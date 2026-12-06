"""MiniMax M4 表演类 MV 两阶段分块流式编剧与逐镜提示词生成服务。

核心功能与职责：
- 第 1 阶段生成全曲 `PerformanceVisualBible`，第 2 阶段按每批最多 6 镜分块生成逐镜剧本
- 支持批内思考深度自适应降级、失败重试与节流 SSE 事件流（思考/正文增量、分批预览、完成）
- 自动将每镜 `StudioIr` 编译为 H3 提示词并持久化至 SQLite `mv_scripts` 与 `shot_prompts`

关联功能文档：
- features/06-mv-script-writer-and-prompt-compiler.md
"""

from __future__ import annotations

from collections.abc import Generator, Iterator
import json
from pathlib import Path
import time

from studio.ai.asset_matcher import build_asset_catalog_summary, normalize_and_number_bindings
from studio.ai.h3_prompt_compiler import compile_h3_prompt
from studio.ai.mv_categories import ensure_category_implemented
from studio.ai.schemas import (
    PerformanceVisualBible,
    ScriptGenerateRequest,
    ScriptGenerateResponse,
    ScriptStreamCompletedEvent,
    ScriptStreamDeltaEvent,
    ScriptStreamErrorEvent,
    ScriptStreamEvent,
    ScriptStreamRetryEvent,
    ScriptStreamShotsBatchEvent,
    ScriptStreamStage,
    ScriptStreamStageEvent,
    ScriptStreamStartedEvent,
    ScriptStreamVisualBibleEvent,
    ShotDraftPreview,
    StudioIr,
    StudioIrSegment,
)
from studio.audio.schemas import AudioTimeline, ShotPlanItem, StoryboardPlan
from studio.db.repository import StudioRepository
from studio.db.schemas import MediaAssetRecord
from studio.providers.base import (
    LlmChatRequest,
    LlmChatResponse,
    LlmMessage,
    LlmProvider,
    LlmStreamDelta,
)
from studio.providers.minimax_m4 import extract_json_object

SCRIPT_SHOT_BATCH_SIZE = 6
_DELTA_FLUSH_CHARS = 24
_DELTA_FLUSH_INTERVAL_S = 0.08


def _load_track_storyboard(workspace_dir: Path, track_id: str) -> StoryboardPlan:
    sb_path = workspace_dir / "tracks" / track_id / f"{track_id}.storyboard.json"
    if not sb_path.exists():
        raise FileNotFoundError(
            f"Storyboard plan not found for track '{track_id}'. Run Stage 3 planning first."
        )
    return StoryboardPlan.model_validate_json(sb_path.read_text(encoding="utf-8"))


def _load_optional_timeline(workspace_dir: Path, track_id: str) -> AudioTimeline | None:
    tl_path = workspace_dir / "tracks" / track_id / f"{track_id}.timeline.json"
    if not tl_path.exists():
        return None
    return AudioTimeline.model_validate_json(tl_path.read_text(encoding="utf-8"))


def _gather_reference_assets(
    repo: StudioRepository, preferred_ids: list[str]
) -> list[MediaAssetRecord]:
    assets: list[MediaAssetRecord] = []
    seen: set[str] = set()
    for aid in preferred_ids:
        item = repo.get_asset(aid)
        if item is not None and item.asset_id not in seen:
            assets.append(item)
            seen.add(item.asset_id)
    for item in repo.list_assets(origin="imported", limit=40):
        if item.asset_id not in seen:
            assets.append(item)
            seen.add(item.asset_id)
    return assets


def _build_shot_brief_for_llm(shot: ShotPlanItem) -> dict[str, object]:
    return {
        "shot_id": shot.shot_id,
        "shot_index": shot.index,
        "recommended_mode": shot.recommended_mode,
        "duration_s": shot.h3_request_duration_s,
        "target_duration_ms": shot.target_duration_ms,
        "trim_tail_frames": shot.trim_tail_frames,
        "section_label": shot.section_label,
        "pacing_hint": shot.pacing_hint,
        "avg_energy": shot.avg_energy,
        "lyric_text": shot.lyric_text,
        "beat_offsets_ms": shot.beat_offsets_ms[:16],
    }


