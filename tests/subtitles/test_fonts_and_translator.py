"""内置开源字体、自定义 SFNT 字体校验、LLM 翻译与字幕路由测试套件。

核心功能与职责：
- 验证 5 款清单化内置 `SIL OFL 1.1` 字体元数据/可读性、自定义上传校验与渲染槽位
- 验证按 `line_id` 映射的双语翻译及 `/api/subtitles/*` 路由端到端功能

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from studio.api.app import create_app
from studio.audio.schemas import AudioTimeline, LyricLine, TrackMetadata
from studio.providers.base import (
    ImageGenerationRequest,
    ImageGenerationResult,
    LlmChatRequest,
    LlmChatResponse,
    LlmStreamDelta,
    VideoGenerationRequest,
    VideoTaskStatus,
    VideoTaskSubmission,
)
from studio.subtitles.fonts import (
    BUILTIN_FONT_SPECS,
    get_font_file_path,
    get_glyph_renderer,
    list_fonts,
    parse_font_family_name,
    register_custom_font,
    register_glyph_renderer,
)
from studio.subtitles.schemas import SubtitleStyleConfig
from studio.subtitles.translator import translate_timeline_lyrics


class _FakeLlmTranslator:
    def chat(self, request: LlmChatRequest) -> LlmChatResponse:
        _ = request
        return LlmChatResponse(
            model="MiniMax-M4",
            content=json.dumps(
                {
                    "translations": [
                        {"line_id": "line_001", "translated_text": "Neon nights fade away"},
                    ]
                },
                ensure_ascii=False,
            ),
        )

    def stream_chat(self, request: LlmChatRequest):  # pragma: no cover - not used here
        yield LlmStreamDelta(channel="content", text=self.chat(request).content)


class _DummyImageProvider:  # pragma: no cover
    def generate_image(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        raise NotImplementedError


class _DummyVideoProvider:  # pragma: no cover
    def submit_video(self, request: VideoGenerationRequest) -> VideoTaskSubmission:
        raise NotImplementedError

    def query_video(self, task_id: str) -> VideoTaskStatus:
        raise NotImplementedError


class _DummyGlyphRenderer:
    renderer_id = "test_brush_glyph"
    display_name = "测试生成毛笔字"

    def render_overlay_sequence(
        self,
        *,
        timeline: object,
        config: SubtitleStyleConfig,
        width: int,
        height: int,
        fps: int,
        output_dir: Path,
    ) -> Path:
        _ = (timeline, config, width, height, fps)
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir


def _build_minimal_sfnt_with_family(family_name: str) -> bytes:
    """Build a tiny valid SFNT TTF binary containing a Windows UTF-16BE `name` table."""
    encoded = family_name.encode("utf-16-be")
    # name header (6 bytes) + 1 record (12 bytes) = 18 bytes
    header = struct.pack(">HHH", 0, 1, 18)
    record = struct.pack(">HHHHHH", 3, 1, 0x0409, 1, len(encoded), 0)
    name_table = header + record + encoded
    # SFNT header (12 bytes) + 1 table directory entry (16 bytes) = 28 bytes
    sfnt_header = struct.pack(">4sHHHH", b"\x00\x01\x00\x00", 1, 16, 0, 0)
    table_entry = struct.pack(">4sIII", b"name", 0, 28, len(name_table))
    return sfnt_header + table_entry + name_table


class TestFontsTranslatorAndRouter(unittest.TestCase):
    def test_all_5_builtin_fonts_present_and_parse_family_names(self) -> None:
        self.assertEqual(len(BUILTIN_FONT_SPECS), 5)
        fonts = list_fonts()
        builtin_fonts = [f for f in fonts if f.kind == "builtin"]
        self.assertEqual(len(builtin_fonts), 5)
        if not all(font.available for font in builtin_fonts):
            self.skipTest("Run `studio-fonts` to download built-in fonts before verifying files.")
        for spec in BUILTIN_FONT_SPECS:
            resolved = get_font_file_path(None, spec.font_id)
            self.assertIsNotNone(resolved, f"Missing built-in font: {spec.font_id}")
            assert resolved is not None
            rec, path = resolved
            self.assertTrue(rec.available)
            self.assertGreater(rec.file_size_bytes, 100 * 1024)
            parsed_family = parse_font_family_name(path)
            self.assertTrue(parsed_family, f"Failed to parse name table for {path.name}")

    def test_custom_font_upload_and_glyph_renderer_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            sfnt_bytes = _build_minimal_sfnt_with_family("Studio Custom Test")
            rec = register_custom_font(
                ws,
                filename="MyCustom.ttf",
                data=sfnt_bytes,
            )
            self.assertEqual(rec.kind, "custom")
            self.assertEqual(rec.family_name, "Studio Custom Test")
            self.assertTrue(get_font_file_path(ws, rec.font_id) is not None)

        renderer = _DummyGlyphRenderer()
        register_glyph_renderer(renderer)
        self.assertIs(get_glyph_renderer("test_brush_glyph"), renderer)

    def test_on_demand_translator_maps_by_line_id_and_warns_on_missing(self) -> None:
        tl = AudioTimeline(
            track_meta=TrackMetadata(
                track_id="track_tr01",
                file_path="track_tr01.mp3",
                sha256="b" * 64,
                duration_ms=10_000,
                sample_rate_hz=44_100,
                channels=2,
                bpm=120.0,
            ),
            lyrics=[
                LyricLine(line_id="line_001", start_ms=500, end_ms=2500, text="霓虹夜色褪去"),
                LyricLine(line_id="line_002", start_ms=3000, end_ms=5000, text="风继续吹"),
            ],
        )
        res = translate_timeline_lyrics(
            tl,
            llm_provider=_FakeLlmTranslator(),
            target_lang="en",
        )
        self.assertEqual(res.translated_count, 1)
        self.assertEqual(res.lyrics[0].translated_text, "Neon nights fade away")
        self.assertIsNone(res.lyrics[1].translated_text)
        self.assertEqual(len(res.warnings), 1)

    def test_subtitles_fastapi_router_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            track_id = "track_api_sub"
            t_dir = ws / "tracks" / track_id
            t_dir.mkdir(parents=True, exist_ok=True)
            tl = AudioTimeline(
                track_meta=TrackMetadata(
                    track_id=track_id,
                    file_path="a.mp3",
                    sha256="c" * 64,
                    duration_ms=12_000,
                    sample_rate_hz=44_100,
                    channels=2,
                    bpm=120.0,
                ),
                lyrics=[
                    LyricLine(line_id="line_001", start_ms=1000, end_ms=4000, text="第一句歌词"),
                ],
            )
            (t_dir / f"{track_id}.timeline.json").write_text(
                tl.model_dump_json(indent=2), encoding="utf-8"
            )

            app = create_app(
                ws,
                llm_provider=_FakeLlmTranslator(),
                image_provider=_DummyImageProvider(),
                video_provider=_DummyVideoProvider(),
            )
            with TestClient(app) as client:
                presets_resp = client.get("/api/subtitles/presets")
                self.assertEqual(presets_resp.status_code, 200)
                self.assertEqual(len(presets_resp.json()), 6)

                fonts_resp = client.get("/api/subtitles/fonts")
                self.assertEqual(fonts_resp.status_code, 200)
                self.assertGreaterEqual(len(fonts_resp.json()), 5)

                if get_font_file_path(ws, "smiley_sans") is not None:
                    font_file_resp = client.get("/api/subtitles/fonts/smiley_sans/file")
                    self.assertEqual(font_file_resp.status_code, 200)
                    self.assertGreater(len(font_file_resp.content), 100 * 1024)
                else:
                    upload_resp = client.post(
                        "/api/subtitles/fonts/upload",
                        files={
                            "file": (
                                "RouterCustom.ttf",
                                _build_minimal_sfnt_with_family("Router Custom"),
                                "font/ttf",
                            )
                        },
                    )
                    self.assertEqual(upload_resp.status_code, 200)
                    uploaded_id = upload_resp.json()["font_id"]
                    font_file_resp = client.get(f"/api/subtitles/fonts/{uploaded_id}/file")
                    self.assertEqual(font_file_resp.status_code, 200)

                lrc_resp = client.get(f"/api/subtitles/tracks/{track_id}/export?format=lrc")
                self.assertEqual(lrc_resp.status_code, 200)
                self.assertIn("第一句歌词", lrc_resp.text)

                edit_resp = client.put(
                    f"/api/subtitles/tracks/{track_id}/lyrics",
                    json={
                        "lines": [
                            {
                                "line_id": "line_001",
                                "start_ms": 1100,
                                "end_ms": 4200,
                                "text": "第一句歌词",
                                "markup_text": "第一句*歌词*",
                            }
                        ]
                    },
                )
                self.assertEqual(edit_resp.status_code, 200)
                self.assertEqual(edit_resp.json()["lyrics"][0]["markup_text"], "第一句*歌词*")

                tr_resp = client.post(
                    f"/api/subtitles/tracks/{track_id}/translate",
                    json={"target_lang": "en"},
                )
                self.assertEqual(tr_resp.status_code, 200)
                self.assertEqual(tr_resp.json()["translated_count"], 1)

                preview_resp = client.post(
                    f"/api/subtitles/tracks/{track_id}/preview-ass",
                    json={
                        "width": 1280,
                        "height": 720,
                        "config": {"show_translation": True, "font_id": "ma_shan_zheng"},
                    },
                )
                self.assertEqual(preview_resp.status_code, 200)
                self.assertIn("Neon nights fade away", preview_resp.json()["ass_content"])


if __name__ == "__main__":
    unittest.main()
