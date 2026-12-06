/**
 * Stage 4-7 全流程（供应商、素材库、编剧 SSE、生成、批量队列、字幕与 MV 导出）API 客户端。
 *
 * 核心功能与职责：
 * - 封装供应商配置/冒烟测试、资产导入与标签同义词管理请求
 * - 封装表演类 MV SSE 流式编剧消费、单镜生图/视频、DAG 批量队列、字幕与 Stage 7 导出接口
 *
 * 关联功能文档：
 * - features/04-asset-library-and-sqlite-ledger.md
 * - features/05-provider-config-and-adapters.md
 * - features/06-mv-script-writer-and-prompt-compiler.md
 * - features/07-image-video-generation-service.md
 * - features/08-batch-generation-queue.md
 * - features/09-mv-assembly-and-export.md
 * - features/10-dynamic-subtitles-fonts-and-overlays.md
 */

import type { AudioTimeline, ShotMode } from "../types/audio";
import type {
  AssetOrigin,
  AssetRole,
  BatchQueueCreateRequest,
  BatchQueueRecord,
  ExternalOverlayKind,
  FontRecord,
  GenerationJobRecord,
  ImageGenerateApiResponse,
  LyricLinePatch,
  LyricTranslateRequest,
  LyricTranslateResponse,
  MediaAssetRecord,
  MediaType,
  MvAssembleRequest,
  MvAssembleResponse,
  MvAssemblyReadiness,
  MvCategory,
  MvCategorySpec,
  MvScriptRecord,
  OutputResolutionPreset,
  PerformanceSubtype,
  PromptOptimizeResult,
  ProviderSmokeTestRequest,
  ProviderSmokeTestResult,
  ProvidersConfigPublicResponse,
  ProvidersConfigSaveResponse,
  ProvidersConfigUpdateRequest,
  ProvidersStatusResponse,
  ScriptGenerateResponse,
  ScriptStreamEvent,
  ShotPromptRecord,
  SubtitleExportFormat,
  SubtitleOverlayRecord,
  SubtitlePosition,
  SubtitlePresetId,
  SubtitlePresetSpec,
  TagCategory,
  TagRecord,
  VideoEngine,
  VideoGenerateApiResponse,
} from "../types/studio";

async function parseApiJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body: unknown = await response.json();
      if (
        typeof body === "object" &&
        body !== null &&
        "detail" in body &&
        typeof (body as { detail: unknown }).detail === "string"
      ) {
        detail = (body as { detail: string }).detail;
      }
    } catch {
      // Fallback to HTTP status when error body is not JSON.
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

export async function fetchProvidersStatus(): Promise<ProvidersStatusResponse> {
  const resp = await fetch("/api/providers/status");
  return parseApiJson<ProvidersStatusResponse>(resp);
}

export async function fetchProvidersConfig(): Promise<ProvidersConfigPublicResponse> {
  const resp = await fetch("/api/providers/config");
  return parseApiJson<ProvidersConfigPublicResponse>(resp);
}

export async function saveProvidersConfig(
  payload: ProvidersConfigUpdateRequest
): Promise<ProvidersConfigSaveResponse> {
  const resp = await fetch("/api/providers/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseApiJson<ProvidersConfigSaveResponse>(resp);
}

export async function runProviderSmokeTest(
  payload: ProviderSmokeTestRequest
): Promise<ProviderSmokeTestResult> {
  const resp = await fetch("/api/providers/smoke-test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseApiJson<ProviderSmokeTestResult>(resp);
}

export async function fetchMvCategories(): Promise<readonly MvCategorySpec[]> {
  const resp = await fetch("/api/ai/categories");
  return parseApiJson<readonly MvCategorySpec[]>(resp);
}

export async function fetchAssets(params?: {
  readonly mediaType?: MediaType | "";
  readonly origin?: AssetOrigin | "";
  readonly role?: AssetRole | "";
  readonly query?: string;
}): Promise<readonly MediaAssetRecord[]> {
  const search = new URLSearchParams();
  if (params?.mediaType) {
    search.set("media_type", params.mediaType);
  }
  if (params?.origin) {
    search.set("origin", params.origin);
  }
  if (params?.role) {
    search.set("role", params.role);
  }
  if (params?.query && params.query.trim().length > 0) {
    search.set("q", params.query.trim());
  }
  const qs = search.toString();
  const resp = await fetch(qs ? `/api/assets?${qs}` : "/api/assets");
  return parseApiJson<readonly MediaAssetRecord[]>(resp);
}

export async function importAssetFile(params: {
  readonly file: File;
  readonly title: string;
  readonly description: string;
  readonly role: AssetRole;
  readonly tagNames: readonly string[];
}): Promise<MediaAssetRecord> {
  const form = new FormData();
  form.append("file", params.file);
  if (params.title.trim()) {
    form.append("title", params.title.trim());
  }
  form.append("description", params.description);
  form.append("role", params.role);
  if (params.tagNames.length > 0) {
    form.append("tag_names", JSON.stringify(params.tagNames));
  }
  const resp = await fetch("/api/assets/import", {
    method: "POST",
    body: form,
  });
  return parseApiJson<MediaAssetRecord>(resp);
}

export async function deleteAssetById(assetId: string): Promise<void> {
  const resp = await fetch(`/api/assets/${encodeURIComponent(assetId)}`, {
    method: "DELETE",
  });
  await parseApiJson<{ readonly deleted: boolean }>(resp);
}

export async function fetchTags(): Promise<readonly TagRecord[]> {
  const resp = await fetch("/api/tags");
  return parseApiJson<readonly TagRecord[]>(resp);
}

export async function createTag(params: {
  readonly canonicalName: string;
  readonly category: TagCategory;
  readonly description: string;
  readonly aliases: readonly string[];
}): Promise<TagRecord> {
  const resp = await fetch("/api/tags", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      canonical_name: params.canonicalName,
      category: params.category,
      description: params.description,
      aliases: params.aliases,
    }),
  });
  return parseApiJson<TagRecord>(resp);
}

