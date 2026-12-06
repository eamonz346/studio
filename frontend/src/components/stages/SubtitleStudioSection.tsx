/**
 * 音乐驱动动态双语字幕样式工作台（预设、字体、翻译、叠层与导出控制面板）。
 *
 * 核心功能与职责：
 * - 选择 6 套音乐动效预设、内置/自定义字体、配色描边、安全区位置及双语显示模式
 * - 集成实时字幕预览叠层、透明艺术字包上传管理、LLM 翻译、歌词编辑与多格式导出
 *
 * 关联功能文档：
 * - features/10-dynamic-subtitles-fonts-and-overlays.md
 */

import type { ChangeEvent, ReactElement } from "react";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";
import DownloadIcon from "@mui/icons-material/Download";
import EditNoteIcon from "@mui/icons-material/EditNote";
import FolderZipIcon from "@mui/icons-material/FolderZip";
import UploadFileIcon from "@mui/icons-material/UploadFile";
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
  MenuItem,
  Select,
  Slider,
  Stack,
  Switch,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import { buildSubtitleExportUrl } from "../../api/studioApi";
import type {
  FontRecord,
  MvAssemblyReadiness,
  SubtitleOverlayRecord,
  SubtitlePosition,
  SubtitlePresetId,
  SubtitlePresetSpec,
  SubtitleRenderMode,
  SubtitleStyleConfig,
} from "../../types/studio";

export interface SubtitleStudioSectionProps {
  readonly trackId: string | null;
  readonly readiness: MvAssemblyReadiness | null;
  readonly config: SubtitleStyleConfig;
  readonly presets: readonly SubtitlePresetSpec[];
  readonly fonts: readonly FontRecord[];
  readonly overlays: readonly SubtitleOverlayRecord[];
  readonly isUploadingFont: boolean;
  readonly isUploadingOverlay: boolean;
  readonly isExportingBundle: boolean;
  readonly onChangeConfig: (next: SubtitleStyleConfig) => void;
  readonly onOpenLyricEditor: () => void;
  readonly onUploadFont: (file: File) => Promise<void>;
  readonly onUploadOverlay: (file: File) => Promise<void>;
  readonly onDeleteOverlay: (overlayId: string) => Promise<void>;
  readonly onDownloadBundle: () => Promise<void>;
}

const COLOR_SWATCHES: readonly { readonly label: string; readonly primary: string; readonly highlight: string }[] = [
  { label: "纯净白金", primary: "#FFFFFF", highlight: "#FFD54F" },
  { label: "舞台冰蓝", primary: "#FFFFFF", highlight: "#38BDF8" },
  { label: "霓虹绯红", primary: "#FFFFFF", highlight: "#FB7185" },
  { label: "薄荷清新", primary: "#F8FAFC", highlight: "#A7F3D0" },
  { label: "国风暖金", primary: "#FEF3C7", highlight: "#F59E0B" },
];

