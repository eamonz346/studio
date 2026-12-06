"""歌词解析器与 Stage 3 H3 `17n+5` 动态规划分镜器单元测试。

核心功能与职责：
- 验证 LRC/SRT/TXT 解析、双语合并、制作信息过滤与不合法格式容错
- 验证 DP 分镜切分连续性、歌词防切断保护、`FL2VA` 尾帧约束与 `Ref2VA` 切片窗口

关联功能文档：
- features/02-timeline-and-lyric-alignment.md
- features/03-h3-storyboard-planner.md
"""

from __future__ import annotations

import unittest

import numpy as np

from studio.audio.extractors import (
    build_lyric_gaps,
    refine_lyric_boundaries_with_audio,
)
from studio.audio.h3_grid import H3_GRID_OFFSET, H3_GRID_STEP, ms_to_frames_24fps
from studio.audio.lyrics_io import parse_lrc, parse_plain_lyrics, parse_srt
from studio.audio.planner import plan_storyboard
from studio.audio.schemas import (
    AudioTimeline,
    BeatEvent,
    EnergyCurve,
    LyricLine,
    PlannerConfig,
    SectionSegment,
    TrackMetadata,
)


def _make_synthetic_timeline(duration_ms: int, with_lyrics: bool = True) -> AudioTimeline:
    beats = [
        BeatEvent(
            time_ms=i * 500,
            beat_index=(i % 4) + 1,
            bar_index=(i // 4) + 1,
            is_downbeat=(i % 4 == 0),
            strength=0.9 if i % 4 == 0 else 0.5,
        )
        for i in range(0, duration_ms // 500)
    ]
    sections = [
        SectionSegment(
            section_id="sec_1",
            label="intro",
            start_ms=0,
            end_ms=min(duration_ms, 8_000),
            avg_energy=0.3,
        ),
    ]
    if duration_ms > 8_000:
        sections.append(
            SectionSegment(
                section_id="sec_2",
                label="verse",
                start_ms=8_000,
                end_ms=min(duration_ms, 60_000),
                avg_energy=0.5,
            )
        )
    if duration_ms > 60_000:
        sections.append(
            SectionSegment(
                section_id="sec_3",
                label="chorus",
                start_ms=60_000,
                end_ms=duration_ms,
                avg_energy=0.82,
            )
        )

    lyrics: list[LyricLine] = []
    if with_lyrics:
        cursor = 8_000
        idx = 1
        while cursor + 3_500 < duration_ms - 4_000:
            end_ms = min(duration_ms - 1_000, cursor + 3_400)
            lyrics.append(
                LyricLine(
                    line_id=f"line_{idx:03d}",
                    start_ms=cursor,
                    end_ms=end_ms,
                    text=f"第{idx}句中文测试歌词落进夜色里",
                    has_vocal=True,
                    confidence=0.95,
                )
            )
            cursor += 4_000
            idx += 1

    hop_ms = 50
    rms = []
    for frame in range(duration_ms // hop_ms):
        t_ms = frame * hop_ms
        if t_ms < 8_000:
            rms.append(0.3)
        elif t_ms < 60_000:
            rms.append(0.5)
        else:
            rms.append(0.82)

    return AudioTimeline(
        track_meta=TrackMetadata(
            track_id="synthetic_song",
            file_path="synthetic.mp3",
            sha256="0" * 64,
            duration_ms=duration_ms,
            sample_rate_hz=44_100,
            channels=2,
            bpm=120.0,
        ),
        beats=beats,
        sections=sections,
        lyrics=lyrics,
        energy_curve=EnergyCurve(hop_ms=hop_ms, rms_normalized=rms, peak_times_ms=[]),
    )


class TestLyricsAndPlanner(unittest.TestCase):
    def test_lrc_srt_and_plain_parsers(self) -> None:
        lrc = (
            "[ti:测试歌曲]\n"
            "[offset:100]\n"
            "[00:08.00][00:24.00]夜色落进霓虹的街道\n"
            "[00:12.50]风吹过旧车站牌\n"
        )
        lines = parse_lrc(lrc, track_duration_ms=60_000)
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0].start_ms, 8_100)
        self.assertEqual(lines[1].start_ms, 12_600)
        self.assertEqual(lines[2].start_ms, 24_100)

        srt = (
            "1\n"
            "00:00:05,000 --> 00:00:08,500\n"
            "第一句歌词\n\n"
            "2\n"
            "00:00:09,000 --> 00:00:13,200\n"
            "第二句歌词\n"
        )
        srt_lines = parse_srt(srt)
        self.assertEqual(len(srt_lines), 2)
        self.assertEqual(srt_lines[0].start_ms, 5_000)
        self.assertEqual(srt_lines[1].end_ms, 13_200)

        plain = parse_plain_lyrics("[主歌]\n\n夜色落进霓虹的街道\n[Chorus]\n风吹过旧车站牌\n")
        self.assertEqual(plain, ["夜色落进霓虹的街道", "风吹过旧车站牌"])

    def test_planner_full_song_invariants_and_zero_drift(self) -> None:
        timeline = _make_synthetic_timeline(duration_ms=185_320, with_lyrics=True)
        plan = plan_storyboard(timeline, config=PlannerConfig(rounding_mode="ceil"))

        self.assertGreater(len(plan.shots), 10)
        self.assertEqual(plan.shots[0].music_start_ms, 0)
        self.assertEqual(plan.shots[-1].music_end_ms, 185_320)
        self.assertEqual(plan.total_target_frames_24fps, ms_to_frames_24fps(185_320))

        for idx, shot in enumerate(plan.shots):
            if idx > 0:
                self.assertEqual(shot.music_start_ms, plan.shots[idx - 1].music_end_ms)
            self.assertGreaterEqual(shot.h3_request_duration_s, 4)
            self.assertLessEqual(shot.h3_request_duration_s, 15)
            self.assertEqual((shot.h3_actual_frames - H3_GRID_OFFSET) % H3_GRID_STEP, 0)
            self.assertGreaterEqual(shot.h3_actual_frames, shot.target_frames_24fps)
            self.assertEqual(shot.h3_actual_frames - shot.target_frames_24fps, shot.trim_tail_frames)
            if shot.recommended_mode == "FL2VA":
                self.assertLessEqual(shot.trim_tail_frames, 2)
            if shot.recommended_mode == "Ref2VA":
                self.assertTrue(len(shot.lyric_line_ids) > 0)
                expected_slice_end = min(185_320, shot.music_start_ms + shot.h3_actual_duration_ms)
                self.assertEqual(shot.audio_slice_end_ms, expected_slice_end)

    def test_planner_handles_short_and_instrumental_tracks(self) -> None:
        short_tl = _make_synthetic_timeline(duration_ms=4_500, with_lyrics=False)
        short_plan = plan_storyboard(short_tl)
        self.assertEqual(len(short_plan.shots), 1)
        self.assertEqual(short_plan.shots[0].music_end_ms, 4_500)

        inst_tl = _make_synthetic_timeline(duration_ms=32_000, with_lyrics=False)
        inst_plan = plan_storyboard(inst_tl)
        self.assertEqual(inst_plan.shots[-1].music_end_ms, 32_000)
        self.assertEqual(inst_plan.total_target_frames_24fps, ms_to_frames_24fps(32_000))

    def test_lrc_filters_credits_and_enforces_tail_guard(self) -> None:
        lrc = (
            "[00:00.000]我不哭 - 王栎鑫\n"
            "[00:01.530]作词：罗耀/胡静宜\n"
            "[00:06.885]混音：王超敏\n"
            "[00:15.300]有完没完 争吵是谁先点燃\n"
            "[00:21.780]左右为难 说不爱了又不断\n"
        )
        lines = parse_lrc(lrc, track_duration_ms=60_000)
        self.assertEqual([line.text for line in lines], [
            "有完没完 争吵是谁先点燃",
            "左右为难 说不爱了又不断",
        ])
        self.assertLessEqual(lines[0].end_ms, lines[1].start_ms - 80)

    def test_acoustic_valley_refinement_prevents_bleed_and_trims_interlude(self) -> None:
        sr = 22_050
        t = np.arange(sr * 16, dtype=np.float32) / sr
        samples = np.zeros_like(t)
        # Phrase 1: 0.5s .. 4.70s (vocal band 800Hz), quiet dip at 4.70s .. 5.00s,
        # Phrase 2: 5.00s .. 8.20s, then long silence/interlude until 16.0s.
        p1 = (t >= 0.50) & (t < 4.70)
        p2 = (t >= 5.00) & (t < 8.20)
        samples[p1] = 0.4 * np.sin(2.0 * np.pi * 800.0 * t[p1])
        samples[p2] = 0.5 * np.sin(2.0 * np.pi * 950.0 * t[p2])

        raw_lines = [
            LyricLine(line_id="line_001", start_ms=500, end_ms=4_950, text="第一句紧接第二句"),
            LyricLine(line_id="line_002", start_ms=5_000, end_ms=15_500, text="第二句后进入长间奏"),
        ]
        refined = refine_lyric_boundaries_with_audio(
            samples=samples,
            sample_rate=sr,
            lines=raw_lines,
            duration_ms=16_000,
        )
        # Line 1 must pull back to the valley before 5000ms (well below 4940ms)
        self.assertLessEqual(refined[0].end_ms, 4_860)
        self.assertGreaterEqual(refined[0].end_ms, 4_650)
        # Line 2 must trim long interlude after 8200ms rather than stretching to 15500ms
        self.assertLess(refined[1].end_ms, 9_000)
        self.assertGreaterEqual(refined[1].end_ms, 8_150)

    def test_planner_never_snaps_boundary_into_next_lyric_onset(self) -> None:
        # Tightly packed lyrics where a beat occurs 60ms AFTER line 2 starts (at 8060ms).
        beats = [
            BeatEvent(
                time_ms=60 + i * 500,
                beat_index=(i % 4) + 1,
                bar_index=(i // 4) + 1,
                is_downbeat=(i % 4 == 0),
                strength=0.9,
            )
            for i in range(0, 32)
        ]
        lyrics = [
            LyricLine(line_id="line_001", start_ms=2_000, end_ms=7_920, text="第一句歌词结尾"),
            LyricLine(line_id="line_002", start_ms=8_000, end_ms=14_920, text="第二句紧接开头第一字"),
        ]
        tl = AudioTimeline(
            track_meta=TrackMetadata(
                track_id="tight_song",
                file_path="tight.mp3",
                sha256="0" * 64,
                duration_ms=16_000,
                sample_rate_hz=44_100,
                channels=2,
                bpm=120.0,
            ),
            beats=beats,
            sections=[
                SectionSegment(section_id="sec_01", label="verse", start_ms=0, end_ms=16_000),
            ],
            lyrics=lyrics,
            energy_curve=EnergyCurve(hop_ms=50, rms_normalized=[0.5] * 320, peak_times_ms=[]),
        )
        plan = plan_storyboard(tl)
        for shot in plan.shots:
            if "line_001" in shot.lyric_line_ids and "line_002" not in shot.lyric_line_ids:
                self.assertLessEqual(shot.music_end_ms, 8_000)

    def test_build_lyric_gaps_three_tiers_cover_full_duration(self) -> None:
        lyrics = [
            LyricLine(line_id="line_001", start_ms=5_000, end_ms=9_500, text="第一句"),
            LyricLine(line_id="line_002", start_ms=9_850, end_ms=14_000, text="紧接第二句"),
            LyricLine(line_id="line_003", start_ms=16_200, end_ms=21_000, text="留白后第三句"),
            LyricLine(line_id="line_004", start_ms=26_500, end_ms=30_500, text="间奏后第四句"),
        ]
        gaps = build_lyric_gaps(
            lyrics,
            duration_ms=35_000,
            short_gap_threshold_ms=1_500,
            interlude_threshold_ms=4_000,
        )
        self.assertEqual(
            [(g.kind, g.standalone, g.start_ms, g.end_ms) for g in gaps],
            [
                ("intro", True, 0, 5_000),
                ("breath", False, 9_500, 9_850),
                ("short_gap", True, 14_000, 16_200),
                ("interlude", True, 21_000, 26_500),
                ("outro", True, 30_500, 35_000),
            ],
        )
        total_lyric_ms = sum(line.end_ms - line.start_ms for line in lyrics)
        total_gap_ms = sum(gap.duration_ms for gap in gaps)
        self.assertEqual(total_lyric_ms + total_gap_ms, 35_000)

    def test_planner_slides_inside_breath_window_to_hit_17n_plus_5_sweet_spot(self) -> None:
        # Breath window [7850ms .. 8150ms] straddles 8000ms (192 frames = D=8 exact zero waste).
        # Next lyric starts at 8150ms, and track ends at 16000ms (another D=8 exact shot).
        lyrics = [
            LyricLine(line_id="line_001", start_ms=500, end_ms=7_850, text="第一句结束在七秒八五"),
            LyricLine(line_id="line_002", start_ms=8_150, end_ms=15_500, text="第二句开始在八秒一五"),
        ]
        gaps = build_lyric_gaps(lyrics, duration_ms=16_000)
        tl = AudioTimeline(
            track_meta=TrackMetadata(
                track_id="breath_slide",
                file_path="breath.mp3",
                sha256="0" * 64,
                duration_ms=16_000,
                sample_rate_hz=44_100,
                channels=2,
                bpm=120.0,
            ),
            beats=[],
            sections=[
                SectionSegment(section_id="sec_01", label="verse", start_ms=0, end_ms=16_000),
            ],
            lyrics=lyrics,
            gaps=gaps,
            energy_curve=EnergyCurve(hop_ms=50, rms_normalized=[0.5] * 320, peak_times_ms=[]),
        )
        plan = plan_storyboard(tl)
        self.assertEqual(len(plan.shots), 2)
        self.assertLessEqual(plan.shots[0].music_end_ms, 8_150)
        self.assertGreaterEqual(plan.shots[0].music_end_ms, 7_850)
        self.assertLessEqual(plan.shots[0].trim_tail_frames, 1)


if __name__ == "__main__":
    unittest.main()