export async function addTagAlias(tagId: string, aliasName: string): Promise<TagRecord> {
  const resp = await fetch(`/api/tags/${encodeURIComponent(tagId)}/aliases`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ alias_name: aliasName }),
  });
  return parseApiJson<TagRecord>(resp);
}

export async function fetchScripts(trackId?: string | null): Promise<readonly MvScriptRecord[]> {
  const url = trackId
    ? `/api/ai/scripts?track_id=${encodeURIComponent(trackId)}`
    : "/api/ai/scripts";
  const resp = await fetch(url);
  return parseApiJson<readonly MvScriptRecord[]>(resp);
}

export async function generatePerformanceScript(params: {
  readonly trackId: string;
  readonly mvCategory: MvCategory;
  readonly performanceSubtype: PerformanceSubtype;
  readonly creativeBrief: string;
  readonly preferredAssetIds: readonly string[];
  readonly aspectRatio: string;
}): Promise<ScriptGenerateResponse> {
  const resp = await fetch("/api/ai/scripts/generate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      track_id: params.trackId,
      mv_category: params.mvCategory,
      performance_subtype: params.performanceSubtype,
      creative_brief: params.creativeBrief,
      preferred_asset_ids: params.preferredAssetIds,
      aspect_ratio: params.aspectRatio,
    }),
  });
  return parseApiJson<ScriptGenerateResponse>(resp);
}

function parseSseFrame(frame: string): ScriptStreamEvent | null {
  const dataLines: string[] = [];
  for (const rawLine of frame.split("\n")) {
    if (!rawLine || rawLine.startsWith(":")) {
      continue;
    }
    if (rawLine.startsWith("data:")) {
      dataLines.push(rawLine.slice(5).trimStart());
    }
  }
  if (dataLines.length === 0) {
    return null;
  }
  const parsed: unknown = JSON.parse(dataLines.join("\n"));
  if (
    typeof parsed !== "object" ||
    parsed === null ||
    !("type" in parsed) ||
    typeof (parsed as { readonly type: unknown }).type !== "string"
  ) {
    throw new Error("流式响应事件格式无效。");
  }
  return parsed as ScriptStreamEvent;
}

