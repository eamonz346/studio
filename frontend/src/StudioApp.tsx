/**
 * Studio 音乐 MV 七阶段制作工作台主应用组件。
 *
 * 核心功能与职责：
 * - 统筹曲目切换、全局健康/供应商就绪态、音频试听及 Stage 1-7 跨阶段状态流转
 * - 基于 MUI AppBar、Stepper 与 Tabs 编排并渲染各阶段子面板与全局配置弹窗
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import { useCallback, useEffect, useRef, useState, type ReactElement } from "react";
import MusicVideoIcon from "@mui/icons-material/MusicVideo";
import SettingsIcon from "@mui/icons-material/Settings";
import {
  AppBar,
  Box,
  Button,
  Container,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Step,
  StepLabel,
  Stepper,
  Tab,
  Tabs,
  Toolbar,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import {
  extractTimeline,
  fetchHealth,
  fetchTracks,
  fetchTrackState,
  generateStoryboard,
  getTrackMediaUrl,
  getTrackStemUrl,
  uploadAndPreprocessAudio,
} from "./api/audioApi";
import {
  addTagAlias,
  assembleFullMv,
  cancelBatchQueue,
  createBatchQueue,
  createTag,
  deleteAssetById,
  fetchAssets,
  fetchBatchQueues,
  fetchJobs,
  fetchMvAssemblyReadiness,
  fetchMvCategories,
  fetchMvExports,
  fetchProvidersConfig,
  fetchProvidersStatus,
  fetchScripts,
  fetchTags,
  generateImageAsset,
  generatePerformanceScriptStream,
  importAssetFile,
  optimizePromptAndMatch,
  pauseBatchQueue,
  pollVideoJob,
  resumeBatchQueue,
  retryFailedBatchQueue,
  runProviderSmokeTest,
  saveProvidersConfig,
  submitVideoGeneration,
  updateShotPrompt,
} from "./api/studioApi";
import { ProviderConfigDialog } from "./components/shared/ProviderConfigDialog";
import { StatusChip } from "./components/shared/StatusChip";
import { AssetLibraryPanel } from "./components/stages/AssetLibraryPanel";
import { GenerationStudioPanel } from "./components/stages/GenerationStudioPanel";
import { MvExportPanel } from "./components/stages/MvExportPanel";
import { PreprocessPanel } from "./components/stages/PreprocessPanel";
import { ScriptPromptPanel } from "./components/stages/ScriptPromptPanel";
import { StoryboardPlanPanel } from "./components/stages/StoryboardPlanPanel";
import { TimelineExtractPanel } from "./components/stages/TimelineExtractPanel";
import { useAudioPlayback } from "./hooks/useAudioPlayback";
import type {
  AudioPreviewSource,
  AudioTimeline,
  ExtractorPreset,
  HealthResponse,
  PlannerConfig,
  PreprocessResult,
  ShotMode,
  StoryboardPlan,
  TrackSummary,
} from "./types/audio";
import type {
  AssetRole,
  BatchQueueCreateRequest,
  BatchQueueRecord,
  GenerationJobRecord,
  MediaAssetRecord,
  MvAssembleRequest,
  MvAssemblyReadiness,
  MvCategory,
  MvCategorySpec,
  MvScriptRecord,
  OutputResolutionPreset,
  PerformanceSubtype,
  ProvidersConfigPublicResponse,
  ProvidersConfigUpdateRequest,
  ProvidersStatusResponse,
  ScriptStreamEvent,
  ScriptStreamLogEntry,
  ScriptStreamState,
  ShotPromptRecord,
  TagCategory,
  TagRecord,
  VideoEngine,
} from "./types/studio";

const STAGE_LABELS = [
  "1. 音频预处理",
  "2. 时间戳提取",
  "3. H3 分镜规划",
  "4. 素材与标签库",
  "5. 表演类剧本与提示词",
  "6. AI 出图与视频",
  "7. 完整 MV 合成与导出",
] as const;

const MAX_STREAM_DISPLAY_CHARS = 16000;

const INITIAL_SCRIPT_STREAM_STATE: ScriptStreamState = {
  status: "idle",
  jobId: null,
  model: "",
  mode: "single",
  stage: null,
  stageLabel: "",
  stepIndex: 0,
  totalSteps: 0,
  batchIndex: 0,
  totalBatches: 0,
  completedShots: 0,
  totalShots: 0,
  activeChannel: "content",
  contentText: "",
  reasoningText: "",
  visualBible: null,
  scriptSummary: null,
  previewShots: [],
  logs: [],
  startedAtMs: null,
  finishedAtMs: null,
};

function appendBoundedStreamText(current: string, addition: string): string {
  const combined = current + addition;
  if (combined.length <= MAX_STREAM_DISPLAY_CHARS) {
    return combined;
  }
  return `...(较早输出已省略)...\n${combined.slice(-MAX_STREAM_DISPLAY_CHARS)}`;
}

function appendStreamLog(
  logs: readonly ScriptStreamLogEntry[],
  text: string,
  severity: ScriptStreamLogEntry["severity"]
): readonly ScriptStreamLogEntry[] {
  const nextEntry: ScriptStreamLogEntry = {
    id: `${logs.length}-${text}`,
    text,
    severity,
  };
  return [...logs, nextEntry].slice(-20);
}

function reduceScriptStreamEvent(
  prev: ScriptStreamState,
  evt: ScriptStreamEvent
): ScriptStreamState {
  switch (evt.type) {
    case "started":
      return {
        ...prev,
        status: "streaming",
        jobId: evt.job_id,
        model: evt.model,
        mode: evt.mode,
        totalShots: evt.total_shots,
        totalBatches: evt.total_batches,
        stageLabel:
          evt.mode === "chunked"
            ? `已启动分段编剧（共 ${evt.total_shots} 镜，分 ${evt.total_batches} 批）...`
            : `已启动流式编剧（共 ${evt.total_shots} 镜）...`,
        logs: appendStreamLog(
          prev.logs,
          `启动任务 ${evt.job_id} (${evt.mode === "chunked" ? `${evt.total_batches} 批` : "单次"})`,
          "info"
        ),
      };
    case "stage": {
      const separator = `\n--- [${evt.label}] ---\n`;
      const shouldSeparateContent = prev.contentText.length > 0 && evt.stage !== "saving";
      const shouldSeparateReasoning = prev.reasoningText.length > 0 && evt.stage !== "saving";
      return {
        ...prev,
        stage: evt.stage,
        stageLabel: evt.label,
        stepIndex: evt.step_index,
        totalSteps: evt.total_steps,
        batchIndex: evt.batch_index,
        totalBatches: evt.total_batches,
        contentText: shouldSeparateContent
          ? appendBoundedStreamText(prev.contentText, separator)
          : prev.contentText,
        reasoningText: shouldSeparateReasoning
          ? appendBoundedStreamText(prev.reasoningText, separator)
          : prev.reasoningText,
        logs: appendStreamLog(prev.logs, evt.label, "info"),
      };
    }
    case "delta":
      if (evt.channel === "reasoning") {
        return {
          ...prev,
          activeChannel: "reasoning",
          reasoningText: appendBoundedStreamText(prev.reasoningText, evt.text),
        };
      }
      return {
        ...prev,
        activeChannel: "content",
        contentText: appendBoundedStreamText(prev.contentText, evt.text),
      };
    case "retry":
      return {
        ...prev,
        logs: appendStreamLog(
          prev.logs,
          `第 ${evt.attempt}/${evt.max_attempts} 次重试：${evt.reason}`,
          "warning"
        ),
      };
    case "visual_bible":
      return {
        ...prev,
        model: evt.model || prev.model,
        visualBible: evt.visual_bible,
        scriptSummary: evt.script_summary,
        logs: appendStreamLog(prev.logs, "视觉圣经 (Visual Bible) 已生成", "success"),
      };
    case "shots_batch": {
      const existingIds = new Set(prev.previewShots.map((s) => s.shot_id));
      const merged = [
        ...prev.previewShots,
        ...evt.shots.filter((s) => !existingIds.has(s.shot_id)),
      ];
      return {
        ...prev,
        completedShots: evt.completed_shots,
        totalShots: evt.total_shots,
        previewShots: merged,
        logs: appendStreamLog(
          prev.logs,
          `批次 ${evt.batch_index}/${evt.total_batches} 完成（${evt.completed_shots}/${evt.total_shots} 镜）`,
          "success"
        ),
      };
    }
    case "completed":
      return {
        ...prev,
        status: "completed",
        completedShots: evt.script.shots.length,
        totalShots: evt.script.shots.length,
        stageLabel: `剧本生成完成（共 ${evt.script.shots.length} 镜）`,
        finishedAtMs: Date.now(),
        logs: appendStreamLog(prev.logs, `剧本 ${evt.script.script_id} 已保存`, "success"),
      };
    case "error":
      return {
        ...prev,
        status: "error",
        stageLabel: evt.message || "流式生成失败",
        finishedAtMs: Date.now(),
        logs: appendStreamLog(prev.logs, `失败：${evt.message}`, "error"),
      };
  }
}

/** Root MUI application for the 6-stage Music MV AIGC workbench. */
export function StudioApp(): ReactElement {
  const [activeStage, setActiveStage] = useState<number>(0);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [tracks, setTracks] = useState<readonly TrackSummary[]>([]);
  const [activeTrackId, setActiveTrackId] = useState<string | null>(null);

  const [preprocessResult, setPreprocessResult] = useState<PreprocessResult | null>(null);
  const [timeline, setTimeline] = useState<AudioTimeline | null>(null);
  const [storyboard, setStoryboard] = useState<StoryboardPlan | null>(null);
  const [savedLyricsFilename, setSavedLyricsFilename] = useState<string | null>(null);
  const [hasVocalsStem, setHasVocalsStem] = useState<boolean>(false);
  const [hasInstrumentalStem, setHasInstrumentalStem] = useState<boolean>(false);
  const [audioPreviewSource, setAudioPreviewSource] = useState<AudioPreviewSource>("mix");

  const [assets, setAssets] = useState<readonly MediaAssetRecord[]>([]);
  const [tags, setTags] = useState<readonly TagRecord[]>([]);
  const [providersStatus, setProvidersStatus] = useState<ProvidersStatusResponse | null>(null);
  const [providersConfig, setProvidersConfig] = useState<ProvidersConfigPublicResponse | null>(null);
  const [configDialogOpen, setConfigDialogOpen] = useState<boolean>(false);
  const [loadingConfig, setLoadingConfig] = useState<boolean>(false);
  const [savingConfig, setSavingConfig] = useState<boolean>(false);
  const [configError, setConfigError] = useState<string | null>(null);
  const [configSuccess, setConfigSuccess] = useState<string | null>(null);
  const [categories, setCategories] = useState<readonly MvCategorySpec[]>([]);
  const [scripts, setScripts] = useState<readonly MvScriptRecord[]>([]);
  const [activeScript, setActiveScript] = useState<MvScriptRecord | null>(null);
  const [selectedShotPromptId, setSelectedShotPromptId] = useState<string | null>(null);
  const [jobs, setJobs] = useState<readonly GenerationJobRecord[]>([]);
  const [batchQueues, setBatchQueues] = useState<readonly BatchQueueRecord[]>([]);
  const [activeQueueId, setActiveQueueId] = useState<string | null>(null);
  const [mvReadiness, setMvReadiness] = useState<MvAssemblyReadiness | null>(null);
  const [mvExports, setMvExports] = useState<readonly MediaAssetRecord[]>([]);
  const [assemblingMv, setAssemblingMv] = useState<boolean>(false);

  const [loadingStage, setLoadingStage] = useState<number | null>(null);
  const [stageError, setStageError] = useState<string | null>(null);
  const [scriptStreamState, setScriptStreamState] = useState<ScriptStreamState>(
    INITIAL_SCRIPT_STREAM_STATE
  );
  const scriptAbortRef = useRef<AbortController | null>(null);
  const lastQueueDoneCountRef = useRef<number>(0);

  const mediaUrl =
    preprocessResult?.accepted && activeTrackId ? getTrackMediaUrl(activeTrackId) : null;
  const activePreviewUrl =
    preprocessResult?.accepted && activeTrackId
      ? audioPreviewSource === "vocals" && hasVocalsStem
        ? getTrackStemUrl(activeTrackId, "vocals")
        : audioPreviewSource === "instrumental" && hasInstrumentalStem
          ? getTrackStemUrl(activeTrackId, "instrumental")
          : mediaUrl
      : null;
  const playback = useAudioPlayback(activePreviewUrl);

  const refreshTracks = useCallback(async (): Promise<void> => {
    try {
      const list = await fetchTracks();
      setTracks(list);
    } catch {
      // Ignore transient list errors on initial mount.
    }
  }, []);

  const refreshLibrary = useCallback(async (): Promise<void> => {
    const [assetList, tagList] = await Promise.all([fetchAssets(), fetchTags()]);
    setAssets(assetList);
    setTags(tagList);
  }, []);

  const refreshJobs = useCallback(async (trackId?: string | null): Promise<void> => {
    const list = await fetchJobs(trackId);
    setJobs(list);
  }, []);

  const refreshQueues = useCallback(async (trackId?: string | null): Promise<readonly BatchQueueRecord[]> => {
    const list = await fetchBatchQueues({ trackId: trackId ?? undefined });
    setBatchQueues(list);
    setActiveQueueId((prev) => {
      if (prev && list.some((q) => q.queue_id === prev)) {
        return prev;
      }
      return list[0]?.queue_id ?? null;
    });
    return list;
  }, []);

  const refreshMvExports = useCallback(async (trackId?: string | null): Promise<void> => {
    const list = await fetchMvExports(trackId);
    setMvExports(list);
  }, []);

  const refreshMvReadiness = useCallback(
    async (
      scriptId?: string | null,
      outputResolution: OutputResolutionPreset = "native"
    ): Promise<void> => {
      const targetScriptId = scriptId ?? activeScript?.script_id ?? null;
      if (!targetScriptId) {
        setMvReadiness(null);
        return;
      }
      const readiness = await fetchMvAssemblyReadiness(targetScriptId, outputResolution);
      setMvReadiness(readiness);
    },
    [activeScript?.script_id]
  );

  useEffect(() => {
    let active = true;
    void Promise.all([
      fetchHealth().catch(() => null),
      fetchTracks().catch(() => [] as readonly TrackSummary[]),
      fetchAssets().catch(() => [] as readonly MediaAssetRecord[]),
      fetchTags().catch(() => [] as readonly TagRecord[]),
      fetchProvidersStatus().catch(() => null),
      fetchProvidersConfig().catch(() => null),
      fetchMvCategories().catch(() => [] as readonly MvCategorySpec[]),
      fetchJobs().catch(() => [] as readonly GenerationJobRecord[]),
      fetchBatchQueues().catch(() => [] as readonly BatchQueueRecord[]),
      fetchMvExports().catch(() => [] as readonly MediaAssetRecord[]),
    ]).then(([h, tr, as, tg, ps, pc, cats, jb, bq, exportsList]) => {
      if (!active) {
        return;
      }
      if (h) {
        setHealth(h);
      }
      setTracks(tr);
      setAssets(as);
      setTags(tg);
      if (ps) {
        setProvidersStatus(ps);
      }
      if (pc) {
        setProvidersConfig(pc);
      }
      setCategories(cats);
      setJobs(jb);
      setBatchQueues(bq);
      setActiveQueueId(bq[0]?.queue_id ?? null);
      setMvExports(exportsList);
    });
    return () => {
      active = false;
      scriptAbortRef.current?.abort();
    };
  }, []);

  const hasActiveBatchQueue = batchQueues.some(
    (q) => q.status === "running" || q.status === "pending" || q.running_count > 0
  );

  useEffect(() => {
    if (!hasActiveBatchQueue) {
      return undefined;
    }
    const timerId = window.setInterval(() => {
      void fetchBatchQueues({ trackId: activeTrackId ?? undefined })
        .then(async (list) => {
          setBatchQueues(list);
          setActiveQueueId((prev) =>
            prev && list.some((q) => q.queue_id === prev) ? prev : (list[0]?.queue_id ?? null)
          );
          const doneSum = list.reduce(
            (acc, q) => acc + q.completed_count + q.failed_count + q.cancelled_count,
            0
          );
          if (doneSum !== lastQueueDoneCountRef.current) {
            lastQueueDoneCountRef.current = doneSum;
            await Promise.all([
              refreshLibrary().catch(() => undefined),
              refreshJobs(activeTrackId).catch(() => undefined),
              refreshMvExports(activeTrackId).catch(() => undefined),
              activeTrackId
                ? fetchScripts(activeTrackId)
                    .then((trackScripts) => {
                      setScripts(trackScripts);
                      setActiveScript((prev) => {
                        if (!prev) {
                          return trackScripts[0] ?? null;
                        }
                        return (
                          trackScripts.find((s) => s.script_id === prev.script_id) ??
                          trackScripts[0] ??
                          null
                        );
                      });
                    })
                    .catch(() => undefined)
                : Promise.resolve(),
            ]);
          }
        })
        .catch(() => undefined);
    }, 2500);
    return () => {
      window.clearInterval(timerId);
    };
  }, [hasActiveBatchQueue, activeTrackId, refreshJobs, refreshLibrary, refreshMvExports]);

  useEffect(() => {
    const scriptId = activeScript?.script_id ?? null;
    if (!scriptId) {
      return undefined;
    }
    let active = true;
    void fetchMvAssemblyReadiness(scriptId, "native")
      .then((res) => {
        if (active) {
          setMvReadiness(res);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [activeScript?.script_id, activeStage]);

  const handleSelectTrack = (event: SelectChangeEvent<string>): void => {
    const trackId = event.target.value;
    if (!trackId) {
      return;
    }
    scriptAbortRef.current?.abort();
    scriptAbortRef.current = null;
    setScriptStreamState(INITIAL_SCRIPT_STREAM_STATE);
    setStageError(null);
    void Promise.all([
      fetchTrackState(trackId),
      fetchScripts(trackId),
      fetchJobs(trackId),
      fetchBatchQueues({ trackId }),
      fetchMvExports(trackId),
    ]).then(
      ([state, trackScripts, trackJobs, trackQueues, trackExports]) => {
        setActiveTrackId(state.track_id);
        setPreprocessResult(state.preprocess);
        setTimeline(state.timeline);
        setStoryboard(state.storyboard);
        setSavedLyricsFilename(state.saved_lyrics_filename);
        setHasVocalsStem(Boolean(state.has_vocals));
        setHasInstrumentalStem(Boolean(state.has_instrumental));
        setAudioPreviewSource("mix");
        setScripts(trackScripts);
        setActiveScript(trackScripts[0] ?? null);
        setJobs(trackJobs);
        setBatchQueues(trackQueues);
        setActiveQueueId(trackQueues[0]?.queue_id ?? null);
        setMvExports(trackExports);
        setMvReadiness(null);
      },
      (err: unknown) => {
        setStageError(err instanceof Error ? err.message : "加载音轨状态失败");
      }
    );
  };

  const handlePreprocessSubmit = async (params: {
    readonly file: File;
    readonly bitrateKbps: number;
    readonly allowVideoContainer: boolean;
  }): Promise<void> => {
    setStageError(null);
    setLoadingStage(1);
    try {
      const res = await uploadAndPreprocessAudio({
        file: params.file,
        targetCbrBitrateKbps: params.bitrateKbps,
        allowVideoContainer: params.allowVideoContainer,
      });
      setPreprocessResult(res);
      if (res.accepted && res.audio) {
        setActiveTrackId(res.audio.track_id);
        setTimeline(null);
        setStoryboard(null);
        setSavedLyricsFilename(null);
        setHasVocalsStem(false);
        setHasInstrumentalStem(false);
        setAudioPreviewSource("mix");
        setScripts([]);
        setActiveScript(null);
        await refreshTracks();
      } else {
        setActiveTrackId(null);
        setTimeline(null);
        setStoryboard(null);
        setSavedLyricsFilename(null);
        setHasVocalsStem(false);
        setHasInstrumentalStem(false);
        setAudioPreviewSource("mix");
      }
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "预处理请求失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handleExtractSubmit = async (params: {
    readonly trackId: string;
    readonly preset: ExtractorPreset;
    readonly lyricsText: string;
    readonly lyricsFile: File | null;
    readonly forceRemoteRefresh?: boolean;
    readonly shortGapThresholdMs: number;
    readonly interludeThresholdMs: number;
  }): Promise<void> => {
    setStageError(null);
    setLoadingStage(2);
    try {
      const tl = await extractTimeline(params);
      setTimeline(tl);
      setStoryboard(null);
      const state = await fetchTrackState(params.trackId);
      setSavedLyricsFilename(state.saved_lyrics_filename);
      setHasVocalsStem(Boolean(state.has_vocals));
      setHasInstrumentalStem(Boolean(state.has_instrumental));
      await refreshTracks();
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "时间戳提取失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handlePlanSubmit = async (params: {
    readonly trackId: string;
    readonly config: PlannerConfig;
  }): Promise<void> => {
    setStageError(null);
    setLoadingStage(3);
    try {
      const plan = await generateStoryboard(params);
      setStoryboard(plan);
      await refreshTracks();
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "生成分镜方案失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handleImportAsset = async (params: {
    readonly file: File;
    readonly title: string;
    readonly description: string;
    readonly role: AssetRole;
    readonly tagNames: readonly string[];
  }): Promise<void> => {
    setStageError(null);
    setLoadingStage(4);
    try {
      await importAssetFile(params);
      await refreshLibrary();
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "导入媒体资产失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handleDeleteAsset = async (assetId: string): Promise<void> => {
    setStageError(null);
    setLoadingStage(4);
    try {
      await deleteAssetById(assetId);
      await refreshLibrary();
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "删除资产失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handleCreateTag = async (params: {
    readonly canonicalName: string;
    readonly category: TagCategory;
    readonly description: string;
    readonly aliases: readonly string[];
  }): Promise<void> => {
    setStageError(null);
    setLoadingStage(4);
    try {
      await createTag(params);
      await refreshLibrary();
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "创建标签失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handleAddAlias = async (tagId: string, aliasName: string): Promise<void> => {
    setStageError(null);
    setLoadingStage(4);
    try {
      await addTagAlias(tagId, aliasName);
      await refreshLibrary();
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "追加同义词失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handleGenerateScript = async (params: {
    readonly trackId: string;
    readonly mvCategory: MvCategory;
    readonly performanceSubtype: PerformanceSubtype;
    readonly creativeBrief: string;
    readonly preferredAssetIds: readonly string[];
    readonly aspectRatio: string;
  }): Promise<void> => {
    scriptAbortRef.current?.abort();
    const controller = new AbortController();
    scriptAbortRef.current = controller;

    setStageError(null);
    setLoadingStage(5);
    setScriptStreamState({
      ...INITIAL_SCRIPT_STREAM_STATE,
      status: "streaming",
      stageLabel: "正在连接 MiniMax M4 流式编剧服务...",
      startedAtMs: Date.now(),
    });

    try {
      const res = await generatePerformanceScriptStream(params, {
        signal: controller.signal,
        onEvent: (evt) => {
          setScriptStreamState((prev) => reduceScriptStreamEvent(prev, evt));
        },
      });
      setActiveScript(res.script);
      const list = await fetchScripts(params.trackId);
      setScripts(list);
      await refreshJobs(params.trackId);
    } catch (err: unknown) {
      if (err instanceof DOMException && err.name === "AbortError") {
        setScriptStreamState((prev) => ({
          ...prev,
          status: "cancelled",
          stageLabel: "已停止生成",
          finishedAtMs: Date.now(),
          logs: appendStreamLog(prev.logs, "用户已取消剧本生成", "warning"),
        }));
        await refreshJobs(params.trackId).catch(() => undefined);
      } else {
        const message = err instanceof Error ? err.message : "MiniMax M4 剧本生成失败";
        setStageError(message);
        setScriptStreamState((prev) => ({
          ...prev,
          status: "error",
          stageLabel: message,
          finishedAtMs: Date.now(),
          logs: appendStreamLog(prev.logs, `失败：${message}`, "error"),
        }));
        await refreshJobs(params.trackId).catch(() => undefined);
      }
    } finally {
      if (scriptAbortRef.current === controller) {
        scriptAbortRef.current = null;
      }
      setLoadingStage(null);
    }
  };

  const handleCancelGenerateScript = (): void => {
    scriptAbortRef.current?.abort();
  };

  const handleDismissStreamStatus = (): void => {
    setScriptStreamState(INITIAL_SCRIPT_STREAM_STATE);
  };

  const handleSaveShotPrompt = async (
    shotPromptId: string,
    patch: {
      readonly image_prompt_first: string;
      readonly image_prompt_last: string;
      readonly video_prompt_compiled: string;
    }
  ): Promise<void> => {
    setStageError(null);
    setLoadingStage(5);
    try {
      const updated = await updateShotPrompt(shotPromptId, patch);
      if (activeScript) {
        const nextScript: MvScriptRecord = {
          ...activeScript,
          shots: activeScript.shots.map((s) =>
            s.shot_prompt_id === updated.shot_prompt_id ? updated : s
          ),
        };
        setActiveScript(nextScript);
      }
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "保存分镜提示词失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handleOptimizeShotPrompt = async (params: {
    readonly shotPrompt: ShotPromptRecord;
    readonly rawPrompt: string;
    readonly durationS: number;
    readonly lyricText: string;
    readonly performanceSubtype: PerformanceSubtype;
  }): Promise<void> => {
    setStageError(null);
    setLoadingStage(5);
    try {
      const normalizedMode: ShotMode =
        params.shotPrompt.shot_mode === "FL2VA" || params.shotPrompt.shot_mode === "I2VA"
          ? params.shotPrompt.shot_mode
          : "Ref2VA";
      const res = await optimizePromptAndMatch({
        rawPrompt: params.rawPrompt,
        shotMode: normalizedMode,
        durationS: params.durationS,
        performanceSubtype: params.performanceSubtype,
        lyricText: params.lyricText,
        candidateAssetIds: params.shotPrompt.matched_assets.map((m) => m.asset_id),
        shotPromptId: params.shotPrompt.shot_prompt_id,
      });
      if (res.updated_shot_prompt && activeScript) {
        const updated = res.updated_shot_prompt;
        setActiveScript({
          ...activeScript,
          shots: activeScript.shots.map((s) =>
            s.shot_prompt_id === updated.shot_prompt_id ? updated : s
          ),
        });
      }
      await refreshJobs(activeTrackId);
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "M4 提示词优化与匹配失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const handleGenerateImage = async (params: {
    readonly prompt: string;
    readonly aspectRatio: string;
    readonly referenceAssetIds: readonly string[];
    readonly title?: string;
    readonly role: "keyframe_first" | "keyframe_last" | "general";
    readonly trackId?: string | null;
    readonly shotId?: string | null;
    readonly shotPromptId?: string | null;
    readonly bindSlot: "none" | "first_frame" | "last_frame";
  }): Promise<MediaAssetRecord | null> => {
    setStageError(null);
    setLoadingStage(6);
    try {
      const res = await generateImageAsset(params);
      if (res.updated_shot_prompt && activeScript) {
        const updated = res.updated_shot_prompt;
        setActiveScript({
          ...activeScript,
          shots: activeScript.shots.map((s) =>
            s.shot_prompt_id === updated.shot_prompt_id ? updated : s
          ),
        });
      }
      await Promise.all([refreshLibrary(), refreshJobs(activeTrackId)]);
      return res.asset;
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "生图失败");
      await refreshJobs(activeTrackId).catch(() => undefined);
      return null;
    } finally {
      setLoadingStage(null);
    }
  };

  const handleSubmitVideo = async (params: {
    readonly videoEngine: VideoEngine;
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
  }): Promise<void> => {
    setStageError(null);
    setLoadingStage(6);
    try {
      await submitVideoGeneration(params);
      await Promise.all([refreshLibrary(), refreshJobs(activeTrackId)]);
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "提交 MiniMax H3 视频任务失败");
      await refreshJobs(activeTrackId).catch(() => undefined);
    } finally {
      setLoadingStage(null);
    }
  };

  const handlePollJob = async (jobId: string): Promise<void> => {
    setStageError(null);
    setLoadingStage(6);
    try {
      const res = await pollVideoJob(jobId);
      if (res.updated_shot_prompt && activeScript) {
        const updated = res.updated_shot_prompt;
        setActiveScript({
          ...activeScript,
          shots: activeScript.shots.map((s) =>
            s.shot_prompt_id === updated.shot_prompt_id ? updated : s
          ),
        });
      }
      await Promise.all([refreshLibrary(), refreshJobs(activeTrackId)]);
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "轮询视频任务失败");
    } finally {
      setLoadingStage(null);
    }
  };

  const applyQueueAction = async (
    action: () => Promise<BatchQueueRecord>,
    fallbackMsg: string
  ): Promise<void> => {
    setStageError(null);
    setLoadingStage(6);
    try {
      const updated = await action();
      setActiveQueueId(updated.queue_id);
      await refreshQueues(activeTrackId);
      await Promise.all([refreshLibrary(), refreshJobs(activeTrackId)]);
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : fallbackMsg);
    } finally {
      setLoadingStage(null);
    }
  };

  const handleCreateBatchQueue = async (payload: BatchQueueCreateRequest): Promise<void> => {
    await applyQueueAction(() => createBatchQueue(payload), "创建批量生成队列失败");
  };

  const handlePauseBatchQueue = async (queueId: string): Promise<void> => {
    await applyQueueAction(() => pauseBatchQueue(queueId), "暂停批量队列失败");
  };

  const handleResumeBatchQueue = async (queueId: string): Promise<void> => {
    await applyQueueAction(() => resumeBatchQueue(queueId), "恢复批量队列失败");
  };

  const handleCancelBatchQueue = async (queueId: string): Promise<void> => {
    await applyQueueAction(() => cancelBatchQueue(queueId), "取消批量队列失败");
  };

  const handleRetryFailedBatchQueue = async (queueId: string): Promise<void> => {
    await applyQueueAction(() => retryFailedBatchQueue(queueId), "重试失败任务失败");
  };

  const handleAssembleMv = async (
    payload: MvAssembleRequest
  ): Promise<MediaAssetRecord | null> => {
    setStageError(null);
    setAssemblingMv(true);
    setLoadingStage(7);
    try {
      const res = await assembleFullMv(payload);
      await Promise.all([
        refreshMvExports(activeTrackId),
        refreshMvReadiness(payload.script_id, payload.output_resolution ?? "native"),
        refreshLibrary(),
        refreshJobs(activeTrackId),
      ]);
      return res.asset;
    } catch (err: unknown) {
      setStageError(err instanceof Error ? err.message : "完整 MV 合成失败");
      await refreshJobs(activeTrackId).catch(() => undefined);
      return null;
    } finally {
      setAssemblingMv(false);
      setLoadingStage(null);
    }
  };

  const loadProvidersConfig = useCallback(async (): Promise<void> => {
    setLoadingConfig(true);
    setConfigError(null);
    try {
      const cfg = await fetchProvidersConfig();
      setProvidersConfig(cfg);
    } catch (err: unknown) {
      const rawMsg = err instanceof Error ? err.message : "加载 API 配置失败";
      if (rawMsg.includes("404") || rawMsg.toLowerCase().includes("not found")) {
        setConfigError(
          `请求 /api/providers/config 返回 404（${rawMsg}）。请重启后端 uvicorn 服务以启用新接口。`
        );
      } else {
        setConfigError(rawMsg);
      }
    } finally {
      setLoadingConfig(false);
    }
  }, []);

  const handleOpenProviderConfig = (): void => {
    setConfigError(null);
    setConfigSuccess(null);
    setConfigDialogOpen(true);
    void loadProvidersConfig();
  };

  const handleSaveProviderConfig = async (
    payload: ProvidersConfigUpdateRequest
  ): Promise<void> => {
    setConfigError(null);
    setConfigSuccess(null);
    setSavingConfig(true);
    try {
      const saved = await saveProvidersConfig(payload);
      setProvidersConfig(saved.config);
      setProvidersStatus(saved.status);
      setConfigSuccess("API 配置已保存并立即热生效。");
    } catch (err: unknown) {
      setConfigError(err instanceof Error ? err.message : "保存 API 配置失败");
    } finally {
      setSavingConfig(false);
    }
  };

  const configuredProvidersCount = providersStatus
    ? (providersStatus.llm.configured ? 1 : 0) +
      (providersStatus.image.configured ? 1 : 0) +
      (providersStatus.comfyui.configured ? 1 : 0) +
      (providersStatus.lyric_aligner.configured ? 1 : 0)
    : 0;

  const completedSteps =
    (preprocessResult?.accepted ? 1 : 0) +
    (timeline ? 1 : 0) +
    (storyboard ? 1 : 0) +
    (assets.length > 0 ? 1 : 0) +
    (activeScript ? 1 : 0) +
    (jobs.some((j) => j.status === "completed" && (j.job_type === "image_generate" || j.job_type === "video_generate"))
      ? 1
      : 0) +
    (mvExports.length > 0 ? 1 : 0);

  return (
    <Box sx={{ minHeight: "100vh", bgcolor: "background.default", pb: 6 }}>
      <AppBar position="sticky" color="inherit" elevation={0} sx={{ borderBottom: 1, borderColor: "divider" }}>
        <Toolbar sx={{ gap: 2, flexWrap: "wrap", py: 1 }}>
          <Stack direction="row" spacing={1.25} alignItems="center" sx={{ flexGrow: 1 }}>
            <MusicVideoIcon color="primary" />
            <Box>
              <Typography variant="subtitle1">Studio · 音乐 MV AIGC 制作工作台</Typography>
              <Typography variant="caption" color="text.secondary">
                音频解析与 H3 规划 → SQLite 资产库 → MiniMax M4 剧本提示词 → OpenAI Image / MiniMax H3
              </Typography>
            </Box>
          </Stack>

          {tracks.length > 0 ? (
            <FormControl size="small" sx={{ minWidth: 220 }}>
              <InputLabel id="history-track-label">历史音轨</InputLabel>
              <Select
                labelId="history-track-label"
                label="历史音轨"
                value={activeTrackId ?? ""}
                onChange={handleSelectTrack}
              >
                {tracks.map((item) => (
                  <MenuItem key={item.track_id} value={item.track_id}>
                    {item.track_id} ({(item.duration_ms / 1000).toFixed(1)}s)
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
          ) : null}

          <Button
            variant="outlined"
            size="small"
            startIcon={<SettingsIcon />}
            onClick={handleOpenProviderConfig}
          >
            {`API 配置 (${configuredProvidersCount}/4)`}
          </Button>

          <StatusChip
            kind={health?.ffmpeg_available ? "accepted" : "reject"}
            label={health?.ffmpeg_available ? "API + SQLite + FFmpeg 就绪" : "检测后端连接中"}
          />
        </Toolbar>
      </AppBar>

      <Container maxWidth="lg" sx={{ mt: 3 }}>
        <Stack spacing={3}>
          <Stepper activeStep={completedSteps} alternativeLabel>
            {STAGE_LABELS.map((label) => (
              <Step key={label}>
                <StepLabel>{label}</StepLabel>
              </Step>
            ))}
          </Stepper>

          <Tabs
            value={activeStage}
            onChange={(_e, next: number) => {
              setStageError(null);
              setActiveStage(next);
            }}
            variant="scrollable"
            scrollButtons="auto"
          >
            {STAGE_LABELS.map((label) => (
              <Tab key={label} label={label} />
            ))}
          </Tabs>

          {activeStage === 0 ? (
            <PreprocessPanel
              result={preprocessResult}
              isLoading={loadingStage === 1}
              errorMessage={stageError}
              playback={playback}
              onSubmit={handlePreprocessSubmit}
              onGoNextStage={() => setActiveStage(1)}
            />
          ) : null}

          {activeStage === 1 ? (
            <TimelineExtractPanel
              trackId={activeTrackId}
              timeline={timeline}
              savedLyricsFilename={savedLyricsFilename}
              lyricAlignerStatus={providersStatus?.lyric_aligner ?? null}
              hasVocalsStem={hasVocalsStem}
              hasInstrumentalStem={hasInstrumentalStem}
              audioPreviewSource={audioPreviewSource}
              onChangeAudioPreviewSource={setAudioPreviewSource}
              onOpenProviderConfig={handleOpenProviderConfig}
              isLoading={loadingStage === 2}
              errorMessage={stageError}
              playback={playback}
              onExtract={handleExtractSubmit}
              onGoNextStage={() => setActiveStage(2)}
            />
          ) : null}

          {activeStage === 2 ? (
            <StoryboardPlanPanel
              trackId={activeTrackId}
              hasTimeline={timeline !== null}
              plan={storyboard}
              isLoading={loadingStage === 3}
              errorMessage={stageError}
              playback={playback}
              onGenerate={handlePlanSubmit}
            />
          ) : null}

          {activeStage === 3 ? (
            <AssetLibraryPanel
              assets={assets}
              tags={tags}
              isLoading={loadingStage === 4}
              errorMessage={stageError}
              onImportAsset={handleImportAsset}
              onDeleteAsset={handleDeleteAsset}
              onCreateTag={handleCreateTag}
              onAddAlias={handleAddAlias}
              onRefresh={refreshLibrary}
            />
          ) : null}

          {activeStage === 4 ? (
            <ScriptPromptPanel
              trackId={activeTrackId}
              storyboard={storyboard}
              categories={categories}
              referenceAssets={assets}
              activeScript={activeScript}
              scripts={scripts}
              llmConfigured={providersStatus?.llm.configured ?? false}
              isLoading={loadingStage === 5}
              errorMessage={stageError}
              streamState={scriptStreamState}
              onOpenProviderConfig={handleOpenProviderConfig}
              onSelectScript={(script) => setActiveScript(script)}
              onGenerateScript={handleGenerateScript}
              onCancelGenerateScript={handleCancelGenerateScript}
              onDismissStreamStatus={handleDismissStreamStatus}
              onSaveShotPrompt={handleSaveShotPrompt}
              onOptimizeShotPrompt={handleOptimizeShotPrompt}
              onGoToGeneration={(shotPromptId) => {
                setSelectedShotPromptId(shotPromptId);
                setActiveStage(5);
              }}
              onGoToBatchQueue={() => setActiveStage(5)}
            />
          ) : null}

          {activeStage === 5 ? (
            <GenerationStudioPanel
              trackId={activeTrackId}
              storyboard={storyboard}
              activeScript={activeScript}
              initialShotPromptId={selectedShotPromptId}
              assets={assets}
              jobs={jobs}
              queues={batchQueues}
              activeQueue={
                batchQueues.find((q) => q.queue_id === activeQueueId) ?? batchQueues[0] ?? null
              }
              providersStatus={providersStatus}
              isLoading={loadingStage === 6}
              errorMessage={stageError}
              onOpenProviderConfig={handleOpenProviderConfig}
              onSelectQueue={(queueId) => setActiveQueueId(queueId)}
              onCreateBatchQueue={handleCreateBatchQueue}
              onPauseBatchQueue={handlePauseBatchQueue}
              onResumeBatchQueue={handleResumeBatchQueue}
              onCancelBatchQueue={handleCancelBatchQueue}
              onRetryFailedBatchQueue={handleRetryFailedBatchQueue}
              onGoToMvExport={() => {
                setStageError(null);
                setActiveStage(6);
              }}
              onGenerateImage={handleGenerateImage}
              onSubmitVideo={handleSubmitVideo}
              onPollJob={handlePollJob}
              onRefreshJobs={() => Promise.all([refreshJobs(activeTrackId), refreshQueues(activeTrackId)]).then(() => undefined)}
            />
          ) : null}

          {activeStage === 6 ? (
            <MvExportPanel
              trackId={activeTrackId}
              activeScript={activeScript}
              timeline={timeline}
              mediaUrl={mediaUrl}
              playback={playback}
              llmConfigured={providersStatus?.llm.configured ?? false}
              readiness={mvReadiness}
              mvExports={mvExports}
              isLoading={loadingStage === 7}
              isAssembling={assemblingMv}
              errorMessage={stageError}
              onRefresh={async (resPreset) => {
                setStageError(null);
                setLoadingStage(7);
                try {
                  await Promise.all([
                    refreshMvReadiness(activeScript?.script_id, resPreset ?? "native"),
                    refreshMvExports(activeTrackId),
                  ]);
                } catch (err: unknown) {
                  setStageError(err instanceof Error ? err.message : "刷新 MV 就绪状态失败");
                } finally {
                  setLoadingStage(null);
                }
              }}
              onAssemble={handleAssembleMv}
              onTimelineUpdated={(updated) => setTimeline(updated)}
              onGoToGeneration={() => {
                setStageError(null);
                setActiveStage(5);
              }}
            />
          ) : null}
        </Stack>
      </Container>

      <ProviderConfigDialog
        open={configDialogOpen}
        config={providersConfig}
        status={providersStatus}
        isLoading={loadingConfig}
        isSaving={savingConfig}
        errorMessage={configError}
        successMessage={configSuccess}
        onClose={() => setConfigDialogOpen(false)}
        onReload={() => void loadProvidersConfig()}
        onSave={handleSaveProviderConfig}
        onSmokeTest={runProviderSmokeTest}
      />
    </Box>
  );
}
