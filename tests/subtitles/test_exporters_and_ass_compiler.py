"""LRC/SRT/CMX3600 EDL 导出器与音乐驱动动态 ASS 编译器单元测试。

核心功能与职责：
- 验证 LRC、逐词 LRC、单双语 SRT 与基于 24fps 的 CMX3600 EDL 导出精度
- 验证 6 套字幕预设、缺省词级 `\\kf` 扫光合成、副歌放大与重拍脉冲标签

关联功能文档：
- features/09-mv-assembly-and-export.md
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import unittest

from studio.audio.schemas import (
    AudioTimeline,
    BeatEvent,
    GapSegment,
    LyricLine,
    LyricWord,
    SectionSegment,
    ShotPlanItem,
    StoryboardPlan,
    TrackMetadata,
)
from studio.subtitles.ass_compiler import (
    SUBTITLE_PRESETS,
    compile_ass_document,
    hex_to_ass_color,
    synthesize_virtual_words,
)
from studio.subtitles.exporters import export_cmx3600_edl, export_lrc, export_srt
from studio.subtitles.schemas import SubtitleStyleConfig


def _sample_timeline() -> AudioTimeline:
    return AudioTimeline(
        track_meta=TrackMetadata(
            track_id="track_sub01",
            file_path="track_sub01.mp3",
            sha256="a" * 64,
            duration_ms=30_000,
            sample_rate_hz=44_100,
            channels=2,
            bpm=120.0,
        ),
        beats=[
            BeatEvent(time_ms=4_000, beat_index=1, bar_index=3, is_downbeat=True, strength=0.95),
            BeatEvent(time_ms=11_500, beat_index=1, bar_index=7, is_downbeat=True, strength=0.98),
        ],
        sections=[
            SectionSegment(section_id="s1", label="intro", start_ms=0, end_ms=3_500, avg_energy=0.25),
            SectionSegment(section_id="s2", label="verse", start_ms=3_500, end_ms=10_000, avg_energy=0.5),
            SectionSegment(section_id="s3", label="chorus", start_ms=10_000, end_ms=25_000, avg_energy=0.88),
        ],
        gaps=[
            GapSegment(
                gap_id="gap_intro",
                kind="intro",
                start_ms=0,
                end_ms=3_500,
                duration_ms=3_500,
                standalone=True,
            )
        ],
        lyrics=[
            LyricLine(
                line_id="line_001",
                start_ms=3_600,
                end_ms=7_200,
                text="夜色落进霓虹",
                translated_text="Night falls into neon",
                words=[
                    LyricWord(word="夜色", start_ms=3_600, end_ms=4_800),
                    LyricWord(word="落进", start_ms=4_800, end_ms=6_000),
                    LyricWord(word="霓虹", start_ms=6_000, end_ms=7_200),
                ],
            ),
            LyricLine(
                line_id="line_002",
                start_ms=10_200,
                end_ms=14_200,
                text="点亮整片星空",
                markup_text="点亮*整片*/~星空~{安全}",
                translated_text="Light up the whole starry sky",
            ),
        ],
    )


class TestExportersAndAssCompiler(unittest.TestCase):
    def test_lrc_word_lrc_srt_and_edl_exports(self) -> None:
        tl = _sample_timeline()
        lrc_mono = export_lrc(tl, word_level=False, include_translation=False, offset_ms=-60, title="测试歌")
        self.assertIn("[ti:测试歌]", lrc_mono)
        self.assertIn("[00:03.54]夜色落进霓虹", lrc_mono)
        self.assertNotIn("Night falls", lrc_mono)

        lrc_word = export_lrc(tl, word_level=True, include_translation=True, offset_ms=0)
        self.assertIn("<00:03.60>夜色<00:04.80>落进<00:06.00>霓虹", lrc_word)
        self.assertIn("[00:03.60]Night falls into neon", lrc_word)

        srt_bi = export_srt(tl, include_translation=True, offset_ms=0)
        self.assertIn("00:00:03,600 --> 00:00:07,200", srt_bi)
        self.assertIn("Night falls into neon", srt_bi)

        sb = StoryboardPlan(
            track_id="track_sub01",
            rounding_mode="ceil",
            total_duration_ms=10_000,
            total_target_frames_24fps=240,
            total_h3_generated_frames=248,
            total_trim_tail_frames=8,
            shots=[
                ShotPlanItem(
                    shot_id="shot_001",
                    index=1,
                    music_start_ms=0,
                    music_end_ms=5_000,
                    target_duration_ms=5_000,
                    target_frames_24fps=120,
                    h3_request_duration_s=5,
                    h3_actual_frames=124,
                    h3_actual_duration_ms=5_167,
                    trim_tail_frames=4,
                    audio_slice_start_ms=0,
                    audio_slice_end_ms=5_167,
                    recommended_mode="I2VA",
                    anchor_type="beat",
                    section_label="verse",
                    lyric_text="夜色落进霓虹",
                ),
            ],
        )
        edl = export_cmx3600_edl(sb, title="track_sub01", fps=24)
        self.assertIn("TITLE: TRACK_SUB01", edl)
        self.assertIn("00:00:00:00 00:00:05:00 00:00:00:00 00:00:05:00", edl)

    def test_hex_to_ass_color_and_virtual_word_synthesis(self) -> None:
        self.assertEqual(hex_to_ass_color("#38BDF8", alpha=0), "&H00F8BD38")
        words = synthesize_virtual_words("Hello 世界", start_ms=1000, end_ms=3000)
        self.assertEqual([w.word for w in words], ["Hello ", "世", "界"])
        self.assertEqual(words[0].start_ms, 1000)
        self.assertEqual(words[-1].end_ms, 3000)

    def test_all_presets_compile_and_respect_bilingual_default_off(self) -> None:
        tl = _sample_timeline()
        for preset_id in SUBTITLE_PRESETS:
            cfg = SubtitleStyleConfig(
                preset=preset_id,
                enable_intro_card=True,
                intro_title="夜色霓虹",
                intro_subtitle="Studio Artist",
            )
            self.assertFalse(cfg.show_translation)
            ass_text = compile_ass_document(
                tl,
                width=1280,
                height=720,
                config=cfg,
                font_family_name="Noto Sans SC",
            )
            self.assertIn("PlayResX: 1280", ass_text)
            self.assertIn("TitleCard", ass_text)
            self.assertNotIn("Night falls into neon", ass_text)
            # Escaped curly braces from line_002
            self.assertIn(r"\{安全\}", ass_text)

    def test_chorus_boost_karaoke_beat_pulse_and_bilingual_on(self) -> None:
        tl = _sample_timeline()
        cfg = SubtitleStyleConfig(
            preset="stage_chorus_boost",
            show_translation=True,
            enable_karaoke=True,
            enable_chorus_boost=True,
            enable_beat_pulse=True,
        )
        ass_text = compile_ass_document(
            tl,
            width=1080,
            height=1920,
            config=cfg,
            font_family_name="Smiley Sans",
        )
        self.assertIn("Style: Chorus", ass_text)
        self.assertIn("Style: Translation", ass_text)
        self.assertIn(r"\kf", ass_text)
        self.assertIn(r"\fscx106\fscy106", ass_text)
        self.assertIn("Night falls into neon", ass_text)
        self.assertIn("Light up the whole starry sky", ass_text)
        # Line 002 falls inside chorus section
        self.assertIn(",Chorus,,0,0,0,,", ass_text)


if __name__ == "__main__":
    unittest.main()
