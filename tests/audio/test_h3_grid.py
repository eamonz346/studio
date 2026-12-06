"""MiniMax H3 `24fps` 与 `17n+5` 时间帧网格数学公式单元测试。

核心功能与职责：
- 验证整数毫秒与 24fps 帧号双向换算、区间帧差校准及 `4~15s` 查表选档
- 验证 `ceil` 与 `round` 模式下的实际输出帧数（如 `8s -> 192`、`5s -> 124`）

关联功能文档：
- features/03-h3-storyboard-planner.md
"""

from __future__ import annotations

import unittest

from studio.audio.h3_grid import (
    H3_GRID_OFFSET,
    H3_GRID_STEP,
    build_h3_duration_table,
    compute_h3_duration_spec,
    frames_24fps_to_ms,
    ms_to_frames_24fps,
    reconcile_segment_frames,
    select_h3_duration_for_frames,
)


class TestH3Grid(unittest.TestCase):
    def test_known_ceil_grid_values(self) -> None:
        s5 = compute_h3_duration_spec(5, rounding_mode="ceil")
        self.assertEqual(s5.block_n, 7)
        self.assertEqual(s5.actual_frames, 124)
        self.assertEqual(s5.actual_duration_ms, 5167)

        s8 = compute_h3_duration_spec(8, rounding_mode="ceil")
        self.assertEqual(s8.block_n, 11)
        self.assertEqual(s8.actual_frames, 192)
        self.assertEqual(s8.actual_duration_ms, 8000)
        self.assertEqual(s8.excess_frames, 0)

        s10 = compute_h3_duration_spec(10, rounding_mode="ceil")
        self.assertEqual(s10.block_n, 14)
        self.assertEqual(s10.actual_frames, 243)
        self.assertEqual(s10.actual_duration_ms, 10125)

        s15 = compute_h3_duration_spec(15, rounding_mode="ceil")
        self.assertEqual(s15.block_n, 21)
        self.assertEqual(s15.actual_frames, 362)
        self.assertEqual(s15.actual_duration_ms, 15083)

    def test_round_mode_differs_on_6s(self) -> None:
        ceil_6 = compute_h3_duration_spec(6, rounding_mode="ceil")
        round_6 = compute_h3_duration_spec(6, rounding_mode="round")
        self.assertEqual(ceil_6.actual_frames, 158)
        self.assertEqual(round_6.actual_frames, 141)

    def test_full_table_all_valid_grid(self) -> None:
        table = build_h3_duration_table("ceil")
        self.assertEqual(len(table), 12)
        for spec in table:
            self.assertEqual((spec.actual_frames - H3_GRID_OFFSET) % H3_GRID_STEP, 0)
            self.assertGreaterEqual(spec.actual_frames, spec.request_duration_s * 24)

    def test_select_h3_duration_for_frames(self) -> None:
        spec_192 = select_h3_duration_for_frames(192, rounding_mode="ceil")
        self.assertIsNotNone(spec_192)
        assert spec_192 is not None
        self.assertEqual(spec_192.request_duration_s, 8)
        self.assertEqual(spec_192.actual_frames, 192)

        spec_193 = select_h3_duration_for_frames(193, rounding_mode="ceil")
        self.assertIsNotNone(spec_193)
        assert spec_193 is not None
        self.assertEqual(spec_193.request_duration_s, 9)
        self.assertEqual(spec_193.actual_frames, 226)

        self.assertIsNone(select_h3_duration_for_frames(363, rounding_mode="ceil"))

    def test_zero_cumulative_drift_across_irregular_segments(self) -> None:
        boundaries = [0, 4317, 9873, 15111, 21459, 28902, 35333, 44444, 52125, 61001]
        for idx in range(10, 31):
            boundaries.append(boundaries[-1] + 5123 + (idx * 137) % 1900)

        summed_frames = sum(
            reconcile_segment_frames(boundaries[i], boundaries[i + 1])
            for i in range(len(boundaries) - 1)
        )
        total_frames = ms_to_frames_24fps(boundaries[-1])
        self.assertEqual(summed_frames, total_frames)
        self.assertEqual(frames_24fps_to_ms(124), 5167)


if __name__ == "__main__":
    unittest.main()
