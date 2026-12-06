/**
 * Stage 6 DAG 依赖感知一键批量生图/生视频队列控制与实时监控面板。
 *
 * 核心功能与职责：
 * - 配置执行范围、生图/生视频并发度、跳过已有资产与完成后自动合成全片选项
 * - 展示整体进度条、逐项任务依赖/状态明细表，并提供暂停、恢复、取消与失败重试按钮
 *
 * 关联功能文档：
 * - features/08-batch-generation-queue.md
 */

import { useState, type ReactElement } from "react";
import CancelIcon from "@mui/icons-material/Cancel";
import PauseIcon from "@mui/icons-material/Pause";
import PlayArrowIcon from "@mui/icons-material/PlayArrow";
import PlaylistPlayIcon from "@mui/icons-material/PlaylistPlay";
import ReplayIcon from "@mui/icons-material/Replay";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Divider,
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
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import type {
  BatchQueueCreateRequest,
  BatchQueueRecord,
  BatchQueueScope,
  BatchQueueStatus,
  BatchTaskKind,
  BatchTaskStatus,
  MediaAssetRecord,
  MvScriptRecord,
  ProvidersStatusResponse,
  VideoEngine,
} from "../../types/studio";
import { StatusChip } from "../shared/StatusChip";

export interface BatchQueuePanelProps {
  readonly activeScript: MvScriptRecord | null;
  readonly queues: readonly BatchQueueRecord[];
  readonly activeQueue: BatchQueueRecord | null;
  readonly assets: readonly MediaAssetRecord[];
  readonly providersStatus: ProvidersStatusResponse | null;
  readonly isLoading: boolean;
  readonly onSelectQueue: (queueId: string) => void;
  readonly onCreateQueue: (payload: BatchQueueCreateRequest) => Promise<void>;
  readonly onPauseQueue: (queueId: string) => Promise<void>;
  readonly onResumeQueue: (queueId: string) => Promise<void>;
  readonly onCancelQueue: (queueId: string) => Promise<void>;
  readonly onRetryFailedQueue: (queueId: string) => Promise<void>;
  readonly onGoToMvExport?: () => void;
}

function getQueueStatusLabel(status: BatchQueueStatus): string {
  switch (status) {
    case "pending":
      return "待启动";
    case "running":
      return "队列执行中";
    case "paused":
      return "已暂停";
    case "completed":
      return "全部完成";
    case "completed_with_errors":
      return "完成（含失败项）";
    case "cancelled":
      return "已取消";
  }
}

function getTaskKindLabel(kind: BatchTaskKind): string {
  switch (kind) {
    case "image_first":
      return "首帧生图";
    case "image_last":
      return "尾帧生图";
    case "video":
      return "视频生成";
    case "mv_assemble":
      return "完整 MV 合成";
  }
}

function getTaskStatusLabel(status: BatchTaskStatus): string {
  switch (status) {
    case "queued":
      return "排队中";
    case "waiting_dependency":
      return "等待关键帧";
    case "running":
      return "执行中";
    case "polling":
      return "远端渲染轮询中";
    case "completed":
      return "已完成";
    case "failed":
      return "失败";
    case "skipped":
      return "已跳过";
    case "cancelled":
      return "已取消";
  }
}

function computeQueueProgress(queue: BatchQueueRecord): number {
  if (queue.total_items <= 0) {
    return 0;
  }
  const doneCount =
    queue.completed_count + queue.failed_count + queue.skipped_count + queue.cancelled_count;
  return Math.round((doneCount / queue.total_items) * 100);
}

