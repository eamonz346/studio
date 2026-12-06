"""音乐驱动动态 ASS 字幕编译器（6 大预设、逐字扫光、副歌爆发、重拍脉冲与双语）。

核心功能与职责：
- 定义 `cinema_minimal` / `pop_karaoke` / `stage_chorus_boost` 等 6 套音乐风格预设
- 基于 `AudioTimeline` 自动合成缺省词级 `\\kf` 扫光时间、副歌放大发光与重拍脉冲动效
- 编译输出完整 `[Script Info]` / `[V4+ Styles]` / `[Events]` ASS 字幕脚本文本

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

from studio.audio.schemas import AudioTimeline, BeatEvent, LyricWord, SectionSegment
from studio.subtitles.layout import (
    balance_wrap_text,
    clamp_line_timings,
    compute_safe_margins,
    default_max_line_units,
    text_visual_width,
)
from studio.subtitles.markup import escape_ass_text, parse_inline_markup, strip_inline_markup
from studio.subtitles.schemas import (
    SubtitlePresetId,
    SubtitlePresetSpec,
    SubtitleStyleConfig,
)

SUBTITLE_PRESETS: dict[SubtitlePresetId, SubtitlePresetSpec] = {
    "cinema_minimal": SubtitlePresetSpec(
        preset_id="cinema_minimal",
        label_zh="电影极简",
        description="思源宋体细描边柔光，淡入淡出与轻柔上浮入场，适合叙事/抒情 MV。",
        recommended_font_id="noto_serif_sc",
        default_primary_color="#F8FAFC",
        default_highlight_color="#FDE68A",
        default_outline_color="#0F172A",
        default_box_opacity=0.0,
        default_position="bottom",
        uses_karaoke=False,
        uses_chorus_boost=False,
        uses_beat_pulse=False,
    ),
    "pop_karaoke": SubtitlePresetSpec(
        preset_id="pop_karaoke",
        label_zh="流行逐字扫光",
        description="基于词级时间戳生成平滑 \\kf 逐字扫光变色（缺词级时自动平滑插值）。",
        recommended_font_id="noto_sans_sc",
        default_primary_color="#FFFFFF",
        default_highlight_color="#FFD54F",
        default_outline_color="#121218",
        default_box_opacity=0.0,
        default_position="bottom",
        uses_karaoke=True,
        uses_chorus_boost=True,
        uses_beat_pulse=False,
    ),
    "stage_chorus_boost": SubtitlePresetSpec(
        preset_id="stage_chorus_boost",
        label_zh="舞台副歌爆发",
        description="主歌克制底栏，副歌/桥段自动放大发光并叠加重拍微脉冲，舞台表演首选。",
        recommended_font_id="noto_sans_sc",
        default_primary_color="#FFFFFF",
        default_highlight_color="#38BDF8",
        default_outline_color="#090D16",
        default_box_opacity=0.0,
        default_position="bottom",
        uses_karaoke=True,
        uses_chorus_boost=True,
        uses_beat_pulse=True,
    ),
    "kinetic_punch": SubtitlePresetSpec(
        preset_id="kinetic_punch",
        label_zh="快歌卡点冲击",
        description="得意黑斜体配合逐词弹性过冲入场与强重拍脉冲，适合快节奏与说唱片段。",
        recommended_font_id="smiley_sans",
        default_primary_color="#FFFFFF",
        default_highlight_color="#FB7185",
        default_outline_color="#111827",
        default_box_opacity=0.0,
        default_position="lower_third",
        uses_karaoke=True,
        uses_chorus_boost=True,
        uses_beat_pulse=True,
    ),
    "editorial_vertical": SubtitlePresetSpec(
        preset_id="editorial_vertical",
        label_zh="竖屏杂志底条",
        description="自带半透明磨砂底条并抬高安全区避让短视频底部栏，9:16 竖屏友好。",
        recommended_font_id="lxgw_wenkai",
        default_primary_color="#F8FAFC",
        default_highlight_color="#A7F3D0",
        default_outline_color="#0F172A",
        default_box_opacity=0.45,
        default_position="lower_third",
        uses_karaoke=False,
        uses_chorus_boost=True,
        uses_beat_pulse=False,
    ),
    "ink_calligraphy": SubtitlePresetSpec(
        preset_id="ink_calligraphy",
        label_zh="国风大字题词",
        description="马善政毛笔楷书大字厚重柔边淡入，副歌放大突出，适配国风/古风 MV。",
        recommended_font_id="ma_shan_zheng",
        default_primary_color="#FEF3C7",
        default_highlight_color="#F59E0B",
        default_outline_color="#1C1917",
        default_box_opacity=0.0,
        default_position="bottom",
        uses_karaoke=False,
        uses_chorus_boost=True,
        uses_beat_pulse=True,
    ),
}


def list_subtitle_presets() -> list[SubtitlePresetSpec]:
    """Return all built-in subtitle presets in display order."""
    return list(SUBTITLE_PRESETS.values())


def get_subtitle_preset(preset_id: SubtitlePresetId) -> SubtitlePresetSpec:
    return SUBTITLE_PRESETS[preset_id]


def format_ass_timestamp(ms: int) -> str:
    """Format non-negative integer milliseconds into ASS `H:MM:SS.cc` timestamp."""
    safe_ms = max(0, ms)
    total_cs = (safe_ms + 5) // 10
    cs = total_cs % 100
    total_s = total_cs // 100
    seconds = total_s % 60
    total_m = total_s // 60
    minutes = total_m % 60
    hours = total_m // 60
    return f"{hours}:{minutes:02d}:{seconds:02d}.{cs:02d}"


def hex_to_ass_color(hex_rgb: str, alpha: int = 0) -> str:
    """Convert `#RRGGBB` + alpha (0=opaque .. 255=transparent) to ASS `&HAABBGGRR`."""
    cleaned = hex_rgb.strip().lstrip("#")
    if len(cleaned) != 6:
        cleaned = "FFFFFF"
    try:
        r = int(cleaned[0:2], 16)
        g = int(cleaned[2:4], 16)
        b = int(cleaned[4:6], 16)
    except ValueError:
        r, g, b = 255, 255, 255
    a = max(0, min(255, alpha))
    return f"&H{a:02X}{b:02X}{g:02X}{r:02X}"


def synthesize_virtual_words(text: str, start_ms: int, end_ms: int) -> list[LyricWord]:
    """Synthesize smooth per-character/word timings when `LyricLine.words` is missing."""
    clean = strip_inline_markup(text)
    if not clean:
        return []
    duration = max(120, end_ms - start_ms)

    # Group contiguous ASCII letters as one token while keeping CJK characters individual.
    tokens: list[str] = []
    idx = 0
    while idx < len(clean):
        ch = clean[idx]
        if ch.isascii() and ch.isalnum():
            end_idx = idx + 1
            while end_idx < len(clean) and clean[end_idx].isascii() and (
                clean[end_idx].isalnum() or clean[end_idx] in ("'", "-")
            ):
                end_idx += 1
            # Attach a single trailing space for natural karaoke pacing.
            if end_idx < len(clean) and clean[end_idx] == " ":
                end_idx += 1
            tokens.append(clean[idx:end_idx])
            idx = end_idx
        else:
            tokens.append(ch)
            idx += 1

    weights = [max(0.35, text_visual_width(tok)) for tok in tokens]
    total_weight = sum(weights) or float(len(tokens))

    words: list[LyricWord] = []
    cursor_ms = start_ms
    acc_weight = 0.0
    for tok_idx, tok in enumerate(tokens):
        acc_weight += weights[tok_idx]
        if tok_idx == len(tokens) - 1:
            tok_end = end_ms
        else:
            tok_end = start_ms + round(duration * (acc_weight / total_weight))
            tok_end = max(cursor_ms + 10, min(end_ms, tok_end))
        words.append(LyricWord(word=tok, start_ms=cursor_ms, end_ms=tok_end))
        cursor_ms = tok_end
    return words


def _is_chorus_time(
    start_ms: int,
    end_ms: int,
    sections: list[SectionSegment],
) -> bool:
    mid_ms = (start_ms + end_ms) // 2
    for sec in sections:
        if sec.start_ms <= mid_ms <= sec.end_ms:
            label = sec.label.lower()
            return any(key in label for key in ("chorus", "bridge", "drop", "副歌", "高潮"))
    return False


def _find_downbeat_offsets(
    start_ms: int,
    end_ms: int,
    beats: list[BeatEvent],
    offset_ms: int,
) -> list[int]:
    rel_offsets: list[int] = []
    for beat in beats:
        if not beat.is_downbeat:
            continue
        shifted_beat = beat.time_ms + offset_ms
        if start_ms + 80 <= shifted_beat <= end_ms - 140:
            rel_offsets.append(shifted_beat - start_ms)
    return rel_offsets[:2]


def _build_beat_pulse_tag(downbeat_offsets: list[int]) -> str:
    if not downbeat_offsets:
        return ""
    tags: list[str] = []
    for rel in downbeat_offsets:
        t1 = max(0, rel - 20)
        t2 = rel + 70
        t3 = rel + 220
        tags.append(rf"\t({t1},{t2},\fscx106\fscy106)\t({t2},{t3},\fscx100\fscy100)")
    return "".join(tags)


def _render_styled_line_body(
    raw_text: str,
    *,
    max_units: float,
    highlight_hex: str,
    primary_hex: str,
    base_font_size: int,
    is_karaoke: bool,
    line_words: list[LyricWord],
    start_ms: int,
    end_ms: int,
    offset_ms: int,
    is_kinetic_punch: bool,
) -> str:
    """Render wrapped lyric text with optional inline markup and karaoke `\\kf` tags."""
    has_markup = any(sym in raw_text for sym in ("*", "~", "/"))

    if is_karaoke and not has_markup:
        wrapped_lines = balance_wrap_text(raw_text, max_units)
        words = line_words if line_words else synthesize_virtual_words(raw_text, start_ms, end_ms)
        if not words:
            return r"\N".join(escape_ass_text(row) for row in wrapped_lines)

        # Build wrapped text breakpoints by character count so \kf aligns with wrapped lines.
        joined_wrapped = "\n".join(wrapped_lines)
        clean_flat = "".join(wrapped_lines)
        total_dur_cs = max(12, (end_ms - start_ms + 5) // 10)
        word_chunks: list[tuple[str, int]] = []
        raw_word_sum_cs = 0
        for w in words:
            w_start = max(start_ms, w.start_ms + offset_ms)
            w_end = max(w_start + 10, w.end_ms + offset_ms)
            cs = max(2, round((w_end - w_start) / 10))
            raw_word_sum_cs += cs
            word_chunks.append((w.word, cs))

        # Normalize centiseconds so karaoke fill completes cleanly inside the line window.
        scale_factor = total_dur_cs / max(1, raw_word_sum_cs)
        line_breaks_remaining = [len(row) for row in wrapped_lines[:-1]]
        char_pos = 0
        break_idx = 0
        next_break = line_breaks_remaining[0] if line_breaks_remaining else len(clean_flat) + 100
        out_parts: list[str] = []

        for tok_idx, (tok_text, tok_cs) in enumerate(word_chunks):
            adj_cs = max(2, round(tok_cs * scale_factor))
            safe_tok = escape_ass_text(tok_text)
            if is_kinetic_punch:
                t0 = max(0, round(sum(c for _, c in word_chunks[:tok_idx]) * scale_factor * 10))
                t1 = t0 + 90
                out_parts.append(
                    rf"{{\kf{adj_cs}\t({t0},{t1},\fscx108\fscy108)\t({t1},{t1 + 90},\fscx100\fscy100)}}{safe_tok}"
                )
            else:
                out_parts.append(rf"{{\kf{adj_cs}}}{safe_tok}")
            char_pos += len(tok_text.strip() if break_idx < len(line_breaks_remaining) and tok_text == " " else tok_text)
            if break_idx < len(line_breaks_remaining) and char_pos >= next_break:
                out_parts.append(r"\N")
                break_idx += 1
                next_break += line_breaks_remaining[break_idx] if break_idx < len(line_breaks_remaining) else 10_000
        _ = joined_wrapped
        return "".join(out_parts)

    # Inline markup path (*emphasis*, ~whisper~, /) or non-karaoke path.
    if has_markup:
        spans = parse_inline_markup(raw_text)
        # If no explicit break and text is still wide, wrap the stripped version instead.
        if not any(sp.break_before for sp in spans) and text_visual_width(strip_inline_markup(raw_text)) > max_units:
            wrapped = balance_wrap_text(strip_inline_markup(raw_text), max_units)
            return r"\N".join(escape_ass_text(row) for row in wrapped)

        accent_ass = hex_to_ass_color(highlight_hex, 0)
        primary_ass = hex_to_ass_color(primary_hex, 0)
        soft_ass = hex_to_ass_color(primary_hex, 70)
        emp_fs = max(14, round(base_font_size * 1.15))
        whisper_fs = max(12, round(base_font_size * 0.84))

        out: list[str] = []
        for span in spans:
            if span.break_before and out:
                out.append(r"\N")
            safe = escape_ass_text(span.text)
            if span.style == "emphasis":
                out.append(rf"{{\c{accent_ass}\fs{emp_fs}\b1}}{safe}{{\r}}")
            elif span.style == "whisper":
                out.append(rf"{{\c{soft_ass}\fs{whisper_fs}\i1}}{safe}{{\r}}")
            else:
                out.append(rf"{{\c{primary_ass}}}{safe}")
        return "".join(out)

    wrapped_lines = balance_wrap_text(raw_text, max_units)
    return r"\N".join(escape_ass_text(row) for row in wrapped_lines)


def _alignment_for_position(position: str) -> int:
    if position == "top":
        return 8
    if position == "center":
        return 5
    return 2


def compile_ass_document(
    timeline: AudioTimeline,
    *,
    width: int,
    height: int,
    config: SubtitleStyleConfig,
    font_family_name: str,
    song_title: str | None = None,
) -> str:
    """Compile a complete music-driven ASS subtitle document from an `AudioTimeline`."""
    preset_spec = get_subtitle_preset(config.preset)
    min_dim = max(320, min(width, height))
    base_fs = max(18, round(min_dim * 0.058 * config.font_size_scale))
    chorus_fs = max(20, round(base_fs * 1.22))
    trans_fs = max(14, round(base_fs * config.translation_scale))
    title_fs = max(24, round(min_dim * 0.072))

    outline_px = max(1.5, round(base_fs * 0.065, 1))
    shadow_px = 0.0 if config.box_opacity > 0 else max(1.0, round(base_fs * 0.04, 1))
    border_style = 3 if config.box_opacity > 0 else 1

    # Note: in ASS `V4+ Styles`, PrimaryColour is post-karaoke highlight fill and
    # SecondaryColour is pre-karaoke un-sung fill when using \kf!
    is_karaoke = bool(config.enable_karaoke and preset_spec.uses_karaoke)
    sung_ass = hex_to_ass_color(config.highlight_color if is_karaoke else config.primary_color, 0)
    unsung_ass = hex_to_ass_color(config.primary_color, 0)
    chorus_sung_ass = hex_to_ass_color(config.highlight_color, 0)
    outline_ass = hex_to_ass_color(config.outline_color, 0)
    box_alpha = round((1.0 - max(0.0, min(0.9, config.box_opacity))) * 255)
    back_ass = (
        hex_to_ass_color("#0B0F19", box_alpha)
        if config.box_opacity > 0
        else hex_to_ass_color("#000000", 145)
    )
    trans_ass = hex_to_ass_color(config.translation_color, 30)

    margin_l, margin_r, margin_v = compute_safe_margins(
        width, height, config.position, config.safe_margin_ratio
    )
    align = _alignment_for_position(config.position)
    # Place translation comfortably adjacent to primary line without collision.
    if config.position == "top":
        trans_margin_v = margin_v + round(base_fs * 2.2)
    else:
        trans_margin_v = max(12, margin_v - round(trans_fs * 1.35))
        primary_margin_v = margin_v + (round(trans_fs * 1.2) if config.show_translation else 0)
    if config.position == "top":
        primary_margin_v = margin_v

    max_units = config.max_line_units or default_max_line_units(width, height)
    safe_font = font_family_name.replace(",", " ").strip() or "Noto Sans SC"

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{safe_font},{base_fs},{sung_ass},{unsung_ass},{outline_ass},"
        f"{back_ass},1,0,0,0,100,100,0,0,{border_style},{outline_px},{shadow_px},{align},"
        f"{margin_l},{margin_r},{primary_margin_v},1",
        f"Style: Chorus,{safe_font},{chorus_fs},{chorus_sung_ass},{unsung_ass},{outline_ass},"
        f"{back_ass},1,0,0,0,100,100,1,0,{border_style},{round(outline_px * 1.2, 1)},{shadow_px},{align},"
        f"{margin_l},{margin_r},{primary_margin_v},1",
        f"Style: Translation,{safe_font},{trans_fs},{trans_ass},{trans_ass},{outline_ass},"
        f"{back_ass},0,0,0,0,100,100,0,0,{border_style},{round(outline_px * 0.8, 1)},{shadow_px},{align},"
        f"{margin_l},{margin_r},{trans_margin_v},1",
        f"Style: TitleCard,{safe_font},{title_fs},{sung_ass},{unsung_ass},{outline_ass},"
        f"{back_ass},1,0,0,0,100,100,2,0,1,{round(outline_px * 1.1, 1)},{shadow_px},5,"
        f"{margin_l},{margin_r},20,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    events = list(header)

    # Optional Intro Title Card derived from GapSegment(kind="intro")
    if config.enable_intro_card:
        intro_gaps = [g for g in timeline.gaps if g.kind == "intro" and g.duration_ms >= 3_000]
        if intro_gaps:
            intro_gap = intro_gaps[0]
            card_start = min(intro_gap.end_ms - 800, intro_gap.start_ms + 500)
            card_end = max(card_start + 1500, intro_gap.end_ms - 250)
            card_title = escape_ass_text((config.intro_title or song_title or timeline.track_meta.track_id).strip())
            card_sub = escape_ass_text(config.intro_subtitle.strip())
            if card_title:
                card_text = (
                    rf"{{\fad(350,400)\blur0.8}}{card_title}"
                    if not card_sub
                    else rf"{{\fad(350,400)\blur0.8}}{card_title}\N{{\fs{max(16, round(title_fs * 0.55))}\alpha&H30&}}{card_sub}"
                )
                events.append(
                    f"Dialogue: 1,{format_ass_timestamp(card_start)},{format_ass_timestamp(card_end)},TitleCard,,0,0,0,,{card_text}"
                )

    timed_lines = clamp_line_timings(timeline.lyrics, offset_ms=config.offset_ms)
    cx = width // 2

    for line, start_ms, end_ms in timed_lines:
        is_chorus = bool(
            config.enable_chorus_boost
            and preset_spec.uses_chorus_boost
            and _is_chorus_time(line.start_ms, line.end_ms, timeline.sections)
        )
        style_name = "Chorus" if is_chorus else "Default"
        active_fs = chorus_fs if is_chorus else base_fs

        raw_source = (line.markup_text or line.text).strip()
        if not raw_source:
            continue

        fx_tags: list[str] = []
        if config.preset == "cinema_minimal":
            fx_tags.append(r"\fad(180,220)")
            if config.position in ("bottom", "lower_third"):
                base_y = height - primary_margin_v
                fx_tags.append(rf"\move({cx},{base_y + 10},{cx},{base_y},0,220)")
        elif config.preset == "ink_calligraphy":
            fx_tags.append(r"\fad(240,260)\blur1.2")
        else:
            fx_tags.append(r"\fad(110,140)")

        if is_chorus:
            fx_tags.append(r"\blur0.9")

        if config.enable_beat_pulse and preset_spec.uses_beat_pulse:
            downbeats = _find_downbeat_offsets(start_ms, end_ms, timeline.beats, config.offset_ms)
            pulse = _build_beat_pulse_tag(downbeats)
            if pulse:
                fx_tags.append(pulse)

        body = _render_styled_line_body(
            raw_source,
            max_units=max_units,
            highlight_hex=config.highlight_color,
            primary_hex=config.primary_color,
            base_font_size=active_fs,
            is_karaoke=is_karaoke,
            line_words=line.words,
            start_ms=start_ms,
            end_ms=end_ms,
            offset_ms=config.offset_ms,
            is_kinetic_punch=(config.preset == "kinetic_punch"),
        )
        prefix = f"{{{''.join(fx_tags)}}}" if fx_tags else ""
        events.append(
            f"Dialogue: 0,{format_ass_timestamp(start_ms)},{format_ass_timestamp(end_ms)},{style_name},,0,0,0,,{prefix}{body}"
        )

        # Bilingual secondary line (strictly gated on show_translation=True; defaults to False)
        if config.show_translation and line.translated_text and line.translated_text.strip():
            trans_wrapped = balance_wrap_text(line.translated_text.strip(), max_units * 1.35)
            trans_body = r"\N".join(escape_ass_text(row) for row in trans_wrapped)
            events.append(
                f"Dialogue: 0,{format_ass_timestamp(start_ms)},{format_ass_timestamp(end_ms)},Translation,,0,0,0,,{{\\fad(120,140)}}{trans_body}"
            )

    return "\n".join(events) + "\n"