export async function generatePerformanceScriptStream(
  params: {
    readonly trackId: string;
    readonly mvCategory: MvCategory;
    readonly performanceSubtype: PerformanceSubtype;
    readonly creativeBrief: string;
    readonly preferredAssetIds: readonly string[];
    readonly aspectRatio: string;
  },
  callbacks: {
    readonly onEvent: (event: ScriptStreamEvent) => void;
    readonly signal?: AbortSignal;
  }
): Promise<ScriptGenerateResponse> {
  const resp = await fetch("/api/ai/scripts/generate/stream", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({
      track_id: params.trackId,
      mv_category: params.mvCategory,
      performance_subtype: params.performanceSubtype,
      creative_brief: params.creativeBrief,
      preferred_asset_ids: params.preferredAssetIds,
      aspect_ratio: params.aspectRatio,
    }),
    signal: callbacks.signal,
  });

  if (!resp.ok) {
    return parseApiJson<ScriptGenerateResponse>(resp);
  }
  if (!resp.body) {
    throw new Error("浏览器不支持流式响应读取。");
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let completedResponse: ScriptGenerateResponse | null = null;

  const processFrame = (frame: string): void => {
    const evt = parseSseFrame(frame);
    if (!evt) {
      return;
    }
    callbacks.onEvent(evt);
    if (evt.type === "error") {
      throw new Error(evt.message || "MiniMax M4 流式剧本生成失败");
    }
    if (evt.type === "completed") {
      completedResponse = { script: evt.script, job: evt.job };
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        break;
      }
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let boundaryIdx = buffer.indexOf("\n\n");
      while (boundaryIdx !== -1) {
        const frame = buffer.slice(0, boundaryIdx);
        buffer = buffer.slice(boundaryIdx + 2);
        processFrame(frame);
        boundaryIdx = buffer.indexOf("\n\n");
      }
    }
    buffer += decoder.decode().replace(/\r\n/g, "\n");
    if (buffer.trim().length > 0) {
      for (const frame of buffer.split("\n\n")) {
        processFrame(frame);
      }
    }
  } finally {
    reader.releaseLock();
  }

  if (completedResponse === null) {
    throw new Error("流式连接已结束，但未收到剧本完成信号。");
  }
  return completedResponse;
}

