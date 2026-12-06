"""LRC、SRT 与纯文本中英文/多语种歌词纯函数解析器。

核心功能与职责：
- 解析 `.lrc` 多时间戳标签、`.srt` 时间轴字幕块与纯文本按行歌词
- 自动过滤制作人员信息、合并同时间戳或双语对照行并输出标准 `LyricLine` 列表

关联功能文档：
- features/02-timeline-and-lyric-alignment.md
"""

from __future__ import annotations

import re
from pathlib import Path

from studio.audio.schemas import LyricLine

_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_LRC_META_RE = re.compile(r"^\[([a-zA-Z]+):(.*)\]$")
_SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)
_SECTION_HEADER_RE = re.compile(
    r"^\[(?:intro|verse|chorus|pre-chorus|bridge|outro|主歌|副歌|前奏|间奏|桥段|尾奏)[^\]]*\]$",
    re.IGNORECASE,
)
_CREDIT_LINE_RE = re.compile(
    r"^(?:作词|作曲|编曲|词曲|混音|母带|制作人|配唱|录音|和声|吉他|贝斯|弦乐|鼓|键盘|监制|出品|视觉|音频|统筹|发行|版权|演唱|原唱|OP|SP|Composed|Lyrics|Produced|Arranged|Mixing|Mastering|Recording|Guitar|Bass|Strings|Vocal)[^:：]{0,14}[:：]",
    re.IGNORECASE,
)
_TITLE_ARTIST_LINE_RE = re.compile(r"^.{1,30}\s*[-—–]\s*.{1,30}$")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")


def _is_non_vocal_credit_line(text: str, timestamp_ms: int) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return True
    if _CREDIT_LINE_RE.match(cleaned):
        return True
    if timestamp_ms <= 500 and _TITLE_ARTIST_LINE_RE.match(cleaned):
        return True
    return False


def _looks_like_bilingual_pair(first: str, second: str) -> bool:
    """Detect whether two stacked SRT rows represent original + translation rather than wrapped lines."""
    first_has_cjk = bool(_CJK_CHAR_RE.search(first))
    second_has_cjk = bool(_CJK_CHAR_RE.search(second))
    return first_has_cjk != second_has_cjk


def _lrc_fraction_to_ms(fraction: str | None) -> int:
    if not fraction:
        return 0
    if len(fraction) == 1:
        return int(fraction) * 100
    if len(fraction) == 2:
        return int(fraction) * 10
    return int(fraction[:3])


def parse_lrc(
    content: str,
    track_duration_ms: int,
    tail_guard_ms: int = 80,
    filter_credits: bool = True,
    merge_bilingual_same_timestamp: bool = True,
) -> list[LyricLine]:
    """Parse LRC lyrics into chronologically sorted LyricLine entries."""
    offset_ms = 0
    raw_entries: list[tuple[int, str]] = []

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        matches = list(_LRC_TAG_RE.finditer(line))
        if not matches:
            meta_match = _LRC_META_RE.match(line)
            if meta_match and meta_match.group(1).lower() == "offset":
                try:
                    offset_ms = int(meta_match.group(2).strip())
                except ValueError:
                    pass
            continue

        lyric_text = _LRC_TAG_RE.sub("", line).strip()
        if not lyric_text:
            continue

        for match in matches:
            minutes = int(match.group(1))
            seconds = int(match.group(2))
            millis = _lrc_fraction_to_ms(match.group(3))
            timestamp_ms = (minutes * 60 + seconds) * 1000 + millis + offset_ms
            clamped_ms = max(0, min(track_duration_ms, timestamp_ms))
            raw_entries.append((clamped_ms, lyric_text))

    raw_entries.sort(key=lambda item: item[0])
    if not raw_entries:
        return []

    if filter_credits:
        filtered = [
            entry for entry in raw_entries if not _is_non_vocal_credit_line(entry[1], entry[0])
        ]
        if filtered:
            raw_entries = filtered

    merged_entries: list[tuple[int, str, str | None]] = []
    for start_ms, text in raw_entries:
        if (
            merge_bilingual_same_timestamp
            and merged_entries
            and abs(start_ms - merged_entries[-1][0]) <= 40
            and merged_entries[-1][2] is None
            and text != merged_entries[-1][1]
        ):
            prev_ms, prev_text, _ = merged_entries[-1]
            merged_entries[-1] = (prev_ms, prev_text, text)
        else:
            merged_entries.append((start_ms, text, None))

    lines: list[LyricLine] = []
    for idx, (start_ms, text, translated_text) in enumerate(merged_entries):
        if idx + 1 < len(merged_entries):
            next_start = merged_entries[idx + 1][0]
            guarded_end = next_start - max(0, tail_guard_ms)
            if guarded_end >= start_ms + 120:
                end_ms = min(track_duration_ms, guarded_end)
            else:
                end_ms = min(track_duration_ms, max(start_ms, next_start))
        else:
            end_ms = min(track_duration_ms, start_ms + 5_000)
        if end_ms < start_ms:
            end_ms = start_ms
        lines.append(
            LyricLine(
                line_id=f"line_{idx + 1:03d}",
                start_ms=start_ms,
                end_ms=end_ms,
                text=text,
                translated_text=translated_text,
                has_vocal=True,
                confidence=0.95,
            )
        )
    return lines


