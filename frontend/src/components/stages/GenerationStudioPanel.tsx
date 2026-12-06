/**
 * Stage 6 单镜关键帧生图、视频生成控制与一键批量队列宿主面板组件。
 *
 * 核心功能与职责：
 * - 支持在单镜工作台与一键批量生产页签间切换，配置 MiniMax H3 / ComfyUI 引擎与分辨率
 * - 触发首/尾关键帧生成、参考音频自动切片、视频任务提交/轮询与成片结果预览
 *
 * 关联功能文档：
 * - features/07-image-video-generation-service.md
 */

import { useState, type ReactElement } from "react";
import ImageIcon from "@mui/icons-material/Image";
import RefreshIcon from "@mui/icons-material/Refresh";
import SettingsIcon from "@mui/icons-material/Settings";
import VideoCallIcon from "@mui/icons-material/VideoCall";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  CardMedia,
  Chip,
  FormControl,
  FormControlLabel,
  Grid,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  Switch,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import type { ShotMode, StoryboardPlan } from "../../types/audio";
import type {
  BatchQueueCreateRequest,
  BatchQueueRecord,
  GenerationJobRecord,
  MediaAssetRecord,
  MvScriptRecord,
  ProvidersStatusResponse,
  ShotPromptRecord,
  VideoEngine,
} from "../../types/studio";
import { SectionCard } from "../shared/SectionCard";
import { StatusChip } from "../shared/StatusChip";
import { BatchQueuePanel } from "./BatchQueuePanel";

export interface GenerationStudioPanelProps {
  readonly trackId: string | null;
  readonly storyboard: StoryboardPlan | null;
  readonly activeScript: MvScriptRecord | null;
  readonly initialShotPromptId: string | null;
  readonly assets: readonly MediaAssetRecord[];
  readonly jobs: readonly GenerationJobRecord[];
  readonly queues: readonly BatchQueueRecord[];
  readonly activeQueue: BatchQueueRecord | null;
  readonly providersStatus: ProvidersStatusResponse | null;
  readonly isLoading: boolean;
  readonly errorMessage: string | null;
  readonly onOpenProviderConfig: () => void;
  readonly onSelectQueue: (queueId: string) => void;
  readonly onCreateBatchQueue: (payload: BatchQueueCreateRequest) => Promise<void>;
  readonly onPauseBatchQueue: (queueId: string) => Promise<void>;
  readonly onResumeBatchQueue: (queueId: string) => Promise<void>;
  readonly onCancelBatchQueue: (queueId: string) => Promise<void>;
  readonly onRetryFailedBatchQueue: (queueId: string) => Promise<void>;
  readonly onGoToMvExport?: () => void;
  readonly onGenerateImage: (params: {
    readonly prompt: string;
    readonly aspectRatio: string;
    readonly referenceAssetIds: readonly string[];
    readonly title?: string;
    readonly role: "keyframe_first" | "keyframe_last" | "general";
    readonly trackId?: string | null;
    readonly shotId?: string | null;
    readonly shotPromptId?: string | null;
    readonly bindSlot: "none" | "first_frame" | "last_frame";
  }) => Promise<MediaAssetRecord | null>;
  readonly onSubmitVideo: (params: {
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
  }) => Promise<void>;
  readonly onPollJob: (jobId: string) => Promise<void>;
  readonly onRefreshJobs: () => Promise<void>;
}

