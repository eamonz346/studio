"""Lyric Aligner FireRed v0.2.0 微服务 HTTP 客户端与纯函数对齐结果解析器。

核心功能与职责：
- 封装健康检查、人声/伴奏分离与 Forced Alignment 提交、轮询及原子文件落盘
- 提供缓存指纹计算、可选鉴权头构建、敏感密钥脱敏与毫秒级字词时间戳钳位解析

关联功能文档：
- features/02-timeline-and-lyric-alignment.md
"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from studio.audio.schemas import LyricLine, LyricWord
from studio.config import LyricAlignerProviderConfig
from studio.providers.base import ProviderConfigError, ProviderError

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9']+")
_AUDIO_MIME_BY_EXT: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
}


def _redact_secret(text: str, secret: str) -> str:
    clean = secret.strip()
    if not clean:
        return text
    return text.replace(clean, "***REDACTED***")


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url.strip()).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _guess_audio_mime(path: Path) -> str:
    return _AUDIO_MIME_BY_EXT.get(path.suffix.lower(), "application/octet-stream")


def resolve_firered_url(base_url: str, path_or_url: str) -> str:
    """Resolve a FireRed relative path (`/v1/...`) or absolute URL safely."""
    clean_path = path_or_url.strip()
    if clean_path.startswith("http://") or clean_path.startswith("https://"):
        return clean_path
    clean_base = base_url.strip().rstrip("/")
    return f"{clean_base}/{clean_path.lstrip('/')}"


def build_firered_auth_headers(api_key: str) -> dict[str, str]:
    """Build FireRed auth headers (omitted when LYRIC_API_KEY is empty)."""
    clean = api_key.strip()
    if not clean:
        return {}
    return {
        "Authorization": f"Bearer {clean}",
        "X-API-Key": clean,
    }


def compute_firered_cache_fingerprint(
    *,
    audio_sha256: str,
    lyrics_sha256: str,
    uvr_model: str,
    asr_backend: str,
    punc_backend: str,
    language: str,
    correct_with_ref: bool,
) -> str:
    """Compute a deterministic cache key for FireRed alignment results."""
    payload = {
        "audio_sha256": audio_sha256,
        "lyrics_sha256": lyrics_sha256,
        "uvr_model": uvr_model,
        "asr_backend": asr_backend,
        "punc_backend": punc_backend,
        "language": language,
        "correct_with_ref": correct_with_ref,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _build_fallback_words(text: str, start_ms: int, end_ms: int) -> list[LyricWord]:
    tokens = _TOKEN_RE.findall(text.strip())
    if not tokens:
        stripped = text.strip()
        tokens = list(stripped) if stripped else []
    if not tokens:
        return []
    span_ms = max(0, end_ms - start_ms)
    count = len(tokens)
    words: list[LyricWord] = []
    for idx, token in enumerate(tokens):
        w_start = start_ms + (span_ms * idx) // count
        w_end = max(w_start, start_ms + (span_ms * (idx + 1)) // count)
        words.append(LyricWord(word=token, start_ms=w_start, end_ms=w_end))
    return words


def _clamp_word_list(words: list[LyricWord], line_start_ms: int, line_end_ms: int) -> list[LyricWord]:
    clamped: list[LyricWord] = []
    cursor = line_start_ms
    for item in words:
        w_start = max(cursor, min(line_end_ms, item.start_ms))
        w_end = max(w_start, min(line_end_ms, item.end_ms))
        cursor = w_start
        clamped.append(LyricWord(word=item.word, start_ms=w_start, end_ms=w_end))
    return clamped


def parse_firered_align_lines(payload: dict[str, Any], duration_ms: int) -> list[LyricLine]:
    """Convert FireRed `/v1/align/{job_id}` JSON output into normalized integer-ms LyricLine objects."""
    if duration_ms <= 0:
        return []
    raw_items = payload.get("lines")
    if not isinstance(raw_items, list):
        raw_items = payload.get("segments")
    if not isinstance(raw_items, list):
        return []

    parsed_rows: list[tuple[int, int, str, list[LyricWord]]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        try:
            raw_start_s = float(entry.get("start", 0.0))
            raw_end_s = float(entry.get("end", raw_start_s))
        except (TypeError, ValueError):
            continue

        start_ms = max(0, min(duration_ms, int(round(raw_start_s * 1000.0))))
        end_ms = max(start_ms, min(duration_ms, int(round(raw_end_s * 1000.0))))

        words: list[LyricWord] = []
        raw_words = entry.get("words")
        if isinstance(raw_words, list):
            for w in raw_words:
                if not isinstance(w, dict):
                    continue
                w_text = str(w.get("text") or w.get("word") or "").strip()
                if not w_text:
                    continue
                try:
                    w_start_s = float(w.get("start", start_ms / 1000.0))
                    w_end_s = float(w.get("end", w_start_s))
                except (TypeError, ValueError):
                    continue
                min_word_start = words[-1].start_ms if words else start_ms
                w_start_ms = max(min_word_start, min(end_ms, int(round(w_start_s * 1000.0))))
                w_end_ms = max(w_start_ms, min(end_ms, int(round(w_end_s * 1000.0))))
                words.append(LyricWord(word=w_text, start_ms=w_start_ms, end_ms=w_end_ms))

        if not words:
            words = _build_fallback_words(text, start_ms, end_ms)

        parsed_rows.append((start_ms, end_ms, text, words))

    parsed_rows.sort(key=lambda row: (row[0], row[1]))
    if not parsed_rows:
        return []

    normalized: list[LyricLine] = []
    for idx, (raw_start, raw_end, text, words) in enumerate(parsed_rows):
        curr_start = raw_start
        curr_end = raw_end
        if normalized:
            prev = normalized[-1]
            if prev.end_ms > curr_start:
                if curr_start >= prev.start_ms:
                    prev_end = curr_start
                    normalized[-1] = prev.model_copy(
                        update={
                            "end_ms": prev_end,
                            "words": _clamp_word_list(prev.words, prev.start_ms, prev_end),
                        }
                    )
                else:
                    curr_start = prev.end_ms
                    curr_end = max(curr_start, curr_end)
        normalized.append(
            LyricLine(
                line_id=f"line_{idx + 1:03d}",
                start_ms=curr_start,
                end_ms=curr_end,
                text=text,
                has_vocal=True,
                confidence=0.96,
                words=_clamp_word_list(words, curr_start, curr_end),
            )
        )
    return normalized


class FireRedHealthInfo(BaseModel):
    """Parsed `/v1/health` capability summary from Lyric Aligner FireRed."""

    ok: bool = True
    service: str = "lyric-aligner-firered"
    version: str = ""
    auth_required: bool = False
    endpoints: dict[str, str] = Field(default_factory=dict)


class FireRedSeparateArtifacts(BaseModel):
    """Persisted stem outputs returned from `POST /v1/separate`."""

    job_id: str
    model: str = ""
    vocals_path: Path | None = None
    instrumental_path: Path | None = None
    raw_response: dict[str, Any] = Field(default_factory=dict)


class FireRedAlignArtifacts(BaseModel):
    """Persisted stem, subtitle, and LyricLine outputs from `POST /v1/align`."""

    job_id: str
    lines: list[LyricLine]
    raw_response: dict[str, Any] = Field(default_factory=dict)
    vocals_path: Path | None = None
    instrumental_path: Path | None = None
    lrc_path: Path | None = None
    ass_path: Path | None = None
    mode_used: str = "mode_a_full"
    cache_hit: bool = False


def _atomic_write_bytes(dest_path: Path, data: bytes) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".firered_", suffix=".tmp", dir=str(dest_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        tmp_path.replace(dest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return dest_path


class LyricAlignerClient:
    """HTTP client for Lyric Aligner FireRed v0.2.0 (`/v1/*` endpoints)."""

    provider_name = "lyric_aligner_firered"

    def __init__(
        self,
        config: LyricAlignerProviderConfig,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self._transport = transport
        self._sleep_fn = sleep_fn

    def _ensure_configured(self) -> str:
        clean_base = self.config.base_url.strip().rstrip("/")
        if not clean_base:
            raise ProviderConfigError(
                "Lyric Aligner FireRed 未配置服务地址：请填写 Base URL（例如 http://127.0.0.1:8088）。"
            )
        parsed = urlparse(clean_base)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ProviderConfigError(
                f"Lyric Aligner FireRed Base URL 格式无效：'{clean_base}'。"
            )
        return clean_base

    def _build_client(self, base_url: str) -> httpx.Client:
        per_request_timeout = max(15.0, min(120.0, float(self.config.timeout_s)))
        return httpx.Client(
            timeout=httpx.Timeout(per_request_timeout, connect=15.0),
            transport=self._transport,
            trust_env=not _is_loopback_url(base_url),
        )

    def _request_json(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        data: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            resp = client.request(
                method,
                url,
                headers=headers or {},
                files=files,
                data=data,
            )
        except httpx.HTTPError as exc:
            msg = _redact_secret(str(exc), self.config.api_key)
            raise ProviderError(f"Lyric Aligner FireRed 网络请求失败 ({url}): {msg}") from exc

        if resp.status_code >= 400:
            snippet = _redact_secret(resp.text.strip()[:260], self.config.api_key)
            raise ProviderError(
                f"Lyric Aligner FireRed HTTP {resp.status_code} ({url}): {snippet}"
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise ProviderError(
                f"Lyric Aligner FireRed 返回了非 JSON 响应 ({url})"
            ) from exc
        if not isinstance(body, dict):
            raise ProviderError(f"Lyric Aligner FireRed 响应不是 JSON 对象 ({url})")
        return body

    def _download_file(
        self,
        client: httpx.Client,
        base_url: str,
        rel_or_abs_url: str,
        dest_path: Path,
        headers: dict[str, str],
    ) -> Path:
        target_url = resolve_firered_url(base_url, rel_or_abs_url)
        try:
            resp = client.get(target_url, headers=headers)
        except httpx.HTTPError as exc:
            msg = _redact_secret(str(exc), self.config.api_key)
            raise ProviderError(f"下载 FireRed 产物失败 ({target_url}): {msg}") from exc
        if resp.status_code >= 400:
            snippet = _redact_secret(resp.text.strip()[:220], self.config.api_key)
            raise ProviderError(
                f"下载 FireRed 产物 HTTP {resp.status_code} ({target_url}): {snippet}"
            )
        return _atomic_write_bytes(dest_path, resp.content)

    def _poll_until_done(
        self,
        client: httpx.Client,
        base_url: str,
        poll_url: str,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        target_url = resolve_firered_url(base_url, poll_url)
        deadline = time.monotonic() + float(self.config.timeout_s)
        while True:
            payload = self._request_json(client, "GET", target_url, headers=headers)
            status = str(payload.get("status") or "").strip().lower()
            if status == "done":
                return payload
            if status == "error":
                err_msg = _redact_secret(
                    str(payload.get("error") or payload.get("message") or "unknown error"),
                    self.config.api_key,
                )
                raise ProviderError(f"Lyric Aligner FireRed 任务失败: {err_msg}")
            if time.monotonic() >= deadline:
                raise ProviderError(
                    f"Lyric Aligner FireRed 任务轮询超时（>{self.config.timeout_s:.0f}s，status={status or 'unknown'}）。"
                )
            remaining = max(0.05, deadline - time.monotonic())
            self._sleep_fn(min(float(self.config.poll_interval_s), remaining))

    def check_health(self) -> FireRedHealthInfo:
        """Query `GET /v1/health` (unauthenticated health endpoint)."""
        base_url = self._ensure_configured()
        health_url = resolve_firered_url(base_url, "/v1/health")
        with self._build_client(base_url) as client:
            body = self._request_json(client, "GET", health_url)
        endpoints_raw = body.get("endpoints")
        endpoints: dict[str, str] = (
            {str(k): str(v) for k, v in endpoints_raw.items()}
            if isinstance(endpoints_raw, dict)
            else {}
        )
        return FireRedHealthInfo(
            ok=bool(body.get("ok", False)),
            service=str(body.get("service") or "lyric-aligner-firered"),
            version=str(body.get("version") or ""),
            auth_required=bool(body.get("auth_required", False)),
            endpoints=endpoints,
        )

    def separate(self, audio_path: Path, output_dir: Path) -> FireRedSeparateArtifacts:
        """Run standalone BS-Roformer separation via `POST /v1/separate` and download stems."""
        if not audio_path.exists():
            raise FileNotFoundError(f"Audio file not found: {audio_path}")
        base_url = self._ensure_configured()
        headers = build_firered_auth_headers(self.config.api_key)
        submit_url = resolve_firered_url(base_url, "/v1/separate")
        audio_bytes = audio_path.read_bytes()

        with self._build_client(base_url) as client:
            submit_data = self._request_json(
                client,
                "POST",
                submit_url,
                headers=headers,
                files={"audio": (audio_path.name, audio_bytes, _guess_audio_mime(audio_path))},
            )
            job_id = str(submit_data.get("job_id") or "").strip()
            if not job_id:
                raise ProviderError("FireRed /v1/separate 未返回 job_id。")
            poll_url = str(submit_data.get("poll_url") or f"/v1/separate/{job_id}")
            done_data = self._poll_until_done(client, base_url, poll_url, headers)

            vocals_path: Path | None = None
            instrumental_path: Path | None = None
            vocals_rel = done_data.get("vocals_url") or submit_data.get("vocals_url")
            if isinstance(vocals_rel, str) and vocals_rel.strip():
                vocals_path = self._download_file(
                    client, base_url, vocals_rel, output_dir / "vocals.wav", headers
                )
            inst_rel = done_data.get("instrumental_url") or submit_data.get("instrumental_url")
            if isinstance(inst_rel, str) and inst_rel.strip():
                instrumental_path = self._download_file(
                    client, base_url, inst_rel, output_dir / "instrumental.wav", headers
                )

        return FireRedSeparateArtifacts(
            job_id=job_id,
            model=str(done_data.get("model") or submit_data.get("model") or ""),
            vocals_path=vocals_path,
            instrumental_path=instrumental_path,
            raw_response=done_data,
        )

    def align(
        self,
        audio_path: Path | None,
        work_dir: Path,
        *,
        duration_ms: int,
        vocals_path: Path | None = None,
        instrumental_path: Path | None = None,
        lyrics_text: str | None = None,
        song_title: str | None = None,
        skip_separation: bool = False,
    ) -> FireRedAlignArtifacts:
        """Run `POST /v1/align` in Mode A (`audio`) or Mode B (`vocals` + optional `instrumental`)."""
        if audio_path is None and vocals_path is None:
            raise ValueError("FireRed align requires either audio_path or vocals_path.")

        base_url = self._ensure_configured()
        headers = build_firered_auth_headers(self.config.api_key)
        submit_url = resolve_firered_url(base_url, "/v1/align")

        files: dict[str, tuple[str, bytes, str]] = {}
        form_data: dict[str, str] = {
            "asr_backend": self.config.asr_backend,
            "punc_backend": self.config.punc_backend,
            "language": self.config.language,
            "device": self.config.device,
            "correct_with_ref": "true" if self.config.correct_with_ref else "false",
        }

        if vocals_path is not None:
            if not vocals_path.exists():
                raise FileNotFoundError(f"Vocals file not found: {vocals_path}")
            mode_used = "mode_b_vocals"
            files["vocals"] = (
                vocals_path.name,
                vocals_path.read_bytes(),
                _guess_audio_mime(vocals_path),
            )
            if instrumental_path is not None and instrumental_path.exists():
                files["instrumental"] = (
                    instrumental_path.name,
                    instrumental_path.read_bytes(),
                    _guess_audio_mime(instrumental_path),
                )
        else:
            assert audio_path is not None
            if not audio_path.exists():
                raise FileNotFoundError(f"Audio file not found: {audio_path}")
            mode_used = "mode_c_skip_sep" if skip_separation else "mode_a_full"
            files["audio"] = (
                audio_path.name,
                audio_path.read_bytes(),
                _guess_audio_mime(audio_path),
            )
            if skip_separation:
                form_data["skip_separation"] = "true"
            elif self.config.uvr_model.strip():
                form_data["uvr_model"] = self.config.uvr_model.strip()

        if lyrics_text is not None and lyrics_text.strip():
            form_data["lyrics"] = lyrics_text.strip()
        if song_title is not None and song_title.strip():
            form_data["song_title"] = song_title.strip()

        stems_dir = work_dir / "stems"
        firered_dir = work_dir / "firered"
        stems_dir.mkdir(parents=True, exist_ok=True)
        firered_dir.mkdir(parents=True, exist_ok=True)

        with self._build_client(base_url) as client:
            submit_data = self._request_json(
                client,
                "POST",
                submit_url,
                headers=headers,
                files=files,
                data=form_data,
            )
            job_id = str(submit_data.get("job_id") or "").strip()
            if not job_id:
                raise ProviderError("FireRed /v1/align 未返回 job_id。")
            poll_url = str(submit_data.get("poll_url") or f"/v1/align/{job_id}")
            done_data = self._poll_until_done(client, base_url, poll_url, headers)

            resolved_vocals: Path | None = vocals_path if (vocals_path and vocals_path.exists()) else None
            resolved_inst: Path | None = (
                instrumental_path if (instrumental_path and instrumental_path.exists()) else None
            )

            vocals_rel = done_data.get("vocals_url")
            if resolved_vocals is None and isinstance(vocals_rel, str) and vocals_rel.strip():
                resolved_vocals = self._download_file(
                    client, base_url, vocals_rel, stems_dir / "vocals.wav", headers
                )

            inst_rel = done_data.get("instrumental_url")
            if resolved_inst is None and isinstance(inst_rel, str) and inst_rel.strip():
                resolved_inst = self._download_file(
                    client, base_url, inst_rel, stems_dir / "instrumental.wav", headers
                )

            formats = done_data.get("formats") if isinstance(done_data.get("formats"), dict) else {}
            lrc_rel = done_data.get("lrc_url") or formats.get("lrc")
            ass_rel = done_data.get("ass_url") or formats.get("ass")

            lrc_path: Path | None = None
            ass_path: Path | None = None
            if isinstance(lrc_rel, str) and lrc_rel.strip():
                lrc_path = self._download_file(
                    client, base_url, lrc_rel, firered_dir / "aligned.lrc", headers
                )
            if isinstance(ass_rel, str) and ass_rel.strip():
                ass_path = self._download_file(
                    client, base_url, ass_rel, firered_dir / "aligned.ass", headers
                )

        _atomic_write_bytes(
            firered_dir / "align_result.json",
            json.dumps(done_data, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        lines = parse_firered_align_lines(done_data, duration_ms=duration_ms)
        return FireRedAlignArtifacts(
            job_id=job_id,
            lines=lines,
            raw_response=done_data,
            vocals_path=resolved_vocals,
            instrumental_path=resolved_inst,
            lrc_path=lrc_path,
            ass_path=ass_path,
            mode_used=mode_used,
            cache_hit=False,
        )
