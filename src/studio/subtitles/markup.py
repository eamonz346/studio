"""轻量级歌词内联导演标记解析器与严格 ASS 控制符防注入转义工具。

核心功能与职责：
- 解析 `*emphasis*`（强调）、`~whisper~`（轻声）与 `/`（强制换行）为结构化 `MarkupSpan`
- 转义反斜杠、花括号与换行符，确保任意歌词文本不破坏 ASS 覆写标签语法

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MarkupStyle = Literal["normal", "emphasis", "whisper"]


@dataclass(frozen=True, slots=True)
class MarkupSpan:
    """Single styled run parsed from inline director markup (*emphasis*, ~whisper~, / break)."""

    text: str
    style: MarkupStyle = "normal"
    break_before: bool = False


def escape_ass_text(text: str) -> str:
    """Escape ASS control characters so arbitrary lyrics never inject ASS override tags."""
    escaped = text.replace("\\", "\\\\").replace("{", r"\{").replace("}", r"\}")
    escaped = escaped.replace("\r\n", "\n").replace("\r", "\n").replace("\n", r"\N")
    return escaped


def parse_inline_markup(raw_text: str) -> list[MarkupSpan]:
    """Parse `*emphasis*`, `~whisper~`, and `/` manual line breaks cleanly.

    Unclosed `*` or `~` delimiters are preserved literally rather than failing.
    """
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    segments = [part for part in normalized.split("\n")]
    spans: list[MarkupSpan] = []

    for line_idx, line in enumerate(segments):
        parts = line.split("/")
        for part_idx, part in enumerate(parts):
            break_before = (line_idx > 0 and part_idx == 0) or part_idx > 0
            tokens = _tokenize_inline_styles(part)
            for tok_idx, (tok_text, tok_style) in enumerate(tokens):
                if not tok_text:
                    continue
                spans.append(
                    MarkupSpan(
                        text=tok_text,
                        style=tok_style,
                        break_before=break_before and tok_idx == 0,
                    )
                )
    return spans


def _tokenize_inline_styles(text: str) -> list[tuple[str, MarkupStyle]]:
    tokens: list[tuple[str, MarkupStyle]] = []
    buf: list[str] = []
    idx = 0
    length = len(text)

    def flush_normal() -> None:
        if buf:
            tokens.append(("".join(buf), "normal"))
            buf.clear()

    while idx < length:
        ch = text[idx]
        if ch in ("*", "~"):
            close_idx = text.find(ch, idx + 1)
            if close_idx > idx + 1:
                inner = text[idx + 1 : close_idx]
                flush_normal()
                style: MarkupStyle = "emphasis" if ch == "*" else "whisper"
                tokens.append((inner, style))
                idx = close_idx + 1
                continue
        buf.append(ch)
        idx += 1

    flush_normal()
    return tokens


def strip_inline_markup(raw_text: str) -> str:
    """Strip `*`, `~`, and `/` director markers to recover clean plain text."""
    spans = parse_inline_markup(raw_text)
    if not spans:
        return ""
    out: list[str] = []
    for span in spans:
        if span.break_before and out:
            out.append(" ")
        out.append(span.text)
    return "".join(out).strip()
