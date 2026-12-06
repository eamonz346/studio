"""Lyric Aligner FireRed 客户端、Stage 2 缓存/Mode-B 路由与冒烟单元测试。

核心功能与职责：
- 验证 FireRed 接口 URL 拼接、鉴权脱敏、原子写入与毫秒级词级时间戳钳位
- 验证 Stage 2 指纹缓存命中、已有 Stem 复用路由及远程不可达报错处理

关联功能文档：
- features/02-timeline-and-lyric-alignment.md
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import httpx

from studio.audio.extractors import extract_audio_timeline
from studio.config import (
    LyricAlignerProviderConfig,
    LyricAlignerProviderConfigUpdate,
    ProvidersConfigUpdateRequest,
    StudioSettings,
)
from studio.providers.lyric_aligner import (
    LyricAlignerClient,
    build_firered_auth_headers,
    parse_firered_align_lines,
    resolve_firered_url,
)
from studio.providers.smoke_test import ProviderSmokeTestRequest, run_provider_smoke_test


class TestLyricAligner(unittest.TestCase):
    def test_url_auth_headers_and_parse_lines(self) -> None:
        self.assertEqual(
            resolve_firered_url("http://127.0.0.1:8088/", "/v1/align/abc/vocals"),
            "http://127.0.0.1:8088/v1/align/abc/vocals",
        )
        self.assertEqual(build_firered_auth_headers("   "), {})
        self.assertEqual(
            build_firered_auth_headers("secret-key"),
            {"Authorization": "Bearer secret-key", "X-API-Key": "secret-key"},
        )

        payload = {
            "lines": [
                {
                    "text": "第二句重叠",
                    "start": 4.9,
                    "end": 12.5,
                    "words": [],
                },
                {
                    "text": "我从山中来",
                    "start": 1.0,
                    "end": 5.2,
                    "words": [
                        {"text": "我", "start": 1.0, "end": 1.5},
                        {"text": "从", "start": 1.5, "end": 2.0},
                        {"text": "山中来", "start": 2.0, "end": 5.2},
                    ],
                },
            ]
        }
        lines = parse_firered_align_lines(payload, duration_ms=10_000)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].line_id, "line_001")
        self.assertEqual(lines[0].start_ms, 1000)
        self.assertEqual(lines[0].end_ms, 4900)
        self.assertEqual(lines[0].words[-1].end_ms, 4900)
        self.assertEqual(lines[1].line_id, "line_002")
        self.assertEqual(lines[1].start_ms, 4900)
        self.assertEqual(lines[1].end_ms, 10_000)
        self.assertGreater(len(lines[1].words), 0)

    def test_client_health_separate_and_align_mode_a_b(self) -> None:
        poll_counts = {"separate": 0, "align": 0}
        observed_auth_headers: list[str | None] = []
        observed_align_bodies: list[bytes] = []

        def handler(request: httpx.Request) -> httpx.Response:
            observed_auth_headers.append(request.headers.get("Authorization"))
            path = request.url.path
            if path == "/v1/health":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "service": "lyric-aligner-firered",
                        "version": "0.2.0",
                        "auth_required": True,
                        "endpoints": {
                            "separate": "POST /v1/separate",
                            "align": "POST /v1/align",
                        },
                    },
                )
            if request.method == "POST" and path == "/v1/separate":
                return httpx.Response(
                    200,
                    json={
                        "job_id": "sep01",
                        "status": "queued",
                        "poll_url": "/v1/separate/sep01",
                    },
                )
            if request.method == "GET" and path == "/v1/separate/sep01":
                poll_counts["separate"] += 1
                if poll_counts["separate"] == 1:
                    return httpx.Response(200, json={"job_id": "sep01", "status": "running"})
                return httpx.Response(
                    200,
                    json={
                        "job_id": "sep01",
                        "status": "done",
                        "model": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
                        "vocals_url": "/v1/separate/sep01/vocals",
                        "instrumental_url": "/v1/separate/sep01/instrumental",
                    },
                )
            if request.method == "GET" and path == "/v1/separate/sep01/vocals":
                return httpx.Response(200, content=b"RIFF_VOCALS_WAV")
            if request.method == "GET" and path == "/v1/separate/sep01/instrumental":
                return httpx.Response(200, content=b"RIFF_INST_WAV")

            if request.method == "POST" and path == "/v1/align":
                observed_align_bodies.append(request.content)
                return httpx.Response(
                    200,
                    json={
                        "job_id": "aln01",
                        "status": "queued",
                        "poll_url": "/v1/align/aln01",
                    },
                )
            if request.method == "GET" and path == "/v1/align/aln01":
                poll_counts["align"] += 1
                return httpx.Response(
                    200,
                    json={
                        "job_id": "aln01",
                        "status": "done",
                        "lines": [
                            {
                                "text": "夜色落进霓虹",
                                "start": 1.0,
                                "end": 3.5,
                                "words": [
                                    {"text": "夜", "start": 1.0, "end": 1.4},
                                    {"text": "色", "start": 1.4, "end": 1.8},
                                ],
                            }
                        ],
                        "vocals_url": "/v1/align/aln01/vocals",
                        "instrumental_url": "/v1/align/aln01/instrumental",
                        "formats": {"lrc": "/v1/align/aln01/lrc", "ass": "/v1/align/aln01/ass"},
                    },
                )
            if request.method == "GET" and path == "/v1/align/aln01/vocals":
                return httpx.Response(200, content=b"RIFF_ALIGN_VOCALS")
            if request.method == "GET" and path == "/v1/align/aln01/instrumental":
                return httpx.Response(200, content=b"RIFF_ALIGN_INST")
            if request.method == "GET" and path == "/v1/align/aln01/lrc":
                return httpx.Response(200, content=b"[00:01.00]test\n")
            if request.method == "GET" and path == "/v1/align/aln01/ass":
                return httpx.Response(200, content=b"[Script Info]\n")
            return httpx.Response(404)

        cfg = LyricAlignerProviderConfig(
            base_url="http://firered.local:8088",
            api_key="my-secret",
            poll_interval_s=0.2,
        )
        client = LyricAlignerClient(
            cfg,
            transport=httpx.MockTransport(handler),
            sleep_fn=lambda _s: None,
        )

        health = client.check_health()
        self.assertTrue(health.ok)
        self.assertTrue(health.auth_required)
        self.assertIsNone(observed_auth_headers[0])

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            song_mp3 = tmp_dir / "song.mp3"
            song_mp3.write_bytes(b"FAKE_MP3")

            sep = client.separate(song_mp3, tmp_dir / "sep_out")
            self.assertEqual(sep.job_id, "sep01")
            self.assertIsNotNone(sep.vocals_path)
            self.assertEqual(sep.vocals_path.read_bytes(), b"RIFF_VOCALS_WAV")  # type: ignore[union-attr]
            self.assertEqual(sep.instrumental_path.read_bytes(), b"RIFF_INST_WAV")  # type: ignore[union-attr]

            # Mode A
            work_a = tmp_dir / "work_a"
            res_a = client.align(song_mp3, work_a, duration_ms=10_000, lyrics_text="夜色落进霓虹")
            self.assertEqual(res_a.mode_used, "mode_a_full")
            self.assertEqual(len(res_a.lines), 1)
            self.assertEqual(res_a.lines[0].words[0].word, "夜")
            self.assertTrue((work_a / "stems" / "vocals.wav").exists())
            self.assertTrue((work_a / "firered" / "aligned.lrc").exists())
            self.assertTrue((work_a / "firered" / "aligned.ass").exists())
            self.assertTrue((work_a / "firered" / "align_result.json").exists())
            self.assertIn(b'name="audio"', observed_align_bodies[0])
            self.assertIn(b'name="uvr_model"', observed_align_bodies[0])

            # Mode B using pre-separated stems
            work_b = tmp_dir / "work_b"
            res_b = client.align(
                None,
                work_b,
                duration_ms=10_000,
                vocals_path=sep.vocals_path,
                instrumental_path=sep.instrumental_path,
            )
            self.assertEqual(res_b.mode_used, "mode_b_vocals")
            self.assertIn(b'name="vocals"', observed_align_bodies[1])
            self.assertIn(b'name="instrumental"', observed_align_bodies[1])
            self.assertNotIn(b'name="audio"', observed_align_bodies[1])
            self.assertNotIn(b'name="uvr_model"', observed_align_bodies[1])

    def test_extract_audio_timeline_firered_cache_and_mode_b(self) -> None:
        post_bodies: list[bytes] = []

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if request.method == "POST" and path == "/v1/align":
                post_bodies.append(request.content)
                return httpx.Response(
                    200,
                    json={"job_id": f"job_{len(post_bodies)}", "status": "done"},
                )
            if request.method == "GET" and path.startswith("/v1/align/job_"):
                job_id = path.split("/")[3]
                if path.endswith("/vocals"):
                    return httpx.Response(200, content=b"RIFF_VOCALS_CACHED")
                if path.endswith("/instrumental"):
                    return httpx.Response(200, content=b"RIFF_INST_CACHED")
                return httpx.Response(
                    200,
                    json={
                        "job_id": job_id,
                        "status": "done",
                        "lines": [
                            {
                                "text": "霓虹点亮舞台",
                                "start": 1.0,
                                "end": 4.2,
                                "words": [{"text": "霓", "start": 1.0, "end": 1.5}],
                            }
                        ],
                        "vocals_url": f"/v1/align/{job_id}/vocals",
                        "instrumental_url": f"/v1/align/{job_id}/instrumental",
                    },
                )
            return httpx.Response(404)

        cfg = LyricAlignerProviderConfig(base_url="http://127.0.0.1:8088", poll_interval_s=0.2)
        client = LyricAlignerClient(
            cfg,
            transport=httpx.MockTransport(handler),
            sleep_fn=lambda _s: None,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wav_path = tmp_dir / "track_demo.wav"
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
                    "sine=frequency=440:duration=8",
                    str(wav_path),
                ],
                check=True,
                shell=False,
            )

            work_dir = tmp_dir / "work"
            lyrics_v1 = tmp_dir / "v1.txt"
            lyrics_v1.write_text("霓虹点亮舞台\n", encoding="utf-8")

            # Run 1 (auto): local ML missing -> triggers FireRed Mode A
            tl1 = extract_audio_timeline(
                wav_path,
                track_id="track_demo",
                lyrics_path=lyrics_v1,
                preset="auto",
                work_dir=work_dir,
                lyric_aligner_config=cfg,
                lyric_aligner_client=client,
            )
            self.assertEqual(len(post_bodies), 1)
            self.assertIn(b'name="audio"', post_bodies[0])
            self.assertEqual(tl1.extractor_meta["firered_cache"], "mode_a_full")
            self.assertEqual(tl1.extractor_meta["has_vocals_stem"], "true")
            self.assertEqual(tl1.extractor_meta["has_instrumental_stem"], "true")
            self.assertEqual(len(tl1.lyrics), 1)

            # Run 2 (same audio + lyrics, different gap threshold): hits cache with zero HTTP calls
            tl2 = extract_audio_timeline(
                wav_path,
                track_id="track_demo",
                lyrics_path=lyrics_v1,
                preset="auto",
                work_dir=work_dir,
                short_gap_threshold_ms=1200,
                lyric_aligner_config=cfg,
                lyric_aligner_client=client,
            )
            self.assertEqual(len(post_bodies), 1)
            self.assertEqual(tl2.extractor_meta["firered_cache"], "hit")

            # Run 3 (modified lyrics): skips UVR via Mode B uploading cached vocals.wav
            lyrics_v2 = tmp_dir / "v2.txt"
            lyrics_v2.write_text("霓虹点亮舞台\n第二句歌词\n", encoding="utf-8")
            tl3 = extract_audio_timeline(
                wav_path,
                track_id="track_demo",
                lyrics_path=lyrics_v2,
                preset="auto",
                work_dir=work_dir,
                lyric_aligner_config=cfg,
                lyric_aligner_client=client,
            )
            self.assertEqual(len(post_bodies), 2)
            self.assertIn(b'name="vocals"', post_bodies[1])
            self.assertNotIn(b'name="audio"', post_bodies[1])
            self.assertEqual(tl3.extractor_meta["firered_cache"], "mode_b_vocals")

            # Run 4 (fast_builtin): bypasses remote FireRed
            tl4 = extract_audio_timeline(
                wav_path,
                track_id="track_demo",
                lyrics_path=lyrics_v2,
                preset="fast_builtin",
                work_dir=work_dir,
                lyric_aligner_config=cfg,
                lyric_aligner_client=client,
            )
            self.assertEqual(len(post_bodies), 2)
            self.assertEqual(tl4.extractor_meta["separator"], "noop_passthrough")

    def test_smoke_test_lyric_aligner_cases(self) -> None:
        base_settings = StudioSettings()

        missing = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(target="lyric_aligner", mode="connectivity"),
        )
        self.assertFalse(missing.ok)
        self.assertEqual(missing.error_type, "MISSING_CONFIG")

        invalid = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="lyric_aligner",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    lyric_aligner=LyricAlignerProviderConfigUpdate(base_url="invalid-url")
                ),
            ),
        )
        self.assertFalse(invalid.ok)
        self.assertEqual(invalid.error_type, "INVALID_URL")

        # Open server (auth_required=False) without API key succeeds
        def open_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/health":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "service": "lyric-aligner-firered",
                        "version": "0.2.0",
                        "auth_required": False,
                        "endpoints": {"separate": "POST /v1/separate", "align": "POST /v1/align"},
                    },
                )
            return httpx.Response(404)

        ok_no_auth = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="lyric_aligner",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    lyric_aligner=LyricAlignerProviderConfigUpdate(base_url="http://127.0.0.1:8088")
                ),
            ),
            transport=httpx.MockTransport(open_handler),
        )
        self.assertTrue(ok_no_auth.ok)
        self.assertFalse(ok_no_auth.details["auth_required"])

        # Auth-protected server rejects missing or bad key, accepts valid key + runs live test
        def secured_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/v1/health":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "service": "lyric-aligner-firered",
                        "version": "0.2.0",
                        "auth_required": True,
                        "endpoints": {"separate": "POST /v1/separate", "align": "POST /v1/align"},
                    },
                )
            if request.headers.get("Authorization") != "Bearer valid-key-999":
                return httpx.Response(401, text="Unauthorized valid-key-999")
            if path == "/v1/align/__studio_auth_probe__":
                return httpx.Response(404, json={"detail": "job not found"})
            if request.method == "POST" and path == "/v1/align":
                return httpx.Response(
                    200,
                    json={"job_id": "smoke01", "status": "queued", "poll_url": "/v1/align/smoke01"},
                )
            if request.method == "GET" and path == "/v1/align/smoke01":
                return httpx.Response(
                    200,
                    json={
                        "job_id": "smoke01",
                        "status": "done",
                        "lines": [{"text": "测试", "start": 0.0, "end": 1.2}],
                        "vocals_url": "/v1/align/smoke01/vocals",
                    },
                )
            if request.method == "GET" and path == "/v1/align/smoke01/vocals":
                return httpx.Response(200, content=b"RIFF_WAV")
            return httpx.Response(404)

        secured_transport = httpx.MockTransport(secured_handler)

        err_missing_key = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="lyric_aligner",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    lyric_aligner=LyricAlignerProviderConfigUpdate(base_url="http://127.0.0.1:8088")
                ),
            ),
            transport=secured_transport,
        )
        self.assertFalse(err_missing_key.ok)
        self.assertEqual(err_missing_key.error_type, "AUTH_ERROR")

        err_bad_key = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="lyric_aligner",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    lyric_aligner=LyricAlignerProviderConfigUpdate(
                        base_url="http://127.0.0.1:8088",
                        api_key="wrong-secret-token",
                    )
                ),
            ),
            transport=secured_transport,
        )
        self.assertFalse(err_bad_key.ok)
        self.assertEqual(err_bad_key.error_type, "AUTH_ERROR")

        ok_auth = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="lyric_aligner",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    lyric_aligner=LyricAlignerProviderConfigUpdate(
                        base_url="http://127.0.0.1:8088",
                        api_key="valid-key-999",
                    )
                ),
            ),
            transport=secured_transport,
        )
        self.assertTrue(ok_auth.ok)
        self.assertTrue(ok_auth.details["auth_required"])

        ok_live = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="lyric_aligner",
                mode="live_generate",
                override=ProvidersConfigUpdateRequest(
                    lyric_aligner=LyricAlignerProviderConfigUpdate(
                        base_url="http://127.0.0.1:8088",
                        api_key="valid-key-999",
                        poll_interval_s=0.2,
                    )
                ),
            ),
            transport=secured_transport,
        )
        self.assertTrue(ok_live.ok)
        self.assertEqual(ok_live.details["line_count"], 1)
        self.assertTrue(ok_live.details["has_vocals"])


if __name__ == "__main__":
    unittest.main()
