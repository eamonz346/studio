"""LLM 驱动的分镜提示词优化与同义词感知参考素材匹配模块。

核心功能与职责：
- 汇总 SQLite 素材及其规范标签/同义词构建紧凑目录供大模型实体召回
- 调用 `LlmProvider` 优化逐镜文案，并按 9 图/3 视频/3 音频上限分配占位符编号

关联功能文档：
- features/06-mv-script-writer-and-prompt-compiler.md
"""

from __future__ import annotations

import re

from studio.ai.h3_prompt_compiler import compile_h3_prompt
from studio.ai.mv_categories import ensure_category_implemented
from studio.ai.schemas import (
    MatchedReferenceBinding,
    PromptOptimizeRequest,
    PromptOptimizeResult,
    StudioIr,
    StudioIrSegment,
)
from studio.db.repository import StudioRepository
from studio.db.schemas import MediaAssetRecord, ShotPromptUpdateRequest
from studio.providers.base import LlmChatRequest, LlmMessage, LlmProvider
from studio.providers.minimax_m4 import extract_json_object

_TOKEN_SPLIT_RE = re.compile(r"[\s,，。；;、/|()（）\[\]【】]+")


def build_asset_catalog_summary(assets: list[MediaAssetRecord]) -> list[dict[str, object]]:
    """Build a compact JSON-serializable catalog of reference assets and their tag aliases."""
    catalog: list[dict[str, object]] = []
    for asset in assets:
        tag_entries = [
            {
                "tag": tag.canonical_name,
                "category": tag.category,
                "aliases": [a.alias_name for a in tag.aliases],
            }
            for tag in asset.tags
        ]
        catalog.append(
            {
                "asset_id": asset.asset_id,
                "media_type": asset.media_type,
                "origin": asset.origin,
                "role": asset.role,
                "title": asset.title,
                "description": asset.description,
                "aspect_ratio": asset.aspect_ratio,
                "duration_ms": asset.duration_ms,
                "tags": tag_entries,
            }
        )
    return catalog


def normalize_and_number_bindings(
    raw_bindings: list[dict[str, object]],
    asset_lookup: dict[str, MediaAssetRecord],
) -> list[MatchedReferenceBinding]:
    """Validate matched asset IDs and assign sequential <Picture/Video/Audio N> placeholders."""
    pic_idx = 0
    vid_idx = 0
    aud_idx = 0
    subj_idx = 0
    seen_ids: set[str] = set()
    bindings: list[MatchedReferenceBinding] = []

    for entry in raw_bindings:
        asset_id = str(entry.get("asset_id") or "").strip()
        if not asset_id or asset_id in seen_ids:
            continue
        asset = asset_lookup.get(asset_id)
        if asset is None:
            continue
        seen_ids.add(asset_id)

        if asset.media_type == "image":
            if pic_idx >= 9:
                continue
            pic_idx += 1
            placeholder = f"<Picture {pic_idx}>"
            default_retention = "fully_preserved"
        elif asset.media_type == "video":
            if vid_idx >= 3:
                continue
            vid_idx += 1
            placeholder = f"<Video {vid_idx}>"
            default_retention = "attribute_transfer"
        else:
            if aud_idx >= 3:
                continue
            aud_idx += 1
            placeholder = f"<Audio {aud_idx}>"
            default_retention = "fully_copy"

        subject_tag = str(entry.get("subject_tag") or "").strip()
        if not subject_tag and asset.role == "character":
            subj_idx += 1
            subject_tag = f"<Subject {subj_idx}>"

        bindings.append(
            MatchedReferenceBinding(
                asset_id=asset.asset_id,
                media_type=asset.media_type,
                placeholder=placeholder,
                subject_tag=subject_tag,
                role_hint=str(entry.get("role_hint") or asset.title),
                retention=str(entry.get("retention") or default_retention),
                reason=str(entry.get("reason") or ""),
            )
        )

    return bindings


