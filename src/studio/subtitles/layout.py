"""字幕排版纯算法辅助工具（视觉宽度、平衡折行、安全边距与时间防重叠钳位）。

核心功能与职责：
- 区分 CJK 与 ASCII 字符视觉宽度，智能平衡切分双行且避免拆断完整英文单词
- 依据横屏/竖屏/方屏分辨率计算防遮挡安全边距，并钳位前后句起止时间消除重叠

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import re

from studio.audio.schemas import LyricLine
from studio.subtitles.schemas import SubtitlePosition

_HALF_PUNCT_OR_SPACE = set(" \t.,;:!?\'\"`~-_/\\|()[]{}<>+*&^%$#@")


def char_visual_width(ch: str) -> float:
    """Estimate visual em-width of a character (CJK=1.0, Latin/digit=0.55, narrow=0.35)."""
    if ch in _HALF_PUNCT_OR_SPACE:
        return 0.35
    code = ord(ch)
    if (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3000 <= code <= 0x303F
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
        or 0xFF00 <= code <= 0xFFEF
    ):
        return 1.0
    if ch.isascii():
        return 0.55
    return 0.95


def text_visual_width(text: str) -> float:
    """Compute total estimated visual em-width for a string."""
    return sum(char_visual_width(ch) for ch in text)


def default_max_line_units(width: int, height: int) -> float:
    """Pick balanced max visual width per line according to frame aspect ratio."""
    ratio = width / max(1, height)
    if ratio < 0.85:
        return 11.5
    if ratio < 1.15:
        return 14.0
    return 18.5


def compute_safe_margins(
    width: int,
    height: int,
    position: SubtitlePosition,
    override_ratio: float | None = None,
) -> tuple[int, int, int]:
    """Compute `(margin_l, margin_r, margin_v)` respecting 16:9 and 9:16 safe areas."""
    margin_lr = max(24, round(width * 0.055))
    ratio = width / max(1, height)
    if override_ratio is not None:
        v_ratio = override_ratio
    elif position == "bottom":
        v_ratio = 0.16 if ratio < 0.85 else 0.065
    elif position == "lower_third":
        v_ratio = 0.22 if ratio < 0.85 else 0.14
    elif position == "top":
        v_ratio = 0.10 if ratio < 0.85 else 0.065
    else:
        v_ratio = 0.05
    margin_v = max(20, round(height * v_ratio))
    return margin_lr, margin_lr, margin_v


def _is_ascii_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in ("'", "-"))


def _split_tokens_preserving_words(line: str) -> list[str]:
    """Split text into atomic visual tokens without breaking ASCII words."""
    tokens: list[str] = []
    idx = 0
    n = len(line)
    while idx < n:
        ch = line[idx]
        if _is_ascii_word_char(ch):
            end = idx + 1
            while end < n and _is_ascii_word_char(line[end]):
                end += 1
            tokens.append(line[idx:end])
            idx = end
        else:
            tokens.append(ch)
            idx += 1
    return tokens


def _find_balanced_split_index(text: str) -> int | None:
    """Find the most balanced split character index avoiding orphan characters and broken English words."""
    tokens = _split_tokens_preserving_words(text)
    if len(tokens) <= 1:
        return None

    # Compute cumulative character offset and visual width at each token boundary.
    total_w = text_visual_width(text)
    target_w = total_w / 2.0

    best_char_idx: int | None = None
    best_score = float("inf")
    char_cursor = 0
    cum_w = 0.0

    for tok_idx in range(len(tokens) - 1):
        tok = tokens[tok_idx]
        char_cursor += len(tok)
        cum_w += text_visual_width(tok)
        left = text[:char_cursor].strip()
        right = text[char_cursor:].strip()
        if not left or not right:
            continue

        # Heavily penalize leaving a single orphan CJK/short character on either side.
        left_w = text_visual_width(left)
        right_w = text_visual_width(right)
        orphan_penalty = 0.0
        if len(left) <= 1 or left_w <= 1.2:
            orphan_penalty += 12.0
        if len(right) <= 1 or right_w <= 1.2:
            orphan_penalty += 12.0

        # Reward breaking right after punctuation or whitespace.
        boundary_bonus = 0.0
        last_left = tok[-1]
        if last_left in (" ", "，", "。", "、", "；", ",", ".", "!", "?", "！", "？"):
            boundary_bonus = -3.0

        score = abs(cum_w - target_w) + orphan_penalty + boundary_bonus
        if score < best_score:
            best_score = score
            best_char_idx = char_cursor

    return best_char_idx


def balance_wrap_text(text: str, max_units: float) -> list[str]:
    """Wrap text into visually balanced lines, respecting explicit `/` breaks first."""
    cleaned = re.sub(r"\s+", " ", text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not cleaned:
        return []

    explicit_lines = [part.strip() for part in re.split(r"[\n/]", cleaned) if part.strip()]
    wrapped: list[str] = []

    for seg in explicit_lines:
        if text_visual_width(seg) <= max_units:
            wrapped.append(seg)
            continue
        split_idx = _find_balanced_split_index(seg)
        if split_idx is None:
            wrapped.append(seg)
            continue
        left = seg[:split_idx].strip()
        right = seg[split_idx:].strip()
        if left and right:
            wrapped.extend([left, right])
        else:
            wrapped.append(seg)
    return wrapped


def clamp_line_timings(
    lines: list[LyricLine],
    *,
    offset_ms: int = 0,
    min_duration_ms: int = 200,
    gap_ms: int = 40,
) -> list[tuple[LyricLine, int, int]]:
    """Apply perceptual offset_ms and clamp overlaps so consecutive lines never collide."""
    ordered = sorted(
        (line for line in lines if line.text.strip()),
        key=lambda item: (item.start_ms, item.end_ms),
    )
    shifted: list[tuple[LyricLine, int, int]] = []
    for line in ordered:
        start = max(0, line.start_ms + offset_ms)
        end = max(start + min_duration_ms, line.end_ms + offset_ms)
        shifted.append((line, start, end))

    clamped: list[tuple[LyricLine, int, int]] = []
    for idx, (line, start, end) in enumerate(shifted):
        if idx + 1 < len(shifted):
            next_start = shifted[idx + 1][1]
            max_allowed_end = next_start - max(0, gap_ms)
            if max_allowed_end >= start + 120:
                end = min(end, max_allowed_end)
            else:
                end = min(end, max(start + 80, next_start))
        if end <= start:
            end = start + 80
        clamped.append((line, start, end))
    return clamped
