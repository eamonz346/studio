/**
 * Stage 7 完整 MV 合成就绪度核查、音画合流生成与外部 NLE 导出包面板。
 *
 * 核心功能与职责：
 * - 展示各分镜视频就绪状态、目标帧数与总裁剪帧数，配置输出分辨率与回贴音源
 * - 支持勾选字幕烧录/透明叠层、触发合成、在线预览成片与打包下载 NLE ZIP 工程
 *
 * 关联功能文档：
 * - features/09-mv-assembly-and-export.md
 */

import { useEffect, useState, type ReactElement } from "react";
import DownloadIcon from "@mui/icons-material/Download";
import MovieCreationIcon from "@mui/icons-material/MovieCreation";
import RefreshIcon from "@mui/icons-material/Refresh";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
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
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import {
  deleteTrackOverlay,
  downloadPostprodBundle,
  fetchSubtitleFonts,
  fetchSubtitlePresets,
  fetchTrackOverlays,
  uploadCustomSubtitleFont,
  uploadTrackOverlay,
} from "../../api/studioApi";
import type { AudioPlaybackState } from "../../hooks/useAudioPlayback";
import type { AudioTimeline } from "../../types/audio";
import type {
  AudioSourceMode,
  FontRecord,
  MediaAssetRecord,
  MvAssembleRequest,
  MvAssemblyReadiness,
  MvScriptRecord,
  OutputResolutionPreset,
  SubtitleOverlayRecord,
  SubtitlePresetSpec,
  SubtitleStyleConfig,
} from "../../types/studio";
import { AudioTransportBar } from "../shared/AudioTransportBar";
import { MetricCard } from "../shared/MetricCard";
import { SectionCard } from "../shared/SectionCard";
import { StatusChip } from "../shared/StatusChip";
import { LyricEditorDialog } from "./LyricEditorDialog";
import { SubtitlePreviewOverlay } from "./SubtitlePreviewOverlay";
import { SubtitleStudioSection } from "./SubtitleStudioSection";

export interface MvExportPanelProps {
  readonly trackId: string | null;
  readonly activeScript: MvScriptRecord | null;
  readonly timeline: AudioTimeline | null;
  readonly mediaUrl: string | null;
  readonly playback: AudioPlaybackState;
  readonly llmConfigured: boolean;
  readonly readiness: MvAssemblyReadiness | null;
  readonly mvExports: readonly MediaAssetRecord[];
  readonly isLoading: boolean;
  readonly isAssembling: boolean;
  readonly errorMessage: string | null;
  readonly onRefresh: (outputResolution?: OutputResolutionPreset) => Promise<void>;
  readonly onAssemble: (payload: MvAssembleRequest) => Promise<MediaAssetRecord | null>;
  readonly onTimelineUpdated: (updated: AudioTimeline) => void;
  readonly onGoToGeneration: () => void;
}

const DEFAULT_SUBTITLE_CONFIG: SubtitleStyleConfig = {
  render_mode: "ass_burn_in",
  preset: "stage_chorus_boost",
  font_id: "noto_sans_sc",
  font_size_scale: 1.0,
  position: "bottom",
  safe_margin_ratio: null,
  primary_color: "#FFFFFF",
  highlight_color: "#38BDF8",
  outline_color: "#090D16",
  box_opacity: 0.0,
  offset_ms: -60,
  enable_karaoke: true,
  enable_chorus_boost: true,
  enable_beat_pulse: true,
  enable_intro_card: false,
  intro_title: "",
  intro_subtitle: "",
  show_translation: false,
  translation_scale: 0.62,
  translation_color: "#E2E8F0",
  max_line_units: null,
  overlay_id: null,
  overlay_source_fps: 24.0,
  custom_glyph_font_id: null,
};

function formatMsAsClock(ms: number | null): string {
  if (ms === null || ms <= 0) {
    return "00:00.0";
  }
  const totalSec = ms / 1000;
  const mins = Math.floor(totalSec / 60);
  const secs = (totalSec % 60).toFixed(1).padStart(4, "0");
  return `${String(mins).padStart(2, "0")}:${secs}`;
}

