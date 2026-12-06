"""Stage 7 完整 MV 合成、Clean Master 缓存、动态字幕/叠层与 NLE 导出打包服务。

核心功能与职责：
- 校验全曲分镜视频就绪度并生成基于 `24fps` 目标帧数的 FFmpeg 裁尾/补帧/拼接计划
- 维护无字幕 Clean Master 指纹缓存（每曲最多 2 份），加速后续字幕样式微调重渲染
- 烧录动态 ASS 字幕/自定义字体/外部透明叠层并回贴原曲音频，同时支持一键导出 NLE ZIP 包

关联功能文档：
- features/09-mv-assembly-and-export.md
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from studio.ai.schemas import (
    AudioSourceMode,
    MvAssembleRequest,
    MvAssembleResponse,
    MvAssemblyClipSpec,
    MvAssemblyPlan,
    MvAssemblyReadiness,
    OutputResolutionPreset,
)
from studio.audio.h3_grid import H3_FPS, frames_24fps_to_ms
from studio.audio.schemas import AudioTimeline, LyricLine, StoryboardPlan
from studio.db.repository import StudioRepository
from studio.db.schemas import MediaAssetRecord, MvScriptRecord
from studio.providers.base import ProviderError, ProviderValidationError
from studio.subtitles.ass_compiler import compile_ass_document, format_ass_timestamp
from studio.subtitles.exporters import export_cmx3600_edl, export_lrc, export_srt
from studio.subtitles.fonts import get_glyph_renderer, resolve_font, stage_fonts_dir
from studio.subtitles.markup import escape_ass_text
from studio.subtitles.overlays import get_track_overlay, prepare_png_zip_sequence
from studio.subtitles.schemas import SubtitleRenderMode, SubtitleStyleConfig

_IGNORED_SOURCE_SUFFIXES = {".json", ".lrc", ".txt", ".srt", ".ass"}
_MAX_CACHED_MASTERS_PER_TRACK = 2


def _even_dim(value: int, fallback: int) -> int:
    resolved = value if value > 1 else fallback
    even = resolved - (resolved % 2)
    return max(2, even)


def resolve_output_dimensions(
    native_width: int,
    native_height: int,
    preset: OutputResolutionPreset,
) -> tuple[int, int]:
    """Compute even output (width, height) for native, 720p, or 1080p presets."""
    w = _even_dim(native_width, 832)
    h = _even_dim(native_height, 480)
    if preset == "native":
        return w, h

    ratio = w / h if h > 0 else 16 / 9
    if preset == "720p":
        if ratio > 1.15:
            return 1280, 720
        if ratio < 0.87:
            return 720, 1280
        return 720, 720

    if ratio > 1.15:
        return 1920, 1080
    if ratio < 0.87:
        return 1080, 1920
    return 1080, 1080


def build_mv_assembly_plan(
    *,
    script: MvScriptRecord,
    storyboard: StoryboardPlan,
    video_assets_by_shot: dict[str, MediaAssetRecord],
    output_resolution: OutputResolutionPreset = "native",
    fps: int = H3_FPS,
) -> MvAssemblyPlan:
    """Build deterministic frame-exact trim/pad/concat assembly plan from storyboard & assets."""
    ordered_shots = sorted(storyboard.shots, key=lambda s: s.index)
    missing_shot_ids: list[str] = []
    warnings: list[str] = []
    clips: list[MvAssemblyClipSpec] = []

    native_width = 0
    native_height = 0
    total_target_frames = 0
    total_source_frames = 0
    total_trimmed_frames = 0

    for shot in ordered_shots:
        asset = video_assets_by_shot.get(shot.shot_id)
        if asset is None:
            missing_shot_ids.append(shot.shot_id)
            continue

        if native_width <= 0 and asset.width and asset.height:
            native_width = asset.width
            native_height = asset.height

        source_frames = (
            asset.frame_count
            if asset.frame_count is not None and asset.frame_count > 0
            else shot.h3_actual_frames
        )
        target_frames = shot.target_frames_24fps
        trim_tail_frames = max(0, source_frames - target_frames)
        pad_tail_frames = max(0, target_frames - source_frames)

        if pad_tail_frames > 0:
            warnings.append(
                f"分镜 {shot.shot_id} 源视频帧数 ({source_frames}) 少于目标帧数 ({target_frames})，"
                f"将使用末帧定格补齐 {pad_tail_frames} 帧以防止音画漂移。"
            )

        total_target_frames += target_frames
        total_source_frames += source_frames
        total_trimmed_frames += trim_tail_frames

        clips.append(
            MvAssemblyClipSpec(
                shot_id=shot.shot_id,
                shot_index=shot.index,
                asset_id=asset.asset_id,
                file_path=asset.file_path,
                music_start_ms=shot.music_start_ms,
                music_end_ms=shot.music_end_ms,
                target_frames=target_frames,
                source_frames=source_frames,
                trim_tail_frames=trim_tail_frames,
                pad_tail_frames=pad_tail_frames,
                width=asset.width,
                height=asset.height,
            )
        )

    output_width, output_height = resolve_output_dimensions(
        native_width, native_height, output_resolution
    )
    expected_duration_ms = frames_24fps_to_ms(total_target_frames) if total_target_frames > 0 else 0

    return MvAssemblyPlan(
        script_id=script.script_id,
        track_id=script.track_id,
        fps=fps,
        output_width=output_width,
        output_height=output_height,
        total_shots=len(ordered_shots),
        ready_shots=len(clips),
        total_target_frames=total_target_frames,
        total_source_frames=total_source_frames,
        total_trimmed_frames=total_trimmed_frames,
        expected_duration_ms=expected_duration_ms,
        missing_shot_ids=missing_shot_ids,
        warnings=warnings,
        clips=clips,
    )


def build_clip_normalize_vf(
    *,
    target_frames: int,
    pad_tail_frames: int,
    width: int,
    height: int,
    fps: int = H3_FPS,
) -> str:
    """Build per-clip FFmpeg filtergraph string normalizing frame count, fps, resolution, and pixel format."""
    parts: list[str] = []
    if pad_tail_frames > 0:
        parts.append(f"tpad=stop_mode=clone:stop={pad_tail_frames}")
    parts.extend(
        [
            f"trim=start_frame=0:end_frame={target_frames}",
            "setpts=PTS-STARTPTS",
            f"fps={fps}",
            f"scale={width}:{height}:force_original_aspect_ratio=decrease",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black",
            "setsar=1",
            "format=yuv420p",
        ]
    )
    return ",".join(parts)


def build_ass_subtitles_from_lyrics(
    lyrics: list[LyricLine],
    *,
    width: int,
    height: int,
) -> str:
    """Build a UTF-8 ASS subtitle script for simple/legacy lyric burn-in calls."""
    font_size = max(20, round(height * 0.055))
    margin_v = max(18, round(height * 0.05))
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,Noto Sans CJK SC,{font_size},&H00FFFFFF,&H000000FF,&H00141414,"
        f"&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,24,24,{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for entry in sorted(lyrics, key=lambda line: (line.start_ms, line.end_ms)):
        clean_text = escape_ass_text(entry.text).strip()
        if not clean_text:
            continue
        start_ts = format_ass_timestamp(entry.start_ms)
        end_ms = max(entry.start_ms + 200, entry.end_ms)
        end_ts = format_ass_timestamp(end_ms)
        lines.append(f"Dialogue: 0,{start_ts},{end_ts},Default,,0,0,0,,{clean_text}")
    return "\n".join(lines) + "\n"


def _find_original_source_audio(track_dir: Path) -> Path | None:
    if not track_dir.exists():
        return None
    candidates = sorted(
        p
        for p in track_dir.glob("source.*")
        if p.is_file() and p.suffix.lower() not in _IGNORED_SOURCE_SUFFIXES
    )
    return candidates[0] if candidates else None


def resolve_track_audio_path(
    workspace_dir: Path,
    track_id: str,
    audio_source: AudioSourceMode,
) -> tuple[Path, AudioSourceMode]:
    """Resolve the requested track audio file (original upload or standardized CBR MP3)."""
    track_dir = workspace_dir / "tracks" / track_id
    original_path = _find_original_source_audio(track_dir)
    mp3_path = track_dir / f"{track_id}.mp3"

    if audio_source == "original" and original_path is not None:
        return original_path, "original"
    if mp3_path.is_file():
        return mp3_path, "standardized_mp3"
    if original_path is not None:
        return original_path, "original"
    raise FileNotFoundError(f"未找到音轨 '{track_id}' 的原曲或标准音频文件。")


def resolve_script_video_assets(
    repo: StudioRepository,
    script: MvScriptRecord,
) -> dict[str, MediaAssetRecord]:
    """Resolve the existing shot_video asset for each shot in an MvScriptRecord."""
    resolved: dict[str, MediaAssetRecord] = {}
    for sp in script.shots:
        candidate: MediaAssetRecord | None = None
        if sp.selected_video_asset_id:
            selected = repo.get_asset(sp.selected_video_asset_id)
            if selected is not None and selected.media_type == "video":
                try:
                    if repo.resolve_asset_path(selected).is_file():
                        candidate = selected
                except ValueError:
                    candidate = None
        if candidate is None:
            fallbacks = repo.list_assets(
                media_type="video",
                role="shot_video",
                track_id=script.track_id,
                shot_id=sp.shot_id,
                limit=5,
            )
            for fb in fallbacks:
                try:
                    if repo.resolve_asset_path(fb).is_file():
                        candidate = fb
                        break
                except ValueError:
                    continue
        if candidate is not None:
            resolved[sp.shot_id] = candidate
    return resolved


def _load_storyboard(workspace_dir: Path, track_id: str) -> StoryboardPlan:
    sb_path = workspace_dir / "tracks" / track_id / f"{track_id}.storyboard.json"
    if not sb_path.is_file():
        raise FileNotFoundError(f"未找到音轨 '{track_id}' 的阶段 3 分镜规划文件。")
    return StoryboardPlan.model_validate_json(sb_path.read_text(encoding="utf-8"))


def _load_timeline_if_present(workspace_dir: Path, track_id: str) -> AudioTimeline | None:
    tl_path = workspace_dir / "tracks" / track_id / f"{track_id}.timeline.json"
    if not tl_path.is_file():
        return None
    try:
        return AudioTimeline.model_validate_json(tl_path.read_text(encoding="utf-8"))
    except ValueError:
        return None


def _compute_master_fingerprint(
    plan: MvAssemblyPlan,
    asset_by_shot_id: dict[str, MediaAssetRecord],
) -> str:
    payload = {
        "w": plan.output_width,
        "h": plan.output_height,
        "fps": plan.fps,
        "clips": [
            {
                "shot_id": clip.shot_id,
                "asset_id": clip.asset_id,
                "sha256": asset_by_shot_id[clip.shot_id].sha256,
                "target_frames": clip.target_frames,
                "pad_tail_frames": clip.pad_tail_frames,
            }
            for clip in plan.clips
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _get_master_cache_path(workspace_dir: Path, track_id: str, fingerprint: str) -> Path:
    return workspace_dir / "tracks" / track_id / "masters" / f"master_{fingerprint}.mp4"


def _prune_old_masters(masters_dir: Path, keep_count: int = _MAX_CACHED_MASTERS_PER_TRACK) -> None:
    if not masters_dir.is_dir():
        return
    files = sorted(
        (p for p in masters_dir.glob("master_*.mp4") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in files[keep_count:]:
        stale.unlink(missing_ok=True)


def _run_ffmpeg(argv: list[str], *, cwd: Path | None = None, timeout: int = 240) -> None:
    proc = subprocess.run(
        argv,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise ProviderError(f"FFmpeg 执行失败 (code={proc.returncode}): {err[-500:]}")


def _ensure_clean_master(
    *,
    plan: MvAssemblyPlan,
    asset_by_shot_id: dict[str, MediaAssetRecord],
    repo: StudioRepository,
    workspace_dir: Path,
    tmp_dir: Path,
    use_master_cache: bool,
) -> tuple[Path, bool]:
    """Return `(clean_master_mp4_path, used_cache)` with high-quality frame-exact stitching."""
    fingerprint = _compute_master_fingerprint(plan, asset_by_shot_id)
    cached_path = _get_master_cache_path(workspace_dir, plan.track_id, fingerprint)
    if use_master_cache and cached_path.is_file() and cached_path.stat().st_size > 1024:
        return cached_path, True

    seg_dir = tmp_dir / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    concat_lines: list[str] = []

    for idx, clip in enumerate(plan.clips, start=1):
        src_asset = asset_by_shot_id[clip.shot_id]
        abs_clip_path = repo.resolve_asset_path(src_asset)
        seg_name = f"seg_{idx:04d}.mp4"
        seg_path = seg_dir / seg_name
        vf = build_clip_normalize_vf(
            target_frames=clip.target_frames,
            pad_tail_frames=clip.pad_tail_frames,
            width=plan.output_width,
            height=plan.output_height,
            fps=plan.fps,
        )
        seg_argv = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(abs_clip_path),
            "-vf",
            vf,
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "15",
            "-bf",
            "0",
            "-g",
            str(plan.fps),
            "-sc_threshold",
            "0",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(plan.fps),
            "-video_track_timescale",
            "24000",
            str(seg_path),
        ]
        _run_ffmpeg(seg_argv, timeout=180)
        if not seg_path.is_file():
            raise ProviderError(f"FFmpeg 未生成分段视频: {seg_name}")
        concat_lines.append(f"file '{seg_name}'")

    concat_list_path = seg_dir / "concat_list.txt"
    concat_list_path.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
    raw_master = tmp_dir / "clean_master.mp4"
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            "concat_list.txt",
            "-c:v",
            "copy",
            str(raw_master),
        ],
        cwd=seg_dir,
        timeout=180,
    )
    if not raw_master.is_file():
        raise ProviderError("FFmpeg 未能生成 Clean Master 无字幕母版。")

    if use_master_cache:
        cached_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_cache = cached_path.with_suffix(".mp4.tmp")
        shutil.copy2(raw_master, tmp_cache)
        tmp_cache.replace(cached_path)
        _prune_old_masters(cached_path.parent)
        return cached_path, False

    return raw_master, False


def preview_mv_assembly_readiness(
    *,
    script_id: str,
    workspace_dir: Path,
    repo: StudioRepository,
    output_resolution: OutputResolutionPreset = "native",
) -> MvAssemblyReadiness:
    """Inspect whether all shot videos, track audio, lyrics, and Clean Master cache are ready."""
    script = repo.get_mv_script(script_id)
    if script is None:
        raise KeyError(f"Script '{script_id}' not found.")

    storyboard = _load_storyboard(workspace_dir, script.track_id)
    video_assets_by_shot = resolve_script_video_assets(repo, script)
    plan = build_mv_assembly_plan(
        script=script,
        storyboard=storyboard,
        video_assets_by_shot=video_assets_by_shot,
        output_resolution=output_resolution,
    )

    track_dir = workspace_dir / "tracks" / script.track_id
    original_audio_available = _find_original_source_audio(track_dir) is not None
    mp3_available = (track_dir / f"{script.track_id}.mp3").is_file()
    audio_available = original_audio_available or mp3_available

    timeline = _load_timeline_if_present(workspace_dir, script.track_id)
    non_empty_lyrics = [line for line in timeline.lyrics if line.text.strip()] if timeline else []
    translated_count = sum(1 for line in non_empty_lyrics if (line.translated_text or "").strip())

    ready = (
        plan.total_shots > 0
        and len(plan.missing_shot_ids) == 0
        and audio_available
    )
    cached_master_available = False
    if ready and len(plan.clips) == plan.total_shots:
        fp = _compute_master_fingerprint(plan, video_assets_by_shot)
        cached_path = _get_master_cache_path(workspace_dir, script.track_id, fp)
        cached_master_available = cached_path.is_file() and cached_path.stat().st_size > 1024

    return MvAssemblyReadiness(
        ready=ready,
        script_id=script.script_id,
        track_id=script.track_id,
        audio_available=audio_available,
        original_audio_available=original_audio_available,
        lyrics_available=bool(non_empty_lyrics),
        total_lyrics_count=len(non_empty_lyrics),
        translated_lyrics_count=translated_count,
        cached_master_available=cached_master_available,
        plan=plan,
    )


def _resolve_effective_subtitle_config(request: MvAssembleRequest) -> SubtitleStyleConfig:
    if request.subtitle_config is not None:
        return request.subtitle_config
    if request.burn_lyrics:
        return SubtitleStyleConfig(render_mode="ass_burn_in")
    return SubtitleStyleConfig(render_mode="none")


def assemble_full_mv(
    *,
    request: MvAssembleRequest,
    workspace_dir: Path,
    repo: StudioRepository,
) -> MvAssembleResponse:
    """Trim 17n+5 tail frames, reuse Clean Master cache, composite dynamic subtitles/overlays, and mux audio."""
    if shutil.which("ffmpeg") is None:
        raise ProviderError("未检测到 ffmpeg，无法合成完整 MV。")

    script = repo.get_mv_script(request.script_id)
    if script is None:
        raise KeyError(f"Script '{request.script_id}' not found.")

    storyboard = _load_storyboard(workspace_dir, script.track_id)
    audio_path, audio_source_used = resolve_track_audio_path(
        workspace_dir, script.track_id, request.audio_source
    )
    video_assets_by_shot = resolve_script_video_assets(repo, script)
    plan = build_mv_assembly_plan(
        script=script,
        storyboard=storyboard,
        video_assets_by_shot=video_assets_by_shot,
        output_resolution=request.output_resolution,
    )

    if plan.total_shots == 0:
        raise ProviderValidationError(f"分镜规划 '{script.track_id}' 不包含任何镜头。")
    if plan.missing_shot_ids:
        preview_missing = ", ".join(plan.missing_shot_ids[:8])
        suffix = f" 等共 {len(plan.missing_shot_ids)} 个镜头" if len(plan.missing_shot_ids) > 8 else ""
        raise ProviderValidationError(
            f"尚有分镜未生成视频，无法合成完整 MV：{preview_missing}{suffix}"
        )

    sub_cfg = _resolve_effective_subtitle_config(request)
    job = repo.create_job(
        job_type="mv_assemble",
        provider="ffmpeg",
        model="libx264+aac",
        status="running",
        track_id=script.track_id,
        script_id=script.script_id,
        request_payload=request.model_dump(),
    )

    try:
        timeline = _load_timeline_if_present(workspace_dir, script.track_id)
        has_lyrics = bool(timeline and any(line.text.strip() for line in timeline.lyrics))
        effective_mode: SubtitleRenderMode = "none"

        with tempfile.TemporaryDirectory(prefix="studio_mv_assemble_") as tmp:
            tmp_dir = Path(tmp)
            master_path, used_master_cache = _ensure_clean_master(
                plan=plan,
                asset_by_shot_id=video_assets_by_shot,
                repo=repo,
                workspace_dir=workspace_dir,
                tmp_dir=tmp_dir,
                use_master_cache=request.use_master_cache,
            )

            out_mp4 = tmp_dir / f"{script.track_id}_full_mv.mp4"

            if sub_cfg.render_mode == "ass_burn_in" and timeline is not None and (
                has_lyrics or sub_cfg.enable_intro_card
            ):
                fonts_dir = tmp_dir / "fonts"
                font_record, _font_warnings = stage_fonts_dir(
                    workspace_dir, sub_cfg.font_id, fonts_dir
                )
                ass_content = compile_ass_document(
                    timeline,
                    width=plan.output_width,
                    height=plan.output_height,
                    config=sub_cfg,
                    font_family_name=font_record.family_name,
                    song_title=script.track_id,
                )
                (tmp_dir / "lyrics.ass").write_text(ass_content, encoding="utf-8")
                effective_mode = "ass_burn_in"
                mux_argv = [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(master_path.resolve()),
                    "-i",
                    str(audio_path.resolve()),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-vf",
                    "ass=lyrics.ass:fontsdir=fonts",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                    "-r",
                    str(plan.fps),
                ]
            elif sub_cfg.render_mode in ("external_overlay", "custom_glyph_overlay"):
                w, h, fps = plan.output_width, plan.output_height, plan.fps
                if sub_cfg.render_mode == "external_overlay":
                    if not sub_cfg.overlay_id:
                        raise ProviderValidationError("外部透明层模式需要选择已上传的 overlay_id。")
                    found_ov = get_track_overlay(
                        workspace_dir, script.track_id, sub_cfg.overlay_id
                    )
                    if found_ov is None:
                        raise ProviderValidationError(
                            f"未找到外部透明层 '{sub_cfg.overlay_id}'。"
                        )
                    ov_rec, ov_source = found_ov
                    ov_kind = ov_rec.kind
                    ov_fps = sub_cfg.overlay_source_fps or ov_rec.fps or float(fps)
                    if ov_kind == "png_zip":
                        seq_dir, _frame_cnt = prepare_png_zip_sequence(
                            ov_source, tmp_dir / "ov_extract"
                        )
                        ov_input_args = [
                            "-framerate",
                            f"{ov_fps:g}",
                            "-i",
                            str((seq_dir / "frame_%06d.png").resolve()),
                        ]
                    else:
                        ov_input_args = ["-i", str(ov_source.resolve())]
                    effective_mode = "external_overlay"
                else:
                    if timeline is None:
                        raise ProviderValidationError("自研生成字体渲染需要阶段 2 歌词时间轴。")
                    renderer_id = sub_cfg.custom_glyph_font_id or sub_cfg.font_id
                    renderer = get_glyph_renderer(renderer_id)
                    if renderer is None:
                        raise ProviderValidationError(
                            f"未注册自研生成字体渲染器 '{renderer_id}'。"
                        )
                    seq_dir = renderer.render_overlay_sequence(
                        timeline=timeline,
                        config=sub_cfg,
                        width=w,
                        height=h,
                        fps=fps,
                        output_dir=tmp_dir / "glyph_seq",
                    )
                    ov_kind = "png_zip"
                    ov_input_args = [
                        "-framerate",
                        str(fps),
                        "-i",
                        str((seq_dir / "frame_%06d.png").resolve()),
                    ]
                    effective_mode = "custom_glyph_overlay"

                if ov_kind == "black_screen_video":
                    filter_complex = (
                        f"[0:v]format=gbrp[base];"
                        f"[1:v]fps={fps},setpts=PTS-STARTPTS,"
                        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,format=gbrp[ov];"
                        f"[base][ov]blend=all_mode=screen:eof_action=pass:shortest=0:repeatlast=0,"
                        f"format=yuv420p[vout]"
                    )
                else:
                    filter_complex = (
                        f"[1:v]fps={fps},setpts=PTS-STARTPTS,"
                        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=0x00000000,format=rgba[ov];"
                        f"[0:v][ov]overlay=0:0:eof_action=pass:shortest=0:repeatlast=0,"
                        f"format=yuv420p[vout]"
                    )

                mux_argv = [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(master_path.resolve()),
                    *ov_input_args,
                    "-i",
                    str(audio_path.resolve()),
                    "-filter_complex",
                    filter_complex,
                    "-map",
                    "[vout]",
                    "-map",
                    "2:a:0",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                    "-r",
                    str(fps),
                ]
            else:
                effective_mode = "none"
                mux_argv = [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(master_path.resolve()),
                    "-i",
                    str(audio_path.resolve()),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "copy",
                ]

            mux_argv.extend(
                [
                    "-c:a",
                    "aac",
                    "-b:a",
                    "320k",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    "-movflags",
                    "+faststart",
                    "-shortest",
                    str(out_mp4),
                ]
            )
            _run_ffmpeg(mux_argv, cwd=tmp_dir, timeout=600)
            if not out_mp4.is_file():
                raise ProviderError("FFmpeg 未输出最终完整 MV 文件。")

            out_bytes = out_mp4.read_bytes()

        applied_lyrics = effective_mode != "none"
        title = (request.title or "").strip() or (
            f"{script.track_id} 完整 MV ({plan.output_width}x{plan.output_height})"
        )
        description = (
            f"Full MV assembled from {plan.ready_shots} shots ({plan.total_target_frames} frames @ {plan.fps}fps, "
            f"trimmed {plan.total_trimmed_frames} H3 tail frames, audio={audio_source_used}, "
            f"subtitle_mode={effective_mode}, master_cache={used_master_cache})."
        )
        asset = repo.save_asset_bytes(
            data=out_bytes,
            media_type="video",
            origin="derived",
            filename=f"{script.track_id}_full_mv.mp4",
            title=title,
            description=description,
            role="full_mv",
            mime_type="video/mp4",
            track_id=script.track_id,
            shot_id=None,
            provider="ffmpeg",
            model="libx264+aac",
            source_asset_ids=[clip.asset_id for clip in plan.clips],
            tag_names=["完整MV", f"track:{script.track_id}"],
            deduplicate=False,
        )
        completed_job = repo.update_job(
            job.job_id,
            status="completed",
            output_asset_id=asset.asset_id,
            response_payload={
                "asset_id": asset.asset_id,
                "output_width": plan.output_width,
                "output_height": plan.output_height,
                "total_target_frames": plan.total_target_frames,
                "total_trimmed_frames": plan.total_trimmed_frames,
                "audio_source_used": audio_source_used,
                "burned_lyrics": applied_lyrics,
                "subtitle_mode_used": effective_mode,
                "used_master_cache": used_master_cache,
            },
            mark_completed=True,
        )
        return MvAssembleResponse(
            job=completed_job,
            asset=asset,
            plan=plan,
            audio_source_used=audio_source_used,
            burned_lyrics=applied_lyrics,
            subtitle_mode_used=effective_mode,
            used_master_cache=used_master_cache,
        )
    except Exception as exc:
        repo.update_job(
            job.job_id,
            status="failed",
            error_message=str(exc)[:600],
            mark_completed=True,
        )
        raise


def build_postprod_bundle_zip(
    *,
    request: MvAssembleRequest,
    workspace_dir: Path,
    repo: StudioRepository,
    dest_zip_path: Path,
) -> tuple[Path, MvAssemblyPlan]:
    """Package Clean Master video, original audio, LRC/SRT/ASS subtitles, storyboard, and EDL into a ZIP."""
    if shutil.which("ffmpeg") is None:
        raise ProviderError("未检测到 ffmpeg，无法打包后期工程包。")

    script = repo.get_mv_script(request.script_id)
    if script is None:
        raise KeyError(f"Script '{request.script_id}' not found.")

    storyboard = _load_storyboard(workspace_dir, script.track_id)
    audio_path, audio_source_used = resolve_track_audio_path(
        workspace_dir, script.track_id, request.audio_source
    )
    video_assets_by_shot = resolve_script_video_assets(repo, script)
    plan = build_mv_assembly_plan(
        script=script,
        storyboard=storyboard,
        video_assets_by_shot=video_assets_by_shot,
        output_resolution=request.output_resolution,
    )
    if plan.total_shots == 0 or plan.missing_shot_ids:
        raise ProviderValidationError("分镜视频未全部就绪，无法导出后期精修工程包。")

    timeline = _load_timeline_if_present(workspace_dir, script.track_id)
    sub_cfg = _resolve_effective_subtitle_config(request)
    font_record, _font_path, _font_warnings = resolve_font(workspace_dir, sub_cfg.font_id)

    with tempfile.TemporaryDirectory(prefix="studio_bundle_") as tmp:
        tmp_dir = Path(tmp)
        master_path, _used_cache = _ensure_clean_master(
            plan=plan,
            asset_by_shot_id=video_assets_by_shot,
            repo=repo,
            workspace_dir=workspace_dir,
            tmp_dir=tmp_dir,
            use_master_cache=request.use_master_cache,
        )

        dest_zip_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(master_path, arcname=f"{script.track_id}_clean_master.mp4")
            zf.write(audio_path, arcname=f"{script.track_id}_audio_{audio_source_used}{audio_path.suffix}")
            zf.writestr(f"{script.track_id}.storyboard.json", storyboard.model_dump_json(indent=2))
            zf.writestr(
                f"{script.track_id}_cuts.edl",
                export_cmx3600_edl(storyboard, title=script.track_id, fps=plan.fps),
            )
            if timeline is not None:
                zf.writestr(f"{script.track_id}.timeline.json", timeline.model_dump_json(indent=2))
                include_trans = sub_cfg.show_translation
                zf.writestr(
                    f"{script.track_id}.lrc",
                    export_lrc(
                        timeline,
                        word_level=False,
                        include_translation=include_trans,
                        offset_ms=sub_cfg.offset_ms,
                        title=script.track_id,
                    ),
                )
                zf.writestr(
                    f"{script.track_id}_word.lrc",
                    export_lrc(
                        timeline,
                        word_level=True,
                        include_translation=include_trans,
                        offset_ms=sub_cfg.offset_ms,
                        title=script.track_id,
                    ),
                )
                zf.writestr(
                    f"{script.track_id}.srt",
                    export_srt(
                        timeline,
                        include_translation=include_trans,
                        offset_ms=sub_cfg.offset_ms,
                    ),
                )
                zf.writestr(
                    f"{script.track_id}.ass",
                    compile_ass_document(
                        timeline,
                        width=plan.output_width,
                        height=plan.output_height,
                        config=sub_cfg,
                        font_family_name=font_record.family_name,
                        song_title=script.track_id,
                    ),
                )
            readme = (
                f"Studio Post-Production Bundle ({script.track_id})\n"
                f"- {script.track_id}_clean_master.mp4 : {plan.output_width}x{plan.output_height} @ {plan.fps}fps 无字幕纯净母版\n"
                f"- {script.track_id}_audio_{audio_source_used}{audio_path.suffix} : 音轨文件\n"
                f"- {script.track_id}_cuts.edl / .storyboard.json : 24fps 分镜切点\n"
                f"- .lrc / _word.lrc / .srt / .ass : 歌词与动态字幕文件（可直接导入 JIZURA / AE / 剪映 / DaVinci）\n"
            )
            zf.writestr("README.txt", readme)

    return dest_zip_path, plan
