"""基于 LLM 的按需分批歌词双语翻译器（严格按 `line_id` 对齐回填）。

核心功能与职责：
- 分批提取含演唱文本的 `LyricLine` 发送给 `LlmProvider` 翻译为目标语言
- 通过 `line_id` 精确映射并回写 `translation` 字段，保留原始时间轴与词级结构

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import json

from studio.audio.schemas import AudioTimeline
from studio.providers.base import LlmChatRequest, LlmMessage, LlmProvider
from studio.providers.minimax_m4 import extract_json_object
from studio.subtitles.schemas import LyricTranslateResponse

_LANG_LABELS: dict[str, str] = {
    "en": "English",
    "zh-CN": "Simplified Chinese (简体中文)",
    "zh-TW": "Traditional Chinese (繁體中文)",
    "ja": "Japanese (日本語)",
    "ko": "Korean (한국어)",
    "es": "Spanish",
    "fr": "French",
}


def translate_timeline_lyrics(
    timeline: AudioTimeline,
    *,
    llm_provider: LlmProvider,
    target_lang: str = "en",
    overwrite_existing: bool = False,
    song_context: str = "",
    batch_size: int = 20,
) -> LyricTranslateResponse:
    """Translate `AudioTimeline.lyrics` in safe batches (`<= 20` lines) mapped by `line_id`.

    This helper is strictly on-demand and never triggered automatically unless the
    user explicitly invokes translation.
    """
    candidates = [
        line
        for line in timeline.lyrics
        if line.text.strip() and (overwrite_existing or not (line.translated_text or "").strip())
    ]
    skipped_count = len([line for line in timeline.lyrics if line.text.strip()]) - len(candidates)

    if not candidates:
        return LyricTranslateResponse(
            track_id=timeline.track_meta.track_id,
            target_lang=target_lang,
            translated_count=0,
            skipped_count=skipped_count,
            warnings=[],
            lyrics=timeline.lyrics,
        )

    lang_desc = _LANG_LABELS.get(target_lang, target_lang)
    translated_by_id: dict[str, str] = {}
    warnings: list[str] = []
    safe_batch_size = max(1, min(30, batch_size))

    for start_idx in range(0, len(candidates), safe_batch_size):
        chunk = candidates[start_idx : start_idx + safe_batch_size]
        payload = [{"line_id": line.line_id, "text": line.text} for line in chunk]
        system_prompt = (
            "You are a professional music lyric translator for Music Video subtitles. "
            f"Translate each lyric line concisely and poetically into {lang_desc}. "
            "Preserve line-by-line correspondence strictly by `line_id`. "
            "Do NOT merge, split, or invent lines. "
            'Return pure JSON strictly matching: {"translations": [{"line_id": "...", "translated_text": "..."}]}.'
        )
        user_prompt = (
            f"Song context: {song_context.strip() or timeline.track_meta.track_id}\n"
            f"Lines JSON:\n{json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            resp = llm_provider.chat(
                LlmChatRequest(
                    messages=[
                        LlmMessage(role="system", content=system_prompt),
                        LlmMessage(role="user", content=user_prompt),
                    ],
                    temperature=0.25,
                    json_mode=True,
                )
            )
            parsed = extract_json_object(resp.content)
            items = parsed.get("translations")
            if not isinstance(items, list):
                raise ValueError("LLM 翻译结果缺少 translations 列表。")
            for item in items:
                if not isinstance(item, dict):
                    continue
                lid = str(item.get("line_id") or "").strip()
                t_text = str(item.get("translated_text") or "").strip()
                if lid and t_text:
                    translated_by_id[lid] = t_text
        except Exception as exc:
            batch_no = (start_idx // safe_batch_size) + 1
            warnings.append(f"第 {batch_no} 批歌词翻译异常，已保留对应原文：{exc}")

    translated_count = 0
    for line in timeline.lyrics:
        new_trans = translated_by_id.get(line.line_id)
        if new_trans:
            line.translated_text = new_trans
            line.translation_lang = target_lang
            translated_count += 1

    missing_ids = [
        line.line_id for line in candidates if line.line_id not in translated_by_id
    ]
    if missing_ids:
        warnings.append(
            f"共有 {len(missing_ids)} 句未返回译文（{', '.join(missing_ids[:5])}），已自动保留原文兜底。"
        )

    return LyricTranslateResponse(
        track_id=timeline.track_meta.track_id,
        target_lang=target_lang,
        translated_count=translated_count,
        skipped_count=skipped_count,
        warnings=warnings,
        lyrics=timeline.lyrics,
    )