def _resolve_batch_reasoning_effort(llm_provider: LlmProvider) -> str | None:
    config = getattr(llm_provider, "config", None)
    effort = getattr(config, "reasoning_effort", None)
    if isinstance(effort, str) and effort.strip().lower() == "high":
        return "medium"
    return str(effort) if effort else None


def _build_section_arc_overview(shots: list[ShotPlanItem]) -> list[dict[str, object]]:
    arc: list[dict[str, object]] = []
    for shot in shots:
        if not arc or arc[-1]["section_label"] != shot.section_label:
            arc.append(
                {
                    "section_label": shot.section_label,
                    "start_shot_index": shot.index,
                    "end_shot_index": shot.index,
                    "shot_count": 1,
                    "sample_lyric": shot.lyric_text,
                }
            )
        else:
            arc[-1]["end_shot_index"] = shot.index
            arc[-1]["shot_count"] = int(arc[-1]["shot_count"]) + 1
            if not arc[-1]["sample_lyric"] and shot.lyric_text:
                arc[-1]["sample_lyric"] = shot.lyric_text
    return arc


def validate_script_generation_prereqs(
    *,
    request: ScriptGenerateRequest,
    workspace_dir: Path,
    llm_provider: LlmProvider,
) -> StoryboardPlan:
    """Validate MV category, storyboard presence, and LLM readiness before opening SSE."""
    ensure_category_implemented(request.mv_category)
    storyboard = _load_track_storyboard(workspace_dir, request.track_id)
    ensure_fn = getattr(llm_provider, "_ensure_configured", None)
    if callable(ensure_fn):
        ensure_fn()
    return storyboard


