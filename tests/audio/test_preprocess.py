"""Stage 1 音频预处理、声学准入规则与 CBR MP3 转码测试套件。

核心功能与职责：
- 验证纯函数 `evaluate_admission` 对空文件、视频流、低码率、静音与爆音的处理
- 验证真实 FFmpeg 声学探测解析与标准 `44.1kHz`/`192k CBR MP3` 转码流程

关联功能文档：
- features/01-audio-preprocess.md
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from studio.audio.preprocess import evaluate_admission, preprocess_audio
from studio.audio.schemas import AudioAdmissionPolicy, RawAudioProbe


def _valid_probe(**overrides: object) -> RawAudioProbe:
    base = RawAudioProbe(
        source_path="/tmp/song.flac",
        file_size_bytes=12_000_000,
        container_format="flac",
        has_audio_stream=True,
        has_video_stream=False,
        codec_name="flac",
        is_lossless_codec=True,
        duration_ms=180_000,
        sample_rate_hz=44_100,
        channels=2,
        bitrate_bps=950_000,
        integrated_lufs=-14.0,
        peak_dbfs=-1.2,
        true_peak_dbtp=-0.8,
        silence_ratio=0.05,
    )
    return base.model_copy(update=overrides)


class TestPreprocessRules(unittest.TestCase):
    def test_valid_audio_accepted_with_no_issues(self) -> None:
        issues = evaluate_admission(_valid_probe(), AudioAdmissionPolicy())
        self.assertEqual(issues, [])

    def test_rejects_short_long_silent_low_sr_low_bitrate_and_video(self) -> None:
        policy = AudioAdmissionPolicy()

        short_codes = {i.code for i in evaluate_admission(_valid_probe(duration_ms=3999), policy)}
        self.assertIn("DURATION_TOO_SHORT", short_codes)

        long_codes = {i.code for i in evaluate_admission(_valid_probe(duration_ms=600_001), policy)}
        self.assertIn("DURATION_TOO_LONG", long_codes)

        silent_codes = {
            i.code
            for i in evaluate_admission(
                _valid_probe(integrated_lufs=-62.0, peak_dbfs=-50.0, silence_ratio=0.95),
                policy,
            )
        }
        self.assertIn("AUDIO_TOO_SILENT", silent_codes)

        sr_codes = {i.code for i in evaluate_admission(_valid_probe(sample_rate_hz=8000), policy)}
        self.assertIn("SAMPLE_RATE_TOO_LOW", sr_codes)

        br_codes = {
            i.code
            for i in evaluate_admission(
                _valid_probe(is_lossless_codec=False, codec_name="mp3", bitrate_bps=48_000),
                policy,
            )
        }
        self.assertIn("BITRATE_TOO_LOW", br_codes)

        vid_codes = {
            i.code for i in evaluate_admission(_valid_probe(has_video_stream=True), policy)
        }
        self.assertIn("VIDEO_CONTAINER_NOT_ALLOWED", vid_codes)

    def test_warns_on_low_recommended_sr_and_clipping_without_rejecting(self) -> None:
        policy = AudioAdmissionPolicy()
        issues = evaluate_admission(
            _valid_probe(sample_rate_hz=22_050, true_peak_dbtp=1.8),
            policy,
        )
        codes = {i.code: i.severity for i in issues}
        self.assertEqual(codes.get("SAMPLE_RATE_BELOW_RECOMMENDED"), "warn")
        self.assertEqual(codes.get("AUDIO_CLIPPING_DETECTED"), "warn")
        self.assertTrue(all(i.severity != "reject" for i in issues))


class TestPreprocessFFmpegIntegration(unittest.TestCase):
    def test_ffmpeg_valid_wav_to_standard_cbr_mp3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wav_path = tmp_dir / "valid_song.wav"
            out_dir = tmp_dir / "out"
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
                    "sine=frequency=440:sample_rate=48000:duration=8",
                    "-ac",
                    "2",
                    str(wav_path),
                ],
                check=True,
                shell=False,
            )

            result = preprocess_audio(wav_path, out_dir, track_id="demo_track")
            self.assertTrue(result.accepted, msg=str(result.issues))
            self.assertIsNotNone(result.audio)
            assert result.audio is not None
            mp3_path = Path(result.audio.mp3_path)
            self.assertTrue(mp3_path.exists())
            self.assertTrue((out_dir / "demo_track.preprocess.json").exists())

            probe_proc = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "quiet",
                    "-print_format",
                    "json",
                    "-show_streams",
                    str(mp3_path),
                ],
                capture_output=True,
                text=True,
                check=True,
                shell=False,
            )
            stream = json.loads(probe_proc.stdout)["streams"][0]
            self.assertEqual(stream["codec_name"], "mp3")
            self.assertEqual(int(stream["sample_rate"]), 44_100)
            self.assertEqual(int(stream["channels"]), 2)
            self.assertEqual(int(stream["bit_rate"]), 192_000)

    def test_ffmpeg_rejects_short_silent_and_video_container(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "out"

            short_wav = tmp_dir / "short.wav"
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
                    "sine=frequency=440:duration=2",
                    str(short_wav),
                ],
                check=True,
                shell=False,
            )
            res_short = preprocess_audio(short_wav, out_dir)
            self.assertFalse(res_short.accepted)
            self.assertIn("DURATION_TOO_SHORT", {i.code for i in res_short.issues})

            silent_wav = tmp_dir / "silent.wav"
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
                    "anullsrc=r=44100:cl=stereo:d=6",
                    str(silent_wav),
                ],
                check=True,
                shell=False,
            )
            res_silent = preprocess_audio(silent_wav, out_dir)
            self.assertFalse(res_silent.accepted)
            self.assertIn("AUDIO_TOO_SILENT", {i.code for i in res_silent.issues})

            mp4_video = tmp_dir / "video_mistake.mp4"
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
                    "color=c=black:s=128x128:d=6",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=6",
                    "-shortest",
                    str(mp4_video),
                ],
                check=True,
                shell=False,
            )
            res_video = preprocess_audio(mp4_video, out_dir)
            self.assertFalse(res_video.accepted)
            self.assertIn("VIDEO_CONTAINER_NOT_ALLOWED", {i.code for i in res_video.issues})


if __name__ == "__main__":
    unittest.main()
