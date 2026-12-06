"""Stage 1 音频声学准入校验与标准 CBR MP3 转码模块。

核心功能与职责：
- 调用 `ffprobe`/`ffmpeg` 提取时长、码率、采样率、LUFS 响度、真峰值与静音占比
- 使用纯函数 `evaluate_admission` 拦截空文件、视频容器、静音死轨与低码率等不合规输入
- 将合规音频统一转码为 `44,100 Hz` 立体声 `192 kbps CBR MP3` 作为全链路单一时间基准

关联功能文档：
- features/01-audio-preprocess.md
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any

from studio.audio.schemas import (
    AudioAdmissionPolicy,
    PreprocessedAudio,
    PreprocessResult,
    RawAudioProbe,
    ValidationIssue,
)

LOSSLESS_CODECS = frozenset(
    {
        "flac",
        "alac",
        "wavpack",
        "ape",
        "tta",
        "pcm_s16le",
        "pcm_s16be",
        "pcm_s24le",
        "pcm_s24be",
        "pcm_s32le",
        "pcm_s32be",
        "pcm_f32le",
        "pcm_f64le",
        "pcm_u8",
    }
)

_EBUR128_INTEGRATED_RE = re.compile(
    r"Integrated loudness:\s+I:\s+([-+]?\d+(?:\.\d+)?|-inf)\s+LUFS",
    re.MULTILINE,
)
_EBUR128_PEAK_RE = re.compile(
    r"True peak:\s+Peak:\s+([-+]?\d+(?:\.\d+)?|-inf)\s+dBFS",
    re.MULTILINE,
)
_VOLUMEDETECT_MAX_RE = re.compile(
    r"max_volume:\s+([-+]?\d+(?:\.\d+)?|-inf)\s+dB",
)
_SILENCE_START_RE = re.compile(r"silence_start:\s+([-+]?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(
    r"silence_end:\s+([-+]?\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s+([-+]?\d+(?:\.\d+)?)"
)


def _parse_float_or_neg_inf(token: str) -> float:
    if token == "-inf":
        return -120.0
    value = float(token)
    if math.isinf(value) and value < 0:
        return -120.0
    return value


def parse_ffmpeg_acoustic_stats(stderr_text: str, duration_ms: int) -> dict[str, float | None]:
    """Parse integrated LUFS, sample peak, true peak, and silence ratio from FFmpeg stderr."""
    integrated_lufs: float | None = None
    true_peak_dbtp: float | None = None
    peak_dbfs: float | None = None

    lufs_match = _EBUR128_INTEGRATED_RE.search(stderr_text)
    if lufs_match:
        integrated_lufs = _parse_float_or_neg_inf(lufs_match.group(1))

    tp_match = _EBUR128_PEAK_RE.search(stderr_text)
    if tp_match:
        true_peak_dbtp = _parse_float_or_neg_inf(tp_match.group(1))

    vol_match = _VOLUMEDETECT_MAX_RE.search(stderr_text)
    if vol_match:
        peak_dbfs = _parse_float_or_neg_inf(vol_match.group(1))
    elif true_peak_dbtp is not None:
        peak_dbfs = true_peak_dbtp

    duration_s = max(0.0, duration_ms / 1000.0)
    total_silence_s = 0.0
    open_silence_start: float | None = None

    for line in stderr_text.splitlines():
        start_match = _SILENCE_START_RE.search(line)
        if start_match:
            open_silence_start = float(start_match.group(1))
            continue
        end_match = _SILENCE_END_RE.search(line)
        if end_match:
            total_silence_s += float(end_match.group(2))
            open_silence_start = None

    if open_silence_start is not None and duration_s > open_silence_start:
        total_silence_s += duration_s - open_silence_start

    silence_ratio: float | None = None
    if duration_s > 0.0:
        silence_ratio = min(1.0, max(0.0, total_silence_s / duration_s))

    return {
        "integrated_lufs": integrated_lufs,
        "peak_dbfs": peak_dbfs,
        "true_peak_dbtp": true_peak_dbtp,
        "silence_ratio": silence_ratio,
    }


def evaluate_admission(
    probe: RawAudioProbe,
    policy: AudioAdmissionPolicy,
) -> list[ValidationIssue]:
    """Evaluate pure admission rules against probed audio properties."""
    issues: list[ValidationIssue] = []

    if probe.file_size_bytes <= 0:
        issues.append(
            ValidationIssue(
                code="FILE_EMPTY",
                severity="reject",
                message="音频文件为空（0 字节）。",
                suggestion="请检查文件是否完整导出并重新上传。",
                actual=str(probe.file_size_bytes),
                limit="> 0 bytes",
            )
        )
        return issues

    if probe.file_size_bytes > policy.max_file_size_bytes:
        max_mb = policy.max_file_size_bytes / (1024 * 1024)
        actual_mb = probe.file_size_bytes / (1024 * 1024)
        issues.append(
            ValidationIssue(
                code="FILE_TOO_LARGE",
                severity="reject",
                message=f"文件体积过大（{actual_mb:.1f} MB），超出允许上限 {max_mb:.0f} MB。",
                suggestion="请先导出为标准音频文件（如 FLAC / WAV / 320k MP3）后再上传。",
                actual=f"{actual_mb:.2f} MB",
                limit=f"<= {max_mb:.0f} MB",
            )
        )

    if probe.has_video_stream and not policy.allow_video_container:
        issues.append(
            ValidationIssue(
                code="VIDEO_CONTAINER_NOT_ALLOWED",
                severity="reject",
                message="检测到视频流，当前预处理仅接收纯音频文件（已排除内嵌专辑封面）。",
                suggestion="请提取纯音频文件（.mp3 / .wav / .flac / .m4a）后重试。",
                actual=probe.container_format,
                limit="audio-only container",
            )
        )

    if not probe.has_audio_stream:
        issues.append(
            ValidationIssue(
                code="NO_AUDIO_STREAM",
                severity="reject",
                message="文件中未检测到有效音频流。",
                suggestion="请确认文件未损坏且包含有效音轨。",
            )
        )
        return issues

    if probe.duration_ms < policy.min_duration_ms:
        issues.append(
            ValidationIssue(
                code="DURATION_TOO_SHORT",
                severity="reject",
                message=(
                    f"音频时长过短（{probe.duration_ms} ms），"
                    f"低于 MiniMax H3 最短单段分镜要求（{policy.min_duration_ms} ms）。"
                ),
                suggestion="请提供不少于 4 秒的完整歌曲或音频片段。",
                actual=f"{probe.duration_ms} ms",
                limit=f">= {policy.min_duration_ms} ms",
            )
        )
    elif probe.duration_ms > policy.max_duration_ms:
        issues.append(
            ValidationIssue(
                code="DURATION_TOO_LONG",
                severity="reject",
                message=(
                    f"音频时长过长（{probe.duration_ms / 1000:.1f} s），"
                    f"超出单曲处理上限（{policy.max_duration_ms / 1000:.0f} s）。"
                ),
                suggestion="请裁剪为不超过 10 分钟的歌曲或拆分段落处理。",
                actual=f"{probe.duration_ms} ms",
                limit=f"<= {policy.max_duration_ms} ms",
            )
        )

    if probe.channels <= 0:
        issues.append(
            ValidationIssue(
                code="INVALID_CHANNELS",
                severity="reject",
                message=f"音频声道数异常（{probe.channels}）。",
                suggestion="请重新导出单声道或立体声音频。",
                actual=str(probe.channels),
                limit=">= 1",
            )
        )

    if probe.sample_rate_hz < policy.min_sample_rate_hz:
        issues.append(
            ValidationIssue(
                code="SAMPLE_RATE_TOO_LOW",
                severity="reject",
                message=(
                    f"采样率过低（{probe.sample_rate_hz} Hz），"
                    f"低于最低要求 {policy.min_sample_rate_hz} Hz，会导致节拍与歌词对齐失真。"
                ),
                suggestion="请提供 44.1 kHz 或 48 kHz 原始音源。",
                actual=f"{probe.sample_rate_hz} Hz",
                limit=f">= {policy.min_sample_rate_hz} Hz",
            )
        )
    elif probe.sample_rate_hz < policy.recommended_sample_rate_hz:
        issues.append(
            ValidationIssue(
                code="SAMPLE_RATE_BELOW_RECOMMENDED",
                severity="warn",
                message=f"音频采样率为 {probe.sample_rate_hz} Hz，低于建议的 44.1 kHz。",
                suggestion="仍可继续处理，但如有条件建议更换 44.1 kHz 及以上音源。",
                actual=f"{probe.sample_rate_hz} Hz",
                limit=f">= {policy.recommended_sample_rate_hz} Hz",
            )
        )

    if (
        not probe.is_lossless_codec
        and probe.bitrate_bps is not None
        and probe.bitrate_bps < policy.min_lossy_bitrate_bps
    ):
        issues.append(
            ValidationIssue(
                code="BITRATE_TOO_LOW",
                severity="reject",
                message=(
                    f"有损音频码率过低（{probe.bitrate_bps // 1000} kbps），"
                    f"低于最低要求 {policy.min_lossy_bitrate_bps // 1000} kbps。"
                ),
                suggestion="请提供更高码率音频（建议 >= 192 kbps 或无损 FLAC/WAV）。",
                actual=f"{probe.bitrate_bps} bps",
                limit=f">= {policy.min_lossy_bitrate_bps} bps",
            )
        )

    silent_reasons: list[str] = []
    if (
        probe.integrated_lufs is not None
        and probe.integrated_lufs < policy.min_integrated_lufs
    ):
        silent_reasons.append(f"整体响度 {probe.integrated_lufs:.1f} LUFS < {policy.min_integrated_lufs} LUFS")
    if probe.peak_dbfs is not None and probe.peak_dbfs < policy.min_peak_dbfs:
        silent_reasons.append(f"峰值电平 {probe.peak_dbfs:.1f} dBFS < {policy.min_peak_dbfs} dBFS")
    if probe.silence_ratio is not None and probe.silence_ratio > policy.max_silence_ratio:
        silent_reasons.append(
            f"静音占比 {probe.silence_ratio * 100:.1f}% > {policy.max_silence_ratio * 100:.0f}%"
        )

    if silent_reasons:
        issues.append(
            ValidationIssue(
                code="AUDIO_TOO_SILENT",
                severity="reject",
                message="检测到静音或极微弱音轨：" + "；".join(silent_reasons) + "。",
                suggestion="请检查是否导出了空音轨或音量过低的工程文件。",
            )
        )

    if (
        probe.true_peak_dbtp is not None
        and probe.true_peak_dbtp > policy.max_true_peak_dbtp
    ):
        issues.append(
            ValidationIssue(
                code="AUDIO_CLIPPING_DETECTED",
                severity="warn",
                message=(
                    f"检测到峰值削波失真（True Peak = {probe.true_peak_dbtp:+.2f} dBTP），"
                    "可能轻微影响人声分离质量。"
                ),
                suggestion="建议在母带导出时留出 -1 dBTP 余量，当前可继续处理。",
                actual=f"{probe.true_peak_dbtp:+.2f} dBTP",
                limit=f"<= {policy.max_true_peak_dbtp:+.2f} dBTP",
            )
        )

    return issues


def _run_ffprobe_json(input_path: Path) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(input_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, shell=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise ValueError(f"ffprobe failed for {input_path}: {proc.stderr.strip()}")
    data: dict[str, Any] = json.loads(proc.stdout)
    return data


def _compute_file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def probe_audio_file(
    input_path: Path,
    policy: AudioAdmissionPolicy | None = None,
) -> RawAudioProbe:
    """Probe container, stream, and acoustic metadata via ffprobe + ffmpeg."""
    _ = policy or AudioAdmissionPolicy()
    file_size = input_path.stat().st_size
    if file_size <= 0:
        return RawAudioProbe(
            source_path=str(input_path),
            file_size_bytes=0,
            container_format="unknown",
            has_audio_stream=False,
            has_video_stream=False,
        )

    meta = _run_ffprobe_json(input_path)
    streams: list[dict[str, Any]] = meta.get("streams", [])
    fmt: dict[str, Any] = meta.get("format", {})

    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    real_video_streams = [
        s
        for s in streams
        if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic", 0) != 1
    ]

    container_format = str(fmt.get("format_name", "unknown"))
    has_audio = len(audio_streams) > 0
    has_video = len(real_video_streams) > 0

    if not has_audio:
        return RawAudioProbe(
            source_path=str(input_path),
            file_size_bytes=file_size,
            container_format=container_format,
            has_audio_stream=False,
            has_video_stream=has_video,
        )

    primary = audio_streams[0]
    codec_name = str(primary.get("codec_name", "")).lower() or None
    is_lossless = codec_name in LOSSLESS_CODECS if codec_name else False

    duration_s_raw = primary.get("duration") or fmt.get("duration") or "0"
    duration_ms = max(0, int(round(float(duration_s_raw) * 1000.0)))
    sample_rate_hz = int(primary.get("sample_rate") or 0)
    channels = int(primary.get("channels") or 0)

    raw_bitrate = primary.get("bit_rate") or fmt.get("bit_rate")
    bitrate_bps = int(raw_bitrate) if raw_bitrate is not None else None

    acoustic_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-i",
        str(input_path),
        "-vn",
        "-af",
        "ebur128=peak=true,silencedetect=noise=-50dB:d=0.5,volumedetect",
        "-f",
        "null",
        "-",
    ]
    acoustic_proc = subprocess.run(
        acoustic_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        shell=False,
    )
    stats = parse_ffmpeg_acoustic_stats(acoustic_proc.stderr, duration_ms=duration_ms)

    return RawAudioProbe(
        source_path=str(input_path),
        file_size_bytes=file_size,
        container_format=container_format,
        has_audio_stream=True,
        has_video_stream=has_video,
        codec_name=codec_name,
        is_lossless_codec=is_lossless,
        duration_ms=duration_ms,
        sample_rate_hz=sample_rate_hz,
        channels=channels,
        bitrate_bps=bitrate_bps,
        integrated_lufs=stats["integrated_lufs"],
        peak_dbfs=stats["peak_dbfs"],
        true_peak_dbtp=stats["true_peak_dbtp"],
        silence_ratio=stats["silence_ratio"],
    )


def transcode_to_standard_mp3(
    input_path: Path,
    output_mp3_path: Path,
    policy: AudioAdmissionPolicy,
    track_id: str | None = None,
) -> PreprocessedAudio:
    """Transcode validated audio to standardized CBR MP3 without destructive loudnorm."""
    output_mp3_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(input_path),
        "-vn",
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-c:a",
        "libmp3lame",
        "-ar",
        str(policy.target_sample_rate_hz),
        "-ac",
        str(policy.target_channels),
        "-b:a",
        f"{policy.target_cbr_bitrate_kbps}k",
        str(output_mp3_path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        shell=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg MP3 transcode failed: {proc.stderr.strip()}")

    mp3_meta = _run_ffprobe_json(output_mp3_path)
    mp3_streams = [s for s in mp3_meta.get("streams", []) if s.get("codec_type") == "audio"]
    if not mp3_streams:
        raise RuntimeError(f"Transcoded MP3 has no audio stream: {output_mp3_path}")

    stream = mp3_streams[0]
    fmt = mp3_meta.get("format", {})
    duration_s = float(stream.get("duration") or fmt.get("duration") or 0.0)
    duration_ms = max(1, int(round(duration_s * 1000.0)))
    start_time_s = float(stream.get("start_time") or fmt.get("start_time") or 0.0)
    encoder_delay_ms = max(0, int(round(start_time_s * 1000.0)))
    resolved_track_id = track_id or input_path.stem

    return PreprocessedAudio(
        track_id=resolved_track_id,
        source_path=str(input_path),
        mp3_path=str(output_mp3_path),
        sha256=_compute_file_sha256(output_mp3_path),
        duration_ms=duration_ms,
        sample_rate_hz=int(stream.get("sample_rate") or policy.target_sample_rate_hz),
        channels=int(stream.get("channels") or policy.target_channels),
        bitrate_kbps=policy.target_cbr_bitrate_kbps,
        encoder_delay_ms=encoder_delay_ms,
    )


def preprocess_audio(
    input_path: Path,
    output_dir: Path,
    policy: AudioAdmissionPolicy | None = None,
    track_id: str | None = None,
) -> PreprocessResult:
    """Stage 1 entry point: validate audio rules and standardize accepted audio to CBR MP3."""
    active_policy = policy or AudioAdmissionPolicy()
    resolved_track_id = track_id or input_path.stem

    if not input_path.exists() or not input_path.is_file():
        return PreprocessResult(
            accepted=False,
            issues=[
                ValidationIssue(
                    code="FILE_NOT_FOUND",
                    severity="reject",
                    message=f"找不到音频文件：{input_path}",
                    suggestion="请确认文件路径正确且文件存在。",
                )
            ],
            probe=None,
            audio=None,
        )

    try:
        probe = probe_audio_file(input_path, policy=active_policy)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return PreprocessResult(
            accepted=False,
            issues=[
                ValidationIssue(
                    code="AUDIO_DECODE_FAILED",
                    severity="reject",
                    message=f"音频文件无法解析或已损坏：{exc}",
                    suggestion="请确认文件为未加密的标准音频格式（mp3/wav/flac/m4a）。",
                )
            ],
            probe=None,
            audio=None,
        )

    issues = evaluate_admission(probe, active_policy)
    has_reject = any(issue.severity == "reject" for issue in issues)
    if has_reject:
        return PreprocessResult(
            accepted=False,
            issues=issues,
            probe=probe,
            audio=None,
        )

    output_mp3 = output_dir / f"{resolved_track_id}.mp3"
    standardized = transcode_to_standard_mp3(
        input_path=input_path,
        output_mp3_path=output_mp3,
        policy=active_policy,
        track_id=resolved_track_id,
    )
    result = PreprocessResult(
        accepted=True,
        issues=issues,
        probe=probe,
        audio=standardized,
    )
    manifest_path = output_dir / f"{resolved_track_id}.preprocess.json"
    manifest_path.write_text(
        result.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return result