/** One-click batch image + video task queue launcher, monitor, and controls. */
export function BatchQueuePanel({
  activeScript,
  queues,
  activeQueue,
  assets,
  providersStatus,
  isLoading,
  onSelectQueue,
  onCreateQueue,
  onPauseQueue,
  onResumeQueue,
  onCancelQueue,
  onRetryFailedQueue,
  onGoToMvExport,
}: BatchQueuePanelProps): ReactElement {
  const [scope, setScope] = useState<BatchQueueScope>("images_and_videos");
  const [videoEngine, setVideoEngine] = useState<VideoEngine>(() =>
    providersStatus?.video.configured && !providersStatus?.comfyui.configured
      ? "minimax_h3_relay"
      : "comfyui"
  );
  const [resolution, setResolution] = useState<string>("480P");
  const [aspectRatio, setAspectRatio] = useState<string>("16:9");
  const [imageConcurrency, setImageConcurrency] = useState<number>(2);
  const [videoConcurrency, setVideoConcurrency] = useState<number>(1);
  const [skipExisting, setSkipExisting] = useState<boolean>(true);
  const [autoSliceTrackAudio, setAutoSliceTrackAudio] = useState<boolean>(true);
  const [autoAssembleMv, setAutoAssembleMv] = useState<boolean>(true);

  const assetById = new Map(assets.map((a) => [a.asset_id, a] as const));

  const shots = activeScript?.shots ?? [];
  const includeImages = scope === "images_only" || scope === "images_and_videos";
  const includeVideos = scope === "videos_only" || scope === "images_and_videos";

  let estFirstImages = 0;
  let estLastImages = 0;
  let estVideos = 0;
  let estSkipped = 0;

  for (const sp of shots) {
    if (includeImages) {
      if (
        skipExisting &&
        sp.selected_first_frame_asset_id &&
        assetById.has(sp.selected_first_frame_asset_id)
      ) {
        estSkipped += 1;
      } else {
        estFirstImages += 1;
      }
      if (sp.shot_mode === "FL2VA" && sp.image_prompt_last.trim().length > 0) {
        if (
          skipExisting &&
          sp.selected_last_frame_asset_id &&
          assetById.has(sp.selected_last_frame_asset_id)
        ) {
          estSkipped += 1;
        } else {
          estLastImages += 1;
        }
      }
    }
    if (includeVideos) {
      if (skipExisting && sp.selected_video_asset_id && assetById.has(sp.selected_video_asset_id)) {
        estSkipped += 1;
      } else {
        estVideos += 1;
      }
    }
  }

  const handleEnqueue = (): void => {
    if (!activeScript) {
      return;
    }
    void onCreateQueue({
      script_id: activeScript.script_id,
      scope,
      video_engine: videoEngine,
      resolution,
      aspect_ratio: aspectRatio,
      auto_slice_track_audio: autoSliceTrackAudio,
      auto_assemble_mv: includeVideos && autoAssembleMv,
      skip_existing: skipExisting,
      image_concurrency: imageConcurrency,
      video_concurrency: videoConcurrency,
    });
  };

  return (
    <Card variant="outlined">
      <CardContent>
        <Stack spacing={2.5}>
          <Stack
            direction={{ xs: "column", sm: "row" }}
            justifyContent="space-between"
            alignItems={{ xs: "flex-start", sm: "center" }}
            spacing={1}
          >
            <Box>
              <Typography variant="subtitle1">
                一键批量生成队列（自动先图后视频 · 支持暂停与重试）
              </Typography>
              <Typography variant="caption" color="text.secondary">
                按剧本镜号顺序自动编排关键帧生图与视频生成；单镜关键帧完成后立即自动触发对应视频任务，全部产出自动入库 SQLite。
              </Typography>
            </Box>
            {activeScript ? (
              <Chip
                size="small"
                color="primary"
                variant="outlined"
                label={`当前剧本 ${activeScript.shots.length} 镜`}
              />
            ) : null}
          </Stack>

          {!activeScript || activeScript.shots.length === 0 ? (
            <Alert severity="info">
              请先在「阶段 5：表演类剧本与提示词」生成剧本，再使用一键批量任务队列。
            </Alert>
          ) : (
            <Stack spacing={2}>
              <Grid container spacing={2}>
                <Grid item xs={12} sm={4}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="batch-scope-label">批量执行范围</InputLabel>
                    <Select
                      labelId="batch-scope-label"
                      label="批量执行范围"
                      value={scope}
                      onChange={(e: SelectChangeEvent<BatchQueueScope>) =>
                        setScope(e.target.value as BatchQueueScope)
                      }
                    >
                      <MenuItem value="images_and_videos">全部图片 + 视频（先图后视频）</MenuItem>
                      <MenuItem value="images_only">仅批量生成关键帧图片</MenuItem>
                      <MenuItem value="videos_only">仅批量生成视频</MenuItem>
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={12} sm={4}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="batch-engine-label">视频生成引擎</InputLabel>
                    <Select
                      labelId="batch-engine-label"
                      label="视频生成引擎"
                      value={videoEngine}
                      onChange={(e: SelectChangeEvent<VideoEngine>) =>
                        setVideoEngine(e.target.value as VideoEngine)
                      }
                    >
                      <MenuItem value="comfyui">远程 ComfyUI 服务器</MenuItem>
                      <MenuItem value="minimax_h3_relay">MiniMax H3 兼容中转（环境变量）</MenuItem>
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={6} sm={2}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="batch-res-label">视频分辨率</InputLabel>
                    <Select
                      labelId="batch-res-label"
                      label="视频分辨率"
                      value={resolution}
                      onChange={(e) => setResolution(e.target.value)}
                    >
                      <MenuItem value="480P">480P</MenuItem>
                      <MenuItem value="768P">768P</MenuItem>
                      <MenuItem value="1080P">1080P</MenuItem>
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={6} sm={2}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="batch-ratio-label">画幅比例</InputLabel>
                    <Select
                      labelId="batch-ratio-label"
                      label="画幅比例"
                      value={aspectRatio}
                      onChange={(e) => setAspectRatio(e.target.value)}
                    >
                      <MenuItem value="16:9">16:9</MenuItem>
                      <MenuItem value="9:16">9:16</MenuItem>
                      <MenuItem value="1:1">1:1</MenuItem>
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={6} sm={3}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="batch-img-conc-label">图片并发数</InputLabel>
                    <Select
                      labelId="batch-img-conc-label"
                      label="图片并发数"
                      value={String(imageConcurrency)}
                      onChange={(e) => setImageConcurrency(Number.parseInt(e.target.value, 10) || 2)}
                    >
                      <MenuItem value="1">1 并发</MenuItem>
                      <MenuItem value="2">2 并发（推荐）</MenuItem>
                      <MenuItem value="3">3 并发</MenuItem>
                      <MenuItem value="4">4 并发</MenuItem>
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={6} sm={3}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="batch-vid-conc-label">视频并发数</InputLabel>
                    <Select
                      labelId="batch-vid-conc-label"
                      label="视频并发数"
                      value={String(videoConcurrency)}
                      onChange={(e) => setVideoConcurrency(Number.parseInt(e.target.value, 10) || 1)}
                    >
                      <MenuItem value="1">1 并发（推荐）</MenuItem>
                      <MenuItem value="2">2 并发</MenuItem>
                      <MenuItem value="3">3 并发</MenuItem>
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={12} sm={6}>
                  <Stack
                    direction={{ xs: "column", sm: "row" }}
                    spacing={2}
                    alignItems={{ xs: "flex-start", sm: "center" }}
                    sx={{ height: "100%" }}
                  >
                    <FormControlLabel
                      control={
                        <Switch
                          checked={skipExisting}
                          onChange={(e) => setSkipExisting(e.target.checked)}
                        />
                      }
                      label="跳过已有产出"
                    />
                    {includeVideos ? (
                      <FormControlLabel
                        control={
                          <Switch
                            checked={autoAssembleMv}
                            onChange={(e) => setAutoAssembleMv(e.target.checked)}
                          />
                        }
                        label="视频完成后自动合成完整 MV"
                      />
                    ) : null}
                    {includeVideos && videoEngine === "minimax_h3_relay" ? (
                      <FormControlLabel
                        control={
                          <Switch
                            checked={autoSliceTrackAudio}
                            onChange={(e) => setAutoSliceTrackAudio(e.target.checked)}
                          />
                        }
                        label="Ref2VA 自动切原曲音频"
                      />
                    ) : null}
                  </Stack>
                </Grid>
              </Grid>

              <Stack
                direction={{ xs: "column", sm: "row" }}
                justifyContent="space-between"
                alignItems={{ xs: "flex-start", sm: "center" }}
                spacing={1.5}
              >
                <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
                  <Chip size="small" variant="outlined" label={`首帧图 ${estFirstImages} 张`} />
                  {estLastImages > 0 ? (
                    <Chip size="small" variant="outlined" label={`尾帧图 ${estLastImages} 张`} />
                  ) : null}
                  {includeVideos ? (
                    <Chip size="small" variant="outlined" label={`视频 ${estVideos} 段`} />
                  ) : null}
                  {estSkipped > 0 ? (
                    <Chip size="small" color="success" variant="outlined" label={`跳过已完成 ${estSkipped} 项`} />
                  ) : null}
                </Stack>

                <Button
                  variant="contained"
                  startIcon={<PlaylistPlayIcon />}
                  disabled={isLoading || shots.length === 0}
                  onClick={handleEnqueue}
                >
                  一键加入队列并开始生成
                </Button>
              </Stack>
            </Stack>
          )}

          {queues.length > 0 ? (
            <>
              <Divider />
              <Stack spacing={2}>
                <Stack
                  direction={{ xs: "column", sm: "row" }}
                  justifyContent="space-between"
                  alignItems={{ xs: "flex-start", sm: "center" }}
                  spacing={1.5}
                >
                  <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                    <Typography variant="subtitle2">队列监控</Typography>
                    {activeQueue ? (
                      <StatusChip
                        kind={activeQueue.status}
                        label={getQueueStatusLabel(activeQueue.status)}
                      />
                    ) : null}
                  </Stack>

                  {queues.length > 1 ? (
                    <FormControl size="small" sx={{ minWidth: 260 }}>
                      <InputLabel id="select-batch-queue-label">切换历史队列</InputLabel>
                      <Select
                        labelId="select-batch-queue-label"
                        label="切换历史队列"
                        value={activeQueue?.queue_id ?? ""}
                        onChange={(e) => onSelectQueue(e.target.value)}
                      >
                        {queues.map((q) => (
                          <MenuItem key={q.queue_id} value={q.queue_id}>
                            {q.queue_id} · {getQueueStatusLabel(q.status)} ({q.completed_count}/
                            {q.total_items})
                          </MenuItem>
                        ))}
                      </Select>
                    </FormControl>
                  ) : null}
                </Stack>

                {activeQueue ? (
                  <Stack spacing={1.5}>
                    <Stack
                      direction={{ xs: "column", sm: "row" }}
                      justifyContent="space-between"
                      alignItems={{ xs: "flex-start", sm: "center" }}
                      spacing={1}
                    >
                      <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                        <Chip
                          size="small"
                          color="success"
                          variant="outlined"
                          label={`已完成 ${activeQueue.completed_count}/${activeQueue.total_items}`}
                        />
                        <Chip
                          size="small"
                          color="primary"
                          variant="outlined"
                          label={`进行中 ${activeQueue.running_count}`}
                        />
                        <Chip
                          size="small"
                          variant="outlined"
                          label={`等待中 ${activeQueue.pending_count}`}
                        />
                        {activeQueue.failed_count > 0 ? (
                          <Chip
                            size="small"
                            color="error"
                            variant="outlined"
                            label={`失败 ${activeQueue.failed_count}`}
                          />
                        ) : null}
                        {activeQueue.skipped_count > 0 ? (
                          <Chip
                            size="small"
                            variant="outlined"
                            label={`已跳过 ${activeQueue.skipped_count}`}
                          />
                        ) : null}
                      </Stack>

                      <Stack direction="row" spacing={1}>
                        {activeQueue.status === "running" || activeQueue.status === "pending" ? (
                          <Button
                            size="small"
                            variant="outlined"
                            color="warning"
                            startIcon={<PauseIcon />}
                            onClick={() => void onPauseQueue(activeQueue.queue_id)}
                          >
                            暂停队列
                          </Button>
                        ) : null}
                        {activeQueue.status === "paused" ? (
                          <Button
                            size="small"
                            variant="contained"
                            startIcon={<PlayArrowIcon />}
                            onClick={() => void onResumeQueue(activeQueue.queue_id)}
                          >
                            继续队列
                          </Button>
                        ) : null}
                        {activeQueue.failed_count > 0 ? (
                          <Button
                            size="small"
                            variant="outlined"
                            startIcon={<ReplayIcon />}
                            onClick={() => void onRetryFailedQueue(activeQueue.queue_id)}
                          >
                            重试失败项 ({activeQueue.failed_count})
                          </Button>
                        ) : null}
                        {activeQueue.status === "running" ||
                        activeQueue.status === "pending" ||
                        activeQueue.status === "paused" ? (
                          <Button
                            size="small"
                            variant="outlined"
                            color="error"
                            startIcon={<CancelIcon />}
                            onClick={() => void onCancelQueue(activeQueue.queue_id)}
                          >
                            取消队列
                          </Button>
                        ) : null}
                      </Stack>
                    </Stack>

                    <LinearProgress
                      variant="determinate"
                      value={computeQueueProgress(activeQueue)}
                    />

                    {activeQueue.status === "completed" && activeQueue.scope !== "images_only" ? (
                      <Alert
                        severity="success"
                        action={
                          onGoToMvExport ? (
                            <Button
                              color="inherit"
                              size="small"
                              variant="outlined"
                              onClick={onGoToMvExport}
                            >
                              前往合成 / 查看完整 MV
                            </Button>
                          ) : undefined
                        }
                      >
                        所有分镜视频均已完成，可立即合成并导出带原曲音轨的完整 MV！
                      </Alert>
                    ) : null}

                    <TableContainer sx={{ maxHeight: 380 }}>
                      <Table size="small" stickyHeader aria-label="批量生成任务队列列表">
                        <TableHead>
                          <TableRow>
                            <TableCell>#</TableCell>
                            <TableCell>镜号</TableCell>
                            <TableCell>任务类型</TableCell>
                            <TableCell>状态</TableCell>
                            <TableCell>说明 / 错误</TableCell>
                            <TableCell>产出预览</TableCell>
                          </TableRow>
                        </TableHead>
                        <TableBody>
                          {activeQueue.items.map((item) => {
                            const outAsset = item.output_asset_id
                              ? assetById.get(item.output_asset_id)
                              : undefined;
                            return (
                              <TableRow key={item.item_id} hover>
                                <TableCell>{item.position + 1}</TableCell>
                                <TableCell>
                                  <Typography variant="body2">
                                    #{item.shot_index} {item.shot_id}
                                  </Typography>
                                </TableCell>
                                <TableCell>{getTaskKindLabel(item.task_kind)}</TableCell>
                                <TableCell>
                                  <StatusChip
                                    kind={item.status}
                                    label={getTaskStatusLabel(item.status)}
                                  />
                                </TableCell>
                                <TableCell sx={{ maxWidth: 280 }}>
                                  {item.error_message ? (
                                    <Typography variant="caption" color="error">
                                      {item.error_message}
                                    </Typography>
                                  ) : item.status === "waiting_dependency" ? (
                                    <Typography variant="caption" color="text.secondary">
                                      等待本镜关键帧完成
                                    </Typography>
                                  ) : item.job_id ? (
                                    <Typography variant="caption" color="text.secondary">
                                      {item.job_id}
                                    </Typography>
                                  ) : (
                                    "—"
                                  )}
                                </TableCell>
                                <TableCell>
                                  {outAsset?.media_type === "image" ? (
                                    <Box
                                      component="img"
                                      src={outAsset.file_url}
                                      alt={outAsset.title}
                                      sx={{
                                        width: 80,
                                        height: 45,
                                        objectFit: "cover",
                                        borderRadius: 1,
                                      }}
                                    />
                                  ) : outAsset?.media_type === "video" ? (
                                    <Box
                                      component="video"
                                      controls
                                      src={outAsset.file_url}
                                      sx={{ width: 128, height: 72, borderRadius: 1 }}
                                    />
                                  ) : (
                                    <Typography variant="caption" color="text.secondary">
                                      {item.output_asset_id ?? "—"}
                                    </Typography>
                                  )}
                                </TableCell>
                              </TableRow>
                            );
                          })}
                        </TableBody>
                      </Table>
                    </TableContainer>
                  </Stack>
                ) : null}
              </Stack>
            </>
          ) : null}
        </Stack>
      </CardContent>
    </Card>
  );
}