def _select_candidate_assets(
    repo: StudioRepository,
    request: PromptOptimizeRequest,
) -> list[MediaAssetRecord]:
    candidates: list[MediaAssetRecord] = []
    seen: set[str] = set()

    for aid in request.candidate_asset_ids:
        asset = repo.get_asset(aid)
        if asset is not None and asset.asset_id not in seen:
            candidates.append(asset)
            seen.add(asset.asset_id)

    terms = [t for t in _TOKEN_SPLIT_RE.split(request.raw_prompt) if len(t) >= 2]
    for asset in repo.find_assets_by_terms(terms, limit=20):
        if asset.asset_id not in seen:
            candidates.append(asset)
            seen.add(asset.asset_id)

    # Ensure imported references are visible even when query uses synonyms not literally matching
    for asset in repo.list_assets(origin="imported", limit=30):
        if asset.asset_id not in seen:
            candidates.append(asset)
            seen.add(asset.asset_id)
        if len(candidates) >= 40:
            break

    return candidates


def optimize_prompt_and_match_assets(
    *,
    request: PromptOptimizeRequest,
    repo: StudioRepository,
    llm_provider: LlmProvider,
) -> PromptOptimizeResult:
    """Use MiniMax M4 to optimize prompts, match reference assets by tag/synonym, and compile H3 IR."""
    ensure_category_implemented(request.mv_category)
    candidates = _select_candidate_assets(repo, request)
    asset_lookup = {a.asset_id: a for a in candidates}
    catalog = build_asset_catalog_summary(candidates)

    system_prompt = (
        "You are an expert Music Video prompt engineer and visual director for "
        "OpenAI Image generation and MiniMax H3 video generation (24fps, 4-15s). "
        "Given a raw shot prompt, MV category (Performance MV: singing/dancing), "
        "and a catalog of available reference assets (each with canonical tags and synonym aliases), "
        "perform two tasks:\n"
        "1. Semantic & synonym matching: Select the most relevant reference assets from the catalog "
        "(even when the raw prompt uses synonyms or paraphrases of tag aliases). "
        "Assign sequential placeholders (<Picture 1>.. for images up to 9, <Video 1>.. for videos up to 3). "
        "If the shot mode is FL2VA or I2VA, keep video bindings empty or minimal because Base mode uses "
        "generated first/last keyframes.\n"
        "2. Prompt optimization: Output a rich, English, production-ready `optimized_image_prompt` "
        "(explicitly noting lighting, lens, framing, performer pose, wardrobe, and no text overlays) "
        "and a structured `studio_ir` JSON object ready for MiniMax H3 compilation.\n"
        "Respond strictly with ONE JSON object matching this schema:\n"
        "{\n"
        '  "optimized_image_prompt": "string",\n'
        '  "matched_bindings": [\n'
        '    {"asset_id": "...", "subject_tag": "<Subject 1> or empty", "role_hint": "...", '
        '"retention": "fully_preserved|partially_preserved|attribute_transfer|weak_reference", "reason": "..."}\n'
        "  ],\n"
        '  "studio_ir": {\n'
        '    "master_visual_style": "string",\n'
        '    "summary": "string",\n'
        '    "overall_soundscape": "string",\n'
        '    "non_diegetic_music": "N/A",\n'
        '    "segments": [\n'
        '      {"start_s": 0.0, "end_s": 4.0, "description": "...", '
        '"dialogue_language": "Mandarin or null", "dialogue_text": "string or null", "speaker_tag": "(S1)"}\n'
        "    ]\n"
        "  }\n"
        "}"
    )

    user_payload = {
        "raw_prompt": request.raw_prompt,
        "shot_mode": request.shot_mode,
        "target_purpose": request.target_purpose,
        "duration_s": request.duration_s,
        "mv_category": request.mv_category,
        "performance_subtype": request.performance_subtype,
        "lyric_text": request.lyric_text,
        "available_assets": catalog,
    }

    job = repo.create_job(
        job_type="llm_prompt_match",
        provider=llm_provider.provider_name,
        model=llm_provider.model_name,
        status="running",
        request_payload=user_payload,
    )

    try:
        import json

        llm_resp = llm_provider.chat(
            LlmChatRequest(
                messages=[
                    LlmMessage(role="system", content=system_prompt),
                    LlmMessage(
                        role="user",
                        content=json.dumps(user_payload, ensure_ascii=False, indent=2),
                    ),
                ],
                temperature=0.3,
                json_mode=True,
                stream=True,
            )
        )
        parsed = extract_json_object(llm_resp.content)
    except Exception as exc:
        repo.update_job(job.job_id, status="failed", error_message=str(exc))
        raise

    raw_bindings = parsed.get("matched_bindings")
    bindings_input = (
        [b for b in raw_bindings if isinstance(b, dict)]
        if isinstance(raw_bindings, list)
        else []
    )
    matched_bindings = normalize_and_number_bindings(bindings_input, asset_lookup)

    ir_raw = parsed.get("studio_ir")
    ir_dict = ir_raw if isinstance(ir_raw, dict) else {}
    raw_segments = ir_dict.get("segments")
    segments: list[StudioIrSegment] = []
    if isinstance(raw_segments, list):
        for seg in raw_segments:
            if not isinstance(seg, dict):
                continue
            try:
                start_s = float(str(seg.get("start_s", 0.0)))
                end_s = max(start_s + 0.5, float(str(seg.get("end_s", float(request.duration_s)))))
                segments.append(
                    StudioIrSegment(
                        start_s=start_s,
                        end_s=end_s,
                        description=str(seg.get("description") or request.raw_prompt),
                        dialogue_language=(
                            str(seg["dialogue_language"])
                            if seg.get("dialogue_language")
                            else None
                        ),
                        dialogue_text=(
                            str(seg["dialogue_text"]) if seg.get("dialogue_text") else None
                        ),
                        speaker_tag=str(seg.get("speaker_tag") or "(S1)"),
                    )
                )
            except (TypeError, ValueError):
                continue

    if not segments:
        segments = [
            StudioIrSegment(
                start_s=0.0,
                end_s=float(request.duration_s),
                description=str(ir_dict.get("summary") or request.raw_prompt),
                dialogue_language="Mandarin" if request.lyric_text.strip() else None,
                dialogue_text=request.lyric_text.strip() or None,
            )
        ]

    studio_ir = StudioIr(
        mode=request.shot_mode,
        master_visual_style=str(
            ir_dict.get("master_visual_style")
            or "Cinematic 35mm performance music video, crisp rim light, shallow depth of field."
        ),
        summary=str(ir_dict.get("summary") or request.raw_prompt),
        segments=segments,
        bindings=matched_bindings if request.shot_mode == "Ref2VA" else [],
        overall_soundscape=str(
            ir_dict.get("overall_soundscape") or "Clean live stage ambience."
        ),
        non_diegetic_music=str(ir_dict.get("non_diegetic_music") or "N/A"),
    )

    video_prompt_compiled, warnings = compile_h3_prompt(studio_ir)
    optimized_image_prompt = str(
        parsed.get("optimized_image_prompt") or request.raw_prompt
    ).strip()

    updated_shot_prompt = None
    if request.shot_prompt_id:
        existing_sp = repo.get_shot_prompt(request.shot_prompt_id)
        if existing_sp is not None:
            updated_shot_prompt = repo.update_shot_prompt(
                request.shot_prompt_id,
                ShotPromptUpdateRequest(
                    image_prompt_first=optimized_image_prompt,
                    studio_ir=studio_ir.model_dump(),
                    video_prompt_compiled=video_prompt_compiled,
                    matched_assets=[b.model_dump() for b in matched_bindings],
                ),
            )

    repo.update_job(
        job.job_id,
        status="completed",
        response_payload={
            "matched_count": len(matched_bindings),
            "warnings": warnings,
        },
        mark_completed=True,
    )

    return PromptOptimizeResult(
        optimized_image_prompt=optimized_image_prompt,
        studio_ir=studio_ir,
        video_prompt_compiled=video_prompt_compiled,
        matched_bindings=matched_bindings,
        warnings=warnings,
        updated_shot_prompt=updated_shot_prompt,
    )