def _compile_shot_draft(
    *,
    sb_shot: ShotPlanItem,
    llm_shot: dict[str, object],
    visual_bible: PerformanceVisualBible,
    request: ScriptGenerateRequest,
    asset_lookup: dict[str, MediaAssetRecord],
) -> tuple[dict[str, object], ShotDraftPreview]:
    raw_bindings = llm_shot.get("matched_bindings")
    bindings_list = (
        [b for b in raw_bindings if isinstance(b, dict)]
        if isinstance(raw_bindings, list)
        else []
    )
    # Fallback: if user picked preferred assets and LLM omitted bindings on Ref2VA, attach preferred
    if not bindings_list and sb_shot.recommended_mode == "Ref2VA" and request.preferred_asset_ids:
        bindings_list = [
            {"asset_id": aid, "reason": "preferred_asset"}
            for aid in request.preferred_asset_ids
        ]

    matched_bindings = normalize_and_number_bindings(bindings_list, asset_lookup)

    raw_segments = llm_shot.get("segments")
    segments: list[StudioIrSegment] = []
    if isinstance(raw_segments, list):
        for seg in raw_segments:
            if not isinstance(seg, dict):
                continue
            try:
                start_s = max(0.0, float(str(seg.get("start_s", 0.0))))
                end_s = max(
                    start_s + 0.5,
                    float(str(seg.get("end_s", float(sb_shot.h3_request_duration_s)))),
                )
                segments.append(
                    StudioIrSegment(
                        start_s=start_s,
                        end_s=min(float(sb_shot.h3_request_duration_s), end_s),
                        description=str(
                            seg.get("description")
                            or llm_shot.get("summary")
                            or f"Performer delivers {sb_shot.section_label} performance."
                        ),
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
                end_s=float(sb_shot.h3_request_duration_s),
                description=(
                    f"{visual_bible.performer_profile or 'The performer'} performs on stage "
                    f"during {sb_shot.section_label} with {sb_shot.pacing_hint} camera pacing."
                ),
                dialogue_language="Mandarin" if sb_shot.lyric_text else None,
                dialogue_text=sb_shot.lyric_text or None,
            )
        ]

    studio_ir = StudioIr(
        mode=sb_shot.recommended_mode,
        master_visual_style=visual_bible.visual_style,
        summary=str(
            llm_shot.get("summary")
            or f"{request.performance_subtype} performance shot for {sb_shot.section_label}."
        ),
        segments=segments,
        bindings=matched_bindings if sb_shot.recommended_mode == "Ref2VA" else [],
        overall_soundscape=str(
            llm_shot.get("overall_soundscape") or "Clean live stage ambience."
        ),
        non_diegetic_music="N/A",
    )
    compiled_prompt, _warnings = compile_h3_prompt(studio_ir)

    img_first = str(
        llm_shot.get("image_prompt_first")
        or f"{visual_bible.visual_style}, {visual_bible.performer_profile}, "
        f"{visual_bible.stage_environment}, {sb_shot.section_label} performance frame, no text"
    )
    img_last = str(llm_shot.get("image_prompt_last") or "")
    if sb_shot.recommended_mode == "FL2VA" and not img_last:
        img_last = f"{img_first}, dynamic final pose at beat resolution"

    perf_focus = str(llm_shot.get("performance_focus") or request.performance_subtype)
    perf_action = str(
        llm_shot.get("performance_action") or f"{sb_shot.section_label} 段落表演"
    )
    cam_dir = str(llm_shot.get("camera_direction") or visual_bible.camera_language)
    light_mood = str(llm_shot.get("lighting_mood") or visual_bible.lighting_palette)

    draft_dict: dict[str, object] = {
        "shot_id": sb_shot.shot_id,
        "shot_index": sb_shot.index,
        "shot_mode": sb_shot.recommended_mode,
        "performance_focus": perf_focus,
        "performance_action": perf_action,
        "camera_direction": cam_dir,
        "lighting_mood": light_mood,
        "image_prompt_first": img_first,
        "image_prompt_last": img_last,
        "studio_ir": studio_ir.model_dump(),
        "video_prompt_compiled": compiled_prompt,
        "matched_assets": [b.model_dump() for b in matched_bindings],
    }
    preview = ShotDraftPreview(
        shot_id=sb_shot.shot_id,
        shot_index=sb_shot.index,
        shot_mode=sb_shot.recommended_mode,
        performance_focus=perf_focus,
        performance_action=perf_action,
        camera_direction=cam_dir,
        lighting_mood=light_mood,
        image_prompt_first=img_first,
        image_prompt_last=img_last,
        studio_ir=studio_ir,
        video_prompt_compiled=compiled_prompt,
        matched_assets=matched_bindings,
    )
    return draft_dict, preview


