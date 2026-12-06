/**
 * Stage 1-3 音频预处理、时间轴提取与 H3 分镜规划 HTTP API 客户端。
 *
 * 核心功能与职责：
 * - 封装 `/api/health`、`/api/tracks` 及曲目状态与标准/分轨音频流 URL 构造
 * - 封装音频上传预处理、时间戳提取与 `17n+5` 分镜规划请求
 *
 * 关联功能文档：
 * - features/01-audio-preprocess.md
 * - features/02-timeline-and-lyric-alignment.md
 * - features/03-h3-storyboard-planner.md
 */

import type {
  AudioTimeline,
  ExtractorPreset,
  HealthResponse,
  PlannerConfig,
  PreprocessResult,
  StoryboardPlan,
  TrackStateResponse,
  TrackSummary,
} from "../types/audio";

async function parseJsonResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const errBody: unknown = await response.json();
      if (
        typeof errBody === "object" &&
        errBody !== null &&
        "detail" in errBody &&
        typeof (errBody as { detail: unknown }).detail === "string"
      ) {
        detail = (errBody as { detail: string }).detail;
      }
    } catch {
      // Fallback to HTTP status text when error body is not JSON.
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

export async function fetchHealth(): Promise<HealthResponse> {
  const resp = await fetch("/api/health");
  return parseJsonResponse<HealthResponse>(resp);
}

export async function fetchTracks(): Promise<readonly TrackSummary[]> {
  const resp = await fetch("/api/audio/tracks");
  return parseJsonResponse<readonly TrackSummary[]>(resp);
}

export async function fetchTrackState(trackId: string): Promise<TrackStateResponse> {
  const resp = await fetch(`/api/audio/tracks/${encodeURIComponent(trackId)}/state`);
  return parseJsonResponse<TrackStateResponse>(resp);
}

export function getTrackMediaUrl(trackId: string): string {
  return `/api/audio/tracks/${encodeURIComponent(trackId)}/media`;
}

export function getTrackStemUrl(trackId: string, stem: "vocals" | "instrumental"): string {
  return `/api/audio/tracks/${encodeURIComponent(trackId)}/stems/${encodeURIComponent(stem)}`;
}

export async function uploadAndPreprocessAudio(params: {
  readonly file: File;
  readonly targetCbrBitrateKbps: number;
  readonly allowVideoContainer: boolean;
}): Promise<PreprocessResult> {
  const form = new FormData();
  form.append("file", params.file);
  form.append("target_cbr_bitrate_kbps", String(params.targetCbrBitrateKbps));
  form.append("allow_video_container", String(params.allowVideoContainer));

  const resp = await fetch("/api/audio/preprocess", {
    method: "POST",
    body: form,
  });
  return parseJsonResponse<PreprocessResult>(resp);
}

export async function extractTimeline(params: {
  readonly trackId: string;
  readonly preset: ExtractorPreset;
  readonly lyricsText: string;
  readonly lyricsFile: File | null;
  readonly forceRemoteRefresh?: boolean;
  readonly shortGapThresholdMs: number;
  readonly interludeThresholdMs: number;
}): Promise<AudioTimeline> {
  const form = new FormData();
  form.append("track_id", params.trackId);
  form.append("preset", params.preset);
  form.append("force_remote_refresh", String(Boolean(params.forceRemoteRefresh)));
  form.append("short_gap_threshold_ms", String(params.shortGapThresholdMs));
  form.append("interlude_threshold_ms", String(params.interludeThresholdMs));
  if (params.lyricsFile !== null) {
    form.append("lyrics_file", params.lyricsFile);
  } else if (params.lyricsText.trim().length > 0) {
    form.append("lyrics_text", params.lyricsText);
  }

  const resp = await fetch("/api/audio/extract", {
    method: "POST",
    body: form,
  });
  return parseJsonResponse<AudioTimeline>(resp);
}

export async function generateStoryboard(params: {
  readonly trackId: string;
  readonly config: PlannerConfig;
}): Promise<StoryboardPlan> {
  const resp = await fetch("/api/audio/plan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      track_id: params.trackId,
      config: params.config,
    }),
  });
  return parseJsonResponse<StoryboardPlan>(resp);
}