export async function updateShotPrompt(
  shotPromptId: string,
  patch: {
    readonly image_prompt_first?: string;
    readonly image_prompt_last?: string;
    readonly video_prompt_compiled?: string;
    readonly performance_action?: string;
    readonly camera_direction?: string;
    readonly lighting_mood?: string;
  }
): Promise<ShotPromptRecord> {
  const resp = await fetch(`/api/ai/shot-prompts/${encodeURIComponent(shotPromptId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  return parseApiJson<ShotPromptRecord>(resp);
}

export async function optimizePromptAndMatch(params: {
  readonly rawPrompt: string;
  readonly shotMode: ShotMode;
  readonly durationS: number;
  readonly performanceSubtype: PerformanceSubtype;
  readonly lyricText: string;
  readonly candidateAssetIds: readonly string[];
  readonly shotPromptId?: string | null;
}): Promise<PromptOptimizeResult> {
  const resp = await fetch("/api/ai/prompts/optimize", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      raw_prompt: params.rawPrompt,
      shot_mode: params.shotMode,
      target_purpose: "both",
      duration_s: params.durationS,
      mv_category: "performance",
      performance_subtype: params.performanceSubtype,
      lyric_text: params.lyricText,
      candidate_asset_ids: params.candidateAssetIds,
      shot_prompt_id: params.shotPromptId ?? null,
    }),
  });
  return parseApiJson<PromptOptimizeResult>(resp);
}

export async function generateImageAsset(params: {
  readonly prompt: string;
  readonly aspectRatio: string;
  readonly referenceAssetIds: readonly string[];
  readonly title?: string;
  readonly role: AssetRole;
  readonly trackId?: string | null;
  readonly shotId?: string | null;
  readonly shotPromptId?: string | null;
  readonly bindSlot: "none" | "first_frame" | "last_frame";
}): Promise<ImageGenerateApiResponse> {
  const resp = await fetch("/api/ai/images/generate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      prompt: params.prompt,
      aspect_ratio: params.aspectRatio,
      reference_asset_ids: params.referenceAssetIds,
      title: params.title ?? null,
      role: params.role,
      track_id: params.trackId ?? null,
      shot_id: params.shotId ?? null,
      shot_prompt_id: params.shotPromptId ?? null,
      bind_slot: params.bindSlot,
    }),
  });
  return parseApiJson<ImageGenerateApiResponse>(resp);
}

export async function submitVideoGeneration(params: {
  readonly videoEngine?: VideoEngine;
  readonly trackId?: string | null;
  readonly shotId?: string | null;
  readonly shotPromptId?: string | null;
  readonly mode: ShotMode;
  readonly prompt: string;
  readonly durationS: number;
  readonly resolution: string;
  readonly aspectRatio: string;
  readonly trimTailFrames?: number | null;
  readonly firstFrameAssetId?: string | null;
  readonly lastFrameAssetId?: string | null;
  readonly referenceAssetIds: readonly string[];
  readonly autoSliceTrackAudio: boolean;
}): Promise<VideoGenerateApiResponse> {
  const resp = await fetch("/api/ai/videos/generate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      video_engine: params.videoEngine ?? "minimax_h3_relay",
      track_id: params.trackId ?? null,
      shot_id: params.shotId ?? null,
      shot_prompt_id: params.shotPromptId ?? null,
      mode: params.mode,
      prompt: params.prompt,
      duration_s: params.durationS,
      resolution: params.resolution,
      aspect_ratio: params.aspectRatio,
      trim_tail_frames: params.trimTailFrames ?? null,
      first_frame_asset_id: params.firstFrameAssetId ?? null,
      last_frame_asset_id: params.lastFrameAssetId ?? null,
      reference_asset_ids: params.referenceAssetIds,
      auto_slice_track_audio: params.autoSliceTrackAudio,
    }),
  });
  return parseApiJson<VideoGenerateApiResponse>(resp);
}

export async function pollVideoJob(jobId: string): Promise<VideoGenerateApiResponse> {
  const resp = await fetch(`/api/ai/videos/jobs/${encodeURIComponent(jobId)}/poll`, {
    method: "POST",
  });
  return parseApiJson<VideoGenerateApiResponse>(resp);
}

export async function fetchJobs(trackId?: string | null): Promise<readonly GenerationJobRecord[]> {
  const url = trackId
    ? `/api/ai/jobs?track_id=${encodeURIComponent(trackId)}`
    : "/api/ai/jobs";
  const resp = await fetch(url);
  return parseApiJson<readonly GenerationJobRecord[]>(resp);
}

export async function createBatchQueue(
  payload: BatchQueueCreateRequest
): Promise<BatchQueueRecord> {
  const resp = await fetch("/api/ai/queues", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseApiJson<BatchQueueRecord>(resp);
}

export async function fetchBatchQueues(params?: {
  readonly trackId?: string | null;
  readonly scriptId?: string | null;
}): Promise<readonly BatchQueueRecord[]> {
  const search = new URLSearchParams();
  if (params?.trackId) {
    search.set("track_id", params.trackId);
  }
  if (params?.scriptId) {
    search.set("script_id", params.scriptId);
  }
  const qs = search.toString();
  const resp = await fetch(qs ? `/api/ai/queues?${qs}` : "/api/ai/queues");
  return parseApiJson<readonly BatchQueueRecord[]>(resp);
}

export async function pauseBatchQueue(queueId: string): Promise<BatchQueueRecord> {
  const resp = await fetch(`/api/ai/queues/${encodeURIComponent(queueId)}/pause`, {
    method: "POST",
  });
  return parseApiJson<BatchQueueRecord>(resp);
}

export async function resumeBatchQueue(queueId: string): Promise<BatchQueueRecord> {
  const resp = await fetch(`/api/ai/queues/${encodeURIComponent(queueId)}/resume`, {
    method: "POST",
  });
  return parseApiJson<BatchQueueRecord>(resp);
}

export async function cancelBatchQueue(queueId: string): Promise<BatchQueueRecord> {
  const resp = await fetch(`/api/ai/queues/${encodeURIComponent(queueId)}/cancel`, {
    method: "POST",
  });
  return parseApiJson<BatchQueueRecord>(resp);
}

export async function retryFailedBatchQueue(queueId: string): Promise<BatchQueueRecord> {
  const resp = await fetch(`/api/ai/queues/${encodeURIComponent(queueId)}/retry-failed`, {
    method: "POST",
  });
  return parseApiJson<BatchQueueRecord>(resp);
}

export async function fetchMvAssemblyReadiness(
  scriptId: string,
  outputResolution: OutputResolutionPreset = "native"
): Promise<MvAssemblyReadiness> {
  const search = new URLSearchParams({
    script_id: scriptId,
    output_resolution: outputResolution,
  });
  const resp = await fetch(`/api/ai/mv/readiness?${search.toString()}`);
  return parseApiJson<MvAssemblyReadiness>(resp);
}

export async function assembleFullMv(
  payload: MvAssembleRequest
): Promise<MvAssembleResponse> {
  const resp = await fetch("/api/ai/mv/assemble", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseApiJson<MvAssembleResponse>(resp);
}

export async function fetchMvExports(
  trackId?: string | null
): Promise<readonly MediaAssetRecord[]> {
  const url = trackId
    ? `/api/ai/mv/exports?track_id=${encodeURIComponent(trackId)}`
    : "/api/ai/mv/exports";
  const resp = await fetch(url);
  return parseApiJson<readonly MediaAssetRecord[]>(resp);
}

export async function fetchSubtitlePresets(): Promise<readonly SubtitlePresetSpec[]> {
  const resp = await fetch("/api/subtitles/presets");
  return parseApiJson<readonly SubtitlePresetSpec[]>(resp);
}

export async function fetchSubtitleFonts(): Promise<readonly FontRecord[]> {
  const resp = await fetch("/api/subtitles/fonts");
  return parseApiJson<readonly FontRecord[]>(resp);
}

export async function uploadCustomSubtitleFont(
  file: File,
  displayName?: string
): Promise<FontRecord> {
  const form = new FormData();
  form.append("file", file);
  if (displayName && displayName.trim()) {
    form.append("display_name", displayName.trim());
  }
  const resp = await fetch("/api/subtitles/fonts/upload", {
    method: "POST",
    body: form,
  });
  return parseApiJson<FontRecord>(resp);
}

export function buildSubtitleExportUrl(params: {
  readonly trackId: string;
  readonly format: SubtitleExportFormat;
  readonly includeTranslation: boolean;
  readonly preset: SubtitlePresetId;
  readonly fontId: string;
  readonly position: SubtitlePosition;
  readonly offsetMs: number;
  readonly width: number;
  readonly height: number;
}): string {
  const search = new URLSearchParams({
    format: params.format,
    include_translation: String(params.includeTranslation),
    preset: params.preset,
    font_id: params.fontId,
    position: params.position,
    offset_ms: String(params.offsetMs),
    width: String(params.width),
    height: String(params.height),
  });
  return `/api/subtitles/tracks/${encodeURIComponent(params.trackId)}/export?${search.toString()}`;
}

export async function updateTrackLyrics(
  trackId: string,
  lines: readonly LyricLinePatch[]
): Promise<AudioTimeline> {
  const resp = await fetch(`/api/subtitles/tracks/${encodeURIComponent(trackId)}/lyrics`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lines }),
  });
  return parseApiJson<AudioTimeline>(resp);
}

export async function translateTrackLyrics(
  trackId: string,
  payload: LyricTranslateRequest
): Promise<LyricTranslateResponse> {
  const resp = await fetch(`/api/subtitles/tracks/${encodeURIComponent(trackId)}/translate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseApiJson<LyricTranslateResponse>(resp);
}

export async function fetchTrackOverlays(
  trackId: string
): Promise<readonly SubtitleOverlayRecord[]> {
  const resp = await fetch(`/api/subtitles/tracks/${encodeURIComponent(trackId)}/overlays`);
  return parseApiJson<readonly SubtitleOverlayRecord[]>(resp);
}

export async function uploadTrackOverlay(params: {
  readonly trackId: string;
  readonly file: File;
  readonly title?: string;
  readonly kind?: ExternalOverlayKind;
  readonly fpsHint?: number;
}): Promise<SubtitleOverlayRecord> {
  const form = new FormData();
  form.append("file", params.file);
  if (params.title) {
    form.append("title", params.title);
  }
  if (params.kind) {
    form.append("kind", params.kind);
  }
  if (params.fpsHint !== undefined) {
    form.append("fps_hint", String(params.fpsHint));
  }
  const resp = await fetch(
    `/api/subtitles/tracks/${encodeURIComponent(params.trackId)}/overlays/upload`,
    {
      method: "POST",
      body: form,
    }
  );
  return parseApiJson<SubtitleOverlayRecord>(resp);
}

export async function deleteTrackOverlay(
  trackId: string,
  overlayId: string
): Promise<void> {
  const resp = await fetch(
    `/api/subtitles/tracks/${encodeURIComponent(trackId)}/overlays/${encodeURIComponent(overlayId)}`,
    { method: "DELETE" }
  );
  await parseApiJson<{ readonly deleted: boolean }>(resp);
}

export async function downloadPostprodBundle(payload: MvAssembleRequest): Promise<Blob> {
  const resp = await fetch("/api/ai/mv/bundle", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) {
    const text = await resp.text();
    throw new Error(text || `导出后期工程包失败 (${resp.status})`);
  }
  return resp.blob();
}
