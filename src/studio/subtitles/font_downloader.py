"""内置开源字体清单校验、镜像回退、ZIP 安全解压与构建期 CLI 下载器。

核心功能与职责：
- 解析 `assets/fonts/builtin/manifest.json` 并校验本地字体文件的 SFNT 头与 SHA-256
- 支持官方源/镜像前缀多源回退下载、Zip Slip 防护解压、原子写盘及 `studio-fonts` CLI

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Literal

import httpx
from pydantic import BaseModel, Field, field_validator

from studio.subtitles.fonts import get_builtin_fonts_dir, is_valid_sfnt_bytes

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_GITHUB_MIRROR_PREFIXES = ("https://github.com/", "https://raw.githubusercontent.com/")
_TRUTHY_ENV_VALUES = {"1", "true", "yes", "on"}
_MAX_ZIP_MEMBER_BYTES = 60 * 1024 * 1024
_MIN_FONT_BYTES = 1024

Fetcher = Callable[[str, float], bytes]


class FontManifestEntry(BaseModel):
    """Manifest entry describing a built-in open-source font and its download sources."""

    font_id: str
    filename: str
    size_bytes: int = Field(gt=0)
    sha256: str
    urls: list[str]
    archive_member: str | None = None
    upstream_repo: str = ""
    license: str = "SIL OFL 1.1"

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        clean = value.strip()
        if not clean or "/" in clean or "\\" in clean or clean in {".", ".."}:
            raise ValueError(f"Invalid font filename in manifest: {value!r}")
        return clean

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        clean = value.strip().lower()
        if not _SHA256_RE.match(clean):
            raise ValueError(f"Invalid SHA-256 hex digest in manifest: {value!r}")
        return clean

    @field_validator("urls")
    @classmethod
    def _validate_urls(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item.strip()]
        if not cleaned:
            raise ValueError("Font manifest entry must include at least one download URL.")
        return cleaned


class FontManifest(BaseModel):
    """Top-level manifest schema for built-in fonts."""

    schema_version: str = "1.0"
    fonts: list[FontManifestEntry]


class FontDownloadItemResult(BaseModel):
    """Result for a single font synchronization or verification step."""

    font_id: str
    filename: str
    status: Literal["skipped_valid", "downloaded", "failed"]
    path: str
    size_bytes: int = 0
    sha256: str = ""
    source_url: str | None = None
    error: str | None = None


class FontSyncReport(BaseModel):
    """Summary report for built-in font synchronization."""

    fonts_dir: str
    manifest_path: str
    items: list[FontDownloadItemResult]

    @property
    def all_ready(self) -> bool:
        return all(item.status in {"skipped_valid", "downloaded"} for item in self.items)


def _default_repo_manifest_path() -> Path:
    return Path(__file__).resolve().parents[3] / "assets" / "fonts" / "builtin" / "manifest.json"


def get_builtin_fonts_manifest_path(fonts_dir: Path | None = None) -> Path:
    """Resolve `manifest.json` from `fonts_dir` if present, otherwise from repo assets."""
    if fonts_dir is not None:
        candidate = fonts_dir / "manifest.json"
        if candidate.is_file():
            return candidate
    return _default_repo_manifest_path()


def load_font_manifest(manifest_path: Path | None = None) -> FontManifest:
    """Load and validate the built-in font manifest JSON."""
    resolved = manifest_path or get_builtin_fonts_manifest_path()
    if not resolved.is_file():
        raise FileNotFoundError(f"Font manifest not found: {resolved}")
    return FontManifest.model_validate_json(resolved.read_text(encoding="utf-8"))


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase SHA-256 digest of a file using streaming 64 KiB reads."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_font_file(path: Path, expected_sha256: str | None = None) -> bool:
    """Verify font existence, minimum size, SFNT magic header, and optional SHA-256."""
    if not path.is_file():
        return False
    try:
        size = path.stat().st_size
        if size <= _MIN_FONT_BYTES:
            return False
        with path.open("rb") as handle:
            header = handle.read(16)
    except OSError:
        return False

    if not is_valid_sfnt_bytes(header):
        return False
    if expected_sha256 is not None:
        return compute_file_sha256(path).lower() == expected_sha256.strip().lower()
    return True


def build_candidate_urls(urls: Sequence[str], mirror_prefix: str | None) -> list[str]:
    """Expand GitHub download URLs with optional mirror prefix while preserving originals."""
    clean_prefix = (mirror_prefix or "").strip().rstrip("/")
    candidates: list[str] = []
    seen: set[str] = set()

    def _append(url: str) -> None:
        if url and url not in seen:
            seen.add(url)
            candidates.append(url)

    for raw_url in urls:
        url = raw_url.strip()
        if not url:
            continue
        if clean_prefix and url.startswith(_GITHUB_MIRROR_PREFIXES):
            _append(f"{clean_prefix}/{url}")
        _append(url)
    return candidates


def _is_safe_zip_member(member_name: str) -> bool:
    if not member_name or "\\" in member_name or member_name.startswith("/"):
        return False
    parts = PurePosixPath(member_name).parts
    if not parts:
        return False
    if any(part in {"", ".", "..", "__MACOSX"} for part in parts):
        return False
    return not PurePosixPath(member_name).name.startswith("._")


def extract_font_from_zip(
    zip_bytes: bytes,
    member_name: str,
    *,
    max_bytes: int = _MAX_ZIP_MEMBER_BYTES,
) -> bytes:
    """Safely extract a single font member from a downloaded ZIP archive."""
    target_norm = PurePosixPath(member_name.lstrip("/")).as_posix()
    target_basename = PurePosixPath(target_norm).name

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        matched_info: zipfile.ZipInfo | None = None
        for info in archive.infolist():
            if info.is_dir():
                continue
            if not _is_safe_zip_member(info.filename):
                continue
            norm = PurePosixPath(info.filename).as_posix()
            if norm == target_norm or PurePosixPath(norm).name == target_basename:
                matched_info = info
                break

        if matched_info is None:
            raise ValueError(f"Font member '{member_name}' not found safely in ZIP archive.")
        if matched_info.file_size <= 0 or matched_info.file_size > max_bytes:
            raise ValueError(
                f"ZIP member '{matched_info.filename}' size {matched_info.file_size} "
                f"exceeds allowed limit {max_bytes}."
            )
        font_bytes = archive.read(matched_info)

    if not is_valid_sfnt_bytes(font_bytes):
        raise ValueError(f"Extracted member '{member_name}' is not a valid SFNT font.")
    return font_bytes


def _default_http_fetcher(url: str, timeout_s: float) -> bytes:
    with httpx.Client(follow_redirects=True, timeout=timeout_s) as client:
        response = client.get(url)
        response.raise_for_status()
        return response.content


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        tmp_path.replace(target_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _resolve_selected_entries(
    manifest: FontManifest,
    font_ids: Sequence[str] | None,
) -> list[FontManifestEntry]:
    if not font_ids:
        return list(manifest.fonts)
    requested = {item.strip() for item in font_ids if item.strip()}
    by_id = {entry.font_id: entry for entry in manifest.fonts}
    unknown = sorted(requested - by_id.keys())
    if unknown:
        raise ValueError(f"Unknown built-in font_id(s): {', '.join(unknown)}")
    return [entry for entry in manifest.fonts if entry.font_id in requested]


def ensure_builtin_fonts(
    *,
    fonts_dir: Path | None = None,
    manifest_path: Path | None = None,
    font_ids: Sequence[str] | None = None,
    force: bool = False,
    verify_sha256: bool = True,
    mirror_prefix: str | None = None,
    timeout_s: float = 120.0,
    fetcher: Fetcher | None = None,
) -> FontSyncReport:
    """Verify and download missing or outdated built-in fonts defined in `manifest.json`."""
    resolved_dir = fonts_dir or get_builtin_fonts_dir()
    resolved_manifest_path = manifest_path or get_builtin_fonts_manifest_path(resolved_dir)
    manifest = load_font_manifest(resolved_manifest_path)
    entries = _resolve_selected_entries(manifest, font_ids)

    resolved_mirror = (
        mirror_prefix
        if mirror_prefix is not None
        else (os.environ.get("STUDIO_FONT_MIRROR_PREFIX", "").strip() or None)
    )
    download_fn = fetcher or _default_http_fetcher

    results: list[FontDownloadItemResult] = []
    for entry in entries:
        target_path = resolved_dir / entry.filename
        expected_hash = entry.sha256 if verify_sha256 else None
        if not force and verify_font_file(target_path, expected_hash):
            actual_hash = compute_file_sha256(target_path)
            results.append(
                FontDownloadItemResult(
                    font_id=entry.font_id,
                    filename=entry.filename,
                    status="skipped_valid",
                    path=str(target_path),
                    size_bytes=target_path.stat().st_size,
                    sha256=actual_hash,
                )
            )
            continue

        candidate_urls = build_candidate_urls(entry.urls, resolved_mirror)
        errors: list[str] = []
        downloaded_item: FontDownloadItemResult | None = None

        for url in candidate_urls:
            try:
                raw_payload = download_fn(url, timeout_s)
                font_bytes = (
                    extract_font_from_zip(raw_payload, entry.archive_member)
                    if entry.archive_member
                    else raw_payload
                )
                if len(font_bytes) <= _MIN_FONT_BYTES or not is_valid_sfnt_bytes(font_bytes):
                    raise ValueError(f"Downloaded payload for '{entry.filename}' is invalid SFNT.")
                actual_hash = hashlib.sha256(font_bytes).hexdigest()
                if verify_sha256 and actual_hash.lower() != entry.sha256.lower():
                    raise ValueError(
                        f"SHA-256 mismatch for '{entry.filename}': "
                        f"expected {entry.sha256}, got {actual_hash}."
                    )
                _atomic_write_bytes(target_path, font_bytes)
                downloaded_item = FontDownloadItemResult(
                    font_id=entry.font_id,
                    filename=entry.filename,
                    status="downloaded",
                    path=str(target_path),
                    size_bytes=len(font_bytes),
                    sha256=actual_hash,
                    source_url=url,
                )
                break
            except Exception as exc:  # pragma: no cover - detailed error recorded below
                errors.append(f"{url} -> {exc}")

        if downloaded_item is not None:
            results.append(downloaded_item)
        else:
            results.append(
                FontDownloadItemResult(
                    font_id=entry.font_id,
                    filename=entry.filename,
                    status="failed",
                    path=str(target_path),
                    error="; ".join(errors) or "Download failed.",
                )
            )

    return FontSyncReport(
        fonts_dir=str(resolved_dir),
        manifest_path=str(resolved_manifest_path),
        items=results,
    )


def check_builtin_fonts(
    *,
    fonts_dir: Path | None = None,
    manifest_path: Path | None = None,
    font_ids: Sequence[str] | None = None,
    verify_sha256: bool = True,
) -> FontSyncReport:
    """Verify local built-in fonts against `manifest.json` without downloading."""
    resolved_dir = fonts_dir or get_builtin_fonts_dir()
    resolved_manifest_path = manifest_path or get_builtin_fonts_manifest_path(resolved_dir)
    manifest = load_font_manifest(resolved_manifest_path)
    entries = _resolve_selected_entries(manifest, font_ids)

    items: list[FontDownloadItemResult] = []
    for entry in entries:
        target_path = resolved_dir / entry.filename
        expected_hash = entry.sha256 if verify_sha256 else None
        if verify_font_file(target_path, expected_hash):
            items.append(
                FontDownloadItemResult(
                    font_id=entry.font_id,
                    filename=entry.filename,
                    status="skipped_valid",
                    path=str(target_path),
                    size_bytes=target_path.stat().st_size,
                    sha256=compute_file_sha256(target_path),
                )
            )
        else:
            reason = (
                f"Missing font file: {target_path}"
                if not target_path.is_file()
                else f"Invalid SFNT or SHA-256 mismatch: {target_path}"
            )
            items.append(
                FontDownloadItemResult(
                    font_id=entry.font_id,
                    filename=entry.filename,
                    status="failed",
                    path=str(target_path),
                    error=reason,
                )
            )

    return FontSyncReport(
        fonts_dir=str(resolved_dir),
        manifest_path=str(resolved_manifest_path),
        items=items,
    )


def is_env_truthy(name: str) -> bool:
    """Return True if environment variable `name` is set to a truthy flag."""
    return os.environ.get(name, "").strip().lower() in _TRUTHY_ENV_VALUES


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point (`studio-fonts`) to check or download built-in open-source fonts."""
    parser = argparse.ArgumentParser(
        prog="studio-fonts",
        description="Verify or download Studio built-in SIL OFL 1.1 Chinese fonts.",
    )
    parser.add_argument(
        "--fonts-dir",
        type=Path,
        default=None,
        help="Target directory for built-in fonts (defaults to STUDIO_BUILTIN_FONTS_DIR or assets).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to manifest.json (defaults to assets/fonts/builtin/manifest.json).",
    )
    parser.add_argument(
        "--font",
        action="append",
        dest="font_ids",
        default=None,
        help="Specific font_id to verify/download (can be repeated).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download fonts even if local files match SHA-256.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify local fonts only without downloading; exits 1 if any font is missing/invalid.",
    )
    parser.add_argument(
        "--mirror-prefix",
        default=None,
        help="Optional GitHub mirror prefix (e.g. https://ghfast.top).",
    )
    parser.add_argument(
        "--no-verify-sha256",
        action="store_true",
        help="Skip SHA-256 digest verification (only validate SFNT header).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="HTTP download timeout in seconds (default: 120).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    if not args.force and not args.check and is_env_truthy("STUDIO_SKIP_FONT_DOWNLOAD"):
        print("[studio-fonts] Skipped font download because STUDIO_SKIP_FONT_DOWNLOAD is enabled.")
        return 0

    verify_sha256 = not args.no_verify_sha256
    if args.check:
        report = check_builtin_fonts(
            fonts_dir=args.fonts_dir,
            manifest_path=args.manifest,
            font_ids=args.font_ids,
            verify_sha256=verify_sha256,
        )
    else:
        report = ensure_builtin_fonts(
            fonts_dir=args.fonts_dir,
            manifest_path=args.manifest,
            font_ids=args.font_ids,
            force=args.force,
            verify_sha256=verify_sha256,
            mirror_prefix=args.mirror_prefix,
            timeout_s=args.timeout,
        )

    print(f"[studio-fonts] fonts_dir={report.fonts_dir}")
    for item in report.items:
        if item.status == "failed":
            print(f"  - {item.font_id} ({item.filename}): FAILED - {item.error}")
        else:
            print(
                f"  - {item.font_id} ({item.filename}): {item.status} "
                f"({item.size_bytes} bytes)"
            )

    return 0 if report.all_ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
