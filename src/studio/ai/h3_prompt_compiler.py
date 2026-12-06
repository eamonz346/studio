"""确定性 `StudioIr` -> MiniMax H3 官方结构化提示词编译器。

核心功能与职责：
- 支持 `FL2VA`/`I2VA` Base 语法及 6 段式 `Ref2VA` 语法（含保留度与 `<d>` 演唱口型标签）
- 自动校验提示词长度上限与未声明占位符，输出编译文本及结构化告警列表

关联功能文档：
- features/06-mv-script-writer-and-prompt-compiler.md
"""

from __future__ import annotations

import re

from studio.ai.schemas import MatchedReferenceBinding, StudioIr

_VALID_VISUAL_RETENTION = frozenset(
    {"fully_preserved", "partially_preserved", "attribute_transfer", "weak_reference"}
)
_VALID_AUDIO_RETENTION = frozenset(
    {"fully_copy", "partially_copy", "reference", "weak_reference"}
)
_PLACEHOLDER_RE = re.compile(r"<(?:Picture|Video|Audio)\s+\d+>")


def _normalize_retention(binding: MatchedReferenceBinding) -> str:
    if binding.media_type == "audio":
        if binding.retention in _VALID_AUDIO_RETENTION:
            return binding.retention
        return "fully_copy"
    if binding.retention in _VALID_VISUAL_RETENTION:
        return binding.retention
    return "fully_preserved"


def _format_segment_line(
    start_s: float,
    end_s: float,
    description: str,
    *,
    dialogue_language: str | None = None,
    dialogue_text: str | None = None,
    speaker_tag: str = "(S1)",
) -> str:
    prefix = f"[{start_s:.1f}s-{end_s:.1f}s]"
    clean_desc = description.strip()
    if dialogue_text and dialogue_text.strip():
        lang = (dialogue_language or "Mandarin").strip() or "Mandarin"
        clean_dialogue = dialogue_text.strip()
        if "<d>" not in clean_desc:
            return (
                f"{prefix} {clean_desc} {speaker_tag} sings with natural lip sync: "
                f"<d>[{lang}] {clean_dialogue}</d>"
            )
    return f"{prefix} {clean_desc}"


def compile_h3_prompt(studio_ir: StudioIr) -> tuple[str, list[str]]:
    """Compile StudioIr into an official MiniMax H3 structured prompt and warnings."""
    warnings: list[str] = []
    style = (
        studio_ir.master_visual_style.strip()
        or "Cinematic 35mm music video visual style, crisp lighting contrast, shallow depth of field."
    )
    soundscape = studio_ir.overall_soundscape.strip() or "Clean performance ambience."
    non_diegetic = studio_ir.non_diegetic_music.strip() or "N/A"

    if studio_ir.mode in ("FL2VA", "I2VA"):
        segment_lines = [
            _format_segment_line(
                seg.start_s,
                seg.end_s,
                seg.description,
                dialogue_language=seg.dialogue_language,
                dialogue_text=seg.dialogue_text,
                speaker_tag=seg.speaker_tag,
            )
            for seg in studio_ir.segments
        ]
        if not segment_lines:
            segment_lines = [
                f"[0.0s-8.0s] {studio_ir.summary.strip() or 'Smooth cinematic performance shot.'}"
            ]
        body = "\n".join([style, *segment_lines])
        compiled = (
            "integrated_multimodal_description:\n"
            f"{body}\n\n"
            "overall_soundscape:\n"
            f"{soundscape}\n\n"
            "non_diegetic_music:\n"
            f"{non_diegetic}"
        )
        if len(compiled) > 6000:
            warnings.append("Base 模式提示词超过 6000 字符，建议精简分段时间片描述。")
        return compiled, warnings

    # Ref2VA 6-section grammar
    subject_lines: list[str] = []
    retention_lines: list[str] = []
    declared_placeholders: set[str] = set()

    for binding in studio_ir.bindings:
        declared_placeholders.add(binding.placeholder)
        role_desc = binding.role_hint.strip() or binding.reason.strip() or "reference asset"
        if binding.subject_tag.strip():
            subject_lines.append(
                f"{binding.subject_tag.strip()} is defined by {binding.placeholder} ({role_desc})."
            )
            retention_key = binding.subject_tag.strip()
        else:
            subject_lines.append(f"{binding.placeholder} defines {role_desc}.")
            retention_key = binding.placeholder
        retention_lines.append(f"{retention_key}: {_normalize_retention(binding)}")

    if not subject_lines:
        subject_lines.append("No external multimodal references attached; rely on visual description.")
        retention_lines.append("N/A")
        warnings.append("Ref2VA 模式下未绑定任何参考素材（<Picture N> / <Audio N>）。")

    summary_text = studio_ir.summary.strip() or "Performance music video shot."
    if not summary_text.startswith("["):
        summary_text = f"[reference generation] {summary_text}"

    segment_lines = [
        _format_segment_line(
            seg.start_s,
            seg.end_s,
            seg.description,
            dialogue_language=seg.dialogue_language,
            dialogue_text=seg.dialogue_text,
            speaker_tag=seg.speaker_tag,
        )
        for seg in studio_ir.segments
    ]
    if not segment_lines:
        segment_lines = [f"[0.0s-8.0s] {summary_text}"]

    detailed_block = "\n".join([style, *segment_lines])
    compiled = (
        "subject_definitions:\n"
        + "\n".join(subject_lines)
        + "\n\nsummary:\n"
        + summary_text
        + "\n\nretention_analysis:\n"
        + "\n".join(retention_lines)
        + "\n\ndetailed_description:\n"
        + detailed_block
        + "\n\noverall_soundscape:\n"
        + soundscape
        + "\n\nnon_diegetic_music:\n"
        + non_diegetic
    )

    referenced_in_desc = set(_PLACEHOLDER_RE.findall(detailed_block + "\n" + summary_text))
    unknown_refs = referenced_in_desc - declared_placeholders
    if unknown_refs:
        warnings.append(
            f"detailed_description 中引用了未绑定的占位符: {', '.join(sorted(unknown_refs))}"
        )
    if len(compiled) > 7000:
        warnings.append("Ref2VA 提示词超过 7000 字符，可能接近文本编码器上限。")

    return compiled, warnings
