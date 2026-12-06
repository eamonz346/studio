"""MiniMax H3 24fps 与 `17n+5` 时长帧网格纯数学计算模块。

核心功能与职责：
- 实现整数毫秒与 24fps 帧号双向半舍五入换算及防漂移区间帧差校验
- 实现 `F_actual(D) = 17n + 5` 网格在 `ceil`/`round` 模式下的 4~15s 查表与选档

关联功能文档：
- features/03-h3-storyboard-planner.md
"""

from __future__ import annotations

import math

from studio.audio.schemas import H3DurationSpec, H3RoundingMode

H3_FPS = 24
H3_GRID_STEP = 17
H3_GRID_OFFSET = 5
H3_MIN_DURATION_S = 4
H3_MAX_DURATION_S = 15


def ms_to_frames_24fps(ms: int) -> int:
    """Convert integer milliseconds to the nearest 24fps frame index."""
    if ms < 0:
        raise ValueError(f"Milliseconds must be non-negative, got {ms}")
    return (ms * H3_FPS + 500) // 1000


def frames_24fps_to_ms(frames: int) -> int:
    """Convert a 24fps frame count to integer milliseconds (rounded half-up)."""
    if frames < 0:
        raise ValueError(f"Frames must be non-negative, got {frames}")
    return (frames * 1000 + (H3_FPS // 2)) // H3_FPS


def reconcile_segment_frames(start_ms: int, end_ms: int) -> int:
    """Compute exact 24fps frame delta between two timeline timestamps.

    Using endpoint frame differences prevents cumulative rounding drift across
    many consecutive MV shots.
    """
    if end_ms < start_ms:
        raise ValueError(f"end_ms ({end_ms}) must be >= start_ms ({start_ms})")
    return ms_to_frames_24fps(end_ms) - ms_to_frames_24fps(start_ms)


def compute_h3_duration_spec(
    duration_s: int,
    rounding_mode: H3RoundingMode = "ceil",
) -> H3DurationSpec:
    """Compute actual H3 output frame count and duration on the 17n+5 grid."""
    if not (H3_MIN_DURATION_S <= duration_s <= H3_MAX_DURATION_S):
        raise ValueError(
            f"MiniMax H3 duration must be in [{H3_MIN_DURATION_S}, {H3_MAX_DURATION_S}], "
            f"got {duration_s}"
        )

    raw_frames = duration_s * H3_FPS
    if rounding_mode == "ceil":
        block_n = math.ceil((raw_frames - H3_GRID_OFFSET) / H3_GRID_STEP)
    elif rounding_mode == "round":
        # Half-up integer rounding to nearest 17n + 5 grid value.
        block_n = (raw_frames - H3_GRID_OFFSET + (H3_GRID_STEP // 2)) // H3_GRID_STEP
    else:
        raise ValueError(f"Unsupported rounding_mode: {rounding_mode}")

    block_n = max(0, block_n)
    actual_frames = H3_GRID_STEP * block_n + H3_GRID_OFFSET
    actual_duration_ms = frames_24fps_to_ms(actual_frames)
    excess_frames = actual_frames - raw_frames

    return H3DurationSpec(
        request_duration_s=duration_s,
        rounding_mode=rounding_mode,
        block_n=block_n,
        actual_frames=actual_frames,
        actual_duration_ms=actual_duration_ms,
        excess_frames=excess_frames,
    )


def build_h3_duration_table(
    rounding_mode: H3RoundingMode = "ceil",
) -> tuple[H3DurationSpec, ...]:
    """Return the complete 4..15s lookup table for a rounding mode."""
    return tuple(
        compute_h3_duration_spec(duration_s, rounding_mode=rounding_mode)
        for duration_s in range(H3_MIN_DURATION_S, H3_MAX_DURATION_S + 1)
    )


def select_h3_duration_for_frames(
    target_frames: int,
    rounding_mode: H3RoundingMode = "ceil",
) -> H3DurationSpec | None:
    """Select the smallest legal H3 duration (4..15s) whose output covers target_frames."""
    if target_frames <= 0:
        raise ValueError(f"target_frames must be positive, got {target_frames}")
    for spec in build_h3_duration_table(rounding_mode=rounding_mode):
        if spec.actual_frames >= target_frames:
            return spec
    return None
