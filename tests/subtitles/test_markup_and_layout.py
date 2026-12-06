"""歌词内联导演标记、视觉宽度平衡折行、安全边距与时间钳位单元测试。

核心功能与职责：
- 验证 `*emphasis*`/`~whisper~`/`/` 解析与 ASS 特殊字符防注入转义
- 验证英文不拆词双行折行、9:16 竖屏安全边距及前后句重叠时间钳位

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import unittest

from studio.audio.lyrics_io import parse_lrc, parse_srt
from studio.audio.schemas import LyricLine
from studio.subtitles.layout import (
    balance_wrap_text,
    clamp_line_timings,
    compute_safe_margins,
    default_max_line_units,
    text_visual_width,
)
from studio.subtitles.markup import (
    escape_ass_text,
    parse_inline_markup,
    strip_inline_markup,
)


class TestMarkupAndLayout(unittest.TestCase):
    def test_inline_markup_parsing_and_ass_escaping(self) -> None:
        raw = "夜色落进*霓虹*的街道/~风吹过~{旧站}"
        spans = parse_inline_markup(raw)
        self.assertEqual(
            [(s.text, s.style, s.break_before) for s in spans],
            [
                ("夜色落进", "normal", False),
                ("霓虹", "emphasis", False),
                ("的街道", "normal", False),
                ("风吹过", "whisper", True),
                ("{旧站}", "normal", False),
            ],
        )
        self.assertEqual(strip_inline_markup(raw), "夜色落进霓虹的街道 风吹过{旧站}")
        self.assertEqual(escape_ass_text(r"A\B{C}"), r"A\\B\{C\}")

        # Unclosed marker stays literal instead of crashing
        unclosed = parse_inline_markup("只有半边*星号")
        self.assertEqual(len(unclosed), 1)
        self.assertEqual(unclosed[0].text, "只有半边*星号")

    def test_balanced_wrapping_avoids_orphans_and_broken_english_words(self) -> None:
        zh = "风吹过霓虹灯照亮整座夜空下的旧车站"
        rows = balance_wrap_text(zh, max_units=12.0)
        self.assertEqual(len(rows), 2)
        self.assertGreater(len(rows[0]), 2)
        self.assertGreater(len(rows[1]), 2)

        en = "Dancing underneath the neon lights tonight"
        en_rows = balance_wrap_text(en, max_units=12.0)
        self.assertEqual(len(en_rows), 2)
        # Ensure no English word was split mid-word
        rejoined = " ".join(en_rows)
        self.assertEqual(rejoined, en)

        explicit = balance_wrap_text("第一句/第二句", max_units=20.0)
        self.assertEqual(explicit, ["第一句", "第二句"])

    def test_safe_margins_and_portrait_vs_landscape(self) -> None:
        w16, h16 = 1920, 1080
        w9, h9 = 1080, 1920
        _, _, mv_land = compute_safe_margins(w16, h16, "bottom")
        _, _, mv_port = compute_safe_margins(w9, h9, "bottom")
        # 9:16 bottom margin percentage is much higher to clear short-video UI overlays
        self.assertGreater(mv_port / h9, mv_land / h16)
        self.assertLess(default_max_line_units(w9, h9), default_max_line_units(w16, h16))
        self.assertGreater(text_visual_width("你好"), text_visual_width("ab"))

    def test_clamp_line_timings_offset_and_overlap(self) -> None:
        lines = [
            LyricLine(line_id="l1", start_ms=40, end_ms=2000, text="第一句"),
            LyricLine(line_id="l2", start_ms=1900, end_ms=4000, text="第二句"),
        ]
        clamped = clamp_line_timings(lines, offset_ms=-60, gap_ms=40)
        self.assertEqual(clamped[0][1], 0)
        self.assertLessEqual(clamped[0][2], clamped[1][1] - 40)

    def test_bilingual_lrc_and_srt_parsing(self) -> None:
        lrc = (
            "[00:05.00]夜色落进霓虹的街道\n"
            "[00:05.00]Night falls onto the neon street\n"
            "[00:10.00]风吹过旧车站牌\n"
        )
        lrc_lines = parse_lrc(lrc, track_duration_ms=30_000)
        self.assertEqual(len(lrc_lines), 2)
        self.assertEqual(lrc_lines[0].text, "夜色落进霓虹的街道")
        self.assertEqual(lrc_lines[0].translated_text, "Night falls onto the neon street")
        self.assertIsNone(lrc_lines[1].translated_text)

        srt = (
            "1\n"
            "00:00:01,000 --> 00:00:04,000\n"
            "星光穿过云层\n"
            "Starlight pierces through the clouds\n\n"
            "2\n"
            "00:00:05,000 --> 00:00:08,000\n"
            "单语第一行\n"
            "单语续行\n"
        )
        srt_lines = parse_srt(srt)
        self.assertEqual(len(srt_lines), 2)
        self.assertEqual(srt_lines[0].text, "星光穿过云层")
        self.assertEqual(srt_lines[0].translated_text, "Starlight pierces through the clouds")
        self.assertEqual(srt_lines[1].text, "单语第一行 单语续行")
        self.assertIsNone(srt_lines[1].translated_text)


if __name__ == "__main__":
    unittest.main()
