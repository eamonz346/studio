/**
 * Stage 2 音频时间戳提取、歌词对齐交互与动态字幕子面板宿主组件。
 *
 * 核心功能与职责：
 * - 配置提取引擎预设（`auto`/`fast_builtin`/`linux_gpu_full`/`remote_firered`）与空档阈值
 * - 集成音轨/人声/伴奏试听、乐段分布、逐句歌词点击跳转与 `SubtitleStudioSection`
 *
 * 关联功能文档：
 * - features/02-timeline-and-lyric-alignment.md
 */

import { useState, type ReactElement } from "react";
import AutoFixHighIcon from "@mui/icons-material/AutoFixHigh";
import DownloadIcon from "@mui/icons-material/Download";
import PlayArrowIcon from "@mui/icons-material/PlayArrow";
import SettingsIcon from "@mui/icons-material/Settings";
import TimelineIcon from "@mui/icons-material/Timeline";
import {
  Alert,
  Button,
  Card,
  CardContent,
  Chip,
  FormControl,
  FormControlLabel,
  Grid,
  IconButton,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Slider,
  Stack,
  Switch,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Tooltip,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import { getTrackStemUrl } from "../../api/audioApi";
import {
  formatMsToFrame24,
  formatMsToTimestamp,
  type AudioPlaybackState,
} from "../../hooks/useAudioPlayback";
import type {
  AudioPreviewSource,
  AudioTimeline,
  ExtractorPreset,
  GapKind,
  GapSegment,
} from "../../types/audio";
import type { ProviderStatusItem } from "../../types/studio";
import { AudioTransportBar } from "../shared/AudioTransportBar";
import { FilePickerField } from "../shared/FilePickerField";
import { MetricCard } from "../shared/MetricCard";
import { SectionCard } from "../shared/SectionCard";
import { StatusChip } from "../shared/StatusChip";

export interface TimelineExtractPanelProps {
  readonly trackId: string | null;
  readonly timeline: AudioTimeline | null;
  readonly savedLyricsFilename: string | null;
  readonly lyricAlignerStatus: ProviderStatusItem | null;
  readonly hasVocalsStem: boolean;
  readonly hasInstrumentalStem: boolean;
  readonly audioPreviewSource: AudioPreviewSource;
  readonly onChangeAudioPreviewSource: (source: AudioPreviewSource) => void;
  readonly onOpenProviderConfig: () => void;
  readonly isLoading: boolean;
  readonly errorMessage: string | null;
  readonly playback: AudioPlaybackState;
  readonly onExtract: (params: {
    readonly trackId: string;
    readonly preset: ExtractorPreset;
    readonly lyricsText: string;
    readonly lyricsFile: File | null;
    readonly forceRemoteRefresh?: boolean;
    readonly shortGapThresholdMs: number;
    readonly interludeThresholdMs: number;
  }) => Promise<void>;
  readonly onGoNextStage: () => void;
}

interface UnifiedTimelineRow {
  readonly id: string;
  readonly rowType: "vocal" | GapKind;
  readonly badgeLabel: string;
  readonly startMs: number;
  readonly endMs: number;
  readonly text: string;
  readonly detailText: string;
  readonly trailingBreathMs: number | null;
}

function gapLabel(kind: GapKind): string {
  switch (kind) {
    case "intro":
      return "前奏";
    case "outro":
      return "尾奏";
    case "interlude":
      return "间奏";
    case "short_gap":
      return "短留白";
    default:
      return "换气";
  }
}

function buildUnifiedRows(timeline: AudioTimeline): readonly UnifiedTimelineRow[] {
  const gaps = timeline.gaps ?? [];
  const breathByStart = new Map<number, GapSegment>();
  for (const gap of gaps) {
    if (!gap.standalone) {
      breathByStart.set(gap.start_ms, gap);
    }
  }

  const rows: UnifiedTimelineRow[] = timeline.lyrics.map((line) => {
    const trailing = breathByStart.get(line.end_ms) ?? null;
    return {
      id: line.line_id,
      rowType: "vocal",
      badgeLabel: "演唱",
      startMs: line.start_ms,
      endMs: line.end_ms,
      text: line.text,
      detailText: `${line.words.length} 词 · 置信度 ${(line.confidence * 100).toFixed(0)}%`,
      trailingBreathMs: trailing ? trailing.duration_ms : null,
    };
  });

  for (const gap of gaps) {
    if (!gap.standalone) {
      continue;
    }
    rows.push({
      id: gap.gap_id,
      rowType: gap.kind,
      badgeLabel: gapLabel(gap.kind),
      startMs: gap.start_ms,
      endMs: gap.end_ms,
      text:
        gap.kind === "short_gap"
          ? "短过门 / 情绪留白（分镜自动吸收为前/后缓冲）"
          : `${gapLabel(gap.kind)}无歌词区间（可独立设为 FL2VA / I2VA 纯画面分镜）`,
      detailText: `无演唱 · ${(gap.duration_ms / 1000).toFixed(3)}s`,
      trailingBreathMs: null,
    });
  }

  rows.sort((a, b) => a.startMs - b.startMs || a.endMs - b.endMs);
  return rows;
}

/** Stage 2 UI: decoupled beat, section, energy, gap classification, and lyric alignment. */
export function TimelineExtractPanel({
  trackId,
  timeline,
  savedLyricsFilename,
  lyricAlignerStatus,
  hasVocalsStem,
  hasInstrumentalStem,
  audioPreviewSource,
  onChangeAudioPreviewSource,
  onOpenProviderConfig,
  isLoading,
  errorMessage,
  playback,
  onExtract,
  onGoNextStage,
}: TimelineExtractPanelProps): ReactElement {
  const [preset, setPreset] = useState<ExtractorPreset>("auto");
  const [lyricsFile, setLyricsFile] = useState<File | null>(null);
  const [lyricsText, setLyricsText] = useState<string>("");
  const [forceRemoteRefresh, setForceRemoteRefresh] = useState<boolean>(false);
  const [shortGapThresholdMs, setShortGapThresholdMs] = useState<number>(1500);
  const [interludeThresholdMs, setInterludeThresholdMs] = useState<number>(4000);

  const handlePresetChange = (event: SelectChangeEvent<ExtractorPreset>): void => {
    setPreset(event.target.value as ExtractorPreset);
  };

  const handleSubmit = (): void => {
    if (!trackId) {
      return;
    }
    void onExtract({
      trackId,
      preset,
      lyricsText,
      lyricsFile,
      forceRemoteRefresh,
      shortGapThresholdMs,
      interludeThresholdMs,
    });
  };

  const unifiedRows = timeline ? buildUnifiedRows(timeline) : [];
  const standaloneGapCount = timeline
    ? (timeline.gaps ?? []).filter((gap) => gap.standalone).length
    : 0;

  return (
    <SectionCard
      stepNumber={2}
      title="音频时间戳提取"
      subtitle="消费标准 CBR MP3 与中文歌词（.lrc / .srt / .txt），输出毫秒级词句时间戳、3 级空隙/间奏切分、节拍与能量曲线"
      action={
        timeline ? (
          <StatusChip
            kind="accepted"
            label={`BPM ${timeline.track_meta.bpm.toFixed(1)} · ${timeline.beats.length} 拍`}
          />
        ) : null
      }
    >
      <Stack spacing={2.5}>
        {!trackId ? (
          <Alert severity="info">
            请先在「阶段 1」完成音频准入校验与标准 MP3 转换，或从顶部下拉栏选择历史音轨。
          </Alert>
        ) : null}

        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
          <StatusChip
            kind={lyricAlignerStatus?.configured ? "accepted" : "warn"}
            label={
              lyricAlignerStatus?.configured
                ? `FireRed 远端人声分离 & 歌词对齐已就绪（${lyricAlignerStatus.model}）`
                : "FireRed 远端人声分离 & 歌词对齐未配置（当前使用本地信号处理兜底）"
            }
          />
          <Button
            size="small"
            variant="outlined"
            startIcon={<SettingsIcon />}
            onClick={onOpenProviderConfig}
          >
            配置 FireRed API
          </Button>
        </Stack>

        <Grid container spacing={2}>
          <Grid item xs={12} md={5}>
            <Stack spacing={2}>
              <FormControl fullWidth size="small">
                <InputLabel id="extractor-preset-label">模型调度策略</InputLabel>
                <Select
                  labelId="extractor-preset-label"
                  label="模型调度策略"
                  value={preset}
                  onChange={handlePresetChange}
                >
                  <MenuItem value="auto">
                    auto（优先本地 GPU 模型 → 缺省自动调用 FireRed 远端 BS-Roformer + ASR2 → 否则内置基线）
                  </MenuItem>
                  <MenuItem value="remote_firered">
                    remote_firered（强制调用 FireRed 远端 BS-Roformer 人声分离 + FireRedASR2）
                  </MenuItem>
                  <MenuItem value="fast_builtin">fast_builtin（纯跨平台快速基线）</MenuItem>
                  <MenuItem value="linux_gpu_full">
                    linux_gpu_full（Linux 强制全套开源模型：RoFormer / BeatThis / SongFormer / Qwen3）
                  </MenuItem>
                </Select>
              </FormControl>

              {preset === "auto" || preset === "remote_firered" ? (
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={forceRemoteRefresh}
                      onChange={(e) => setForceRemoteRefresh(e.target.checked)}
                    />
                  }
                  label="强制重新远端识别（忽略本地 FireRed 缓存）"
                />
              ) : null}

              <FilePickerField
                label="上传歌词文件（可选，配置 FireRed 时可免歌词自动听写）"
                accept=".lrc,.srt,.txt"
                selectedFile={lyricsFile}
                helperText="支持 .lrc / .srt / .txt；若已配置 FireRed，未传歌词将自动 ASR 听写，上传歌词则自动纠错并生成字级时间戳。"
                onFileSelect={setLyricsFile}
              />

              {savedLyricsFilename && !lyricsFile && lyricsText.trim().length === 0 ? (
                <Alert severity="success" variant="outlined">
                  当前音轨已缓存歌词：{savedLyricsFilename}（调整阈值后可直接点击「开始提取时间戳」复用，或重新上传覆盖）。
                </Alert>
              ) : null}

              <Stack spacing={0.5}>
                <Typography variant="caption" color="text.secondary">
                  独立留白空隙阈值：{(shortGapThresholdMs / 1000).toFixed(1)}s（低于此值视为句间换气安全区）
                </Typography>
                <Slider
                  size="small"
                  min={500}
                  max={3500}
                  step={100}
                  value={shortGapThresholdMs}
                  onChange={(_e, val) => {
                    const next = Array.isArray(val) ? (val[0] ?? 1500) : val;
                    setShortGapThresholdMs(Math.min(next, interludeThresholdMs));
                  }}
                  aria-label="独立留白空隙阈值"
                />
              </Stack>

              <Stack spacing={0.5}>
                <Typography variant="caption" color="text.secondary">
                  独立纯画面间奏阈值：{(interludeThresholdMs / 1000).toFixed(1)}s（达到 H3 下限可独立成镜）
                </Typography>
                <Slider
                  size="small"
                  min={4000}
                  max={8000}
                  step={500}
                  value={interludeThresholdMs}
                  onChange={(_e, val) => {
                    const next = Array.isArray(val) ? (val[0] ?? 4000) : val;
                    setInterludeThresholdMs(next);
                    if (shortGapThresholdMs > next) {
                      setShortGapThresholdMs(next);
                    }
                  }}
                  aria-label="独立间奏分镜阈值"
                />
              </Stack>
            </Stack>
          </Grid>

          <Grid item xs={12} md={7}>
            <TextField
              fullWidth
              multiline
              minRows={7}
              maxRows={11}
              label="或直接粘贴中文歌词（支持 LRC 时间标签或纯文本分行）"
              placeholder={"[00:08.00]夜色落进霓虹的街道\n[00:12.50]风吹过旧车站牌"}
              value={lyricsText}
              disabled={lyricsFile !== null}
              onChange={(event) => setLyricsText(event.target.value)}
            />
          </Grid>
        </Grid>

        <Stack direction="row" justifyContent="flex-end">
          <Button
            variant="contained"
            startIcon={<TimelineIcon />}
            disabled={!trackId || isLoading}
            onClick={handleSubmit}
          >
            {isLoading ? "提取时间戳中..." : "开始提取时间戳"}
          </Button>
        </Stack>

        {isLoading ? <LinearProgress /> : null}
        {errorMessage ? <Alert severity="error">{errorMessage}</Alert> : null}

        {timeline ? (
          <Stack spacing={2.5}>
            {hasVocalsStem || hasInstrumentalStem ? (
              <Card variant="outlined">
                <CardContent sx={{ py: 1.5, "&:last-child": { pb: 1.5 } }}>
                  <Stack
                    direction={{ xs: "column", sm: "row" }}
                    justifyContent="space-between"
                    alignItems={{ xs: "flex-start", sm: "center" }}
                    spacing={1.5}
                  >
                    <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap alignItems="center">
                      <Typography variant="caption" color="text.secondary">
                        试听音轨切换：
                      </Typography>
                      <Chip
                        size="small"
                        color={audioPreviewSource === "mix" ? "primary" : "default"}
                        variant={audioPreviewSource === "mix" ? "filled" : "outlined"}
                        label="原曲混音"
                        onClick={() => onChangeAudioPreviewSource("mix")}
                      />
                      {hasVocalsStem ? (
                        <Chip
                          size="small"
                          color={audioPreviewSource === "vocals" ? "primary" : "default"}
                          variant={audioPreviewSource === "vocals" ? "filled" : "outlined"}
                          label="BS-Roformer 人声 (vocals)"
                          onClick={() => onChangeAudioPreviewSource("vocals")}
                        />
                      ) : null}
                      {hasInstrumentalStem ? (
                        <Chip
                          size="small"
                          color={audioPreviewSource === "instrumental" ? "primary" : "default"}
                          variant={audioPreviewSource === "instrumental" ? "filled" : "outlined"}
                          label="BS-Roformer 伴奏 (instrumental)"
                          onClick={() => onChangeAudioPreviewSource("instrumental")}
                        />
                      ) : null}
                    </Stack>

                    {trackId ? (
                      <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                        {hasVocalsStem ? (
                          <Button
                            size="small"
                            variant="outlined"
                            startIcon={<DownloadIcon />}
                            component="a"
                            href={getTrackStemUrl(trackId, "vocals")}
                            download={`${trackId}_vocals.wav`}
                          >
                            下载人声 WAV
                          </Button>
                        ) : null}
                        {hasInstrumentalStem ? (
                          <Button
                            size="small"
                            variant="outlined"
                            startIcon={<DownloadIcon />}
                            component="a"
                            href={getTrackStemUrl(trackId, "instrumental")}
                            download={`${trackId}_instrumental.wav`}
                          >
                            下载伴奏 WAV
                          </Button>
                        ) : null}
                      </Stack>
                    ) : null}
                  </Stack>
                </CardContent>
              </Card>
            ) : null}

            <AudioTransportBar
              trackId={timeline.track_meta.track_id}
              totalDurationMs={timeline.track_meta.duration_ms}
              playback={playback}
            />

            <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
              <Chip
                size="small"
                variant="outlined"
                label={`人声分离: ${timeline.extractor_meta.separator ?? "noop"}`}
              />
              <Chip
                size="small"
                variant="outlined"
                label={`歌词对齐: ${timeline.extractor_meta.lyric_aligner ?? "auto"}`}
              />
              {timeline.extractor_meta.firered_cache ? (
                <Chip
                  size="small"
                  color="primary"
                  variant="outlined"
                  label={`FireRed 模式: ${timeline.extractor_meta.firered_cache}`}
                />
              ) : null}
            </Stack>

            <Grid container spacing={2}>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="估算速度 (BPM)"
                  value={timeline.track_meta.bpm.toFixed(1)}
                  helperText={`拍号 ${timeline.track_meta.time_signature}`}
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="节拍 / 小节重拍"
                  value={`${timeline.beats.length} 拍`}
                  helperText={`${timeline.beats.filter((b) => b.is_downbeat).length} 个小节首拍`}
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="乐段 / 独立间奏"
                  value={`${timeline.sections.length} 段`}
                  helperText={`${standaloneGapCount} 个独立空隙/间奏区间`}
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="歌词行数 / 对齐器"
                  value={`${timeline.lyrics.length} 句`}
                  helperText={timeline.extractor_meta.lyric_aligner ?? "auto"}
                />
              </Grid>
            </Grid>

            <Stack spacing={1}>
              <Typography variant="subtitle2" color="text.secondary">
                乐段结构分布（点击可试听）
              </Typography>
              <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                {timeline.sections.map((sec) => (
                  <Button
                    key={sec.section_id}
                    size="small"
                    variant="outlined"
                    onClick={() => playback.playSegment(sec.start_ms, sec.end_ms)}
                  >
                    <Stack direction="row" spacing={1} alignItems="center">
                      <StatusChip kind={sec.label} label={sec.label} size="small" />
                      <Typography variant="caption">
                        {formatMsToTimestamp(sec.start_ms)}–{formatMsToTimestamp(sec.end_ms)}
                      </Typography>
                    </Stack>
                  </Button>
                ))}
              </Stack>
            </Stack>

            {unifiedRows.length > 0 ? (
              <TableContainer>
                <Table size="small" aria-label="歌词与独立空隙时间戳明细">
                  <TableHead>
                    <TableRow>
                      <TableCell>编号 / 类型</TableCell>
                      <TableCell>精确起止时间（毫秒 / 24fps 帧）</TableCell>
                      <TableCell>内容与句间气口说明</TableCell>
                      <TableCell>明细</TableCell>
                      <TableCell align="right">试听</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {unifiedRows.map((row) => {
                      const durationMs = row.endMs - row.startMs;
                      return (
                        <TableRow key={row.id} hover>
                          <TableCell>
                            <Stack direction="row" spacing={1} alignItems="center">
                              <StatusChip kind={row.rowType} label={row.badgeLabel} />
                              <Typography variant="caption" color="text.secondary">
                                {row.id}
                              </Typography>
                            </Stack>
                          </TableCell>
                          <TableCell>
                            <Typography variant="body2">
                              {formatMsToTimestamp(row.startMs)} → {formatMsToTimestamp(row.endMs)}
                            </Typography>
                            <Typography variant="caption" color="text.secondary">
                              {(durationMs / 1000).toFixed(3)}s · {formatMsToFrame24(row.startMs)}–
                              {formatMsToFrame24(row.endMs)}
                            </Typography>
                          </TableCell>
                          <TableCell>
                            <Typography variant="body2">{row.text}</Typography>
                            {row.trailingBreathMs !== null ? (
                              <Typography variant="caption" color="text.secondary">
                                句尾保留 +{row.trailingBreathMs}ms 安全换气区（供阶段 3 滑动对齐 17n+5）
                              </Typography>
                            ) : null}
                          </TableCell>
                          <TableCell>
                            <Typography variant="caption" color="text.secondary">
                              {row.detailText}
                            </Typography>
                          </TableCell>
                          <TableCell align="right">
                            <Tooltip title={`试听 ${row.badgeLabel}`}>
                              <IconButton
                                size="small"
                                color="primary"
                                onClick={() => playback.playSegment(row.startMs, row.endMs)}
                                aria-label={`试听 ${row.id}`}
                              >
                                <PlayArrowIcon fontSize="small" />
                              </IconButton>
                            </Tooltip>
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              </TableContainer>
            ) : (
              <Alert severity="info">
                当前未检测到独立分段，阶段 3 将自动按节拍与乐段能量生成分镜方案。
              </Alert>
            )}

            <Stack direction="row" justifyContent="flex-end">
              <Button
                variant="contained"
                color="secondary"
                endIcon={<AutoFixHighIcon />}
                onClick={onGoNextStage}
              >
                进入阶段 3：生成 17n+5 分镜方案
              </Button>
            </Stack>
          </Stack>
        ) : null}
      </Stack>
    </SectionCard>
  );
}