def _iter_call_llm_json_with_retry(
    *,
    llm_provider: LlmProvider,
    system_prompt: str,
    user_payload: dict[str, object],
    stage: ScriptStreamStage,
    batch_index: int = 0,
    reasoning_effort: str | None = None,
    max_attempts: int = 2,
) -> Generator[ScriptStreamEvent, None, tuple[dict[str, object], str]]:
    last_exc: Exception | None = None
    user_content = json.dumps(user_payload, ensure_ascii=False, indent=2)
    iter_fn = getattr(llm_provider, "iter_chat", None)

    for attempt in range(1, max_attempts + 1):
        try:
            chat_req = LlmChatRequest(
                messages=[
                    LlmMessage(role="system", content=system_prompt),
                    LlmMessage(role="user", content=user_content),
                ],
                temperature=0.4,
                json_mode=True,
                reasoning_effort=reasoning_effort,
                stream=True,
            )
            llm_resp: LlmChatResponse | None = None
            if callable(iter_fn):
                buf_channel: str | None = None
                buf_parts: list[str] = []
                buf_len = 0
                last_flush = time.monotonic()

                for item in iter_fn(chat_req):
                    if isinstance(item, LlmStreamDelta):
                        if buf_channel is not None and buf_channel != item.channel and buf_parts:
                            yield ScriptStreamDeltaEvent(
                                stage=stage,
                                batch_index=batch_index,
                                channel="reasoning" if buf_channel == "reasoning" else "content",
                                text="".join(buf_parts),
                            )
                            buf_parts.clear()
                            buf_len = 0
                            last_flush = time.monotonic()
                        buf_channel = item.channel
                        buf_parts.append(item.text)
                        buf_len += len(item.text)
                        now = time.monotonic()
                        if (
                            buf_len >= _DELTA_FLUSH_CHARS
                            or (now - last_flush) >= _DELTA_FLUSH_INTERVAL_S
                        ):
                            yield ScriptStreamDeltaEvent(
                                stage=stage,
                                batch_index=batch_index,
                                channel="reasoning" if buf_channel == "reasoning" else "content",
                                text="".join(buf_parts),
                            )
                            buf_parts.clear()
                            buf_len = 0
                            last_flush = now
                    elif isinstance(item, LlmChatResponse):
                        if buf_channel is not None and buf_parts:
                            yield ScriptStreamDeltaEvent(
                                stage=stage,
                                batch_index=batch_index,
                                channel="reasoning" if buf_channel == "reasoning" else "content",
                                text="".join(buf_parts),
                            )
                            buf_parts.clear()
                            buf_len = 0
                        llm_resp = item

                if buf_channel is not None and buf_parts:
                    yield ScriptStreamDeltaEvent(
                        stage=stage,
                        batch_index=batch_index,
                        channel="reasoning" if buf_channel == "reasoning" else "content",
                        text="".join(buf_parts),
                    )
                if llm_resp is None:
                    raise RuntimeError("LLM stream ended without a completion response.")
            else:
                llm_resp = llm_provider.chat(chat_req)
                if llm_resp.reasoning_content:
                    yield ScriptStreamDeltaEvent(
                        stage=stage,
                        batch_index=batch_index,
                        channel="reasoning",
                        text=llm_resp.reasoning_content,
                    )
                if llm_resp.content:
                    yield ScriptStreamDeltaEvent(
                        stage=stage,
                        batch_index=batch_index,
                        channel="content",
                        text=llm_resp.content,
                    )

            return extract_json_object(llm_resp.content), llm_resp.model
        except Exception as exc:
            last_exc = exc
            if attempt < max_attempts:
                yield ScriptStreamRetryEvent(
                    stage=stage,
                    batch_index=batch_index,
                    attempt=attempt + 1,
                    max_attempts=max_attempts,
                    reason=str(exc)[:300],
                )

    assert last_exc is not None
    raise last_exc


