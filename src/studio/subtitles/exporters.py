"""纯函数字幕与非线性编辑时间线导出器（LRC、逐字 LRC、SRT 与 CMX3600 EDL）。

核心功能与职责：
- 导出标准行级 `.lrc`、逐词时间戳增强 `.lrc` 与单双语 `.srt` 字幕文件
- 基于 `24fps` 帧网格与 `StoryboardPlan` 生成标准 CMX3600 `.edl` 剪辑切点表

关联功能文档：
- features/09-mv-assembly-and-export.md
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

from studio.audio.h3_grid import H3_FPS, ms_to_frames_24fps
from studio.audio.schemas import AudioTimeline, StoryboardPlan
from studio.subtitles.layout import clamp_line_timings
from studio.subtitles.markup import strip_inline_markup


def format_lrc_timestamp(ms: int) -> str:
    """Format integer milliseconds into `[mm:ss.xx]` centisecond LRC tag."""
    safe_ms = max(0, ms)
    total_cs = (safe_ms + 5) // 10
    cs = total_cs % 100
    total_s = total_cs // 100
    seconds = total_s % 60
    minutes = total_s // 60
    return f"[{minutes:02d}:{seconds:02d}.{cs:02d}]"


def format_lrc_word_timestamp(ms: int) -> str:
    """Format integer milliseconds into `<mm:ss.xx>` enhanced LRC inline word tag."""
    safe_ms = max(0, ms)
    total_cs = (safe_ms + 5) // 10
    cs = total_cs % 100
    total_s = total_cs // 100
    seconds = total_s % 60
    minutes = total_s // 60
    return f"<{minutes:02d}:{seconds:02d}.{cs:02d}>"


def format_srt_timestamp(ms: int) -> str:
    """Format integer milliseconds into `HH:MM:SS,mmm` SRT timestamp."""
    safe_ms = max(0, ms)
    millis = safe_ms % 1000
    total_s = safe_ms // 1000
    seconds = total_s % 60
    total_m = total_s // 60
    minutes = total_m % 60
    hours = total_m // 60
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def format_smpte_timecode(frames: int, fps: int = H3_FPS) -> str:
    """Format non-negative integer frame index into `HH:MM:SS:FF` SMPTE timecode."""
    safe_frames = max(0, frames)
    ff = safe_frames % fps
    total_s = safe_frames // fps
    ss = total_s % 60
    total_m = total_s // 60
    mm = total_m % 60
    hh = total_m // 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def export_lrc(
    timeline: AudioTimeline,
    *,
    word_level: bool = False,
    include_translation: bool = False,
    offset_ms: int = 0,
    title: str | None = None,
) -> str:
    """Export `AudioTimeline.lyrics` as standard or enhanced word-timed LRC."""
    rows: list[str] = []
    if title:
        rows.append(f"[ti:{title}]")
    rows.append("[by:Studio Music MV Workbench]")

    timed_lines = clamp_line_timings(timeline.lyrics, offset_ms=offset_ms)
    for line, start_ms, _end_ms in timed_lines:
        base_tag = format_lrc_timestamp(start_ms)
        if word_level and line.words:
            pieces: list[str] = []
            for word in line.words:
                w_start = max(start_ms, word.start_ms + offset_ms)
                pieces.append(f"{format_lrc_word_timestamp(w_start)}{word.word}")
            rows.append(f"{base_tag}{''.join(pieces)}")
        else:
            clean = strip_inline_markup(line.markup_text or line.text)
            rows.append(f"{base_tag}{clean}")

        if include_translation and line.translated_text and line.translated_text.strip():
            rows.append(f"{base_tag}{line.translated_text.strip()}")

    return "\n".join(rows) + "\n"


def export_srt(
    timeline: AudioTimeline,
    *,
    include_translation: bool = False,
    offset_ms: int = 0,
) -> str:
    """Export `AudioTimeline.lyrics` as UTF-8 SRT subtitle blocks."""
    timed_lines = clamp_line_timings(timeline.lyrics, offset_ms=offset_ms)
    blocks: list[str] = []
    for idx, (line, start_ms, end_ms) in enumerate(timed_lines, start=1):
        clean = strip_inline_markup(line.markup_text or line.text)
        start_ts = format_srt_timestamp(start_ms)
        end_ts = format_srt_timestamp(end_ms)
        body_lines = [clean]
        if include_translation and line.translated_text and line.translated_text.strip():
            body_lines.append(line.translated_text.strip())
        blocks.append(f"{idx}\n{start_ts} --> {end_ts}\n" + "\n".join(body_lines))
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def export_cmx3600_edl(
    storyboard: StoryboardPlan,
    *,
    title: str = "STUDIO_MV",
    fps: int = H3_FPS,
) -> str:
    """Export a standard 24fps CMX3600 EDL cut list for NLE handoff (AE / DaVinci / Premiere)."""
    safe_title = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in title.upper())[:32] or "STUDIO_MV"
    lines = [
        f"TITLE: {safe_title}",
        "FCM: NON-DROP FRAME",
        "",
    ]
    rec_cursor_frames = 0
    for idx, shot in enumerate(sorted(storyboard.shots, key=lambda s: s.index), start=1):
        dur_frames = max(1, shot.target_frames_24fps)
        src_in = format_smpte_timecode(0, fps=fps)
        src_out = format_smpte_timecode(dur_frames, fps=fps)
        rec_in = format_smpte_timecode(rec_cursor_frames, fps=fps)
        rec_out = format_smpte_timecode(rec_cursor_frames + dur_frames, fps=fps)
        reel = shot.shot_id.upper()[:8].ljust(8)
        lines.append(f"{idx:03d}  {reel} V     C        {src_in} {src_out} {rec_in} {rec_out}")
        lines.append(f"* FROM CLIP NAME: {shot.shot_id}.mp4")
        if shot.lyric_text.strip():
            lines.append(f"* COMMENT: {shot.section_label} | {shot.lyric_text.strip()[:80]}")
        rec_cursor_frames += dur_frames
    return "\n".join(lines) + "\n"