def _srt_components_to_ms(hours: str, minutes: str, seconds: str, millis: str) -> int:
    return ((int(hours) * 3600) + (int(minutes) * 60) + int(seconds)) * 1000 + int(millis)


def parse_srt(
    content: str,
    track_duration_ms: int | None = None,
    split_bilingual_lines: bool = True,
) -> list[LyricLine]:
    """Parse SRT subtitle/lyric blocks into LyricLine entries."""
    blocks = re.split(r"\r?\n\s*\r?\n", content.strip())
    lines: list[LyricLine] = []
    for block in blocks:
        rows = [row.strip() for row in block.splitlines() if row.strip()]
        if not rows:
            continue
        time_row_idx = 0
        if rows[0].isdigit() and len(rows) > 1:
            time_row_idx = 1
        match = _SRT_TIME_RE.search(rows[time_row_idx])
        if not match:
            continue

        start_ms = _srt_components_to_ms(*match.groups()[:4])
        end_ms = _srt_components_to_ms(*match.groups()[4:])
        if track_duration_ms is not None:
            start_ms = max(0, min(track_duration_ms, start_ms))
            end_ms = max(start_ms, min(track_duration_ms, end_ms))

        body_rows = rows[time_row_idx + 1 :]
        if not body_rows:
            continue

        translated_text: str | None = None
        if split_bilingual_lines and len(body_rows) == 2 and _looks_like_bilingual_pair(body_rows[0], body_rows[1]):
            text = body_rows[0].strip()
            translated_text = body_rows[1].strip()
        else:
            text = " ".join(body_rows).strip()

        if not text:
            continue
        lines.append(
            LyricLine(
                line_id=f"line_{len(lines) + 1:03d}",
                start_ms=start_ms,
                end_ms=end_ms,
                text=text,
                translated_text=translated_text,
                has_vocal=True,
                confidence=0.98,
            )
        )
    return lines


def parse_plain_lyrics(content: str) -> list[str]:
    """Parse plain lyric text lines, filtering blank rows and section tags."""
    result: list[str] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _SECTION_HEADER_RE.match(line):
            continue
        result.append(line)
    return result


def load_lyrics_file(
    path: Path,
    track_duration_ms: int,
) -> tuple[list[LyricLine], list[str]]:
    """Load `.lrc`, `.srt`, or plain `.txt` lyrics.

    Returns `(timed_lines, plain_lines)`. For timed formats, `plain_lines`
    is also populated with the clean line texts.
    """
    content = path.read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    if suffix == ".lrc":
        timed = parse_lrc(content, track_duration_ms=track_duration_ms)
        return timed, [item.text for item in timed]
    if suffix == ".srt":
        timed = parse_srt(content, track_duration_ms=track_duration_ms)
        return timed, [item.text for item in timed]
    plain = parse_plain_lyrics(content)
    return [], plain
