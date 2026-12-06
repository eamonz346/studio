"""音频三阶段解耦命令行工具（`studio-audio` CLI 入口）。

核心功能与职责：
- 提供 `preprocess`（Stage 1 准入校验与 CBR MP3 转码）独立子命令
- 提供 `extract`（Stage 2 节拍、结构与歌词时间戳提取）与 `plan`（Stage 3 DP 分镜）子命令
- 提供 `run` 端到端串联与 `h3-table` 17n+5 帧数查表辅助命令

关联功能文档：
- features/01-audio-preprocess.md
- features/02-timeline-and-lyric-alignment.md
- features/03-h3-storyboard-planner.md
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from studio.audio.extractors import ExtractorPreset, extract_audio_timeline
from studio.audio.planner import plan_storyboard
from studio.audio.preprocess import preprocess_audio
from studio.audio.schemas import AudioTimeline, H3RoundingMode, PlannerConfig


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="studio-audio",
        description="Music MV three-stage audio pipeline (preprocess -> extract -> plan).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preprocess", help="Stage 1: validate audio and transcode to CBR MP3.")
    p_pre.add_argument("input", type=Path, help="Input audio file path.")
    p_pre.add_argument("--out-dir", type=Path, required=True, help="Output directory.")
    p_pre.add_argument("--track-id", type=str, default=None, help="Optional track identifier.")

    p_ext = sub.add_parser("extract", help="Stage 2: extract beats, sections, and lyric timings.")
    p_ext.add_argument("mp3", type=Path, help="Standardized CBR MP3 from Stage 1.")
    p_ext.add_argument("--out-dir", type=Path, required=True, help="Output directory.")
    p_ext.add_argument("--lyrics", type=Path, default=None, help="Optional .lrc / .srt / .txt file.")
    p_ext.add_argument(
        "--preset",
        choices=["auto", "fast_builtin", "linux_gpu_full"],
        default="auto",
        help="Extractor backend preset.",
    )
    p_ext.add_argument("--track-id", type=str, default=None, help="Optional track identifier.")
    p_ext.add_argument("--short-gap-ms", type=int, default=1500, help="Standalone short gap threshold (ms).")
    p_ext.add_argument("--interlude-ms", type=int, default=4000, help="Standalone interlude threshold (ms).")

    p_plan = sub.add_parser("plan", help="Stage 3: compute MiniMax H3 17n+5 storyboard plan.")
    p_plan.add_argument("timeline_json", type=Path, help="AudioTimeline JSON from Stage 2.")
    p_plan.add_argument("--out", type=Path, required=True, help="Output StoryboardPlan JSON path.")
    p_plan.add_argument(
        "--rounding",
        choices=["ceil", "round"],
        default="ceil",
        help="H3 17n+5 frame rounding policy.",
    )

    p_run = sub.add_parser("run", help="Run Stage 1 -> Stage 2 -> Stage 3 end-to-end.")
    p_run.add_argument("input", type=Path, help="Input audio file path.")
    p_run.add_argument("--out-dir", type=Path, required=True, help="Workspace output directory.")
    p_run.add_argument("--lyrics", type=Path, default=None, help="Optional .lrc / .srt / .txt file.")
    p_run.add_argument(
        "--preset",
        choices=["auto", "fast_builtin", "linux_gpu_full"],
        default="auto",
        help="Extractor backend preset.",
    )
    p_run.add_argument(
        "--rounding",
        choices=["ceil", "round"],
        default="ceil",
        help="H3 17n+5 frame rounding policy.",
    )
    p_run.add_argument("--track-id", type=str, default=None, help="Optional track identifier.")
    p_run.add_argument("--short-gap-ms", type=int, default=1500, help="Standalone short gap threshold (ms).")
    p_run.add_argument("--interlude-ms", type=int, default=4000, help="Standalone interlude threshold (ms).")
    return parser


def _cmd_preprocess(args: argparse.Namespace) -> int:
    result = preprocess_audio(args.input, args.out_dir, track_id=args.track_id)
    if not result.accepted:
        for issue in result.issues:
            print(f"[{issue.severity.upper()}] {issue.code}: {issue.message}", file=sys.stderr)
        return 2
    assert result.audio is not None
    print(f"Accepted: {result.audio.mp3_path} ({result.audio.duration_ms} ms)")
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    preset: ExtractorPreset = args.preset
    timeline = extract_audio_timeline(
        args.mp3,
        track_id=args.track_id,
        lyrics_path=args.lyrics,
        preset=preset,
        work_dir=args.out_dir,
        short_gap_threshold_ms=args.short_gap_ms,
        interlude_threshold_ms=args.interlude_ms,
    )
    print(
        f"Timeline ready: {timeline.track_meta.track_id} "
        f"({len(timeline.beats)} beats, {len(timeline.sections)} sections, "
        f"{len(timeline.lyrics)} lyric lines)"
    )
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    timeline = AudioTimeline.model_validate_json(args.timeline_json.read_text(encoding="utf-8"))
    rounding: H3RoundingMode = args.rounding
    plan = plan_storyboard(timeline, config=PlannerConfig(rounding_mode=rounding))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    print(
        f"Storyboard ready: {len(plan.shots)} shots, "
        f"target_frames={plan.total_target_frames_24fps}, "
        f"generated_frames={plan.total_h3_generated_frames}"
    )
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    pre = preprocess_audio(args.input, args.out_dir, track_id=args.track_id)
    if not pre.accepted or pre.audio is None:
        for issue in pre.issues:
            print(f"[{issue.severity.upper()}] {issue.code}: {issue.message}", file=sys.stderr)
        return 2

    preset: ExtractorPreset = args.preset
    timeline = extract_audio_timeline(
        Path(pre.audio.mp3_path),
        track_id=pre.audio.track_id,
        lyrics_path=args.lyrics,
        preset=preset,
        work_dir=args.out_dir,
        short_gap_threshold_ms=args.short_gap_ms,
        interlude_threshold_ms=args.interlude_ms,
    )
    rounding: H3RoundingMode = args.rounding
    plan = plan_storyboard(timeline, config=PlannerConfig(rounding_mode=rounding))
    plan_path = args.out_dir / f"{pre.audio.track_id}.storyboard.json"
    plan_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    print(f"Pipeline complete -> {plan_path} ({len(plan.shots)} shots)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "preprocess":
        return _cmd_preprocess(args)
    if args.command == "extract":
        return _cmd_extract(args)
    if args.command == "plan":
        return _cmd_plan(args)
    return _cmd_run(args)


if __name__ == "__main__":
    raise SystemExit(main())