def iter_generate_performance_mv_script(
    *,
    request: ScriptGenerateRequest,
    workspace_dir: Path,
    repo: StudioRepository,
    llm_provider: LlmProvider,
    emit_error_event: bool = True,
) -> Iterator[ScriptStreamEvent]:
    """Stream real-time progress, LLM token deltas, and batch previews while generating MV script."""
    storyboard = validate_script_generation_prereqs(
        request=request,
        workspace_dir=workspace_dir,
        llm_provider=llm_provider,
    )
    timeline = _load_optional_timeline(workspace_dir, request.track_id)

    ref_assets = _gather_reference_assets(repo, request.preferred_asset_ids)
    asset_lookup = {a.asset_id: a for a in ref_assets}
    catalog = build_asset_catalog_summary(ref_assets)
    creative_brief = (
        request.creative_brief or "打造舞台质感强烈、唱跳节奏紧扣鼓点的表演类音乐 MV。"
    )

    single_system_prompt = (
        "You are a senior Performance Music Video Director & Prompt Architect.\n"
        "Currently ONLY Performance MV (表演类: singing / dancing / singing_and_dancing) is active.\n"
        "Your job is to take an audio-aligned StoryboardPlan (exact 4-15s shots aligned to MiniMax H3 17n+5) "
        "and available reference assets (with canonical tags & synonym aliases), then output:\n"
        "1. `visual_bible`: unified visual style, performer appearance, wardrobe, stage/location, lighting palette, camera language.\n"
        "2. `script_summary`: overall performance arc across intro/verse/chorus/bridge/outro.\n"
        "3. `shots`: ONE entry per input shot (exact same `shot_id` and `shot_index`), tailored to its "
        "`recommended_mode`, `duration_s`, `section_label`, `pacing_hint`, and `lyric_text`.\n"
        "Rules for prompts:\n"
        "- `image_prompt_first` (and `image_prompt_last` for FL2VA shots): detailed English visual prompt for OpenAI Image keyframe generation (no embedded text/subtitles/watermarks).\n"
        "- `matched_asset_ids`: list of asset_id strings from available_assets matched by tag/synonym/role (empty if none fit).\n"
        "- `segments`: 1 to 3 sub-time intervals inside [0.0, duration_s] describing choreography, singing/lip-sync, camera motion, and lighting.\n"
        "- For Ref2VA singing shots with lyrics, include `dialogue_language` (e.g. 'Mandarin') and `dialogue_text` matching `lyric_text`.\n"
        "- Always respond with a single valid JSON object:\n"
        "{\n"
        '  "visual_bible": {\n'
        '    "visual_style": "...", "performer_profile": "...", "wardrobe_and_styling": "...",\n'
        '    "stage_environment": "...", "lighting_palette": "...", "camera_language": "..."\n'
        "  },\n"
        '  "script_summary": {"title": "...", "concept": "...", "choreography_arc": "..."},\n'
        '  "shots": [\n'
        "    {\n"
        '      "shot_id": "shot_001", "shot_index": 1,\n'
        '      "performance_focus": "singing_closeup|choreography|stage_wide|instrumental_performance",\n'
        '      "performance_action": "Chinese or concise director note",\n'
        '      "camera_direction": "camera movement note",\n'
        '      "lighting_mood": "lighting cue",\n'
        '      "image_prompt_first": "English keyframe prompt",\n'
        '      "image_prompt_last": "English ending keyframe prompt (required if FL2VA else empty)",\n'
        '      "matched_bindings": [{"asset_id": "...", "subject_tag": "<Subject 1>", "role_hint": "...", "retention": "fully_preserved", "reason": "..."}],\n'
        '      "summary": "English shot summary",\n'
        '      "overall_soundscape": "Clean stage ambience",\n'
        '      "segments": [{"start_s": 0.0, "end_s": 4.0, "description": "...", "dialogue_language": "Mandarin", "dialogue_text": null}]\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    user_payload: dict[str, object] = {
        "track_id": request.track_id,
        "mv_category": request.mv_category,
        "performance_subtype": request.performance_subtype,
        "aspect_ratio": request.aspect_ratio,
        "creative_brief": creative_brief,
        "bpm": timeline.track_meta.bpm if timeline else None,
        "total_duration_ms": storyboard.total_duration_ms,
        "shot_count": len(storyboard.shots),
        "available_reference_assets": catalog,
        "storyboard_shots": [_build_shot_brief_for_llm(s) for s in storyboard.shots],
    }

    job = repo.create_job(
        job_type="llm_script",
        provider=llm_provider.provider_name,
        model=llm_provider.model_name,
        status="running",
        track_id=request.track_id,
        request_payload=user_payload,
    )

    total_shots = len(storyboard.shots)
    is_chunked = total_shots > SCRIPT_SHOT_BATCH_SIZE
    total_batches = (
        ((total_shots + SCRIPT_SHOT_BATCH_SIZE - 1) // SCRIPT_SHOT_BATCH_SIZE)
        if is_chunked
        else 1
    )
    total_steps = (1 + total_batches) if is_chunked else 1

    yield ScriptStreamStartedEvent(
        job_id=job.job_id,
        track_id=request.track_id,
        total_shots=total_shots,
        total_batches=total_batches,
        mode="chunked" if is_chunked else "single",
        model=llm_provider.model_name,
    )

    shot_drafts: list[dict[str, object]] = []
    llm_model = llm_provider.model_name

    try:
        if not is_chunked:
            yield ScriptStreamStageEvent(
                stage="single_pass",
                label=f"正在一次性编写全部 {total_shots} 个分镜脚本...",
                step_index=1,
                total_steps=1,
                batch_index=1,
                total_batches=1,
                shot_range=[1, total_shots] if total_shots else [],
            )
            parsed, llm_model = yield from _iter_call_llm_json_with_retry(
                llm_provider=llm_provider,
                system_prompt=single_system_prompt,
                user_payload=user_payload,
                stage="single_pass",
                batch_index=1,
            )
            raw_bible = parsed.get("visual_bible")
            visual_bible = PerformanceVisualBible.model_validate(
                raw_bible if isinstance(raw_bible, dict) else {}
            )
            raw_summary = parsed.get("script_summary")
            script_summary = (
                raw_summary if isinstance(raw_summary, dict) else {"title": request.track_id}
            )
            yield ScriptStreamVisualBibleEvent(
                visual_bible=visual_bible,
                script_summary=script_summary,
                model=llm_model,
            )

            raw_shots = parsed.get("shots")
            llm_shots_by_id: dict[str, dict[str, object]] = {}
            if isinstance(raw_shots, list):
                for item in raw_shots:
                    if isinstance(item, dict) and item.get("shot_id"):
                        llm_shots_by_id[str(item["shot_id"])] = item

            batch_previews: list[ShotDraftPreview] = []
            for sb_shot in storyboard.shots:
                llm_shot = llm_shots_by_id.get(sb_shot.shot_id, {})
                draft_dict, preview = _compile_shot_draft(
                    sb_shot=sb_shot,
                    llm_shot=llm_shot,
                    visual_bible=visual_bible,
                    request=request,
                    asset_lookup=asset_lookup,
                )
                shot_drafts.append(draft_dict)
                batch_previews.append(preview)

            yield ScriptStreamShotsBatchEvent(
                batch_index=1,
                total_batches=1,
                completed_shots=len(shot_drafts),
                total_shots=total_shots,
                shots=batch_previews,
            )
        else:
            reasoning_effort = _resolve_batch_reasoning_effort(llm_provider)
            bible_system_prompt = (
                "You are a senior Performance Music Video Director & Prompt Architect.\n"
                "Currently ONLY Performance MV (表演类: singing / dancing / singing_and_dancing) is active.\n"
                "Phase 1: Given the track overview, section progression, and available reference assets, "
                "establish a cohesive Visual Bible and overall Script Summary (do NOT output individual shots yet).\n"
                "Respond strictly with ONE valid JSON object:\n"
                "{\n"
                '  "visual_bible": {\n'
                '    "visual_style": "...", "performer_profile": "...", "wardrobe_and_styling": "...",\n'
                '    "stage_environment": "...", "lighting_palette": "...", "camera_language": "..."\n'
                "  },\n"
                '  "script_summary": {"title": "...", "concept": "...", "choreography_arc": "..."}\n'
                "}"
            )
            bible_payload: dict[str, object] = {
                "track_id": request.track_id,
                "mv_category": request.mv_category,
                "performance_subtype": request.performance_subtype,
                "aspect_ratio": request.aspect_ratio,
                "creative_brief": creative_brief,
                "bpm": timeline.track_meta.bpm if timeline else None,
                "total_duration_ms": storyboard.total_duration_ms,
                "total_shots": total_shots,
                "section_arc": _build_section_arc_overview(storyboard.shots),
                "available_reference_assets": catalog,
            }

            yield ScriptStreamStageEvent(
                stage="visual_bible",
                label=f"阶段 1/{total_steps}：正在生成全片视觉圣经与剧情总纲...",
                step_index=1,
                total_steps=total_steps,
                batch_index=0,
                total_batches=total_batches,
            )
            bible_parsed, llm_model = yield from _iter_call_llm_json_with_retry(
                llm_provider=llm_provider,
                system_prompt=bible_system_prompt,
                user_payload=bible_payload,
                stage="visual_bible",
                batch_index=0,
                reasoning_effort=reasoning_effort,
            )
            raw_bible = bible_parsed.get("visual_bible")
            visual_bible = PerformanceVisualBible.model_validate(
                raw_bible if isinstance(raw_bible, dict) else {}
            )
            raw_summary = bible_parsed.get("script_summary")
            script_summary = (
                raw_summary if isinstance(raw_summary, dict) else {"title": request.track_id}
            )
            yield ScriptStreamVisualBibleEvent(
                visual_bible=visual_bible,
                script_summary=script_summary,
                model=llm_model,
            )

            batch_system_prompt = (
                "You are a senior Performance Music Video Director & Prompt Architect.\n"
                "Phase 2: Write detailed shot prompts ONLY for the given batch of `storyboard_shots`, "
                "staying strictly consistent with `visual_bible`, `script_summary`, and `previous_shot_continuity`.\n"
                "Rules for prompts:\n"
                "- Return ONE entry per input shot in `storyboard_shots` (exact same `shot_id` and `shot_index`).\n"
                "- `image_prompt_first` (and `image_prompt_last` for FL2VA shots): detailed English visual prompt for OpenAI Image keyframe generation (no embedded text/subtitles/watermarks).\n"
                "- `matched_bindings`: reference assets from `available_reference_assets` matched by tag/synonym/role (empty if none fit).\n"
                "- `segments`: 1 to 3 sub-time intervals inside [0.0, duration_s] describing choreography, singing/lip-sync, camera motion, and lighting.\n"
                "- For Ref2VA singing shots with lyrics, include `dialogue_language` (e.g. 'Mandarin') and `dialogue_text` matching `lyric_text`.\n"
                "Respond strictly with ONE valid JSON object:\n"
                "{\n"
                '  "shots": [\n'
                "    {\n"
                '      "shot_id": "shot_001", "shot_index": 1,\n'
                '      "performance_focus": "singing_closeup|choreography|stage_wide|instrumental_performance",\n'
                '      "performance_action": "Chinese or concise director note",\n'
                '      "camera_direction": "camera movement note",\n'
                '      "lighting_mood": "lighting cue",\n'
                '      "image_prompt_first": "English keyframe prompt",\n'
                '      "image_prompt_last": "English ending keyframe prompt (required if FL2VA else empty)",\n'
                '      "matched_bindings": [{"asset_id": "...", "subject_tag": "<Subject 1>", "role_hint": "...", "retention": "fully_preserved", "reason": "..."}],\n'
                '      "summary": "English shot summary",\n'
                '      "overall_soundscape": "Clean stage ambience",\n'
                '      "segments": [{"start_s": 0.0, "end_s": 4.0, "description": "...", "dialogue_language": "Mandarin", "dialogue_text": null}]\n'
                "    }\n"
                "  ]\n"
                "}"
            )

            previous_continuity: dict[str, object] | None = None
            for batch_idx, offset in enumerate(
                range(0, total_shots, SCRIPT_SHOT_BATCH_SIZE), start=1
            ):
                batch_shots = storyboard.shots[offset : offset + SCRIPT_SHOT_BATCH_SIZE]
                start_idx, end_idx = batch_shots[0].index, batch_shots[-1].index
                yield ScriptStreamStageEvent(
                    stage="shot_batch",
                    label=f"阶段 {1 + batch_idx}/{total_steps}：正在编写分镜批次 {batch_idx}/{total_batches}（镜 #{start_idx}~#{end_idx}）...",
                    step_index=1 + batch_idx,
                    total_steps=total_steps,
                    batch_index=batch_idx,
                    total_batches=total_batches,
                    shot_range=[start_idx, end_idx],
                )
                batch_payload: dict[str, object] = {
                    "track_id": request.track_id,
                    "mv_category": request.mv_category,
                    "performance_subtype": request.performance_subtype,
                    "aspect_ratio": request.aspect_ratio,
                    "creative_brief": creative_brief,
                    "batch_index": batch_idx,
                    "total_batches": total_batches,
                    "visual_bible": visual_bible.model_dump(),
                    "script_summary": script_summary,
                    "previous_shot_continuity": previous_continuity,
                    "available_reference_assets": catalog,
                    "storyboard_shots": [_build_shot_brief_for_llm(s) for s in batch_shots],
                }
                batch_parsed, batch_model = yield from _iter_call_llm_json_with_retry(
                    llm_provider=llm_provider,
                    system_prompt=batch_system_prompt,
                    user_payload=batch_payload,
                    stage="shot_batch",
                    batch_index=batch_idx,
                    reasoning_effort=reasoning_effort,
                )
                if batch_model:
                    llm_model = batch_model

                batch_llm_by_id: dict[str, dict[str, object]] = {}
                raw_shots = batch_parsed.get("shots")
                if isinstance(raw_shots, list):
                    for idx, item in enumerate(raw_shots):
                        if not isinstance(item, dict):
                            continue
                        shot_id = str(item.get("shot_id") or "").strip()
                        if not shot_id and idx < len(batch_shots):
                            shot_id = batch_shots[idx].shot_id
                        if shot_id:
                            batch_llm_by_id[shot_id] = item

                batch_previews = []
                for sb_shot in batch_shots:
                    llm_shot = batch_llm_by_id.get(sb_shot.shot_id, {})
                    draft_dict, preview = _compile_shot_draft(
                        sb_shot=sb_shot,
                        llm_shot=llm_shot,
                        visual_bible=visual_bible,
                        request=request,
                        asset_lookup=asset_lookup,
                    )
                    shot_drafts.append(draft_dict)
                    batch_previews.append(preview)

                last_sb_shot = batch_shots[-1]
                last_llm = batch_llm_by_id.get(last_sb_shot.shot_id, {})
                previous_continuity = {
                    "shot_id": last_sb_shot.shot_id,
                    "shot_index": last_sb_shot.index,
                    "section_label": last_sb_shot.section_label,
                    "performance_action": last_llm.get("performance_action"),
                    "camera_direction": last_llm.get("camera_direction"),
                    "lighting_mood": last_llm.get("lighting_mood"),
                    "summary": last_llm.get("summary"),
                }

                yield ScriptStreamShotsBatchEvent(
                    batch_index=batch_idx,
                    total_batches=total_batches,
                    completed_shots=len(shot_drafts),
                    total_shots=total_shots,
                    shots=batch_previews,
                )

        yield ScriptStreamStageEvent(
            stage="saving",
            label="正在保存完整剧本与 H3 提示词到数据库...",
            step_index=total_steps,
            total_steps=total_steps,
            batch_index=total_batches,
            total_batches=total_batches,
        )

        script = repo.save_mv_script(
            track_id=request.track_id,
            mv_category=request.mv_category,
            performance_subtype=request.performance_subtype,
            creative_brief=request.creative_brief,
            visual_bible=visual_bible.model_dump(),
            script_summary=script_summary,
            llm_model=llm_model,
            shot_drafts=shot_drafts,
        )

        completed_job = repo.update_job(
            job.job_id,
            status="completed",
            response_payload={
                "script_id": script.script_id,
                "shot_count": len(script.shots),
            },
            mark_completed=True,
        )

        yield ScriptStreamCompletedEvent(script=script, job=completed_job)
    except GeneratorExit:
        repo.update_job(job.job_id, status="failed", error_message="用户已取消剧本生成。")
        raise
    except Exception as exc:
        repo.update_job(job.job_id, status="failed", error_message=str(exc))
        if emit_error_event:
            yield ScriptStreamErrorEvent(message=str(exc), job_id=job.job_id)
            return
        raise


def generate_performance_mv_script(
    *,
    request: ScriptGenerateRequest,
    workspace_dir: Path,
    repo: StudioRepository,
    llm_provider: LlmProvider,
) -> ScriptGenerateResponse:
    """Generate a Performance MV script + per-shot image/H3 prompts using MiniMax M4."""
    completed_resp: ScriptGenerateResponse | None = None
    for event in iter_generate_performance_mv_script(
        request=request,
        workspace_dir=workspace_dir,
        repo=repo,
        llm_provider=llm_provider,
        emit_error_event=False,
    ):
        if isinstance(event, ScriptStreamCompletedEvent):
            completed_resp = ScriptGenerateResponse(script=event.script, job=event.job)
    if completed_resp is None:
        raise RuntimeError("Script generation stream finished without completed response.")
    return completed_resp
