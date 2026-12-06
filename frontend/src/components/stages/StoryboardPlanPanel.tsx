/**
 * Stage 3 MiniMax H3 `17n+5` 帧网格与动态规划分镜面板组件。
 *
 * 核心功能与职责：
 * - 配置 `ceil`/`round` 网格策略、4~15s 目标时长偏好及歌词/节拍权重参数
 * - 展示总镜数、总 24fps 帧数、尾帧裁剪统计及分镜明细表，支持按分镜时间窗试听
 *
 * 关联功能文档：
 * - features/03-h3-storyboard-planner.md
 */

import { useState, type ReactElement } from "react";
import MovieCreationIcon from "@mui/icons-material/MovieCreation";
import PlayArrowIcon from "@mui/icons-material/PlayArrow";
import {
  Alert,
  Button,
  FormControl,
  Grid,
  IconButton,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Slider,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tooltip,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import {
  formatMsToFrame24,
  formatMsToTimestamp,
  type AudioPlaybackState,
} from "../../hooks/useAudioPlayback";
import type { H3RoundingMode, PlannerConfig, StoryboardPlan } from "../../types/audio";
import { AudioTransportBar } from "../shared/AudioTransportBar";
import { MetricCard } from "../shared/MetricCard";
import { SectionCard } from "../shared/SectionCard";
import { StatusChip } from "../shared/StatusChip";

export interface StoryboardPlanPanelProps {
  readonly trackId: string | null;
  readonly hasTimeline: boolean;
  readonly plan: StoryboardPlan | null;
  readonly isLoading: boolean;
  readonly errorMessage: string | null;
  readonly playback: AudioPlaybackState;
  readonly onGenerate: (params: {
    readonly trackId: string;
    readonly config: PlannerConfig;
  }) => Promise<void>;
}

/** Stage 3 UI: MiniMax H3 17n+5 frame-grid DP storyboard planning and audition. */
export function StoryboardPlanPanel({
  trackId,
  hasTimeline,
  plan,
  isLoading,
  errorMessage,
  playback,
  onGenerate,
}: StoryboardPlanPanelProps): ReactElement {
  const [roundingMode, setRoundingMode] = useState<H3RoundingMode>("ceil");
  const [minShotMs, setMinShotMs] = useState<number>(4000);
  const [maxFl2vaTrimFrames, setMaxFl2vaTrimFrames] = useState<number>(2);

  const handleRoundingChange = (event: SelectChangeEvent<H3RoundingMode>): void => {
    setRoundingMode(event.target.value as H3RoundingMode);
  };

  const handleGenerate = (): void => {
    if (!trackId) {
      return;
    }
    void onGenerate({
      trackId,
      config: {
        rounding_mode: roundingMode,
        min_shot_ms: minShotMs,
        max_shot_ms: 15000,
        beat_snap_tolerance_ms: 180,
        max_fl2va_trim_frames: maxFl2vaTrimFrames,
      },
    });
  };

  return (
    <SectionCard
      stepNumber={3}
      title="MiniMax H3 17n+5 分镜方案"
      subtitle="以音乐节拍与歌词边界为约束，结合 24fps 帧网格（F = 17n + 5）进行动态规划切镜，输出 Ref2VA/FL2VA 参数与音频切片范围"
      action={
        plan ? (
          <StatusChip
            kind="accepted"
            label={`共 ${plan.shots.length} 镜 · 零累计漂移`}
          />
        ) : null
      }
    >
      <Stack spacing={2.5}>
        {!hasTimeline ? (
          <Alert severity="info">
            请先完成「阶段 2：音频时间戳提取」后再生成分镜方案。
          </Alert>
        ) : null}

        <Grid container spacing={3} alignItems="center">
          <Grid item xs={12} sm={4} md={3}>
            <FormControl fullWidth size="small">
              <InputLabel id="rounding-mode-label">H3 帧网格取整策略</InputLabel>
              <Select
                labelId="rounding-mode-label"
                label="H3 帧网格取整策略"
                value={roundingMode}
                onChange={handleRoundingChange}
              >
                <MenuItem value="ceil">ceil（向上取整，官方默认）</MenuItem>
                <MenuItem value="round">round（就近取整，部分中转站）</MenuItem>
              </Select>
            </FormControl>
          </Grid>

          <Grid item xs={12} sm={4} md={3}>
            <Typography variant="caption" color="text.secondary">
              最短单镜时长：{(minShotMs / 1000).toFixed(1)}s
            </Typography>
            <Slider
              size="small"
              min={4000}
              max={8000}
              step={500}
              value={minShotMs}
              onChange={(_e, v) => setMinShotMs(Array.isArray(v) ? (v[0] ?? 4000) : v)}
              aria-label="最短单镜时长"
            />
          </Grid>

          <Grid item xs={12} sm={4} md={3}>
            <Typography variant="caption" color="text.secondary">
              FL2VA 允许裁尾上限：{maxFl2vaTrimFrames} 帧
            </Typography>
            <Slider
              size="small"
              min={0}
              max={6}
              step={1}
              value={maxFl2vaTrimFrames}
              onChange={(_e, v) => setMaxFl2vaTrimFrames(Array.isArray(v) ? (v[0] ?? 2) : v)}
              aria-label="FL2VA 最大裁尾帧数"
            />
          </Grid>

          <Grid item xs={12} md={3}>
            <Stack direction="row" justifyContent={{ xs: "flex-start", md: "flex-end" }}>
              <Button
                variant="contained"
                startIcon={<MovieCreationIcon />}
                disabled={!trackId || !hasTimeline || isLoading}
                onClick={handleGenerate}
              >
                {isLoading ? "规划分镜中..." : "生成分镜方案"}
              </Button>
            </Stack>
          </Grid>
        </Grid>

        {isLoading ? <LinearProgress /> : null}
        {errorMessage ? <Alert severity="error">{errorMessage}</Alert> : null}

        {plan ? (
          <Stack spacing={2.5}>
            <AudioTransportBar
              trackId={plan.track_id}
              totalDurationMs={plan.total_duration_ms}
              playback={playback}
            />

            <Grid container spacing={2}>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="分镜总数量"
                  value={`${plan.shots.length} 镜`}
                  helperText={`整曲 ${formatMsToTimestamp(plan.total_duration_ms)}`}
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="成片目标总帧 (24fps)"
                  value={`${plan.total_target_frames_24fps} 帧`}
                  helperText="严格等于整曲总帧数"
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="H3 实际生成总帧"
                  value={`${plan.total_h3_generated_frames} 帧`}
                  helperText={`取整策略: ${plan.rounding_mode}`}
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="总尾部待裁帧"
                  value={`${plan.total_trim_tail_frames} 帧`}
                  helperText={`约 ${(plan.total_trim_tail_frames / 24).toFixed(2)}s 冗余`}
                />
              </Grid>
            </Grid>

            <TableContainer>
              <Table size="small" aria-label="MiniMax H3 分镜计划表">
                <TableHead>
                  <TableRow>
                    <TableCell>镜号</TableCell>
                    <TableCell>音乐区间</TableCell>
                    <TableCell>目标帧</TableCell>
                    <TableCell>H3 请求 / 实际帧</TableCell>
                    <TableCell>裁尾</TableCell>
                    <TableCell>推荐模式 / 乐段 / 节奏</TableCell>
                    <TableCell>对应歌词与切片</TableCell>
                    <TableCell align="right">试听</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {plan.shots.map((shot) => (
                    <TableRow key={shot.shot_id} hover>
                      <TableCell>#{shot.index}</TableCell>
                      <TableCell>
                        <Typography variant="body2">
                          {formatMsToTimestamp(shot.music_start_ms)} →{" "}
                          {formatMsToTimestamp(shot.music_end_ms)}
                        </Typography>
                        <Typography variant="caption" color="text.secondary">
                          {(shot.target_duration_ms / 1000).toFixed(3)}s ·{" "}
                          {formatMsToFrame24(shot.music_start_ms)}–
                          {formatMsToFrame24(shot.music_end_ms)}
                        </Typography>
                      </TableCell>
                      <TableCell>{shot.target_frames_24fps}f</TableCell>
                      <TableCell>
                        <Typography variant="body2">
                          {shot.h3_request_duration_s}s → {shot.h3_actual_frames}f
                        </Typography>
                        <Typography variant="caption" color="text.secondary">
                          {(shot.h3_actual_duration_ms / 1000).toFixed(3)}s
                        </Typography>
                      </TableCell>
                      <TableCell>{shot.trim_tail_frames}f</TableCell>
                      <TableCell>
                        <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
                          <StatusChip kind={shot.recommended_mode} />
                          <StatusChip kind={shot.section_label} variant="outlined" />
                          <StatusChip kind={shot.pacing_hint} variant="outlined" />
                        </Stack>
                      </TableCell>
                      <TableCell>
                        <Typography variant="body2">
                          {shot.lyric_text || "（无演唱纯画面/器乐段）"}
                        </Typography>
                        <Typography variant="caption" color="text.secondary">
                          切片：{formatMsToTimestamp(shot.audio_slice_start_ms)} →{" "}
                          {formatMsToTimestamp(shot.audio_slice_end_ms)}
                        </Typography>
                      </TableCell>
                      <TableCell align="right">
                        <Tooltip title="试听本镜原曲片段">
                          <IconButton
                            size="small"
                            color="primary"
                            onClick={() =>
                              playback.playSegment(shot.music_start_ms, shot.music_end_ms)
                            }
                            aria-label={`试听 ${shot.shot_id}`}
                          >
                            <PlayArrowIcon fontSize="small" />
                          </IconButton>
                        </Tooltip>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
          </Stack>
        ) : null}
      </Stack>
    </SectionCard>
  );
}
