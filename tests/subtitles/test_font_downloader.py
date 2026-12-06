"""离线模拟测试字体清单完整性、SHA-256/SFNT 校验、ZIP 解压与 CLI 行为。

核心功能与职责：
- 校验 `assets/fonts/builtin/manifest.json` 与 `BUILTIN_FONT_SPECS` 的完整性与格式合法性
- 离线验证直接下载、ZIP 安全提取（含 Zip Slip 拦截）、镜像前缀改写、幂等跳过与 CLI 退出码

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from studio.subtitles.font_downloader import (
    build_candidate_urls,
    ensure_builtin_fonts,
    extract_font_from_zip,
    load_font_manifest,
    main,
    verify_font_file,
)
from studio.subtitles.fonts import BUILTIN_FONT_SPECS


def _build_valid_sfnt_payload(family_name: str, pad_bytes: int = 2048) -> bytes:
    encoded = family_name.encode("utf-16-be")
    header = struct.pack(">HHH", 0, 1, 18)
    record = struct.pack(">HHHHHH", 3, 1, 0x0409, 1, len(encoded), 0)
    name_table = header + record + encoded
    sfnt_header = struct.pack(">4sHHHH", b"\x00\x01\x00\x00", 1, 16, 0, 0)
    table_entry = struct.pack(">4sIII", b"name", 0, 28, len(name_table))
    return sfnt_header + table_entry + name_table + (b"\x00" * pad_bytes)


def _build_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buf.getvalue()


class TestFontDownloader(unittest.TestCase):
    def test_repo_manifest_matches_all_builtin_specs(self) -> None:
        manifest = load_font_manifest()
        manifest_ids = {entry.font_id for entry in manifest.fonts}
        spec_ids = {spec.font_id for spec in BUILTIN_FONT_SPECS}
        self.assertEqual(manifest_ids, spec_ids)

        spec_filenames = {spec.font_id: spec.filename for spec in BUILTIN_FONT_SPECS}
        for entry in manifest.fonts:
            self.assertEqual(entry.filename, spec_filenames[entry.font_id])
            self.assertEqual(len(entry.sha256), 64)
            self.assertTrue(all(url.startswith("https://") for url in entry.urls))

    def test_build_candidate_urls_applies_mirror_only_to_github(self) -> None:
        urls = [
            "https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf",
            "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf",
        ]
        expanded = build_candidate_urls(urls, "https://ghfast.top/")
        self.assertEqual(
            expanded,
            [
                "https://ghfast.top/https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf",
                "https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf",
                "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf",
            ],
        )

    def test_extract_font_from_zip_and_reject_zip_slip(self) -> None:
        font_bytes = _build_valid_sfnt_payload("Zip Test Font")
        safe_zip = _build_zip_bytes(
            {
                "__MACOSX/._SmileySans-Oblique.ttf": b"junk",
                "nested/SmileySans-Oblique.ttf": font_bytes,
            }
        )
        extracted = extract_font_from_zip(safe_zip, "SmileySans-Oblique.ttf")
        self.assertEqual(extracted, font_bytes)

        unsafe_zip = _build_zip_bytes({"../../evil/SmileySans-Oblique.ttf": font_bytes})
        with self.assertRaises(ValueError):
            extract_font_from_zip(unsafe_zip, "SmileySans-Oblique.ttf")

    def test_offline_download_fallback_idempotency_and_sha_failure(self) -> None:
        direct_font = _build_valid_sfnt_payload("Direct Font")
        direct_sha = hashlib.sha256(direct_font).hexdigest()

        zip_member_font = _build_valid_sfnt_payload("Zip Member Font")
        zip_member_sha = hashlib.sha256(zip_member_font).hexdigest()
        zip_payload = _build_zip_bytes({"dist/MemberFont.ttf": zip_member_font})

        with tempfile.TemporaryDirectory() as tmp:
            fonts_dir = Path(tmp) / "fonts"
            fonts_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = Path(tmp) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "fonts": [
                            {
                                "font_id": "direct_font",
                                "filename": "DirectFont.otf",
                                "size_bytes": len(direct_font),
                                "sha256": direct_sha,
                                "urls": [
                                    "https://primary.example.invalid/DirectFont.otf",
                                    "https://fallback.example.invalid/DirectFont.otf",
                                ],
                                "archive_member": None,
                            },
                            {
                                "font_id": "zip_font",
                                "filename": "MemberFont.ttf",
                                "size_bytes": len(zip_member_font),
                                "sha256": zip_member_sha,
                                "urls": ["https://example.invalid/member.zip"],
                                "archive_member": "MemberFont.ttf",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            requested_urls: list[str] = []

            def fake_fetcher(url: str, timeout_s: float) -> bytes:
                _ = timeout_s
                requested_urls.append(url)
                if "primary.example.invalid" in url:
                    raise RuntimeError("simulated primary outage")
                if "fallback.example.invalid" in url:
                    return direct_font
                if url.endswith("member.zip"):
                    return zip_payload
                raise AssertionError(f"Unexpected URL: {url}")

            report = ensure_builtin_fonts(
                fonts_dir=fonts_dir,
                manifest_path=manifest_path,
                fetcher=fake_fetcher,
            )
            self.assertTrue(report.all_ready)
            self.assertEqual([item.status for item in report.items], ["downloaded", "downloaded"])
            self.assertEqual(len(requested_urls), 3)
            self.assertTrue(verify_font_file(fonts_dir / "DirectFont.otf", direct_sha))
            self.assertTrue(verify_font_file(fonts_dir / "MemberFont.ttf", zip_member_sha))

            # Second pass should be completely idempotent with zero fetcher calls.
            requested_urls.clear()
            second = ensure_builtin_fonts(
                fonts_dir=fonts_dir,
                manifest_path=manifest_path,
                fetcher=fake_fetcher,
            )
            self.assertTrue(second.all_ready)
            self.assertEqual([item.status for item in second.items], ["skipped_valid", "skipped_valid"])
            self.assertEqual(requested_urls, [])

            # Mismatched SHA-256 on force re-download must fail without corrupting existing file.
            def bad_fetcher(url: str, timeout_s: float) -> bytes:
                _ = (url, timeout_s)
                return _build_valid_sfnt_payload("Tampered Font")

            failed = ensure_builtin_fonts(
                fonts_dir=fonts_dir,
                manifest_path=manifest_path,
                font_ids=["direct_font"],
                force=True,
                fetcher=bad_fetcher,
            )
            self.assertFalse(failed.all_ready)
            self.assertEqual(failed.items[0].status, "failed")
            self.assertEqual(list(fonts_dir.glob("*.tmp")), [])
            self.assertTrue(verify_font_file(fonts_dir / "DirectFont.otf", direct_sha))

    def test_cli_check_and_skip_env(self) -> None:
        font_bytes = _build_valid_sfnt_payload("CLI Font")
        font_sha = hashlib.sha256(font_bytes).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            fonts_dir = Path(tmp) / "fonts"
            fonts_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = Path(tmp) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "fonts": [
                            {
                                "font_id": "cli_font",
                                "filename": "CliFont.ttf",
                                "size_bytes": len(font_bytes),
                                "sha256": font_sha,
                                "urls": ["https://example.invalid/CliFont.ttf"],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            missing_code = main(
                ["--check", "--fonts-dir", str(fonts_dir), "--manifest", str(manifest_path)]
            )
            self.assertEqual(missing_code, 1)

            with patch.dict(os.environ, {"STUDIO_SKIP_FONT_DOWNLOAD": "true"}, clear=False):
                skip_code = main(
                    ["--fonts-dir", str(fonts_dir), "--manifest", str(manifest_path)]
                )
            self.assertEqual(skip_code, 0)

            (fonts_dir / "CliFont.ttf").write_bytes(font_bytes)
            ok_code = main(
                ["--check", "--fonts-dir", str(fonts_dir), "--manifest", str(manifest_path)]
            )
            self.assertEqual(ok_code, 0)


if __name__ == "__main__":
    unittest.main()
