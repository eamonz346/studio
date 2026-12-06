"""音频三阶段流水线端到端集成测试（FFmpeg 合成音频 -> 预处理 -> 提取 -> 分镜）。

核心功能与职责：
- 验证从原始音频与歌词输入到 Stage 3 `StoryboardPlan` 的全链路闭环产物格式
- 校验全曲总帧数与各分镜目标 24fps 帧数之和精确守恒、零漂移

关联功能文档：
- features/01-audio-preprocess.md
- features/02-timeline-and-lyric-alignment.md
- features/03-h3-storyboard-planner.md
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from studio.audio import (
    H3_GRID_OFFSET,
    H3_GRID_STEP,
    extract_audio_timeline,
    ms_to_frames_24fps,
    plan_storyboard,
    preprocess_audio,
)


class TestEndToEndAudioPipeline(unittest.TestCase):
    def test_three_stage_pipeline_on_rhythmic_wav_and_chinese_lrc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            raw_wav = tmp_dir / "rhythmic_demo.wav"
            lrc_path = tmp_dir / "rhythmic_demo.lrc"
            work_dir = tmp_dir / "work"

            # Synthesize a 24s 120-BPM stereo track with periodic 0.5s beat pulses
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    (
                        "aevalsrc="
                        "0.35*sin(2*PI*220*t)*exp(-6*mod(t\\,0.5))"
                        "+0.12*sin(2*PI*440*t)"
                        ":s=44100:c=stereo:d=24"
                    ),
                    str(raw_wav),
                ],
                check=True,
                shell=False,
            )

            lrc_path.write_text(
                "[00:04.00]城市在夜幕中缓缓亮起\n"
                "[00:08.50]霓虹倒映在潮湿路面\n"
                "[00:13.00]节拍穿过人群和微风\n"
                "[00:17.50]我们走向光影的尽头\n",
                encoding="utf-8",
            )

            # Stage 1: Preprocess
            pre_res = preprocess_audio(raw_wav, work_dir, track_id="e2e_demo")
            self.assertTrue(pre_res.accepted, msg=str(pre_res.issues))
            assert pre_res.audio is not None
            mp3_path = Path(pre_res.audio.mp3_path)
            self.assertTrue(mp3_path.exists())

            # Stage 2: Extract timeline
            timeline = extract_audio_timeline(
                mp3_path,
                track_id=pre_res.audio.track_id,
                lyrics_path=lrc_path,
                preset="fast_builtin",
                work_dir=work_dir,
            )
            self.assertTrue((work_dir / "e2e_demo.timeline.json").exists())
            self.assertGreaterEqual(len(timeline.beats), 20)
            self.assertEqual(len(timeline.lyrics), 4)
            self.assertTrue(all(len(line.words) > 0 for line in timeline.lyrics))
            self.assertGreater(len(timeline.energy_curve.rms_normalized), 100)

            # Stage 3: Plan storyboard
            plan = plan_storyboard(timeline)
            self.assertGreaterEqual(len(plan.shots), 2)
            self.assertEqual(plan.shots[0].music_start_ms, 0)
            self.assertEqual(plan.shots[-1].music_end_ms, timeline.track_meta.duration_ms)
            self.assertEqual(
                plan.total_target_frames_24fps,
                ms_to_frames_24fps(timeline.track_meta.duration_ms),
            )
            for shot in plan.shots:
                self.assertEqual((shot.h3_actual_frames - H3_GRID_OFFSET) % H3_GRID_STEP, 0)
                self.assertGreaterEqual(shot.h3_actual_frames, shot.target_frames_24fps)


if __name__ == "__main__":
    unittest.main()