/** Stage 6 UI: OpenAI Image Relay + MiniMax H3 Video Relay with SQLite ledger tracking. */
export function GenerationStudioPanel({
  trackId,
  storyboard,
  activeScript,
  initialShotPromptId,
  assets,
  jobs,
  queues,
  activeQueue,
  providersStatus,
  isLoading,
  errorMessage,
  onOpenProviderConfig,
  onSelectQueue,
  onCreateBatchQueue,
  onPauseBatchQueue,
  onResumeBatchQueue,
  onCancelBatchQueue,
  onRetryFailedBatchQueue,
  onGoToMvExport,
  onGenerateImage,
  onSubmitVideo,
  onPollJob,
  onRefreshJobs,
}: GenerationStudioPanelProps): ReactElement {
  const [selectedShotPromptId, setSelectedShotPromptId] = useState<string>(
    initialShotPromptId ?? ""
  );
  const [imagePrompt, setImagePrompt] = useState<string>("");
  const [imageAspectRatio, setImageAspectRatio] = useState<string>("16:9");
  const [imageRefAssetIds, setImageRefAssetIds] = useState<string[]>([]);
  const [imageBindSlot, setImageBindSlot] = useState<"none" | "first_frame" | "last_frame">(
    "first_frame"
  );
  const [lastGeneratedImage, setLastGeneratedImage] = useState<MediaAssetRecord | null>(null);

  const [videoEngine, setVideoEngine] = useState<VideoEngine>("comfyui");
  const [videoMode, setVideoMode] = useState<ShotMode>("Ref2VA");
  const [videoDurationS, setVideoDurationS] = useState<number>(8);
  const [videoResolution, setVideoResolution] = useState<string>("480P");
  const [videoAspectRatio, setVideoAspectRatio] = useState<string>("16:9");
  const [videoPrompt, setVideoPrompt] = useState<string>("");
  const [firstFrameAssetId, setFirstFrameAssetId] = useState<string>("");
  const [lastFrameAssetId, setLastFrameAssetId] = useState<string>("");
  const [videoRefAssetIds, setVideoRefAssetIds] = useState<string[]>([]);
  const [autoSliceTrackAudio, setAutoSliceTrackAudio] = useState<boolean>(true);

  const shotPrompts = activeScript?.shots ?? [];
  const activeShotPrompt: ShotPromptRecord | undefined = shotPrompts.find(
    (s) => s.shot_prompt_id === (selectedShotPromptId || initialShotPromptId)
  );
  const sbShot = storyboard?.shots.find((s) => s.shot_id === activeShotPrompt?.shot_id);

  const applyShotPreset = (sp: ShotPromptRecord): void => {
    setSelectedShotPromptId(sp.shot_prompt_id);
    setImagePrompt(sp.image_prompt_first);
    setVideoPrompt(sp.video_prompt_compiled);
    const normalizedMode: ShotMode =
      sp.shot_mode === "FL2VA" || sp.shot_mode === "I2VA" ? sp.shot_mode : "Ref2VA";
    setVideoMode(normalizedMode);
    const matchingSb = storyboard?.shots.find((s) => s.shot_id === sp.shot_id);
    if (matchingSb) {
      setVideoDurationS(matchingSb.h3_request_duration_s);
    }
    const matchedIds = sp.matched_assets
      .filter((m) => m.media_type === "image" || m.media_type === "video")
      .map((m) => m.asset_id);
    setImageRefAssetIds(
      sp.matched_assets.filter((m) => m.media_type === "image").map((m) => m.asset_id)
    );
    setVideoRefAssetIds(matchedIds);
    setFirstFrameAssetId(sp.selected_first_frame_asset_id ?? "");
    setLastFrameAssetId(sp.selected_last_frame_asset_id ?? "");
    setAutoSliceTrackAudio(normalizedMode === "Ref2VA");
  };

  const handleSelectShotChange = (event: SelectChangeEvent<string>): void => {
    const id = event.target.value;
    setSelectedShotPromptId(id);
    const found = shotPrompts.find((s) => s.shot_prompt_id === id);
    if (found) {
      applyShotPreset(found);
    }
  };

  const imageAssets = assets.filter((a) => a.media_type === "image");
  const refMediaAssets = assets.filter(
    (a) => a.media_type === "image" || a.media_type === "video" || a.media_type === "audio"
  );
  const assetById = new Map(assets.map((a) => [a.asset_id, a] as const));

  const effectiveImagePrompt = imagePrompt || activeShotPrompt?.image_prompt_first || "";
  const effectiveVideoPrompt = videoPrompt || activeShotPrompt?.video_prompt_compiled || "";

  const handleImageSubmit = (): void => {
    if (!effectiveImagePrompt.trim()) {
      return;
    }
    void onGenerateImage({
      prompt: effectiveImagePrompt,
      aspectRatio: imageAspectRatio,
      referenceAssetIds: imageRefAssetIds,
      role: imageBindSlot === "last_frame" ? "keyframe_last" : "keyframe_first",
      trackId: activeShotPrompt?.track_id ?? trackId,
      shotId: activeShotPrompt?.shot_id ?? null,
      shotPromptId: activeShotPrompt?.shot_prompt_id ?? null,
      bindSlot: activeShotPrompt ? imageBindSlot : "none",
    }).then((created) => {
      if (created) {
        setLastGeneratedImage(created);
        if (imageBindSlot === "first_frame") {
          setFirstFrameAssetId(created.asset_id);
        } else if (imageBindSlot === "last_frame") {
          setLastFrameAssetId(created.asset_id);
        }
      }
    });
  };

  const handleVideoSubmit = (): void => {
    if (!effectiveVideoPrompt.trim()) {
      return;
    }
    void onSubmitVideo({
      videoEngine,
      trackId: activeShotPrompt?.track_id ?? trackId,
      shotId: activeShotPrompt?.shot_id ?? null,
      shotPromptId: activeShotPrompt?.shot_prompt_id ?? null,
      mode: videoMode,
      prompt: effectiveVideoPrompt,
      durationS: videoDurationS,
      resolution: videoResolution,
      aspectRatio: videoAspectRatio,
      trimTailFrames: sbShot?.trim_tail_frames ?? null,
      firstFrameAssetId: videoMode !== "Ref2VA" && firstFrameAssetId ? firstFrameAssetId : null,
      lastFrameAssetId: videoMode === "FL2VA" && lastFrameAssetId ? lastFrameAssetId : null,
      referenceAssetIds: videoMode === "Ref2VA" ? videoRefAssetIds : [],
      autoSliceTrackAudio: videoMode === "Ref2VA" && autoSliceTrackAudio,
    });
  };

  return (
    <SectionCard
      stepNumber={6}
      title="AI 生图与 MiniMax H3 视频生成工作台"
      subtitle="调用第三方 OpenAI Image 中转站生成首尾关键帧，再交由第三方 MiniMax H3 中转站生成 4–15s 表演视频，全部产出自动入库 SQLite"
      action={
        <Button variant="outlined" size="small" startIcon={<RefreshIcon />} onClick={() => void onRefreshJobs()}>
          刷新任务账本
        </Button>
      }
    >
      <Stack spacing={3}>
        {providersStatus ? (
          <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
            <StatusChip
              kind={providersStatus.llm.configured ? "accepted" : "warn"}
              label={`LLM: ${providersStatus.llm.model} (${providersStatus.llm.configured ? "已配置" : "未配置 Key"})`}
            />
            <StatusChip
              kind={providersStatus.image.configured ? "accepted" : "warn"}
              label={`Image: ${providersStatus.image.model} (${providersStatus.image.configured ? "已配置" : "未配置中转站"})`}
            />
            <StatusChip
              kind={providersStatus.comfyui.configured ? "accepted" : "warn"}
              label={`ComfyUI: ${providersStatus.comfyui.configured ? "已配置账号" : "未配置"}`}
            />
            <StatusChip
              kind={providersStatus.lyric_aligner.configured ? "accepted" : "warn"}
              label={`音频对齐: FireRed (${providersStatus.lyric_aligner.configured ? "已配置" : "未配置"})`}
            />
            <Button
              size="small"
              variant="outlined"
              startIcon={<SettingsIcon />}
              onClick={onOpenProviderConfig}
            >
              配置模型 API
            </Button>
          </Stack>
        ) : null}

        {isLoading ? <LinearProgress /> : null}
        {errorMessage ? <Alert severity="error">{errorMessage}</Alert> : null}

        <BatchQueuePanel
          activeScript={activeScript}
          queues={queues}
          activeQueue={activeQueue}
          assets={assets}
          providersStatus={providersStatus}
          isLoading={isLoading}
          onSelectQueue={onSelectQueue}
          onCreateQueue={onCreateBatchQueue}
          onPauseQueue={onPauseBatchQueue}
          onResumeQueue={onResumeBatchQueue}
          onCancelQueue={onCancelBatchQueue}
          onRetryFailedQueue={onRetryFailedBatchQueue}
          onGoToMvExport={onGoToMvExport}
        />

        {shotPrompts.length > 0 ? (
          <Card variant="outlined">
            <CardContent>
              <Stack direction={{ xs: "column", sm: "row" }} spacing={2} alignItems={{ xs: "stretch", sm: "center" }}>
                <FormControl fullWidth size="small">
                  <InputLabel id="active-shot-select">选择剧本分镜（自动载入提示词与参考资产）</InputLabel>
                  <Select
                    labelId="active-shot-select"
                    label="选择剧本分镜（自动载入提示词与参考资产）"
                    value={activeShotPrompt?.shot_prompt_id ?? ""}
                    onChange={handleSelectShotChange}
                  >
                    <MenuItem value="">自由出图 / 自由生视频（不绑定分镜）</MenuItem>
                    {shotPrompts.map((sp) => (
                      <MenuItem key={sp.shot_prompt_id} value={sp.shot_prompt_id}>
                        #{sp.shot_index} {sp.shot_id} ({sp.shot_mode}) — {sp.performance_action}
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>
                {activeShotPrompt ? (
                  <Button
                    variant="outlined"
                    size="small"
                    sx={{ whiteSpace: "nowrap" }}
                    onClick={() => applyShotPreset(activeShotPrompt)}
                  >
                    重载分镜预设
                  </Button>
                ) : null}
              </Stack>
            </CardContent>
          </Card>
        ) : null}

        <Grid container spacing={3}>
          <Grid item xs={12} md={6}>
            <Card variant="outlined" sx={{ height: "100%" }}>
              <CardContent>
                <Stack spacing={2}>
                  <Typography variant="subtitle1">1. OpenAI Image 中转站出图</Typography>
                  <TextField
                    fullWidth
                    multiline
                    minRows={4}
                    size="small"
                    label="生图提示词（可使用上一步优化后的英文 Prompt）"
                    value={effectiveImagePrompt}
                    onChange={(e) => setImagePrompt(e.target.value)}
                    placeholder="输入分镜关键帧提示词..."
                  />
                  <Grid container spacing={2}>
                    <Grid item xs={6}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="img-ratio-label">画幅比例</InputLabel>
                        <Select
                          labelId="img-ratio-label"
                          label="画幅比例"
                          value={imageAspectRatio}
                          onChange={(e) => setImageAspectRatio(e.target.value)}
                        >
                          <MenuItem value="16:9">16:9 (1536x1024)</MenuItem>
                          <MenuItem value="9:16">9:16 (1024x1536)</MenuItem>
                          <MenuItem value="1:1">1:1 (1024x1024)</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>
                    <Grid item xs={6}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="img-slot-label">绑定到分镜槽位</InputLabel>
                        <Select
                          labelId="img-slot-label"
                          label="绑定到分镜槽位"
                          value={imageBindSlot}
                          onChange={(e) =>
                            setImageBindSlot(e.target.value as "none" | "first_frame" | "last_frame")
                          }
                        >
                          <MenuItem value="first_frame">绑定为首帧 (first_frame)</MenuItem>
                          <MenuItem value="last_frame">绑定为尾帧 (last_frame)</MenuItem>
                          <MenuItem value="none">仅入库不绑定</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>
                  </Grid>
                  <FormControl fullWidth size="small">
                    <InputLabel id="img-refs-label">垫图参考（可选，来自数据库）</InputLabel>
                    <Select
                      labelId="img-refs-label"
                      label="垫图参考（可选，来自数据库）"
                      multiple
                      value={imageRefAssetIds}
                      onChange={(e) => {
                        const val = e.target.value;
                        setImageRefAssetIds(typeof val === "string" ? val.split(",") : val);
                      }}
                      renderValue={(selected) => (
                        <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.5 }}>
                          {selected.map((id) => (
                            <Chip key={id} size="small" label={assetById.get(id)?.title ?? id} />
                          ))}
                        </Box>
                      )}
                    >
                      {imageAssets.map((asset) => (
                        <MenuItem key={asset.asset_id} value={asset.asset_id}>
                          [{asset.origin}] {asset.title}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                  <Button
                    variant="contained"
                    startIcon={<ImageIcon />}
                    disabled={!effectiveImagePrompt.trim() || isLoading}
                    onClick={handleImageSubmit}
                  >
                    调用 OpenAI Image 出图并入库
                  </Button>
                  {lastGeneratedImage ? (
                    <Card variant="outlined">
                      <CardMedia
                        component="img"
                        height={200}
                        image={lastGeneratedImage.file_url}
                        alt={lastGeneratedImage.title}
                        sx={{ objectFit: "contain", bgcolor: "background.default" }}
                      />
                      <CardContent sx={{ py: 1 }}>
                        <Typography variant="caption" color="text.secondary">
                          已入库：{lastGeneratedImage.asset_id} · {lastGeneratedImage.title}
                        </Typography>
                      </CardContent>
                    </Card>
                  ) : null}
                </Stack>
              </CardContent>
            </Card>
          </Grid>

          <Grid item xs={12} md={6}>
            <Card variant="outlined" sx={{ height: "100%" }}>
              <CardContent>
                <Stack spacing={2}>
                  <Typography variant="subtitle1">2. 视频生成（MiniMax H3 / 远程 ComfyUI）</Typography>
                  <FormControl fullWidth size="small">
                    <InputLabel id="vid-engine-label">视频生成引擎</InputLabel>
                    <Select
                      labelId="vid-engine-label"
                      label="视频生成引擎"
                      value={videoEngine}
                      onChange={(e) => setVideoEngine(e.target.value as VideoEngine)}
                    >
                      <MenuItem value="comfyui">远程 ComfyUI 服务器（账号密码登录）</MenuItem>
                      <MenuItem value="minimax_h3_relay">MiniMax H3 兼容中转（环境变量）</MenuItem>
                    </Select>
                  </FormControl>
                  <Grid container spacing={2}>
                    <Grid item xs={6} sm={3}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="vid-mode-label">H3 模式</InputLabel>
                        <Select
                          labelId="vid-mode-label"
                          label="H3 模式"
                          value={videoMode}
                          onChange={(e) => setVideoMode(e.target.value as ShotMode)}
                        >
                          <MenuItem value="Ref2VA">Ref2VA 全参考</MenuItem>
                          <MenuItem value="FL2VA">FL2VA 首尾帧</MenuItem>
                          <MenuItem value="I2VA">I2VA 首帧图生</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>
                    <Grid item xs={6} sm={3}>
                      <TextField
                        fullWidth
                        size="small"
                        type="number"
                        label="时长 (4-15s)"
                        value={videoDurationS}
                        onChange={(e) =>
                          setVideoDurationS(
                            Math.max(4, Math.min(15, Number.parseInt(e.target.value || "8", 10) || 8))
                          )
                        }
                      />
                    </Grid>
                    <Grid item xs={6} sm={3}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="vid-res-label">分辨率</InputLabel>
                        <Select
                          labelId="vid-res-label"
                          label="分辨率"
                          value={videoResolution}
                          onChange={(e) => setVideoResolution(e.target.value)}
                        >
                          <MenuItem value="480P">480P (省钱草稿)</MenuItem>
                          <MenuItem value="768P">768P</MenuItem>
                          <MenuItem value="1080P">1080P</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>
                    <Grid item xs={6} sm={3}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="vid-ratio-label">比例</InputLabel>
                        <Select
                          labelId="vid-ratio-label"
                          label="比例"
                          value={videoAspectRatio}
                          onChange={(e) => setVideoAspectRatio(e.target.value)}
                        >
                          <MenuItem value="16:9">16:9</MenuItem>
                          <MenuItem value="9:16">9:16</MenuItem>
                          <MenuItem value="adaptive">adaptive</MenuItem>
                          <MenuItem value="1:1">1:1</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>
                  </Grid>

                  {videoMode === "Ref2VA" ? (
                    <Stack spacing={1.5}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="vid-refs-label">Ref2VA 多模态参考（最多9图/3视频/3音频）</InputLabel>
                        <Select
                          labelId="vid-refs-label"
                          label="Ref2VA 多模态参考（最多9图/3视频/3音频）"
                          multiple
                          value={videoRefAssetIds}
                          onChange={(e) => {
                            const val = e.target.value;
                            setVideoRefAssetIds(typeof val === "string" ? val.split(",") : val);
                          }}
                          renderValue={(selected) => (
                            <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.5 }}>
                              {selected.map((id) => (
                                <Chip key={id} size="small" label={assetById.get(id)?.title ?? id} />
                              ))}
                            </Box>
                          )}
                        >
                          {refMediaAssets.map((asset) => (
                            <MenuItem key={asset.asset_id} value={asset.asset_id}>
                              [{asset.media_type}/{asset.origin}] {asset.title}
                            </MenuItem>
                          ))}
                        </Select>
                      </FormControl>
                      <FormControlLabel
                        control={
                          <Switch
                            checked={autoSliceTrackAudio}
                            onChange={(e) => setAutoSliceTrackAudio(e.target.checked)}
                          />
                        }
                        label="自动按 17n+5 窗口裁切原曲 MP3 作为 Ref2VA 对口型参考音频"
                      />
                    </Stack>
                  ) : (
                    <Grid container spacing={2}>
                      <Grid item xs={12} sm={videoMode === "FL2VA" ? 6 : 12}>
                        <FormControl fullWidth size="small">
                          <InputLabel id="vid-first-label">首帧图像 (first_frame)</InputLabel>
                          <Select
                            labelId="vid-first-label"
                            label="首帧图像 (first_frame)"
                            value={firstFrameAssetId}
                            onChange={(e) => setFirstFrameAssetId(e.target.value)}
                          >
                            <MenuItem value="">不使用首帧</MenuItem>
                            {imageAssets.map((asset) => (
                              <MenuItem key={asset.asset_id} value={asset.asset_id}>
                                [{asset.origin}] {asset.title}
                              </MenuItem>
                            ))}
                          </Select>
                        </FormControl>
                      </Grid>
                      {videoMode === "FL2VA" ? (
                        <Grid item xs={12} sm={6}>
                          <FormControl fullWidth size="small">
                            <InputLabel id="vid-last-label">尾帧图像 (last_frame)</InputLabel>
                            <Select
                              labelId="vid-last-label"
                              label="尾帧图像 (last_frame)"
                              value={lastFrameAssetId}
                              onChange={(e) => setLastFrameAssetId(e.target.value)}
                            >
                              <MenuItem value="">不使用尾帧</MenuItem>
                              {imageAssets.map((asset) => (
                                <MenuItem key={asset.asset_id} value={asset.asset_id}>
                                  [{asset.origin}] {asset.title}
                                </MenuItem>
                              ))}
                            </Select>
                          </FormControl>
                        </Grid>
                      ) : null}
                    </Grid>
                  )}

                  <TextField
                    fullWidth
                    multiline
                    minRows={5}
                    size="small"
                    label="MiniMax H3 提示词（支持 Base / Ref2VA 结构化格式）"
                    value={effectiveVideoPrompt}
                    onChange={(e) => setVideoPrompt(e.target.value)}
                  />
                  <Button
                    variant="contained"
                    color="secondary"
                    startIcon={<VideoCallIcon />}
                    disabled={!effectiveVideoPrompt.trim() || isLoading}
                    onClick={handleVideoSubmit}
                  >
                    提交 MiniMax H3 视频生成任务
                  </Button>
                </Stack>
              </CardContent>
            </Card>
          </Grid>
        </Grid>

        <Card variant="outlined">
          <CardContent>
            <Stack spacing={2}>
              <Typography variant="subtitle1">生成任务账本（SQLite 追溯与成片预览）</Typography>
              {jobs.length === 0 ? (
                <Alert severity="info">暂无生成任务记录。</Alert>
              ) : (
                <TableContainer>
                  <Table size="small" aria-label="AI 生成任务账本">
                    <TableHead>
                      <TableRow>
                        <TableCell>任务 ID</TableCell>
                        <TableCell>类型 / 模型</TableCell>
                        <TableCell>状态</TableCell>
                        <TableCell>关联镜号</TableCell>
                        <TableCell>产出预览</TableCell>
                        <TableCell align="right">操作</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {jobs.map((job) => {
                        const outAsset = job.output_asset_id
                          ? assetById.get(job.output_asset_id)
                          : undefined;
                        return (
                          <TableRow key={job.job_id} hover>
                            <TableCell>
                              <Typography variant="body2">{job.job_id}</Typography>
                              {job.remote_task_id ? (
                                <Typography variant="caption" color="text.secondary">
                                  远端: {job.remote_task_id}
                                </Typography>
                              ) : null}
                            </TableCell>
                            <TableCell>
                              <Typography variant="body2">{job.job_type}</Typography>
                              <Typography variant="caption" color="text.secondary">
                                {job.model}
                              </Typography>
                            </TableCell>
                            <TableCell>
                              <StatusChip kind={job.status} />
                              {job.error_message ? (
                                <Typography variant="caption" color="error" display="block">
                                  {job.error_message}
                                </Typography>
                              ) : null}
                            </TableCell>
                            <TableCell>{job.shot_id ?? "—"}</TableCell>
                            <TableCell>
                              {outAsset?.media_type === "image" ? (
                                <Box
                                  component="img"
                                  src={outAsset.file_url}
                                  alt={outAsset.title}
                                  sx={{ width: 96, height: 54, objectFit: "cover", borderRadius: 1 }}
                                />
                              ) : outAsset?.media_type === "video" ? (
                                <Box
                                  component="video"
                                  controls
                                  src={outAsset.file_url}
                                  sx={{ width: 160, height: 90, borderRadius: 1 }}
                                />
                              ) : (
                                <Typography variant="caption" color="text.secondary">
                                  {job.output_asset_id ?? "—"}
                                </Typography>
                              )}
                            </TableCell>
                            <TableCell align="right">
                              {job.job_type === "video_generate" &&
                              (job.status === "submitted" || job.status === "running") ? (
                                <Button
                                  size="small"
                                  variant="outlined"
                                  onClick={() => void onPollJob(job.job_id)}
                                >
                                  轮询状态
                                </Button>
                              ) : (
                                "—"
                              )}
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>
                </TableContainer>
              )}
            </Stack>
          </CardContent>
        </Card>
      </Stack>
    </SectionCard>
  );
}
