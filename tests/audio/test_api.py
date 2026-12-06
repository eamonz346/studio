"""Stage 1-3 音频流水线 FastAPI HTTP 端点集成测试套件。

核心功能与职责：
- 验证 `/api/health`、`/api/audio/preprocess`、`/api/audio/extract-timeline` 与 `/api/audio/plan`
- 验证曲目工作区状态恢复、标准 MP3 流访问与输入参数校验拦截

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

from fastapi.testclient import TestClient

from studio.api.app import create_app
from studio.audio.h3_grid import H3_GRID_OFFSET, H3_GRID_STEP


class TestAudioApiEndpoints(unittest.TestCase):
    def test_health_preprocess_extract_plan_and_media_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ws_dir = tmp_dir / "workspace"
            app = create_app(workspace_dir=ws_dir)
            client = TestClient(app)

            health_resp = client.get("/api/health")
            self.assertEqual(health_resp.status_code, 200)
            health_json = health_resp.json()
            self.assertEqual(health_json["status"], "ok")
            self.assertTrue(health_json["ffmpeg_available"])

            # Short 2s audio must be rejected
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
            with short_wav.open("rb") as fh:
                reject_resp = client.post(
                    "/api/audio/preprocess",
                    files={"file": ("short.wav", fh, "audio/wav")},
                )
            self.assertEqual(reject_resp.status_code, 200)
            reject_body = reject_resp.json()
            self.assertFalse(reject_body["accepted"])
            self.assertIn("DURATION_TOO_SHORT", {i["code"] for i in reject_body["issues"]})

            # Valid 12s rhythmic WAV
            valid_wav = tmp_dir / "valid.wav"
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
                    "aevalsrc=0.4*sin(2*PI*220*t)*exp(-5*mod(t\\,0.5)):s=44100:c=stereo:d=12",
                    str(valid_wav),
                ],
                check=True,
                shell=False,
            )
            with valid_wav.open("rb") as fh:
                pre_resp = client.post(
                    "/api/audio/preprocess",
                    files={"file": ("valid.wav", fh, "audio/wav")},
                    data={"target_cbr_bitrate_kbps": "192"},
                )
            self.assertEqual(pre_resp.status_code, 200)
            pre_body = pre_resp.json()
            self.assertTrue(pre_body["accepted"])
            track_id = pre_body["audio"]["track_id"]

            # Media stream endpoint
            media_resp = client.get(f"/api/audio/tracks/{track_id}/media")
            self.assertEqual(media_resp.status_code, 200)
            self.assertEqual(media_resp.headers["content-type"], "audio/mpeg")

            # Stage 2 extract with Chinese LRC and custom gap thresholds
            ext_resp = client.post(
                "/api/audio/extract",
                data={
                    "track_id": track_id,
                    "preset": "fast_builtin",
                    "short_gap_threshold_ms": "1200",
                    "interlude_threshold_ms": "4000",
                    "lyrics_text": "[00:01.00]夜色落进霓虹的街道\n[00:05.50]节拍穿过人群和微风\n",
                },
            )
            self.assertEqual(ext_resp.status_code, 200)
            tl_body = ext_resp.json()
            self.assertEqual(len(tl_body["lyrics"]), 2)
            self.assertGreater(len(tl_body["beats"]), 5)
            self.assertGreaterEqual(len(tl_body["gaps"]), 1)
            self.assertEqual(tl_body["extractor_meta"]["short_gap_threshold_ms"], "1200")

            # Re-running extract without re-uploading lyrics must reuse cached lyrics
            re_ext_resp = client.post(
                "/api/audio/extract",
                data={
                    "track_id": track_id,
                    "preset": "fast_builtin",
                    "short_gap_threshold_ms": "1500",
                    "interlude_threshold_ms": "4000",
                },
            )
            self.assertEqual(re_ext_resp.status_code, 200)
            re_tl_body = re_ext_resp.json()
            self.assertEqual(len(re_tl_body["lyrics"]), 2)
            self.assertEqual(re_tl_body["extractor_meta"]["short_gap_threshold_ms"], "1500")

            # Stage 3 storyboard plan
            plan_resp = client.post(
                "/api/audio/plan",
                json={"track_id": track_id, "config": {"rounding_mode": "ceil"}},
            )
            self.assertEqual(plan_resp.status_code, 200)
            plan_body = plan_resp.json()
            self.assertGreaterEqual(len(plan_body["shots"]), 1)
            for shot in plan_body["shots"]:
                self.assertEqual((shot["h3_actual_frames"] - H3_GRID_OFFSET) % H3_GRID_STEP, 0)

            # Tracks listing & state hydration
            tracks_resp = client.get("/api/audio/tracks")
            self.assertEqual(tracks_resp.status_code, 200)
            self.assertEqual(len(tracks_resp.json()), 1)
            self.assertTrue(tracks_resp.json()[0]["has_storyboard"])

            state_resp = client.get(f"/api/audio/tracks/{track_id}/state")
            self.assertEqual(state_resp.status_code, 200)
            self.assertIsNotNone(state_resp.json()["storyboard"])
            self.assertFalse(state_resp.json()["has_vocals"])
            self.assertFalse(state_resp.json()["has_instrumental"])

            # Stem endpoints (404 before stems exist, 200 WAV once stems are saved)
            self.assertEqual(
                client.get(f"/api/audio/tracks/{track_id}/stems/vocals").status_code, 404
            )
            self.assertEqual(
                client.get(f"/api/audio/tracks/{track_id}/stems/badname").status_code, 400
            )
            stems_dir = ws_dir / "tracks" / track_id / "stems"
            stems_dir.mkdir(parents=True, exist_ok=True)
            (stems_dir / "vocals.wav").write_bytes(b"RIFF_VOCALS")
            (stems_dir / "instrumental.wav").write_bytes(b"RIFF_INST")

            vocals_resp = client.get(f"/api/audio/tracks/{track_id}/stems/vocals")
            self.assertEqual(vocals_resp.status_code, 200)
            self.assertEqual(vocals_resp.content, b"RIFF_VOCALS")
            state_with_stems = client.get(f"/api/audio/tracks/{track_id}/state").json()
            self.assertTrue(state_with_stems["has_vocals"])
            self.assertTrue(state_with_stems["has_instrumental"])

            # Provider config update for lyric_aligner & hot-reload check
            put_resp = client.put(
                "/api/providers/config",
                json={
                    "lyric_aligner": {
                        "base_url": "http://127.0.0.1:8088",
                        "asr_backend": "firered2",
                        "punc_backend": "funasr",
                    }
                },
            )
            self.assertEqual(put_resp.status_code, 200)
            cfg_body = put_resp.json()
            self.assertTrue(cfg_body["status"]["lyric_aligner"]["configured"])
            self.assertEqual(cfg_body["config"]["lyric_aligner"]["base_url"], "http://127.0.0.1:8088")
            health_after = client.get("/api/health").json()
            self.assertTrue(health_after["ml_backends"]["lyric_aligner_remote"])


if __name__ == "__main__":
    unittest.main()
