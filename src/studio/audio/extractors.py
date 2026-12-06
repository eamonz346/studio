"""Stage 2 音频时间戳提取引擎（Linux CUDA 模型栈、FireRed 远程对齐与离线基线）。

核心功能与职责：
- 通过 Protocol 解耦人声分离、节拍/能量曲线、宏观乐段切分与词句级歌词对齐四大后端
- 实现无外部 GPU 依赖的 NumPy/SciPy 离线信号基线，确保开发测试与兜底可用
- 集成 FireRed v0.2.0 微服务与指纹缓存机制，输出整数毫秒统一基准 `AudioTimeline`

关联功能文档：
- features/02-timeline-and-lyric-alignment.md
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

import numpy as np
from scipy.signal import butter, find_peaks, sosfilt

from studio.audio.lyrics_io import load_lyrics_file
from studio.audio.schemas import (
    AudioTimeline,
    BeatEvent,
    EnergyCurve,
    GapKind,
    GapSegment,
    LyricLine,
    LyricWord,
    SectionSegment,
    TrackMetadata,
)

if TYPE_CHECKING:
    from studio.config import LyricAlignerProviderConfig
    from studio.providers.lyric_aligner import LyricAlignerClient

ExtractorPreset = Literal["auto", "fast_builtin", "linux_gpu_full", "remote_firered"]

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9']+")


class VocalSeparatorBackend(Protocol):
    """Protocol for vocal/accompaniment separation."""

    name: str

    def separate(self, audio_path: Path, work_dir: Path) -> Path:
        """Return path to isolated vocal audio (or original path for no-op)."""
        ...


class BeatAndEnergyBackend(Protocol):
    """Protocol for beat, downbeat, BPM, and energy curve extraction."""

    name: str

    def extract(
        self,
        audio_path: Path,
        duration_ms: int,
    ) -> tuple[float, list[BeatEvent], EnergyCurve]:
        """Return `(bpm, beats, energy_curve)`."""
        ...


class StructureBackend(Protocol):
    """Protocol for macro musical structure segmentation."""

    name: str

    def segment(
        self,
        audio_path: Path,
        duration_ms: int,
        beats: list[BeatEvent],
        energy_curve: EnergyCurve,
    ) -> list[SectionSegment]:
        """Return ordered non-overlapping SectionSegment entries covering `[0, duration_ms]`."""
        ...


class LyricAlignmentBackend(Protocol):
    """Protocol for Chinese/multilingual singing lyric alignment or ASR fallback."""

    name: str

    def align(
        self,
        vocal_audio_path: Path,
        duration_ms: int,
        timed_lines: list[LyricLine],
        plain_lines: list[str],
        energy_curve: EnergyCurve,
    ) -> list[LyricLine]:
        """Return word/line-aligned LyricLine objects."""
        ...


def _module_available(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


def _release_cuda_cache() -> None:
    if not _module_available("torch"):
        return
    import torch  # type: ignore[import-not-found]

    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _probe_audio_stream_meta(audio_path: Path) -> tuple[int, int, int]:
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(audio_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, shell=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"ffprobe failed for {audio_path}: {proc.stderr.strip()}")
    meta: dict[str, Any] = json.loads(proc.stdout)
    audio_streams = [s for s in meta.get("streams", []) if s.get("codec_type") == "audio"]
    if not audio_streams:
        raise RuntimeError(f"No audio stream found in {audio_path}")
    primary = audio_streams[0]
    fmt = meta.get("format", {})
    duration_s = float(primary.get("duration") or fmt.get("duration") or 0.0)
    duration_ms = max(1, int(round(duration_s * 1000.0)))
    sample_rate = int(primary.get("sample_rate") or 44_100)
    channels = int(primary.get("channels") or 2)
    return duration_ms, sample_rate, channels


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def decode_mono_pcm(audio_path: Path, sample_rate: int = 22_050) -> np.ndarray:
    """Decode any FFmpeg-readable audio into float32 mono samples in [-1, 1]."""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(audio_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False, shell=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(f"FFmpeg PCM decode failed: {err}")
    if not proc.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32)


def compute_energy_curve(
    samples: np.ndarray,
    sample_rate: int,
    hop_ms: int = 50,
) -> EnergyCurve:
    """Compute normalized RMS loudness envelope and prominent energy peaks."""
    if samples.size == 0:
        return EnergyCurve(hop_ms=hop_ms, rms_normalized=[], peak_times_ms=[])

    hop_samples = max(1, int(round(sample_rate * hop_ms / 1000.0)))
    frame_count = max(1, (samples.size + hop_samples - 1) // hop_samples)
    padded_len = frame_count * hop_samples
    if samples.size < padded_len:
        padded = np.pad(samples, (0, padded_len - samples.size))
    else:
        padded = samples[:padded_len]

    frames = padded.reshape(frame_count, hop_samples)
    rms = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1))
    max_rms = float(np.max(rms)) if rms.size > 0 else 0.0
    if max_rms > 1e-9:
        norm_rms = np.clip(rms / max_rms, 0.0, 1.0)
    else:
        norm_rms = np.zeros_like(rms)

    min_peak_dist_frames = max(1, 2_000 // hop_ms)
    peaks, _ = find_peaks(norm_rms, height=0.65, prominence=0.15, distance=min_peak_dist_frames)
    peak_times_ms = [int(idx * hop_ms) for idx in peaks.tolist()]

    return EnergyCurve(
        hop_ms=hop_ms,
        rms_normalized=[round(float(val), 4) for val in norm_rms.tolist()],
        peak_times_ms=peak_times_ms,
    )


def _split_lyric_tokens(text: str) -> list[str]:
    tokens = _TOKEN_RE.findall(text.strip())
    if tokens:
        return tokens
    stripped = text.strip()
    return list(stripped) if stripped else []


def distribute_word_timestamps(line: LyricLine) -> LyricLine:
    """Populate character/word-level LyricWord entries evenly if not already present."""
    if line.words:
        return line
    tokens = _split_lyric_tokens(line.text)
    if not tokens:
        return line
    span_ms = max(0, line.end_ms - line.start_ms)
    count = len(tokens)
    words: list[LyricWord] = []
    for idx, token in enumerate(tokens):
        w_start = line.start_ms + (span_ms * idx) // count
        w_end = line.start_ms + (span_ms * (idx + 1)) // count
        if w_end < w_start:
            w_end = w_start
        words.append(LyricWord(word=token, start_ms=w_start, end_ms=w_end))
    return line.model_copy(update={"words": words})


def _estimate_bpm_and_beats_from_samples(
    samples: np.ndarray,
    sample_rate: int,
    duration_ms: int,
) -> tuple[float, list[BeatEvent]]:
    """Pure NumPy/SciPy onset-flux + autocorrelation BPM & beat-grid tracker."""
    if samples.size < sample_rate:
        return 120.0, [
            BeatEvent(
                time_ms=t,
                beat_index=(i % 4) + 1,
                bar_index=(i // 4) + 1,
                is_downbeat=(i % 4 == 0),
                strength=0.6,
            )
            for i, t in enumerate(range(0, duration_ms, 500))
        ]

    n_fft = 1024
    hop = 256
    frame_rate = sample_rate / hop
    usable = (samples.size - n_fft) // hop + 1
    if usable <= 4:
        return 120.0, [
            BeatEvent(time_ms=0, beat_index=1, bar_index=1, is_downbeat=True, strength=0.7)
        ]

    window = np.hanning(n_fft).astype(np.float32)
    idx = np.arange(n_fft)[None, :] + (np.arange(usable) * hop)[:, None]
    frames = samples[idx] * window[None, :]
    mag = np.abs(np.fft.rfft(frames, axis=1))
    log_mag = np.log1p(10.0 * mag)
    flux = np.maximum(0.0, np.diff(log_mag, axis=0, prepend=log_mag[:1])).mean(axis=1)

    max_flux = float(np.max(flux))
    if max_flux > 1e-9:
        flux = flux / max_flux

    # Autocorrelation across 60..180 BPM
    min_lag = max(1, int(round(frame_rate * 60.0 / 180.0)))
    max_lag = max(min_lag + 1, int(round(frame_rate * 60.0 / 60.0)))
    centered = flux - np.mean(flux)
    acf = np.correlate(centered, centered, mode="full")[flux.size - 1 :]

    best_lag = int(round(frame_rate * 60.0 / 120.0))
    if max_lag < acf.size:
        search = acf[min_lag : max_lag + 1]
        if search.size > 0 and float(np.max(search)) > 0.0:
            best_lag = min_lag + int(np.argmax(search))

    period_frames = max(1, best_lag)
    bpm = round(float(60.0 * frame_rate / period_frames), 2)
    bpm = max(60.0, min(180.0, bpm))
    beat_period_ms = int(round(60_000.0 / bpm))

    # Choose phase maximizing onset flux
    best_phase = 0
    best_score = -1.0
    for phase in range(period_frames):
        score = float(np.sum(flux[phase::period_frames]))
        if score > best_score:
            best_score = score
            best_phase = phase

    # Choose downbeat offset in {0, 1, 2, 3} with strongest mean flux
    beat_indices = list(range(best_phase, flux.size, period_frames))
    downbeat_mod = 0
    if len(beat_indices) >= 4:
        mod_scores = [
            float(np.mean(flux[beat_indices[offset::4]])) if beat_indices[offset::4] else 0.0
            for offset in range(4)
        ]
        downbeat_mod = int(np.argmax(mod_scores))

    beats: list[BeatEvent] = []
    first_beat_ms = int(round(best_phase * 1000.0 / frame_rate))
    t_ms = first_beat_ms
    counter = 0
    while t_ms < duration_ms:
        bar_pos = (counter - downbeat_mod) % 4
        bar_idx = max(1, ((counter - downbeat_mod) // 4) + 1)
        flux_idx = min(flux.size - 1, max(0, int(round(t_ms * frame_rate / 1000.0))))
        strength = round(float(np.clip(flux[flux_idx], 0.1, 1.0)), 3)
        beats.append(
            BeatEvent(
                time_ms=t_ms,
                beat_index=bar_pos + 1,
                bar_index=bar_idx,
                is_downbeat=(bar_pos == 0),
                strength=strength,
            )
        )
        counter += 1
        t_ms = first_beat_ms + counter * beat_period_ms

    return bpm, beats


class NoOpSeparatorBackend:
    """Bypass vocal separation when running fast built-in baseline."""

    name = "noop_passthrough"

    def separate(self, audio_path: Path, work_dir: Path) -> Path:
        _ = work_dir
        return audio_path


class AudioSeparatorBackend:
    """Linux/Windows Mel-Band RoFormer vocal separator via python-audio-separator."""

    name = "audio_separator_mel_band_roformer"

    def __init__(self, model_filename: str = "model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt") -> None:
        self._model_filename = model_filename

    def separate(self, audio_path: Path, work_dir: Path) -> Path:
        from audio_separator.separator import Separator  # type: ignore[import-not-found]

        stems_dir = work_dir / "stems"
        stems_dir.mkdir(parents=True, exist_ok=True)
        separator = Separator(output_dir=str(stems_dir), output_format="WAV")
        separator.load_model(model_filename=self._model_filename)
        outputs = separator.separate(str(audio_path))
        _release_cuda_cache()
        for out in outputs:
            out_path = Path(out)
            if not out_path.is_absolute():
                out_path = stems_dir / out_path
            if "vocal" in out_path.name.lower() and out_path.exists():
                return out_path
        return audio_path


class SignalProcessingBeatBackend:
    """Cross-platform built-in beat & energy extractor backed by FFmpeg + NumPy/SciPy."""

    name = "builtin_signal_beat_energy"

    def extract(
        self,
        audio_path: Path,
        duration_ms: int,
    ) -> tuple[float, list[BeatEvent], EnergyCurve]:
        sample_rate = 22_050
        samples = decode_mono_pcm(audio_path, sample_rate=sample_rate)
        energy = compute_energy_curve(samples, sample_rate=sample_rate, hop_ms=50)
        bpm, beats = _estimate_bpm_and_beats_from_samples(
            samples,
            sample_rate=sample_rate,
            duration_ms=duration_ms,
        )
        return bpm, beats, energy


class BeatThisBackend:
    """CPJKU Beat This! deep-learning beat & downbeat tracker."""

    name = "cpjku_beat_this"

    def extract(
        self,
        audio_path: Path,
        duration_ms: int,
    ) -> tuple[float, list[BeatEvent], EnergyCurve]:
        from beat_this.inference import File2Beats  # type: ignore[import-not-found]

        samples = decode_mono_pcm(audio_path, sample_rate=22_050)
        energy = compute_energy_curve(samples, sample_rate=22_050, hop_ms=50)

        tracker = File2Beats(checkpoint_path="final0", dbn=False)
        beats_s, downbeats_s = tracker(str(audio_path))
        _release_cuda_cache()

        downbeat_ms_set = [int(round(float(t) * 1000.0)) for t in downbeats_s]
        beats_ms = [
            int(round(float(t) * 1000.0))
            for t in beats_s
            if 0 <= int(round(float(t) * 1000.0)) < duration_ms
        ]

        if len(beats_ms) >= 2:
            diffs = np.diff(beats_ms)
            median_beat_ms = float(np.median(diffs[diffs > 0])) if np.any(diffs > 0) else 500.0
            bpm = round(max(40.0, min(220.0, 60_000.0 / median_beat_ms)), 2)
        else:
            bpm = 120.0

        events: list[BeatEvent] = []
        bar_index = 0
        beat_in_bar = 0
        for b_ms in beats_ms:
            is_db = any(abs(b_ms - db_ms) <= 60 for db_ms in downbeat_ms_set)
            if is_db or bar_index == 0:
                bar_index += 1
                beat_in_bar = 1
            else:
                beat_in_bar += 1
            events.append(
                BeatEvent(
                    time_ms=b_ms,
                    beat_index=beat_in_bar,
                    bar_index=bar_index,
                    is_downbeat=is_db,
                    strength=0.9 if is_db else 0.65,
                )
            )
        return bpm, events, energy


class EnergyNoveltyStructureBackend:
    """Built-in structural segmentation using energy shifts snapped to downbeats."""

    name = "builtin_energy_structure"

    def segment(
        self,
        audio_path: Path,
        duration_ms: int,
        beats: list[BeatEvent],
        energy_curve: EnergyCurve,
    ) -> list[SectionSegment]:
        _ = audio_path
        if duration_ms <= 12_000 or not energy_curve.rms_normalized:
            avg_e = (
                float(np.mean(energy_curve.rms_normalized))
                if energy_curve.rms_normalized
                else 0.5
            )
            return [
                SectionSegment(
                    section_id="sec_01",
                    label="verse",
                    start_ms=0,
                    end_ms=duration_ms,
                    avg_energy=round(avg_e, 3),
                )
            ]

        rms = np.asarray(energy_curve.rms_normalized, dtype=np.float64)
        hop_ms = energy_curve.hop_ms
        win = max(1, 8_000 // hop_ms)
        min_gap_ms = 12_000

        novelty = np.zeros(rms.size, dtype=np.float64)
        for idx in range(win, rms.size - win):
            left = float(np.mean(rms[idx - win : idx]))
            right = float(np.mean(rms[idx : idx + win]))
            novelty[idx] = abs(right - left)

        peaks, _ = find_peaks(
            novelty,
            prominence=0.08,
            distance=max(1, min_gap_ms // hop_ms),
        )
        downbeats = [b.time_ms for b in beats if b.is_downbeat]

        boundaries = [0]
        for peak_idx in peaks.tolist():
            raw_ms = int(peak_idx * hop_ms)
            snapped = raw_ms
            if downbeats:
                nearest = min(downbeats, key=lambda t: abs(t - raw_ms))
                if abs(nearest - raw_ms) <= 1_500:
                    snapped = nearest
            if snapped - boundaries[-1] >= min_gap_ms and duration_ms - snapped >= 6_000:
                boundaries.append(snapped)
        boundaries.append(duration_ms)

        energies: list[float] = []
        for idx in range(len(boundaries) - 1):
            s_idx = min(rms.size - 1, boundaries[idx] // hop_ms)
            e_idx = max(s_idx + 1, min(rms.size, boundaries[idx + 1] // hop_ms))
            energies.append(float(np.mean(rms[s_idx:e_idx])))

        median_energy = float(np.median(energies)) if energies else 0.5
        sections: list[SectionSegment] = []
        total = len(boundaries) - 1
        for idx in range(total):
            start_ms = boundaries[idx]
            end_ms = boundaries[idx + 1]
            avg_e = round(energies[idx], 3)
            if total == 1:
                label = "verse"
            elif idx == 0 and avg_e < median_energy * 0.9:
                label = "intro"
            elif idx == total - 1 and avg_e < median_energy * 0.9:
                label = "outro"
            elif avg_e >= median_energy * 1.08:
                label = "chorus"
            elif idx >= total - 2 and total >= 4 and avg_e < median_energy:
                label = "bridge"
            else:
                label = "verse"
            sections.append(
                SectionSegment(
                    section_id=f"sec_{idx + 1:02d}",
                    label=label,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    avg_energy=avg_e,
                )
            )
        return sections


class SongFormerBackend:
    """ASLP-lab SongFormer music structure analysis backend (Linux GPU)."""

    name = "aslp_songformer"

    def segment(
        self,
        audio_path: Path,
        duration_ms: int,
        beats: list[BeatEvent],
        energy_curve: EnergyCurve,
    ) -> list[SectionSegment]:
        import os
        from transformers import AutoModel  # type: ignore[import-not-found]

        local_dir = os.environ.get("SONGFORMER_LOCAL_DIR", "ASLP-lab/SongFormer")
        model = AutoModel.from_pretrained(local_dir, trust_remote_code=True)
        if _module_available("torch"):
            import torch

            if torch.cuda.is_available():
                model = model.to("cuda:0")
        model.eval()
        raw_result = model(str(audio_path))
        _release_cuda_cache()

        rms = np.asarray(energy_curve.rms_normalized, dtype=np.float64)
        hop_ms = energy_curve.hop_ms
        sections: list[SectionSegment] = []
        items = raw_result if isinstance(raw_result, list) else raw_result.get("segments", [])
        for idx, item in enumerate(items):
            start_ms = max(0, int(round(float(item["start"]) * 1000.0)))
            end_ms = min(duration_ms, int(round(float(item["end"]) * 1000.0)))
            if end_ms <= start_ms:
                continue
            avg_e = 0.5
            if rms.size > 0:
                s_idx = min(rms.size - 1, start_ms // hop_ms)
                e_idx = max(s_idx + 1, min(rms.size, end_ms // hop_ms))
                avg_e = float(np.mean(rms[s_idx:e_idx]))
            sections.append(
                SectionSegment(
                    section_id=f"sec_{idx + 1:02d}",
                    label=str(item.get("label", "verse")).lower(),
                    start_ms=start_ms,
                    end_ms=end_ms,
                    avg_energy=round(avg_e, 3),
                )
            )
        if not sections:
            return EnergyNoveltyStructureBackend().segment(
                audio_path, duration_ms, beats, energy_curve
            )
        return sections


def refine_lyric_boundaries_with_audio(
    samples: np.ndarray,
    sample_rate: int,
    lines: list[LyricLine],
    duration_ms: int,
    min_gap_ms: int = 60,
) -> list[LyricLine]:
    """Refine timed lyric end_ms to vocal-band energy valleys before the next line's onset."""
    if not lines or samples.size < max(64, sample_rate // 10) or sample_rate < 8_000:
        return lines

    nyq = sample_rate * 0.5
    low_hz = min(300.0, nyq * 0.4)
    high_hz = min(3400.0, nyq * 0.92)
    if low_hz >= high_hz:
        vocal_sig = samples.astype(np.float64)
    else:
        sos = butter(2, [low_hz, high_hz], btype="bandpass", fs=sample_rate, output="sos")
        vocal_sig = sosfilt(sos, samples.astype(np.float64))

    hop_ms = 10
    hop_samples = max(1, int(round(sample_rate * hop_ms / 1000.0)))
    frame_count = max(1, (vocal_sig.size + hop_samples - 1) // hop_samples)
    padded_len = frame_count * hop_samples
    if vocal_sig.size < padded_len:
        padded = np.pad(vocal_sig, (0, padded_len - vocal_sig.size))
    else:
        padded = vocal_sig[:padded_len]
    rms = np.sqrt(np.mean(np.square(padded.reshape(frame_count, hop_samples)), axis=1))

    refined: list[LyricLine] = []
    for idx, line in enumerate(lines):
        next_start = lines[idx + 1].start_ms if idx + 1 < len(lines) else duration_ms
        if next_start - line.start_ms > min_gap_ms + 150:
            hard_cap = min(duration_ms, next_start - min_gap_ms)
        else:
            hard_cap = min(duration_ms, next_start)

        target_end = min(line.end_ms, hard_cap)
        if target_end < line.start_ms:
            target_end = line.start_ms

        s_frame = max(0, min(frame_count - 1, line.start_ms // hop_ms))
        cap_frame = max(s_frame + 1, min(frame_count, hard_cap // hop_ms))
        line_rms = rms[s_frame:cap_frame]
        peak_rms = float(np.max(line_rms)) if line_rms.size > 0 else 0.0

        if peak_rms > 1e-8 and target_end - line.start_ms >= 350:
            # 1) If a long gap/interlude precedes next_start, trim after sustained low vocal energy
            if next_start - line.start_ms > 6_000:
                active = np.where(line_rms >= 0.15 * peak_rms)[0]
                if active.size > 0:
                    last_active_ms = line.start_ms + int((active[-1] + 1) * hop_ms) + 120
                    if line.start_ms + 1_200 <= last_active_ms < target_end - 800:
                        target_end = min(target_end, last_active_ms)

            # 2) Tight transition valley search right before next line's onset
            search_start_ms = max(line.start_ms + 250, next_start - 360)
            search_end_ms = min(target_end, hard_cap)
            if search_end_ms - search_start_ms >= 40:
                v_start = max(0, min(frame_count - 1, search_start_ms // hop_ms))
                v_end = max(v_start + 1, min(frame_count, search_end_ms // hop_ms))
                window_rms = rms[v_start:v_end]
                min_val = float(np.min(window_rms))
                valley_thresh = max(min_val * 1.25, 0.10 * peak_rms)
                quiet_indices = np.where(window_rms <= valley_thresh)[0]
                if quiet_indices.size > 0:
                    valley_rel = int(quiet_indices[0])
                    valley_ms = (v_start + valley_rel) * hop_ms + 20
                else:
                    valley_rel = int(np.argmin(window_rms))
                    valley_ms = (v_start + valley_rel) * hop_ms
                if valley_ms >= line.start_ms + 250:
                    target_end = min(hard_cap, valley_ms)

        refined.append(
            line.model_copy(
                update={
                    "end_ms": max(line.start_ms, target_end),
                    "words": [],
                }
            )
        )
    return refined


class LrcOrProportionalAlignerBackend:
    """Built-in lyric aligner: preserves timed LRC/SRT or aligns plain lyrics over active audio."""

    name = "builtin_lrc_or_proportional"

    def align(
        self,
        vocal_audio_path: Path,
        duration_ms: int,
        timed_lines: list[LyricLine],
        plain_lines: list[str],
        energy_curve: EnergyCurve,
    ) -> list[LyricLine]:
        if timed_lines:
            refined_lines = timed_lines
            if vocal_audio_path.exists():
                samples = decode_mono_pcm(vocal_audio_path, sample_rate=22_050)
                if samples.size > 0:
                    refined_lines = refine_lyric_boundaries_with_audio(
                        samples=samples,
                        sample_rate=22_050,
                        lines=timed_lines,
                        duration_ms=duration_ms,
                    )
            return [distribute_word_timestamps(line) for line in refined_lines]

        if not plain_lines:
            return []

        # Estimate active vocal span from energy envelope (trim leading/trailing low-energy intro/outro)
        active_start_ms = 0
        active_end_ms = duration_ms
        if energy_curve.rms_normalized:
            rms = np.asarray(energy_curve.rms_normalized, dtype=np.float64)
            active_indices = np.where(rms >= 0.12)[0]
            if active_indices.size > 0:
                active_start_ms = int(active_indices[0] * energy_curve.hop_ms)
                active_end_ms = min(
                    duration_ms,
                    int((active_indices[-1] + 1) * energy_curve.hop_ms),
                )
        if active_end_ms - active_start_ms < max(2_000, duration_ms // 4):
            active_start_ms = 0
            active_end_ms = duration_ms

        weights = [max(1, len(_split_lyric_tokens(text))) for text in plain_lines]
        total_weight = sum(weights)
        total_span = max(len(plain_lines), active_end_ms - active_start_ms)

        aligned: list[LyricLine] = []
        cursor = active_start_ms
        accum_weight = 0
        for idx, (text, weight) in enumerate(zip(plain_lines, weights, strict=True)):
            accum_weight += weight
            if idx == len(plain_lines) - 1:
                end_ms = active_end_ms
            else:
                end_ms = active_start_ms + (total_span * accum_weight) // total_weight
            end_ms = max(cursor, min(duration_ms, end_ms))
            line = LyricLine(
                line_id=f"line_{idx + 1:03d}",
                start_ms=cursor,
                end_ms=end_ms,
                text=text,
                has_vocal=True,
                confidence=0.45,
            )
            aligned.append(distribute_word_timestamps(line))
            cursor = end_ms
        return aligned


class Qwen3ForcedAlignerBackend:
    """Alibaba Qwen3-ForcedAligner-0.6B backend with automatic <=175s LRC/window chunking."""

    name = "qwen3_forced_aligner_0_6b"

    def align(
        self,
        vocal_audio_path: Path,
        duration_ms: int,
        timed_lines: list[LyricLine],
        plain_lines: list[str],
        energy_curve: EnergyCurve,
    ) -> list[LyricLine]:
        if not timed_lines and not plain_lines:
            return []

        from qwen_asr import Qwen3ForcedAligner  # type: ignore[import-not-found]

        aligner = Qwen3ForcedAligner.from_pretrained("Qwen/Qwen3-ForcedAligner-0.6B")
        # Group into chunks under 175 seconds to respect Qwen3-ForcedAligner 180s context limit
        source_lines = timed_lines or LrcOrProportionalAlignerBackend().align(
            vocal_audio_path, duration_ms, [], plain_lines, energy_curve
        )
        chunks: list[list[LyricLine]] = []
        current_chunk: list[LyricLine] = []
        chunk_start_ms = source_lines[0].start_ms
        for line in source_lines:
            if current_chunk and (line.end_ms - chunk_start_ms) > 170_000:
                chunks.append(current_chunk)
                current_chunk = [line]
                chunk_start_ms = line.start_ms
            else:
                current_chunk.append(line)
        if current_chunk:
            chunks.append(current_chunk)

        aligned_lines: list[LyricLine] = []
        for chunk_idx, chunk in enumerate(chunks):
            c_start_ms = chunk[0].start_ms
            c_end_ms = min(duration_ms, chunk[-1].end_ms + 500)
            chunk_wav = vocal_audio_path.parent / f".qwen_chunk_{chunk_idx}.wav"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{c_start_ms / 1000.0:.3f}",
                    "-to",
                    f"{c_end_ms / 1000.0:.3f}",
                    "-i",
                    str(vocal_audio_path),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    str(chunk_wav),
                ],
                check=True,
                shell=False,
            )
            full_text = "\n".join(item.text for item in chunk)
            results = aligner.align(audio=str(chunk_wav), text=full_text, language="Chinese")
            chunk_wav.unlink(missing_ok=True)
            word_items = results[0] if results else []
            cursor = 0
            for item in chunk:
                tokens = _split_lyric_tokens(item.text)
                matched = word_items[cursor : cursor + len(tokens)]
                cursor += len(tokens)
                if matched:
                    words = [
                        LyricWord(
                            word=str(getattr(w, "text", tokens[i])),
                            start_ms=c_start_ms + int(round(float(w.start_time) * 1000.0)),
                            end_ms=c_start_ms + int(round(float(w.end_time) * 1000.0)),
                        )
                        for i, w in enumerate(matched)
                    ]
                    aligned_lines.append(
                        LyricLine(
                            line_id=item.line_id,
                            start_ms=words[0].start_ms,
                            end_ms=max(words[-1].end_ms, words[0].start_ms),
                            text=item.text,
                            has_vocal=True,
                            confidence=0.95,
                            words=words,
                        )
                    )
                else:
                    aligned_lines.append(distribute_word_timestamps(item))
        _release_cuda_cache()
        return aligned_lines


class CtcForcedAlignerBackend:
    """MahmoudAshraf97/ctc-forced-aligner backend supporting full-song multilingual alignment."""

    name = "ctc_forced_aligner_mms"

    def align(
        self,
        vocal_audio_path: Path,
        duration_ms: int,
        timed_lines: list[LyricLine],
        plain_lines: list[str],
        energy_curve: EnergyCurve,
    ) -> list[LyricLine]:
        _ = (duration_ms, energy_curve)
        if not timed_lines and not plain_lines:
            return []

        from ctc_forced_aligner import (  # type: ignore[import-not-found]
            generate_emissions,
            get_alignments,
            get_spans,
            load_alignment_model,
            load_audio,
            postprocess_results,
            preprocess_text,
        )

        import torch  # type: ignore[import-not-found]

        device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.float16 if device == "cuda" else torch.float32
        model, tokenizer = load_alignment_model(device, dtype=dtype)
        waveform = load_audio(str(vocal_audio_path), model.dtype, model.device)
        emissions, stride = generate_emissions(model, waveform, batch_size=8)

        source_lines = timed_lines or [
            LyricLine(line_id=f"line_{idx + 1:03d}", start_ms=0, end_ms=0, text=text)
            for idx, text in enumerate(plain_lines)
        ]
        line_texts = [line.text for line in source_lines]
        tokens_starred, text_starred = preprocess_text(
            " ".join(line_texts), romanize=True, language="cmn"
        )
        segments, scores, blank_token = get_alignments(emissions, tokens_starred, tokenizer)
        spans = get_spans(tokens_starred, segments, blank_token)
        word_timestamps = postprocess_results(text_starred, spans, stride, scores)
        _release_cuda_cache()

        aligned: list[LyricLine] = []
        cursor = 0
        for line in source_lines:
            token_count = max(1, len(line.text.split()))
            chunk = word_timestamps[cursor : cursor + token_count]
            cursor += token_count
            if chunk:
                words = [
                    LyricWord(
                        word=str(entry["text"]),
                        start_ms=int(round(float(entry["start"]) * 1000.0)),
                        end_ms=int(round(float(entry["end"]) * 1000.0)),
                    )
                    for entry in chunk
                ]
                aligned.append(
                    LyricLine(
                        line_id=line.line_id,
                        start_ms=words[0].start_ms,
                        end_ms=max(words[-1].end_ms, words[0].start_ms),
                        text=line.text,
                        has_vocal=True,
                        confidence=0.9,
                        words=words,
                    )
                )
            else:
                aligned.append(distribute_word_timestamps(line))
        return aligned


def _select_backends(
    preset: ExtractorPreset,
) -> tuple[
    VocalSeparatorBackend,
    BeatAndEnergyBackend,
    StructureBackend,
    LyricAlignmentBackend,
]:
    if preset == "fast_builtin":
        return (
            NoOpSeparatorBackend(),
            SignalProcessingBeatBackend(),
            EnergyNoveltyStructureBackend(),
            LrcOrProportionalAlignerBackend(),
        )

    effective_preset: ExtractorPreset = "auto" if preset == "remote_firered" else preset

    missing: list[str] = []
    has_sep = _module_available("audio_separator")
    has_beat = _module_available("beat_this")
    has_songformer = _module_available("transformers")
    has_qwen = _module_available("qwen_asr")
    has_ctc = _module_available("ctc_forced_aligner")

    if effective_preset == "linux_gpu_full":
        if not has_sep:
            missing.append("audio-separator")
        if not has_beat:
            missing.append("beat-this")
        if not has_songformer:
            missing.append("transformers (SongFormer)")
        if not (has_qwen or has_ctc):
            missing.append("qwen-asr or ctc-forced-aligner")
        if missing:
            raise RuntimeError(
                "preset='linux_gpu_full' requires Linux ML dependencies that are missing: "
                + ", ".join(missing)
            )

    separator: VocalSeparatorBackend = (
        AudioSeparatorBackend() if has_sep else NoOpSeparatorBackend()
    )
    beat_backend: BeatAndEnergyBackend = (
        BeatThisBackend() if has_beat else SignalProcessingBeatBackend()
    )
    structure_backend: StructureBackend = (
        SongFormerBackend()
        if effective_preset == "linux_gpu_full" and has_songformer
        else EnergyNoveltyStructureBackend()
    )
    if has_qwen:
        lyric_backend: LyricAlignmentBackend = Qwen3ForcedAlignerBackend()
    elif has_ctc:
        lyric_backend = CtcForcedAlignerBackend()
    else:
        lyric_backend = LrcOrProportionalAlignerBackend()

    return separator, beat_backend, structure_backend, lyric_backend


def build_lyric_gaps(
    lyrics: list[LyricLine],
    duration_ms: int,
    short_gap_threshold_ms: int = 1_500,
    interlude_threshold_ms: int = 4_000,
) -> list[GapSegment]:
    """Classify all non-lyric intervals into breath, short_gap, or standalone sections."""
    if duration_ms <= 0:
        return []
    if short_gap_threshold_ms > interlude_threshold_ms:
        raise ValueError(
            "short_gap_threshold_ms must be <= interlude_threshold_ms"
        )

    raw_intervals: list[tuple[int, int]] = []
    if not lyrics:
        raw_intervals.append((0, duration_ms))
    else:
        ordered = sorted(lyrics, key=lambda line: (line.start_ms, line.end_ms))
        if ordered[0].start_ms > 0:
            raw_intervals.append((0, ordered[0].start_ms))
        for idx in range(len(ordered) - 1):
            gap_start = ordered[idx].end_ms
            gap_end = ordered[idx + 1].start_ms
            if gap_end > gap_start:
                raw_intervals.append((gap_start, gap_end))
        if ordered[-1].end_ms < duration_ms:
            raw_intervals.append((ordered[-1].end_ms, duration_ms))

    segments: list[GapSegment] = []
    for start_ms, end_ms in raw_intervals:
        dur = end_ms - start_ms
        if dur <= 0:
            continue
        if dur < short_gap_threshold_ms:
            kind: GapKind = "breath"
            standalone = False
        elif dur < interlude_threshold_ms:
            kind = "short_gap"
            standalone = True
        else:
            if start_ms == 0 and end_ms >= duration_ms:
                kind = "interlude"
            elif start_ms == 0:
                kind = "intro"
            elif end_ms >= duration_ms:
                kind = "outro"
            else:
                kind = "interlude"
            standalone = True
        segments.append(
            GapSegment(
                gap_id=f"gap_{len(segments) + 1:03d}",
                kind=kind,
                start_ms=start_ms,
                end_ms=end_ms,
                duration_ms=dur,
                standalone=standalone,
            )
        )
    return segments


def extract_audio_timeline(
    audio_mp3_path: Path,
    track_id: str | None = None,
    lyrics_path: Path | None = None,
    preset: ExtractorPreset = "auto",
    work_dir: Path | None = None,
    short_gap_threshold_ms: int = 1_500,
    interlude_threshold_ms: int = 4_000,
    lyric_aligner_config: LyricAlignerProviderConfig | None = None,
    force_remote_refresh: bool = False,
    lyric_aligner_client: LyricAlignerClient | None = None,
) -> AudioTimeline:
    """Stage 2 entry point: extract beats, sections, energy curve, and aligned lyrics."""
    if not audio_mp3_path.exists():
        raise FileNotFoundError(f"Audio file not found: {audio_mp3_path}")

    resolved_track_id = track_id or audio_mp3_path.stem
    resolved_work_dir = work_dir or audio_mp3_path.parent
    resolved_work_dir.mkdir(parents=True, exist_ok=True)

    duration_ms, sample_rate_hz, channels = _probe_audio_stream_meta(audio_mp3_path)
    sha256 = _sha256_file(audio_mp3_path)

    has_local_sep = _module_available("audio_separator")
    has_local_align = _module_available("qwen_asr") or _module_available("ctc_forced_aligner")
    remote_configured = (lyric_aligner_client is not None) or (
        lyric_aligner_config is not None and lyric_aligner_config.is_configured
    )
    if preset == "remote_firered" and not remote_configured:
        raise RuntimeError(
            "preset='remote_firered' 需要先在 API 配置中设置 Lyric Aligner FireRed 服务地址。"
        )

    use_firered = (preset == "remote_firered") or (
        preset == "auto" and remote_configured and (not has_local_sep or not has_local_align)
    )

    timed_lines: list[LyricLine] = []
    plain_lines: list[str] = []
    if lyrics_path is not None:
        timed_lines, plain_lines = load_lyrics_file(lyrics_path, track_duration_ms=duration_ms)

    separator, beat_backend, structure_backend, lyric_backend = _select_backends(preset)
    bpm, beats, energy_curve = beat_backend.extract(audio_mp3_path, duration_ms=duration_ms)
    sections = structure_backend.segment(
        audio_mp3_path,
        duration_ms=duration_ms,
        beats=beats,
        energy_curve=energy_curve,
    )

    stems_dir = resolved_work_dir / "stems"
    cached_vocals = stems_dir / "vocals.wav"
    cached_inst = stems_dir / "instrumental.wav"

    if use_firered:
        from studio.config import LyricAlignerProviderConfig
        from studio.providers.lyric_aligner import (
            LyricAlignerClient,
            compute_firered_cache_fingerprint,
            parse_firered_align_lines,
        )

        cfg = lyric_aligner_config or (
            lyric_aligner_client.config
            if lyric_aligner_client is not None
            else LyricAlignerProviderConfig()
        )
        ref_lyrics = (
            "\n".join(line.text for line in timed_lines if line.text.strip())
            if timed_lines
            else "\n".join(text for text in plain_lines if text.strip())
        )
        lyrics_sha256 = hashlib.sha256(ref_lyrics.encode("utf-8")).hexdigest()
        fingerprint = compute_firered_cache_fingerprint(
            audio_sha256=sha256,
            lyrics_sha256=lyrics_sha256,
            uvr_model=cfg.uvr_model,
            asr_backend=cfg.asr_backend,
            punc_backend=cfg.punc_backend,
            language=cfg.language,
            correct_with_ref=cfg.correct_with_ref,
        )

        firered_dir = resolved_work_dir / "firered"
        align_json_path = firered_dir / "align_result.json"
        cache_meta_path = firered_dir / "align_cache_meta.json"
        stems_meta_path = stems_dir / "stems_meta.json"

        cache_hit = False
        if not force_remote_refresh and align_json_path.exists() and cache_meta_path.exists():
            try:
                meta = json.loads(cache_meta_path.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and meta.get("fingerprint") == fingerprint:
                    raw_payload = json.loads(align_json_path.read_text(encoding="utf-8"))
                    if isinstance(raw_payload, dict):
                        lyrics = parse_firered_align_lines(raw_payload, duration_ms=duration_ms)
                        cache_hit = True
            except (OSError, ValueError):
                cache_hit = False

        if cache_hit:
            cache_mode = "hit"
        else:
            client = lyric_aligner_client or LyricAlignerClient(cfg)
            stems_match = False
            if not force_remote_refresh and cached_vocals.exists() and stems_meta_path.exists():
                try:
                    stems_meta = json.loads(stems_meta_path.read_text(encoding="utf-8"))
                    stems_match = (
                        isinstance(stems_meta, dict) and stems_meta.get("audio_sha256") == sha256
                    )
                except (OSError, ValueError):
                    stems_match = False

            if stems_match:
                artifacts = client.align(
                    audio_path=None,
                    work_dir=resolved_work_dir,
                    duration_ms=duration_ms,
                    vocals_path=cached_vocals,
                    instrumental_path=cached_inst if cached_inst.exists() else None,
                    lyrics_text=ref_lyrics or None,
                    song_title=resolved_track_id,
                )
                cache_mode = "mode_b_vocals"
            else:
                artifacts = client.align(
                    audio_path=audio_mp3_path,
                    work_dir=resolved_work_dir,
                    duration_ms=duration_ms,
                    lyrics_text=ref_lyrics or None,
                    song_title=resolved_track_id,
                )
                if artifacts.vocals_path is not None and artifacts.vocals_path.exists():
                    stems_dir.mkdir(parents=True, exist_ok=True)
                    stems_meta_path.write_text(
                        json.dumps(
                            {
                                "audio_sha256": sha256,
                                "uvr_model": cfg.uvr_model,
                                "job_id": artifacts.job_id,
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                cache_mode = "mode_a_full"

            lyrics = artifacts.lines
            firered_dir.mkdir(parents=True, exist_ok=True)
            cache_meta_path.write_text(
                json.dumps(
                    {
                        "fingerprint": fingerprint,
                        "audio_sha256": sha256,
                        "lyrics_sha256": lyrics_sha256,
                        "job_id": artifacts.job_id,
                        "mode_used": cache_mode,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

        extractor_meta: dict[str, str] = {
            "preset": preset,
            "separator": f"firered_bs_roformer ({cfg.uvr_model})",
            "beat_energy": beat_backend.name,
            "structure": structure_backend.name,
            "lyric_aligner": f"firered_asr ({cfg.asr_backend}/{cfg.punc_backend})",
            "firered_cache": cache_mode,
            "has_vocals_stem": "true" if cached_vocals.exists() else "false",
            "has_instrumental_stem": "true" if cached_inst.exists() else "false",
            "short_gap_threshold_ms": str(short_gap_threshold_ms),
            "interlude_threshold_ms": str(interlude_threshold_ms),
        }
    else:
        vocal_path = separator.separate(audio_mp3_path, resolved_work_dir)
        lyrics = lyric_backend.align(
            vocal_audio_path=vocal_path,
            duration_ms=duration_ms,
            timed_lines=timed_lines,
            plain_lines=plain_lines,
            energy_curve=energy_curve,
        )
        extractor_meta = {
            "preset": preset,
            "separator": separator.name,
            "beat_energy": beat_backend.name,
            "structure": structure_backend.name,
            "lyric_aligner": lyric_backend.name,
            "has_vocals_stem": "true" if cached_vocals.exists() else "false",
            "has_instrumental_stem": "true" if cached_inst.exists() else "false",
            "short_gap_threshold_ms": str(short_gap_threshold_ms),
            "interlude_threshold_ms": str(interlude_threshold_ms),
        }

    gaps = build_lyric_gaps(
        lyrics=lyrics,
        duration_ms=duration_ms,
        short_gap_threshold_ms=short_gap_threshold_ms,
        interlude_threshold_ms=interlude_threshold_ms,
    )

    timeline = AudioTimeline(
        track_meta=TrackMetadata(
            track_id=resolved_track_id,
            file_path=str(audio_mp3_path),
            sha256=sha256,
            duration_ms=duration_ms,
            sample_rate_hz=sample_rate_hz,
            channels=channels,
            bpm=bpm,
            time_signature="4/4",
        ),
        beats=beats,
        sections=sections,
        lyrics=lyrics,
        gaps=gaps,
        energy_curve=energy_curve,
        extractor_meta=extractor_meta,
    )

    timeline_path = resolved_work_dir / f"{resolved_track_id}.timeline.json"
    timeline_path.write_text(timeline.model_dump_json(indent=2), encoding="utf-8")
    return timeline