function formatBytes(bytes: number): string {
  if (bytes <= 0) {
    return "0 B";
  }
  const mb = bytes / (1024 * 1024);
  if (mb >= 1) {
    return `${mb.toFixed(2)} MB`;
  }
  return `${Math.round(bytes / 1024)} KB`;
}

/** Stage 7 UI: Clean Master cache, music-driven dynamic subtitles, JIZURA overlays, and full MV export. */
export function MvExportPanel({
  trackId,
  activeScript,
  timeline,
  mediaUrl,
  playback,
  llmConfigured,
  readiness,
  mvExports,
  isLoading,
  isAssembling,
  errorMessage,
  onRefresh,
  onAssemble,
  onTimelineUpdated,
  onGoToGeneration,
}: MvExportPanelProps): ReactElement {
  const [outputResolution, setOutputResolution] = useState<OutputResolutionPreset>("native");
  const [audioSource, setAudioSource] = useState<AudioSourceMode>("original");
  const [useMasterCache, setUseMasterCache] = useState<boolean>(true);
  const [subtitleConfig, setSubtitleConfig] = useState<SubtitleStyleConfig>(DEFAULT_SUBTITLE_CONFIG);
  const [selectedExportId, setSelectedExportId] = useState<string>("");

  const [presets, setPresets] = useState<readonly SubtitlePresetSpec[]>([]);
  const [fonts, setFonts] = useState<readonly FontRecord[]>([]);
  const [overlays, setOverlays] = useState<readonly SubtitleOverlayRecord[]>([]);
  const [localError, setLocalError] = useState<string | null>(null);
  const [isUploadingFont, setIsUploadingFont] = useState<boolean>(false);
  const [isUploadingOverlay, setIsUploadingOverlay] = useState<boolean>(false);
  const [isExportingBundle, setIsExportingBundle] = useState<boolean>(false);
  const [editorOpen, setEditorOpen] = useState<boolean>(false);
  const [videoTimeMs, setVideoTimeMs] = useState<number>(0);
  const [showOverlayOnVideo, setShowOverlayOnVideo] = useState<boolean>(false);

  useEffect(() => {
    let active = true;
    void Promise.all([fetchSubtitlePresets(), fetchSubtitleFonts()]).then(
      ([presetList, fontList]) => {
        if (!active) {
          return;
        }
        setPresets(presetList);
        setFonts(fontList);
      },
      () => undefined
    );
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!trackId) {
      setOverlays([]);
      return undefined;
    }
    let active = true;
    void fetchTrackOverlays(trackId).then(
      (list) => {
        if (active) {
          setOverlays(list);
        }
      },
      () => undefined
    );
    return () => {
      active = false;
    };
  }, [trackId]);

  const plan = readiness?.plan ?? null;
  const selectedExport =
    mvExports.find((item) => item.asset_id === selectedExportId) ?? mvExports[0] ?? null;
  const effectiveWidth = selectedExport?.width ?? plan?.output_width ?? 1280;
  const effectiveHeight = selectedExport?.height ?? plan?.output_height ?? 720;

  const handleResolutionChange = (event: SelectChangeEvent<OutputResolutionPreset>): void => {
    const nextPreset = event.target.value as OutputResolutionPreset;
    setOutputResolution(nextPreset);
    void onRefresh(nextPreset);
  };

  const handleAssembleClick = (): void => {
    if (!activeScript) {
      return;
    }
    setLocalError(null);
    const effectiveSubConfig: SubtitleStyleConfig =
      !readiness?.lyrics_available &&
      !subtitleConfig.enable_intro_card &&
      subtitleConfig.render_mode === "ass_burn_in"
        ? { ...subtitleConfig, render_mode: "none" }
        : subtitleConfig;

    void onAssemble({
      script_id: activeScript.script_id,
      output_resolution: outputResolution,
      audio_source: audioSource,
      burn_lyrics: effectiveSubConfig.render_mode === "ass_burn_in",
      subtitle_config: effectiveSubConfig,
      use_master_cache: useMasterCache,
    }).then((created) => {
      if (created) {
        setSelectedExportId(created.asset_id);
      }
    });
  };

  const handleUploadFont = async (file: File): Promise<void> => {
    setLocalError(null);
    setIsUploadingFont(true);
    try {
      const created = await uploadCustomSubtitleFont(file);
      const updated = await fetchSubtitleFonts();
      setFonts(updated);
      setSubtitleConfig((prev) => ({ ...prev, font_id: created.font_id }));
    } catch (err: unknown) {
      setLocalError(err instanceof Error ? err.message : "上传自定义字体失败");
    } finally {
      setIsUploadingFont(false);
    }
  };

  const handleUploadOverlay = async (file: File): Promise<void> => {
    if (!trackId) {
      return;
    }
    setLocalError(null);
    setIsUploadingOverlay(true);
    try {
      const created = await uploadTrackOverlay({
        trackId,
        file,
        fpsHint: subtitleConfig.overlay_source_fps,
      });
      const updated = await fetchTrackOverlays(trackId);
      setOverlays(updated);
      setSubtitleConfig((prev) => ({
        ...prev,
        render_mode: "external_overlay",
        overlay_id: created.overlay_id,
        overlay_source_fps: created.fps ?? prev.overlay_source_fps,
      }));
    } catch (err: unknown) {
      setLocalError(err instanceof Error ? err.message : "上传外部透明层失败");
    } finally {
      setIsUploadingOverlay(false);
    }
  };

  const handleDeleteOverlay = async (overlayId: string): Promise<void> => {
    if (!trackId) {
      return;
    }
    setLocalError(null);
    try {
      await deleteTrackOverlay(trackId, overlayId);
      const updated = await fetchTrackOverlays(trackId);
      setOverlays(updated);
      if (subtitleConfig.overlay_id === overlayId) {
        setSubtitleConfig((prev) => ({
          ...prev,
          overlay_id: updated[0]?.overlay_id ?? null,
        }));
      }
    } catch (err: unknown) {
      setLocalError(err instanceof Error ? err.message : "删除透明层失败");
    }
  };

  const handleDownloadBundle = async (): Promise<void> => {
    if (!activeScript) {
      return;
    }
    setLocalError(null);
    setIsExportingBundle(true);
    try {
      const blob = await downloadPostprodBundle({
        script_id: activeScript.script_id,
        output_resolution: outputResolution,
        audio_source: audioSource,
        burn_lyrics: subtitleConfig.render_mode === "ass_burn_in",
        subtitle_config: subtitleConfig,
        use_master_cache: useMasterCache,
      });
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = `${trackId ?? "studio"}_postprod_bundle.zip`;
      anchor.click();
      URL.revokeObjectURL(objectUrl);
    } catch (err: unknown) {
      setLocalError(err instanceof Error ? err.message : "导出后期工程包失败");
    } finally {
      setIsExportingBundle(false);
    }
  };

  return (
    <SectionCard
      stepNumber={7}
      title="完整 MV 合成、动态歌词字幕与导出"
      subtitle="Clean Master 母版缓存 + 音乐驱动动态 ASS / 5 款商用开源字体 / 原文+译文双语 / JIZURA 透明层合流 / 原曲无损回贴"
      action={
        <Button
          variant="outlined"
          size="small"
          startIcon={<RefreshIcon />}
          disabled={isLoading || isAssembling || !activeScript}
          onClick={() => void onRefresh(outputResolution)}
        >
          刷新就绪状态
        </Button>
      }
    >
      <Stack spacing={3}>
        {errorMessage ? <Alert severity="error">{errorMessage}</Alert> : null}
        {localError ? <Alert severity="error">{localError}</Alert> : null}

        {!activeScript ? (
          <Alert severity="info">
            请先选择已生成剧本与分镜视频的音轨，再进行完整 MV 合成与导出。
          </Alert>
        ) : (
          <Stack spacing={3}>
            {plan ? (
              <Grid container spacing={2}>
                <Grid item xs={12} sm={6} md={3}>
                  <MetricCard
                    label="分镜就绪进度"
                    value={`${plan.ready_shots} / ${plan.total_shots} 镜`}
                    helperText={readiness?.ready ? "全部镜头已就绪" : "存在未完成镜头"}
                  />
                </Grid>
                <Grid item xs={12} sm={6} md={3}>
                  <MetricCard
                    label="成片对齐时长"
                    value={formatMsAsClock(plan.expected_duration_ms)}
                    helperText={`精确 ${plan.total_target_frames} 帧 @ ${plan.fps}fps`}
                  />
                </Grid>
                <Grid item xs={12} sm={6} md={3}>
                  <MetricCard
                    label="17n+5 尾帧裁剪"
                    value={`-${plan.total_trimmed_frames} 帧`}
                    helperText={`原累计 ${plan.total_source_frames} 帧`}
                  />
                </Grid>
                <Grid item xs={12} sm={6} md={3}>
                  <MetricCard
                    label="音轨与输出规格"
                    value={`${plan.output_width}×${plan.output_height}`}
                    helperText={
                      readiness?.original_audio_available
                        ? "原曲源音轨 + 标准音轨均就绪"
                        : readiness?.audio_available
                          ? "标准 CBR MP3 音轨就绪"
                          : "未找到可用音轨"
                    }
                  />
                </Grid>
              </Grid>
            ) : null}

            {readiness && !readiness.ready ? (
              <Alert
                severity="warning"
                action={
                  <Button color="inherit" size="small" variant="outlined" onClick={onGoToGeneration}>
                    返回阶段 6 补全
                  </Button>
                }
              >
                {plan && plan.missing_shot_ids.length > 0
                  ? `尚有 ${plan.missing_shot_ids.length} 个镜头缺少视频资产（${plan.missing_shot_ids.slice(0, 8).join(", ")}${plan.missing_shot_ids.length > 8 ? " 等" : ""}），暂无法合成完整 MV。`
                  : "音轨或分镜规划缺失，暂无法合成完整 MV。"}
              </Alert>
            ) : null}

            {plan && plan.warnings.length > 0 ? (
              <Alert severity="info">{plan.warnings[0]}</Alert>
            ) : null}

            <SubtitleStudioSection
              trackId={trackId}
              readiness={readiness}
              config={subtitleConfig}
              presets={presets}
              fonts={fonts}
              overlays={overlays}
              isUploadingFont={isUploadingFont}
              isUploadingOverlay={isUploadingOverlay}
              isExportingBundle={isExportingBundle}
              onChangeConfig={setSubtitleConfig}
              onOpenLyricEditor={() => setEditorOpen(true)}
              onUploadFont={handleUploadFont}
              onUploadOverlay={handleUploadOverlay}
              onDeleteOverlay={handleDeleteOverlay}
              onDownloadBundle={handleDownloadBundle}
            />

            {timeline && readiness?.lyrics_available && subtitleConfig.render_mode !== "none" ? (
              <Card variant="outlined">
                <CardContent>
                  <Stack spacing={1.5}>
                    <Stack direction="row" justifyContent="space-between" alignItems="center" flexWrap="wrap" useFlexGap>
                      <Typography variant="subtitle2">实时字幕样式与安全区试看画布</Typography>
                      <Chip
                        size="small"
                        variant="outlined"
                        label={`画幅 ${effectiveWidth}×${effectiveHeight} | 提前量 ${subtitleConfig.offset_ms}ms`}
                      />
                    </Stack>
                    {mediaUrl ? (
                      <AudioTransportBar
                        trackId={timeline.track_meta.track_id}
                        totalDurationMs={timeline.track_meta.duration_ms}
                        playback={playback}
                      />
                    ) : null}
                    <Box
                      sx={{
                        position: "relative",
                        width: "100%",
                        maxWidth: effectiveWidth < effectiveHeight ? 320 : 680,
                        mx: "auto",
                        aspectRatio: `${effectiveWidth} / ${effectiveHeight}`,
                        borderRadius: 1,
                        overflow: "hidden",
                        bgcolor: "grey.900",
                        backgroundImage:
                          "radial-gradient(circle at 30% 25%, rgba(79,70,229,0.28), transparent 55%), radial-gradient(circle at 75% 75%, rgba(13,148,136,0.22), transparent 50%)",
                      }}
                    >
                      <SubtitlePreviewOverlay
                        timeline={timeline}
                        currentTimeMs={playback.currentTimeMs}
                        config={subtitleConfig}
                        fonts={fonts}
                        frameWidth={effectiveWidth}
                        frameHeight={effectiveHeight}
                        songTitle={trackId ?? undefined}
                      />
                    </Box>
                  </Stack>
                </CardContent>
              </Card>
            ) : null}

            <Card variant="outlined">
              <CardContent>
                <Stack spacing={2}>
                  <Typography variant="subtitle1">合成参数与一键导出</Typography>
                  <Grid container spacing={2} alignItems="center">
                    <Grid item xs={12} sm={4}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="mv-res-preset-label">输出画幅 / 分辨率</InputLabel>
                        <Select
                          labelId="mv-res-preset-label"
                          label="输出画幅 / 分辨率"
                          value={outputResolution}
                          onChange={handleResolutionChange}
                        >
                          <MenuItem value="native">跟随分镜原画幅（速度最快）</MenuItem>
                          <MenuItem value="720p">720p 高清缩放（1280×720）</MenuItem>
                          <MenuItem value="1080p">1080p 全高清缩放（1920×1080）</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>

                    <Grid item xs={12} sm={4}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="mv-audio-source-label">音频回贴源</InputLabel>
                        <Select
                          labelId="mv-audio-source-label"
                          label="音频回贴源"
                          value={audioSource}
                          onChange={(e) => setAudioSource(e.target.value as AudioSourceMode)}
                        >
                          <MenuItem
                            value="original"
                            disabled={!readiness?.original_audio_available}
                          >
                            上传原曲文件（无损/原始音质优先）
                          </MenuItem>
                          <MenuItem value="standardized_mp3">阶段 1 标准 CBR MP3</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>

                    <Grid item xs={12} sm={4}>
                      <FormControlLabel
                        control={
                          <Switch
                            checked={useMasterCache}
                            onChange={(e) => setUseMasterCache(e.target.checked)}
                          />
                        }
                        label="启用 Clean Master 母版缓存"
                      />
                    </Grid>
                  </Grid>

                  <Stack
                    direction={{ xs: "column", sm: "row" }}
                    justifyContent="space-between"
                    alignItems={{ xs: "flex-start", sm: "center" }}
                    spacing={1.5}
                  >
                    <Typography variant="caption" color="text.secondary">
                      两阶段 FFmpeg 帧精确拼接：逐镜裁剪 trim_tail_frames（H3 17n+5 网格补偿），零音画漂移回贴原曲。
                    </Typography>
                    <Button
                      variant="contained"
                      startIcon={<MovieCreationIcon />}
                      disabled={isAssembling || !readiness?.ready}
                      onClick={handleAssembleClick}
                    >
                      {isAssembling ? "正在合成完整 MV..." : "一键合成完整 MV"}
                    </Button>
                  </Stack>

                  {isAssembling ? <LinearProgress /> : null}
                </Stack>
              </CardContent>
            </Card>

            {selectedExport ? (
              <Card variant="outlined">
                <CardContent>
                  <Stack spacing={2}>
                    <Stack
                      direction={{ xs: "column", sm: "row" }}
                      justifyContent="space-between"
                      alignItems={{ xs: "flex-start", sm: "center" }}
                      spacing={1.5}
                    >
                      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                        <Typography variant="subtitle1">完整 MV 成片预览</Typography>
                        <StatusChip kind="completed" label="成片已入库" />
                        <FormControlLabel
                          control={
                            <Switch
                              size="small"
                              checked={showOverlayOnVideo}
                              onChange={(e) => setShowOverlayOnVideo(e.target.checked)}
                            />
                          }
                          label="叠层试看字幕"
                        />
                      </Stack>

                      <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
                        {mvExports.length > 1 ? (
                          <FormControl size="small" sx={{ minWidth: 240 }}>
                            <InputLabel id="mv-export-select-label">切换历史成片</InputLabel>
                            <Select
                              labelId="mv-export-select-label"
                              label="切换历史成片"
                              value={selectedExport.asset_id}
                              onChange={(e) => setSelectedExportId(e.target.value)}
                            >
                              {mvExports.map((exp) => (
                                <MenuItem key={exp.asset_id} value={exp.asset_id}>
                                  {exp.title} ({formatMsAsClock(exp.duration_ms)})
                                </MenuItem>
                              ))}
                            </Select>
                          </FormControl>
                        ) : null}

                        <Button
                          component="a"
                          href={selectedExport.file_url}
                          download={`${trackId ?? "studio"}_full_mv.mp4`}
                          variant="contained"
                          color="secondary"
                          startIcon={<DownloadIcon />}
                        >
                          下载完整 MV (.mp4)
                        </Button>
                      </Stack>
                    </Stack>

                    <Box
                      sx={{
                        position: "relative",
                        width: "100%",
                        bgcolor: "common.black",
                        borderRadius: 1,
                        overflow: "hidden",
                      }}
                    >
                      <Box
                        component="video"
                        controls
                        preload="metadata"
                        src={selectedExport.file_url}
                        onTimeUpdate={(e) =>
                          setVideoTimeMs(Math.round(e.currentTarget.currentTime * 1000))
                        }
                        sx={{
                          display: "block",
                          width: "100%",
                          maxHeight: 480,
                        }}
                      />
                      {showOverlayOnVideo ? (
                        <SubtitlePreviewOverlay
                          timeline={timeline}
                          currentTimeMs={videoTimeMs}
                          config={subtitleConfig}
                          fonts={fonts}
                          frameWidth={effectiveWidth}
                          frameHeight={effectiveHeight}
                          songTitle={trackId ?? undefined}
                        />
                      ) : null}
                    </Box>

                    <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                      <Chip size="small" variant="outlined" label={`资产 ID: ${selectedExport.asset_id}`} />
                      {selectedExport.width && selectedExport.height ? (
                        <Chip
                          size="small"
                          variant="outlined"
                          label={`分辨率: ${selectedExport.width}×${selectedExport.height}`}
                        />
                      ) : null}
                      {selectedExport.fps ? (
                        <Chip size="small" variant="outlined" label={`帧率: ${selectedExport.fps} fps`} />
                      ) : null}
                      <Chip
                        size="small"
                        variant="outlined"
                        label={`时长: ${formatMsAsClock(selectedExport.duration_ms)}`}
                      />
                      <Chip
                        size="small"
                        variant="outlined"
                        label={`体积: ${formatBytes(selectedExport.file_size_bytes)}`}
                      />
                    </Stack>
                  </Stack>
                </CardContent>
              </Card>
            ) : null}

            {plan && plan.clips.length > 0 ? (
              <Card variant="outlined">
                <CardContent>
                  <Stack spacing={1.5}>
                    <Typography variant="subtitle2">分镜尾帧裁剪与时间轴对齐清单</Typography>
                    <TableContainer sx={{ maxHeight: 360 }}>
                      <Table size="small" stickyHeader aria-label="完整 MV 合成镜头裁剪清单">
                        <TableHead>
                          <TableRow>
                            <TableCell>#</TableCell>
                            <TableCell>镜号</TableCell>
                            <TableCell>音乐时间轴</TableCell>
                            <TableCell>源帧 → 目标帧</TableCell>
                            <TableCell>尾帧裁剪</TableCell>
                            <TableCell>状态</TableCell>
                          </TableRow>
                        </TableHead>
                        <TableBody>
                          {plan.clips.map((clip) => (
                            <TableRow key={clip.shot_id} hover>
                              <TableCell>{clip.shot_index}</TableCell>
                              <TableCell>{clip.shot_id}</TableCell>
                              <TableCell>
                                {formatMsAsClock(clip.music_start_ms)} – {formatMsAsClock(clip.music_end_ms)}
                              </TableCell>
                              <TableCell>
                                {clip.source_frames} → {clip.target_frames} 帧
                              </TableCell>
                              <TableCell>
                                {clip.trim_tail_frames > 0
                                  ? `裁尾 -${clip.trim_tail_frames} 帧`
                                  : clip.pad_tail_frames > 0
                                    ? `补齐 +${clip.pad_tail_frames} 帧`
                                    : "零裁剪"}
                              </TableCell>
                              <TableCell>
                                <StatusChip kind="completed" label="就绪" />
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </TableContainer>
                  </Stack>
                </CardContent>
              </Card>
            ) : null}
          </Stack>
        )}
      </Stack>

      {editorOpen ? (
        <LyricEditorDialog
          open={editorOpen}
          trackId={trackId}
          timeline={timeline}
          mediaUrl={mediaUrl}
          llmConfigured={llmConfigured}
          onClose={() => setEditorOpen(false)}
          onSaved={(updated) => {
            onTimelineUpdated(updated);
            void onRefresh(outputResolution);
          }}
        />
      ) : null}
    </SectionCard>
  );
}
