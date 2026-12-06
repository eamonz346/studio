"""Stage 3 纯算法 MiniMax H3 `17n+5` 动态规划分镜切分器。

核心功能与职责：
- 汇总乐段、间奏空档、气口及吸附至重拍/节拍的歌词边界构建候选切点且防切词
- 基于 DP 全局优化 4~15s 镜长、余帧浪费与锚点得分，决策 `Ref2VA`/`FL2VA`/`I2VA` 模式
- 计算每镜 `trim_tail_frames` 与 `Ref2VA` 向后延展的参考音频切片窗口

关联功能文档：
- features/03-h3-storyboard-planner.md
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from studio.audio.h3_grid import (
    H3_MAX_DURATION_S,
    compute_h3_duration_spec,
    ms_to_frames_24fps,
    reconcile_segment_frames,
    select_h3_duration_for_frames,
)
from studio.audio.schemas import (
    AudioTimeline,
    LyricLine,
    PacingHint,
    PlannerConfig,
    ShotMode,
    ShotPlanItem,
    StoryboardPlan,
)

_ANCHOR_PRIORITY = {
    "track_end": 100,
    "track_start": 100,
    "section_boundary": 90,
    "gap_boundary": 85,
    "downbeat_and_lyric": 80,
    "breath_window": 72,
    "lyric_boundary": 70,
    "downbeat": 50,
    "beat": 30,
    "grid_fallback": 10,
}

_ANCHOR_BONUS = {
    "track_end": 6.0,
    "track_start": 6.0,
    "section_boundary": 5.0,
    "gap_boundary": 4.8,
    "downbeat_and_lyric": 4.5,
    "breath_window": 3.8,
    "lyric_boundary": 3.5,
    "downbeat": 2.5,
    "beat": 1.0,
    "grid_fallback": 0.0,
}


@dataclass(frozen=True)
class _CandidatePoint:
    time_ms: int
    anchor_type: str
    priority: int


def _inside_active_lyric(
    time_ms: int,
    lyrics: list[LyricLine],
    pre_onset_guard_ms: int = 35,
    tail_margin_ms: int = 60,
) -> bool:
    for line in lyrics:
        if not line.has_vocal:
            continue
        if (line.start_ms - pre_onset_guard_ms) < time_ms < (line.end_ms - tail_margin_ms):
            return True
    return False


def _snap_to_nearest_beat(
    time_ms: int,
    beat_times: list[tuple[int, bool]],
    tolerance_ms: int,
    lyrics: list[LyricLine],
    edge_kind: Literal["start", "end"],
    hard_max_ms: int | None = None,
) -> tuple[int, bool]:
    if not beat_times or tolerance_ms <= 0:
        return time_ms, False

    candidates = [
        (t, is_db)
        for t, is_db in beat_times
        if abs(t - time_ms) <= tolerance_ms
        and (edge_kind != "start" or t <= time_ms)
        and (hard_max_ms is None or t <= hard_max_ms)
        and not _inside_active_lyric(t, lyrics)
    ]
    if not candidates:
        return time_ms, False
    best_t, best_is_db = min(candidates, key=lambda item: abs(item[0] - time_ms))
    return best_t, best_is_db


def _build_candidates(
    timeline: AudioTimeline,
    config: PlannerConfig,
) -> list[_CandidatePoint]:
    duration_ms = timeline.track_meta.duration_ms
    beat_pairs = [(b.time_ms, b.is_downbeat) for b in timeline.beats]

    raw_points: list[_CandidatePoint] = [
        _CandidatePoint(0, "track_start", _ANCHOR_PRIORITY["track_start"]),
        _CandidatePoint(duration_ms, "track_end", _ANCHOR_PRIORITY["track_end"]),
    ]

    for sec in timeline.sections:
        if 0 < sec.start_ms < duration_ms:
            raw_points.append(
                _CandidatePoint(
                    sec.start_ms,
                    "section_boundary",
                    _ANCHOR_PRIORITY["section_boundary"],
                )
            )
        if 0 < sec.end_ms < duration_ms:
            raw_points.append(
                _CandidatePoint(
                    sec.end_ms,
                    "section_boundary",
                    _ANCHOR_PRIORITY["section_boundary"],
                )
            )

    for idx, line in enumerate(timeline.lyrics):
        if 0 < line.start_ms < duration_ms:
            snapped_start, is_db_start = _snap_to_nearest_beat(
                line.start_ms,
                beat_pairs,
                tolerance_ms=config.beat_snap_tolerance_ms,
                lyrics=timeline.lyrics,
                edge_kind="start",
            )
            anchor = "downbeat_and_lyric" if is_db_start else "lyric_boundary"
            raw_points.append(
                _CandidatePoint(snapped_start, anchor, _ANCHOR_PRIORITY[anchor])
            )
        if 0 < line.end_ms < duration_ms:
            next_start = (
                timeline.lyrics[idx + 1].start_ms
                if idx + 1 < len(timeline.lyrics)
                else duration_ms
            )
            hard_max = max(line.end_ms, next_start - 50)
            snapped_end, is_db_end = _snap_to_nearest_beat(
                line.end_ms,
                beat_pairs,
                tolerance_ms=config.beat_snap_tolerance_ms,
                lyrics=timeline.lyrics,
                edge_kind="end",
                hard_max_ms=hard_max,
            )
            anchor = "downbeat_and_lyric" if is_db_end else "lyric_boundary"
            raw_points.append(
                _CandidatePoint(snapped_end, anchor, _ANCHOR_PRIORITY[anchor])
            )

    for gap in timeline.gaps:
        if gap.standalone:
            for edge in (gap.start_ms, gap.end_ms):
                if 0 < edge < duration_ms:
                    raw_points.append(
                        _CandidatePoint(edge, "gap_boundary", _ANCHOR_PRIORITY["gap_boundary"])
                    )
        elif gap.duration_ms >= 80:
            win_start = max(1, gap.start_ms)
            win_end = min(duration_ms - 1, gap.end_ms - 25)
            if win_end > win_start + 42:
                step = max(42, (win_end - win_start) // 5)
                sample_t = win_start + step
                count = 0
                while sample_t <= win_end and count < 5:
                    raw_points.append(
                        _CandidatePoint(
                            sample_t,
                            "breath_window",
                            _ANCHOR_PRIORITY["breath_window"],
                        )
                    )
                    sample_t += step
                    count += 1

    for beat in timeline.beats:
        if 0 < beat.time_ms < duration_ms:
            anchor = "downbeat" if beat.is_downbeat else "beat"
            raw_points.append(
                _CandidatePoint(beat.time_ms, anchor, _ANCHOR_PRIORITY[anchor])
            )

    # Deduplicate points closer than 35ms (< 1 frame at 24fps) to preserve 1-frame breath snapping.
    raw_points.sort(key=lambda p: (p.time_ms, -p.priority))
    merged: list[_CandidatePoint] = []
    for pt in raw_points:
        if not merged:
            merged.append(pt)
            continue
        prev = merged[-1]
        if pt.time_ms - prev.time_ms < 35:
            if (
                pt.priority > prev.priority
                and prev.time_ms != 0
                and pt.time_ms != duration_ms
                and not _inside_active_lyric(pt.time_ms, timeline.lyrics)
            ):
                merged[-1] = pt
            continue
        merged.append(pt)

    if merged[-1].time_ms != duration_ms:
        merged[-1] = _CandidatePoint(duration_ms, "track_end", _ANCHOR_PRIORITY["track_end"])

    # Ensure no gap exceeds min_shot_ms so DP can always reach duration_ms cleanly.
    step_ms = max(1_000, config.min_shot_ms // 2)
    dense: list[_CandidatePoint] = [merged[0]]
    for nxt in merged[1:]:
        cur_t = dense[-1].time_ms
        if nxt.time_ms - cur_t > config.min_shot_ms:
            t = cur_t + step_ms
            while nxt.time_ms - t >= 1_500:
                dense.append(
                    _CandidatePoint(t, "grid_fallback", _ANCHOR_PRIORITY["grid_fallback"])
                )
                t += step_ms
        dense.append(nxt)
    return dense


def _window_avg_energy(timeline: AudioTimeline, start_ms: int, end_ms: int) -> float:
    rms = timeline.energy_curve.rms_normalized
    if not rms:
        return 0.5
    hop = timeline.energy_curve.hop_ms
    s_idx = max(0, min(len(rms) - 1, start_ms // hop))
    e_idx = max(s_idx + 1, min(len(rms), (end_ms + hop - 1) // hop))
    segment = rms[s_idx:e_idx]
    return round(float(sum(segment) / len(segment)), 3)


def _count_lyric_splits(start_ms: int, end_ms: int, lyrics: list[LyricLine]) -> int:
    splits = 0
    for edge in (start_ms, end_ms):
        if _inside_active_lyric(edge, lyrics):
            splits += 1
    return splits


def _preferred_duration_ms(avg_energy: float) -> float:
    if avg_energy >= 0.65:
        return 5_500.0
    if avg_energy >= 0.4:
        return 8_000.0
    return 10_500.0


def _pacing_hint(avg_energy: float, duration_ms: int) -> PacingHint:
    if avg_energy >= 0.65 or duration_ms <= 5_500:
        return "fast_cut"
    if avg_energy <= 0.35 or duration_ms >= 10_500:
        return "slow"
    return "medium"


def _section_label_for_window(timeline: AudioTimeline, start_ms: int, end_ms: int) -> str:
    if not timeline.sections:
        return "verse"
    best_label = timeline.sections[0].label
    best_overlap = -1
    for sec in timeline.sections:
        overlap = min(end_ms, sec.end_ms) - max(start_ms, sec.start_ms)
        if overlap > best_overlap:
            best_overlap = overlap
            best_label = sec.label
    return best_label


def plan_storyboard(
    timeline: AudioTimeline,
    config: PlannerConfig | None = None,
) -> StoryboardPlan:
    """Plan gapless Music MV shots aligned to both beat/lyric cues and H3 17n+5 grid."""
    cfg = config or PlannerConfig()
    duration_ms = timeline.track_meta.duration_ms
    if duration_ms < 4_000:
        raise ValueError(
            f"Track duration {duration_ms}ms is shorter than MiniMax H3 4000ms minimum."
        )

    max_spec = compute_h3_duration_spec(H3_MAX_DURATION_S, rounding_mode=cfg.rounding_mode)
    max_allowed_frames = min(
        max_spec.actual_frames,
        ms_to_frames_24fps(cfg.max_shot_ms) if cfg.max_shot_ms < max_spec.actual_duration_ms else max_spec.actual_frames,
    )
    effective_min_ms = min(cfg.min_shot_ms, duration_ms)
    min_allowed_frames = ms_to_frames_24fps(effective_min_ms)

    candidates = _build_candidates(timeline, cfg)
    n = len(candidates)

    dp_cost = [math.inf] * n
    dp_prev = [-1] * n
    dp_cost[0] = 0.0

    for i in range(n):
        if math.isinf(dp_cost[i]):
            continue
        start_pt = candidates[i]
        for j in range(i + 1, n):
            end_pt = candidates[j]
            seg_frames = reconcile_segment_frames(start_pt.time_ms, end_pt.time_ms)
            if seg_frames < min_allowed_frames:
                continue
            if seg_frames > max_allowed_frames:
                break

            spec = select_h3_duration_for_frames(seg_frames, rounding_mode=cfg.rounding_mode)
            if spec is None:
                break

            trim_frames = spec.actual_frames - seg_frames
            avg_energy = _window_avg_energy(timeline, start_pt.time_ms, end_pt.time_ms)
            seg_ms = end_pt.time_ms - start_pt.time_ms
            pref_ms = _preferred_duration_ms(avg_energy)

            waste_cost = cfg.waste_frame_weight * float(trim_frames)
            split_count = _count_lyric_splits(start_pt.time_ms, end_pt.time_ms, timeline.lyrics)
            split_cost = cfg.lyric_split_penalty * float(split_count)
            pacing_cost = cfg.pacing_weight * (abs(seg_ms - pref_ms) / 1000.0)
            anchor_bonus = cfg.anchor_bonus_weight * _ANCHOR_BONUS.get(end_pt.anchor_type, 0.0)
            has_vocal_overlap = any(
                line.has_vocal
                and min(end_pt.time_ms, line.end_ms) - max(start_pt.time_ms, line.start_ms) > 250
                for line in timeline.lyrics
            )
            fl2va_bonus = 2.0 if (not has_vocal_overlap and trim_frames <= cfg.max_fl2va_trim_frames) else 0.0

            step_cost = waste_cost + split_cost + pacing_cost - anchor_bonus - fl2va_bonus
            candidate_total = dp_cost[i] + step_cost
            if candidate_total < dp_cost[j]:
                dp_cost[j] = candidate_total
                dp_prev[j] = i

    # Fallback guarantee: if strict min_allowed_frames blocked the final path, relax last edge.
    if dp_prev[n - 1] == -1:
        chosen_indices = [0, n - 1] if duration_ms <= max_spec.actual_duration_ms else []
        if not chosen_indices:
            # Uniform safe split inside 4..15s
            chosen_indices = [0]
            last_idx = 0
            for idx in range(1, n):
                seg_ms = candidates[idx].time_ms - candidates[last_idx].time_ms
                rem_ms = duration_ms - candidates[idx].time_ms
                if (seg_ms >= 8_000 and rem_ms >= 4_000) or seg_ms >= 14_000:
                    chosen_indices.append(idx)
                    last_idx = idx
            if chosen_indices[-1] != n - 1:
                chosen_indices.append(n - 1)
    else:
        chosen_indices = []
        cursor = n - 1
        while cursor != -1:
            chosen_indices.append(cursor)
            cursor = dp_prev[cursor]
        chosen_indices.reverse()

    shots: list[ShotPlanItem] = []
    for shot_idx in range(1, len(chosen_indices)):
        s_pt = candidates[chosen_indices[shot_idx - 1]]
        e_pt = candidates[chosen_indices[shot_idx]]
        start_ms = s_pt.time_ms
        end_ms = e_pt.time_ms
        target_dur_ms = end_ms - start_ms
        target_frames = reconcile_segment_frames(start_ms, end_ms)

        spec = select_h3_duration_for_frames(target_frames, rounding_mode=cfg.rounding_mode)
        if spec is None:
            raise RuntimeError(
                f"Segment [{start_ms}, {end_ms}] ({target_frames} frames) exceeds H3 15s limit."
            )

        trim_tail_frames = spec.actual_frames - target_frames
        slice_start_ms = start_ms
        slice_end_ms = min(duration_ms, start_ms + spec.actual_duration_ms)

        overlapping_lyrics = [
            line
            for line in timeline.lyrics
            if line.has_vocal and min(end_ms, line.end_ms) - max(start_ms, line.start_ms) > 250
        ]
        if overlapping_lyrics:
            mode: ShotMode = "Ref2VA"
        elif trim_tail_frames <= cfg.max_fl2va_trim_frames:
            mode = "FL2VA"
        else:
            mode = "I2VA"

        avg_energy = _window_avg_energy(timeline, start_ms, end_ms)
        beat_offsets = [
            b.time_ms - start_ms for b in timeline.beats if start_ms <= b.time_ms < end_ms
        ]

        warnings: list[str] = []
        if slice_end_ms - slice_start_ms < spec.actual_duration_ms:
            warnings.append(
                f"音频切片受歌曲总长限制（{slice_end_ms - slice_start_ms}ms < "
                f"H3实际输出 {spec.actual_duration_ms}ms），末尾将按 {trim_tail_frames} 帧裁尾对齐。"
            )

        shots.append(
            ShotPlanItem(
                shot_id=f"shot_{shot_idx:03d}",
                index=shot_idx,
                music_start_ms=start_ms,
                music_end_ms=end_ms,
                target_duration_ms=target_dur_ms,
                target_frames_24fps=target_frames,
                h3_request_duration_s=spec.request_duration_s,
                h3_actual_frames=spec.actual_frames,
                h3_actual_duration_ms=spec.actual_duration_ms,
                trim_tail_frames=trim_tail_frames,
                audio_slice_start_ms=slice_start_ms,
                audio_slice_end_ms=slice_end_ms,
                recommended_mode=mode,
                anchor_type=e_pt.anchor_type,
                section_label=_section_label_for_window(timeline, start_ms, end_ms),
                lyric_line_ids=[line.line_id for line in overlapping_lyrics],
                lyric_text=" / ".join(line.text for line in overlapping_lyrics),
                beat_offsets_ms=beat_offsets,
                avg_energy=avg_energy,
                pacing_hint=_pacing_hint(avg_energy, target_dur_ms),
                warnings=warnings,
            )
        )

    total_target_frames = sum(s.target_frames_24fps for s in shots)
    total_generated_frames = sum(s.h3_actual_frames for s in shots)
    total_trim = sum(s.trim_tail_frames for s in shots)

    return StoryboardPlan(
        track_id=timeline.track_meta.track_id,
        rounding_mode=cfg.rounding_mode,
        total_duration_ms=duration_ms,
        total_target_frames_24fps=total_target_frames,
        total_h3_generated_frames=total_generated_frames,
        total_trim_tail_frames=total_trim,
        shots=shots,
    )