/** Stage 7 MUI studio section for dynamic music-driven subtitles, 5+N fonts, bilingual toggle & JIZURA overlays. */
export function SubtitleStudioSection({
  trackId,
  readiness,
  config,
  presets,
  fonts,
  overlays,
  isUploadingFont,
  isUploadingOverlay,
  isExportingBundle,
  onChangeConfig,
  onOpenLyricEditor,
  onUploadFont,
  onUploadOverlay,
  onDeleteOverlay,
  onDownloadBundle,
}: SubtitleStudioSectionProps): ReactElement {
  const plan = readiness?.plan ?? null;
  const outW = plan?.output_width ?? 1280;
  const outH = plan?.output_height ?? 720;
  const hasLyrics = Boolean(readiness?.lyrics_available);
  const translatedCount = readiness?.translated_lyrics_count ?? 0;

  const handleModeChange = (
    _event: unknown,
    nextMode: SubtitleRenderMode | null
  ): void => {
    if (nextMode) {
      onChangeConfig({ ...config, render_mode: nextMode });
    }
  };

  const handlePresetChange = (event: SelectChangeEvent<SubtitlePresetId>): void => {
    const nextId = event.target.value as SubtitlePresetId;
    const spec = presets.find((p) => p.preset_id === nextId);
    if (!spec) {
      onChangeConfig({ ...config, preset: nextId });
      return;
    }
    onChangeConfig({
      ...config,
      preset: nextId,
      font_id: spec.recommended_font_id,
      primary_color: spec.default_primary_color,
      highlight_color: spec.default_highlight_color,
      outline_color: spec.default_outline_color,
      box_opacity: spec.default_box_opacity,
      position: spec.default_position,
      enable_karaoke: spec.uses_karaoke,
      enable_chorus_boost: spec.uses_chorus_boost,
      enable_beat_pulse: spec.uses_beat_pulse,
    });
  };

  const handleFontFileChange = (event: ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (file) {
      void onUploadFont(file);
    }
  };

  const handleOverlayFileChange = (event: ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (file) {
      void onUploadOverlay(file);
    }
  };

  const activePreset = presets.find((p) => p.preset_id === config.preset) ?? null;

  return (
    <Card variant="outlined">
      <CardContent>
        <Stack spacing={2.5}>
          <Stack
            direction={{ xs: "column", sm: "row" }}
            justifyContent="space-between"
            alignItems={{ xs: "flex-start", sm: "center" }}
            spacing={1.5}
          >
            <Stack spacing={0.5}>
              <Typography variant="subtitle1">音乐驱动动态歌词与透明层工作台</Typography>
              <Typography variant="caption" color="text.secondary">
                支持 6 套动态 ASS 预设、5 款内置开源商用字体（+ 自定义字体上传）、默认关闭的原文+译文双语、以及 JIZURA 透明序列合流。
              </Typography>
            </Stack>

            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
              <Button
                size="small"
                variant="outlined"
                startIcon={<EditNoteIcon />}
                disabled={!trackId || !hasLyrics}
                onClick={onOpenLyricEditor}
              >
                歌词校对 / 敲点 / 双语翻译
              </Button>
              <Button
                size="small"
                variant="outlined"
                color="secondary"
                startIcon={<FolderZipIcon />}
                disabled={!readiness?.ready || isExportingBundle}
                onClick={() => void onDownloadBundle()}
              >
                {isExportingBundle ? "打包工程包中..." : "后期精修包 (.zip)"}
              </Button>
            </Stack>
          </Stack>

          <Stack direction={{ xs: "column", sm: "row" }} spacing={2} alignItems={{ sm: "center" }}>
            <ToggleButtonGroup
              size="small"
              exclusive
              value={config.render_mode}
              onChange={handleModeChange}
              aria-label="字幕合成模式"
            >
              <ToggleButton value="none">不烧录字幕（纯净母版）</ToggleButton>
              <ToggleButton value="ass_burn_in" disabled={!hasLyrics && !config.enable_intro_card}>
                内置动态 ASS 字幕
              </ToggleButton>
              <ToggleButton value="external_overlay">外部透明层（JIZURA / Alpha）</ToggleButton>
            </ToggleButtonGroup>

            {readiness?.cached_master_available ? (
              <Chip
                size="small"
                color="success"
                variant="outlined"
                label="Clean Master 母版缓存就绪（改字幕秒级重出片）"
              />
            ) : null}
          </Stack>

          {config.render_mode === "ass_burn_in" ? (
            <Stack spacing={2}>
              <Grid container spacing={2}>
                <Grid item xs={12} sm={6} md={4}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="sub-preset-label">动态字幕预设</InputLabel>
                    <Select
                      labelId="sub-preset-label"
                      label="动态字幕预设"
                      value={config.preset}
                      onChange={handlePresetChange}
                    >
                      {presets.map((p) => (
                        <MenuItem key={p.preset_id} value={p.preset_id}>
                          {p.label_zh}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                  {activePreset ? (
                    <Typography variant="caption" color="text.secondary" sx={{ display: "block", mt: 0.5 }}>
                      {activePreset.description}
                    </Typography>
                  ) : null}
                </Grid>

                <Grid item xs={12} sm={6} md={4}>
                  <Stack direction="row" spacing={1} alignItems="center">
                    <FormControl fullWidth size="small">
                      <InputLabel id="sub-font-label">字体（5 款商用开源 + 自定义）</InputLabel>
                      <Select
                        labelId="sub-font-label"
                        label="字体（5 款商用开源 + 自定义）"
                        value={config.font_id}
                        onChange={(e) => onChangeConfig({ ...config, font_id: e.target.value })}
                      >
                        {fonts
                          .filter((f) => f.kind !== "generated_glyph")
                          .map((f) => (
                            <MenuItem key={f.font_id} value={f.font_id} disabled={!f.available}>
                              {f.display_name} ({f.license_name})
                            </MenuItem>
                          ))}
                      </Select>
                    </FormControl>
                    <Button
                      component="label"
                      size="small"
                      variant="outlined"
                      disabled={isUploadingFont}
                      sx={{ whiteSpace: "nowrap", minWidth: 92 }}
                    >
                      {isUploadingFont ? "上传中" : "+ 字体"}
                      <Box
                        component="input"
                        type="file"
                        accept=".ttf,.otf"
                        onChange={handleFontFileChange}
                        sx={{ display: "none" }}
                      />
                    </Button>
                  </Stack>
                </Grid>

                <Grid item xs={12} sm={6} md={4}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="sub-pos-label">位置与安全区</InputLabel>
                    <Select
                      labelId="sub-pos-label"
                      label="位置与安全区"
                      value={config.position}
                      onChange={(e) =>
                        onChangeConfig({
                          ...config,
                          position: e.target.value as SubtitlePosition,
                        })
                      }
                    >
                      <MenuItem value="bottom">底部安全区（横竖屏自适应）</MenuItem>
                      <MenuItem value="lower_third">中下部（避让短视频交互栏）</MenuItem>
                      <MenuItem value="center">画面居中</MenuItem>
                      <MenuItem value="top">顶部居中</MenuItem>
                    </Select>
                  </FormControl>
                </Grid>
              </Grid>

              <Grid container spacing={2} alignItems="center">
                <Grid item xs={12} sm={4}>
                  <Typography variant="caption" color="text.secondary">
                    字号比例：{config.font_size_scale.toFixed(2)}x
                  </Typography>
                  <Slider
                    size="small"
                    min={0.7}
                    max={1.5}
                    step={0.05}
                    value={config.font_size_scale}
                    onChange={(_e, val) =>
                      onChangeConfig({
                        ...config,
                        font_size_scale: Array.isArray(val) ? (val[0] ?? 1) : val,
                      })
                    }
                  />
                </Grid>

                <Grid item xs={12} sm={4}>
                  <Typography variant="caption" color="text.secondary">
                    视觉提前量：{config.offset_ms} ms（推荐 -60ms）
                  </Typography>
                  <Slider
                    size="small"
                    min={-400}
                    max={400}
                    step={20}
                    value={config.offset_ms}
                    onChange={(_e, val) =>
                      onChangeConfig({
                        ...config,
                        offset_ms: Array.isArray(val) ? (val[0] ?? -60) : val,
                      })
                    }
                  />
                </Grid>

                <Grid item xs={12} sm={4}>
                  <Typography variant="caption" color="text.secondary">
                    磨砂底框透明度：{Math.round(config.box_opacity * 100)}%
                  </Typography>
                  <Slider
                    size="small"
                    min={0}
                    max={0.85}
                    step={0.05}
                    value={config.box_opacity}
                    onChange={(_e, val) =>
                      onChangeConfig({
                        ...config,
                        box_opacity: Array.isArray(val) ? (val[0] ?? 0) : val,
                      })
                    }
                  />
                </Grid>
              </Grid>

              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                <Typography variant="caption" color="text.secondary">
                  快捷配色：
                </Typography>
                {COLOR_SWATCHES.map((sw) => (
                  <Chip
                    key={sw.label}
                    size="small"
                    variant={
                      config.primary_color === sw.primary && config.highlight_color === sw.highlight
                        ? "filled"
                        : "outlined"
                    }
                    label={sw.label}
                    onClick={() =>
                      onChangeConfig({
                        ...config,
                        primary_color: sw.primary,
                        highlight_color: sw.highlight,
                      })
                    }
                  />
                ))}
                <TextField
                  size="small"
                  label="主色"
                  value={config.primary_color}
                  onChange={(e) => onChangeConfig({ ...config, primary_color: e.target.value })}
                  sx={{ width: 112 }}
                />
                <TextField
                  size="small"
                  label="高亮/卡拉OK"
                  value={config.highlight_color}
                  onChange={(e) => onChangeConfig({ ...config, highlight_color: e.target.value })}
                  sx={{ width: 118 }}
                />
              </Stack>

              <Stack direction="row" spacing={2} flexWrap="wrap" useFlexGap>
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={config.enable_karaoke}
                      onChange={(e) =>
                        onChangeConfig({ ...config, enable_karaoke: e.target.checked })
                      }
                    />
                  }
                  label="逐字卡拉OK扫光"
                />
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={config.enable_chorus_boost}
                      onChange={(e) =>
                        onChangeConfig({ ...config, enable_chorus_boost: e.target.checked })
                      }
                    />
                  }
                  label="副歌自动放大发光"
                />
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={config.enable_beat_pulse}
                      onChange={(e) =>
                        onChangeConfig({ ...config, enable_beat_pulse: e.target.checked })
                      }
                    />
                  }
                  label="重拍脉冲动效"
                />
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={config.enable_intro_card}
                      onChange={(e) =>
                        onChangeConfig({ ...config, enable_intro_card: e.target.checked })
                      }
                    />
                  }
                  label="前奏歌名片头卡"
                />
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={config.show_translation}
                      onChange={(e) =>
                        onChangeConfig({ ...config, show_translation: e.target.checked })
                      }
                    />
                  }
                  label={`显示双语译文（已有 ${translatedCount} 句，默认关）`}
                />
              </Stack>

              {config.enable_intro_card ? (
                <Grid container spacing={2}>
                  <Grid item xs={12} sm={6}>
                    <TextField
                      fullWidth
                      size="small"
                      label="片头主标题（留空则用 track_id）"
                      value={config.intro_title}
                      onChange={(e) =>
                        onChangeConfig({ ...config, intro_title: e.target.value })
                      }
                    />
                  </Grid>
                  <Grid item xs={12} sm={6}>
                    <TextField
                      fullWidth
                      size="small"
                      label="片头副标题 / 歌手信息（可选）"
                      value={config.intro_subtitle}
                      onChange={(e) =>
                        onChangeConfig({ ...config, intro_subtitle: e.target.value })
                      }
                    />
                  </Grid>
                </Grid>
              ) : null}

              {config.show_translation && translatedCount === 0 ? (
                <Alert severity="info">
                  已开启双语显示，但当前尚无译文；可点击右上角「歌词校对 / 敲点 / 双语翻译」录入或按需 AI 生成译文。
                </Alert>
              ) : null}
            </Stack>
          ) : null}

          {config.render_mode === "external_overlay" ? (
            <Stack spacing={2}>
              <Stack direction={{ xs: "column", sm: "row" }} spacing={1.5} alignItems={{ sm: "center" }}>
                <Button
                  component="label"
                  variant="outlined"
                  startIcon={<UploadFileIcon />}
                  disabled={!trackId || isUploadingOverlay}
                >
                  {isUploadingOverlay ? "上传解析中..." : "上传 JIZURA 透明 PNG ZIP / Alpha 视频 / 黑底视频"}
                  <Box
                    component="input"
                    type="file"
                    accept=".zip,.webm,.mov,.mp4"
                    onChange={handleOverlayFileChange}
                    sx={{ display: "none" }}
                  />
                </Button>
                <TextField
                  size="small"
                  type="number"
                  label="源帧率 (fps)"
                  value={config.overlay_source_fps}
                  onChange={(e) =>
                    onChangeConfig({
                      ...config,
                      overlay_source_fps: Math.max(1, Math.min(120, Number(e.target.value) || 24)),
                    })
                  }
                  sx={{ width: 130 }}
                />
              </Stack>

              {overlays.length === 0 ? (
                <Alert severity="info">
                  尚未上传外部透明动效层。你可以先点击下方导出 `.lrc`，在 JIZURA 生成透明 PNG 序列 ZIP 后上传至此一键合流。
                </Alert>
              ) : (
                <Stack spacing={1}>
                  {overlays.map((ov) => {
                    const selected = config.overlay_id === ov.overlay_id;
                    return (
                      <Stack
                        key={ov.overlay_id}
                        direction="row"
                        justifyContent="space-between"
                        alignItems="center"
                        sx={{
                          px: 1.5,
                          py: 1,
                          borderRadius: 1,
                          border: 1,
                          borderColor: selected ? "primary.main" : "divider",
                        }}
                      >
                        <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                          <Button
                            size="small"
                            variant={selected ? "contained" : "outlined"}
                            onClick={() =>
                              onChangeConfig({
                                ...config,
                                overlay_id: ov.overlay_id,
                                overlay_source_fps: ov.fps ?? 24,
                              })
                            }
                          >
                            {selected ? "已选用" : "选用"}
                          </Button>
                          <Typography variant="body2">{ov.title}</Typography>
                          <Chip size="small" variant="outlined" label={ov.kind} />
                          {ov.frame_count ? (
                            <Chip size="small" variant="outlined" label={`${ov.frame_count} 帧`} />
                          ) : null}
                        </Stack>
                        <Button
                          size="small"
                          color="error"
                          startIcon={<DeleteOutlineIcon />}
                          onClick={() => void onDeleteOverlay(ov.overlay_id)}
                        >
                          删除
                        </Button>
                      </Stack>
                    );
                  })}
                </Stack>
              )}
            </Stack>
          ) : null}

          {trackId && hasLyrics ? (
            <>
              <Divider />
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                <Typography variant="caption" color="text.secondary">
                  单文件导出字幕（可直接喂给 JIZURA / 剪映 / AE）：
                </Typography>
                {(
                  [
                    ["lrc", "标准 .lrc"],
                    ["lrc_word", "逐字增强 .lrc"],
                    ["srt", "双语/标准 .srt"],
                    ["ass", "动态特效 .ass"],
                  ] as const
                ).map(([fmt, label]) => (
                  <Button
                    key={fmt}
                    size="small"
                    variant="text"
                    component="a"
                    startIcon={<DownloadIcon />}
                    href={buildSubtitleExportUrl({
                      trackId,
                      format: fmt,
                      includeTranslation: config.show_translation,
                      preset: config.preset,
                      fontId: config.font_id,
                      position: config.position,
                      offsetMs: config.offset_ms,
                      width: outW,
                      height: outH,
                    })}
                  >
                    {label}
                  </Button>
                ))}
              </Stack>
            </>
          ) : null}
        </Stack>
      </CardContent>
    </Card>
  );
}
