/**
 * Stage 5 表演类 MV AI 编剧配置、视觉圣经展示与逐镜提示词编辑面板。
 *
 * 核心功能与职责：
 * - 选择 MV 分类/表演子类型、填写创意简报并触发 SSE 分块流式编剧
 * - 展示全局视觉圣经与逐镜首尾帧/视频编译提示词，支持单镜编辑保存与 LLM 匹配优化
 *
 * 关联功能文档：
 * - features/06-mv-script-writer-and-prompt-compiler.md
 */

import { useState, type ReactElement } from "react";
import AutoFixHighIcon from "@mui/icons-material/AutoFixHigh";
import MovieFilterIcon from "@mui/icons-material/MovieFilter";
import PlaylistPlayIcon from "@mui/icons-material/PlaylistPlay";
import SaveIcon from "@mui/icons-material/Save";
import SendIcon from "@mui/icons-material/Send";
import SettingsIcon from "@mui/icons-material/Settings";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  FormControl,
  Grid,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import type { StoryboardPlan } from "../../types/audio";
import type {
  MediaAssetRecord,
  MvCategory,
  MvCategorySpec,
  MvScriptRecord,
  PerformanceSubtype,
  ScriptStreamState,
  ShotPromptRecord,
} from "../../types/studio";
import { SectionCard } from "../shared/SectionCard";
import { StatusChip } from "../shared/StatusChip";
import { ScriptStreamProgress } from "./ScriptStreamProgress";

export interface ScriptPromptPanelProps {
  readonly trackId: string | null;
  readonly storyboard: StoryboardPlan | null;
  readonly categories: readonly MvCategorySpec[];
  readonly referenceAssets: readonly MediaAssetRecord[];
  readonly activeScript: MvScriptRecord | null;
  readonly scripts: readonly MvScriptRecord[];
  readonly llmConfigured: boolean;
  readonly isLoading: boolean;
  readonly errorMessage: string | null;
  readonly streamState: ScriptStreamState;
  readonly onOpenProviderConfig: () => void;
  readonly onSelectScript: (script: MvScriptRecord) => void;
  readonly onGenerateScript: (params: {
    readonly trackId: string;
    readonly mvCategory: MvCategory;
    readonly performanceSubtype: PerformanceSubtype;
    readonly creativeBrief: string;
    readonly preferredAssetIds: readonly string[];
    readonly aspectRatio: string;
  }) => Promise<void>;
  readonly onCancelGenerateScript: () => void;
  readonly onDismissStreamStatus: () => void;
  readonly onSaveShotPrompt: (
    shotPromptId: string,
    patch: {
      readonly image_prompt_first: string;
      readonly image_prompt_last: string;
      readonly video_prompt_compiled: string;
    }
  ) => Promise<void>;
  readonly onOptimizeShotPrompt: (params: {
    readonly shotPrompt: ShotPromptRecord;
    readonly rawPrompt: string;
    readonly durationS: number;
    readonly lyricText: string;
    readonly performanceSubtype: PerformanceSubtype;
  }) => Promise<void>;
  readonly onGoToGeneration: (shotPromptId: string) => void;
  readonly onGoToBatchQueue: () => void;
}

interface ShotDraftEdit {
  readonly imagePromptFirst: string;
  readonly imagePromptLast: string;
  readonly videoPromptCompiled: string;
}

const SUBTYPE_OPTIONS: readonly { readonly value: PerformanceSubtype; readonly label: string }[] = [
  { value: "singing_and_dancing", label: "唱跳结合 (singing_and_dancing)" },
  { value: "singing", label: "纯演唱对口型 (singing)" },
  { value: "dancing", label: "纯舞蹈卡点 (dancing)" },
];

/** Stage 5 UI: MiniMax M4 Performance MV script writer & prompt optimizer/matcher. */
export function ScriptPromptPanel({
  trackId,
  storyboard,
  categories,
  referenceAssets,
  activeScript,
  scripts,
  llmConfigured,
  isLoading,
  errorMessage,
  streamState,
  onOpenProviderConfig,
  onSelectScript,
  onGenerateScript,
  onCancelGenerateScript,
  onDismissStreamStatus,
  onSaveShotPrompt,
  onOptimizeShotPrompt,
  onGoToGeneration,
  onGoToBatchQueue,
}: ScriptPromptPanelProps): ReactElement {
  const [mvCategory, setMvCategory] = useState<MvCategory>("performance");
  const [subtype, setSubtype] = useState<PerformanceSubtype>("singing_and_dancing");
  const [aspectRatio, setAspectRatio] = useState<string>("16:9");
  const [creativeBrief, setCreativeBrief] = useState<string>(
    "霓虹都市夜色舞台，突出歌手情绪张力与鼓点卡点编舞。"
  );
  const [preferredAssetIds, setPreferredAssetIds] = useState<string[]>([]);
  const [editsById, setEditsById] = useState<Readonly<Record<string, ShotDraftEdit>>>({});

  const getDraft = (sp: ShotPromptRecord): ShotDraftEdit =>
    editsById[sp.shot_prompt_id] ?? {
      imagePromptFirst: sp.image_prompt_first,
      imagePromptLast: sp.image_prompt_last,
      videoPromptCompiled: sp.video_prompt_compiled,
    };

  const updateDraft = (shotPromptId: string, patch: Partial<ShotDraftEdit>, base: ShotPromptRecord): void => {
    const current = editsById[shotPromptId] ?? {
      imagePromptFirst: base.image_prompt_first,
      imagePromptLast: base.image_prompt_last,
      videoPromptCompiled: base.video_prompt_compiled,
    };
    setEditsById((prev) => ({
      ...prev,
      [shotPromptId]: { ...current, ...patch },
    }));
  };

  const handleGenerate = (): void => {
    if (!trackId) {
      return;
    }
    void onGenerateScript({
      trackId,
      mvCategory,
      performanceSubtype: subtype,
      creativeBrief,
      preferredAssetIds,
      aspectRatio,
    });
  };

  const shotLookup = new Map(
    (storyboard?.shots ?? []).map((s) => [s.shot_id, s] as const)
  );

  return (
    <SectionCard
      stepNumber={5}
      title="MiniMax M4 剧本与提示词工坊"
      subtitle="当前优先开放「表演类（唱歌 / 跳舞）」MV；由 MiniMax M4 自动生成视觉圣经、分镜脚本、引用标签匹配并编译 H3 结构化提示词"
      action={
        activeScript ? (
          <StatusChip kind="performance" label={`脚本 ${activeScript.shots.length} 镜 · ${activeScript.llm_model}`} />
        ) : null
      }
    >
      <Stack spacing={3}>
        {!llmConfigured ? (
          <Alert
            severity="warning"
            action={
              <Button
                color="inherit"
                size="small"
                startIcon={<SettingsIcon />}
                onClick={onOpenProviderConfig}
              >
                配置 MiniMax M4
              </Button>
            }
          >
            尚未配置 MiniMax M4 API Key，无法调用 LLM 编剧或优化提示词。
          </Alert>
        ) : null}

        {!trackId || !storyboard ? (
          <Alert severity="info">
            请先完成「阶段 3：H3 17n+5 分镜规划」，再由 MiniMax M4 生成表演类剧本与提示词。
          </Alert>
        ) : null}

        <Card variant="outlined">
          <CardContent>
            <Stack spacing={2}>
              <Grid container spacing={2}>
                <Grid item xs={12} sm={4}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="mv-cat-label">MV 类型</InputLabel>
                    <Select
                      labelId="mv-cat-label"
                      label="MV 类型"
                      value={mvCategory}
                      onChange={(e: SelectChangeEvent<MvCategory>) =>
                        setMvCategory(e.target.value as MvCategory)
                      }
                    >
                      {(categories.length > 0
                        ? categories
                        : [
                            {
                              category: "performance" as const,
                              label_zh: "表演类（唱歌 / 跳舞）",
                              description: "",
                              implemented: true,
                              subtypes: ["singing", "dancing", "singing_and_dancing"] as const,
                            },
                            {
                              category: "narrative" as const,
                              label_zh: "剧情类（故事）",
                              description: "",
                              implemented: false,
                              subtypes: [] as const,
                            },
                            {
                              category: "scenery" as const,
                              label_zh: "风景类",
                              description: "",
                              implemented: false,
                              subtypes: [] as const,
                            },
                            {
                              category: "experimental" as const,
                              label_zh: "实验类（情绪引导）",
                              description: "",
                              implemented: false,
                              subtypes: [] as const,
                            },
                          ]
                      ).map((cat) => (
                        <MenuItem
                          key={cat.category}
                          value={cat.category}
                          disabled={!cat.implemented}
                        >
                          {cat.label_zh}
                          {!cat.implemented ? "（后续开放）" : ""}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={12} sm={4}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="perf-subtype-label">表演重心</InputLabel>
                    <Select
                      labelId="perf-subtype-label"
                      label="表演重心"
                      value={subtype}
                      onChange={(e: SelectChangeEvent<PerformanceSubtype>) =>
                        setSubtype(e.target.value as PerformanceSubtype)
                      }
                    >
                      {SUBTYPE_OPTIONS.map((opt) => (
                        <MenuItem key={opt.value} value={opt.value}>
                          {opt.label}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={12} sm={4}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="script-ratio-label">目标画幅</InputLabel>
                    <Select
                      labelId="script-ratio-label"
                      label="目标画幅"
                      value={aspectRatio}
                      onChange={(e) => setAspectRatio(e.target.value)}
                    >
                      <MenuItem value="16:9">16:9 横屏 MV</MenuItem>
                      <MenuItem value="9:16">9:16 竖屏短视频</MenuItem>
                      <MenuItem value="21:9">21:9 电影宽银幕</MenuItem>
                      <MenuItem value="1:1">1:1 方形</MenuItem>
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={12}>
                  <TextField
                    fullWidth
                    multiline
                    minRows={2}
                    size="small"
                    label="导演创意简报（视觉风格、歌手形象、舞台调性）"
                    value={creativeBrief}
                    onChange={(e) => setCreativeBrief(e.target.value)}
                  />
                </Grid>

                <Grid item xs={12} sm={8}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="pref-assets-label">优先绑定参考资产（可选，多选）</InputLabel>
                    <Select
                      labelId="pref-assets-label"
                      label="优先绑定参考资产（可选，多选）"
                      multiple
                      value={preferredAssetIds}
                      onChange={(e) => {
                        const val = e.target.value;
                        setPreferredAssetIds(typeof val === "string" ? val.split(",") : val);
                      }}
                      renderValue={(selected) => (
                        <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.5 }}>
                          {selected.map((id) => {
                            const found = referenceAssets.find((a) => a.asset_id === id);
                            return <Chip key={id} size="small" label={found?.title ?? id} />;
                          })}
                        </Box>
                      )}
                    >
                      {referenceAssets.map((asset) => (
                        <MenuItem key={asset.asset_id} value={asset.asset_id}>
                          [{asset.media_type}/{asset.role}] {asset.title}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                </Grid>

                <Grid item xs={12} sm={4}>
                  <Stack direction="row" justifyContent="flex-end" sx={{ height: "100%", alignItems: "center" }}>
                    <Button
                      variant="contained"
                      startIcon={<MovieFilterIcon />}
                      disabled={!trackId || !storyboard || isLoading}
                      onClick={handleGenerate}
                    >
                      {isLoading ? "MiniMax M4 编剧中..." : "生成表演类剧本与提示词"}
                    </Button>
                  </Stack>
                </Grid>
              </Grid>
            </Stack>
          </CardContent>
        </Card>

        {scripts.length > 1 ? (
          <FormControl size="small" sx={{ maxWidth: 360 }}>
            <InputLabel id="history-script-label">切换本曲历史剧本</InputLabel>
            <Select
              labelId="history-script-label"
              label="切换本曲历史剧本"
              value={activeScript?.script_id ?? ""}
              onChange={(e) => {
                const found = scripts.find((s) => s.script_id === e.target.value);
                if (found) {
                  onSelectScript(found);
                }
              }}
            >
              {scripts.map((s) => (
                <MenuItem key={s.script_id} value={s.script_id}>
                  {s.script_id} ({s.performance_subtype ?? s.mv_category} · {s.shots.length} 镜)
                </MenuItem>
              ))}
            </Select>
          </FormControl>
        ) : null}

        {streamState.status !== "idle" ? (
          <ScriptStreamProgress
            streamState={streamState}
            onCancel={onCancelGenerateScript}
            onDismiss={onDismissStreamStatus}
          />
        ) : null}

        {isLoading && streamState.status !== "streaming" ? <LinearProgress /> : null}
        {errorMessage ? <Alert severity="error">{errorMessage}</Alert> : null}

        {streamState.status === "streaming" ? (
          <Stack spacing={2.5}>
            {streamState.visualBible ? (
              <Card variant="outlined">
                <CardContent>
                  <Stack spacing={1}>
                    <Stack direction="row" spacing={1} alignItems="center">
                      <StatusChip kind="running" label="流式预览" />
                      <Typography variant="subtitle1">Visual Bible（全片视觉圣经）</Typography>
                    </Stack>
                    <Typography variant="body2">
                      风格：{streamState.visualBible.visual_style ?? "—"}
                    </Typography>
                    <Typography variant="body2" color="text.secondary">
                      歌手造型：{streamState.visualBible.performer_profile ?? "—"} ·{" "}
                      {streamState.visualBible.wardrobe_and_styling ?? ""}
                    </Typography>
                    <Typography variant="body2" color="text.secondary">
                      舞台与光影：{streamState.visualBible.stage_environment ?? "—"} ·{" "}
                      {streamState.visualBible.lighting_palette ?? ""}
                    </Typography>
                  </Stack>
                </CardContent>
              </Card>
            ) : null}

            {streamState.previewShots.map((shot) => {
              const sbShot = shotLookup.get(shot.shot_id);
              const durationS = sbShot?.h3_request_duration_s ?? 8;
              const lyricText = sbShot?.lyric_text ?? "";

              return (
                <Card key={shot.shot_id} variant="outlined">
                  <CardContent>
                    <Stack spacing={1.5}>
                      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                        <StatusChip kind="running" label="流式预览" />
                        <Chip size="small" color="primary" label={`#${shot.shot_index} ${shot.shot_id}`} />
                        <StatusChip kind={shot.shot_mode} />
                        <Chip size="small" variant="outlined" label={`${durationS}s`} />
                        {shot.performance_focus ? (
                          <Chip size="small" variant="outlined" label={shot.performance_focus} />
                        ) : null}
                      </Stack>
                      <Typography variant="body2" color="text.secondary">
                        表演调度：{shot.performance_action} · 运镜：{shot.camera_direction}
                        {lyricText ? ` · 歌词：「${lyricText}」` : ""}
                      </Typography>
                      <Typography variant="body2">
                        首帧提示词：{shot.image_prompt_first}
                      </Typography>
                      <Typography variant="caption" color="text.secondary" sx={{ whiteSpace: "pre-wrap" }}>
                        {shot.video_prompt_compiled}
                      </Typography>
                    </Stack>
                  </CardContent>
                </Card>
              );
            })}
          </Stack>
        ) : activeScript ? (
          <Stack spacing={2.5}>
            <Card variant="outlined">
              <CardContent>
                <Stack spacing={1}>
                  <Stack
                    direction={{ xs: "column", sm: "row" }}
                    justifyContent="space-between"
                    alignItems={{ xs: "flex-start", sm: "center" }}
                    spacing={1}
                  >
                    <Typography variant="subtitle1">Visual Bible（全片视觉圣经）</Typography>
                    <Button
                      variant="contained"
                      size="small"
                      startIcon={<PlaylistPlayIcon />}
                      onClick={onGoToBatchQueue}
                    >
                      去阶段 6 一键批量出图与视频
                    </Button>
                  </Stack>
                  <Typography variant="body2">
                    风格：{activeScript.visual_bible.visual_style ?? "—"}
                  </Typography>
                  <Typography variant="body2" color="text.secondary">
                    歌手造型：{activeScript.visual_bible.performer_profile ?? "—"} ·{" "}
                    {activeScript.visual_bible.wardrobe_and_styling ?? ""}
                  </Typography>
                  <Typography variant="body2" color="text.secondary">
                    舞台与光影：{activeScript.visual_bible.stage_environment ?? "—"} ·{" "}
                    {activeScript.visual_bible.lighting_palette ?? ""}
                  </Typography>
                </Stack>
              </CardContent>
            </Card>

            {activeScript.shots.map((sp) => {
              const draft = getDraft(sp);
              const sbShot = shotLookup.get(sp.shot_id);
              const durationS = sbShot?.h3_request_duration_s ?? 8;
              const lyricText = sbShot?.lyric_text ?? "";

              return (
                <Card key={sp.shot_prompt_id} variant="outlined">
                  <CardContent>
                    <Stack spacing={2}>
                      <Stack
                        direction={{ xs: "column", sm: "row" }}
                        justifyContent="space-between"
                        alignItems={{ xs: "flex-start", sm: "center" }}
                        spacing={1}
                      >
                        <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                          <Chip size="small" color="primary" label={`#${sp.shot_index} ${sp.shot_id}`} />
                          <StatusChip kind={sp.shot_mode} />
                          <Chip size="small" variant="outlined" label={`${durationS}s`} />
                          {sp.performance_focus ? (
                            <Chip size="small" variant="outlined" label={sp.performance_focus} />
                          ) : null}
                        </Stack>
                        <Stack direction="row" spacing={1}>
                          <Button
                            size="small"
                            variant="outlined"
                            startIcon={<AutoFixHighIcon />}
                            disabled={isLoading}
                            onClick={() =>
                              void onOptimizeShotPrompt({
                                shotPrompt: sp,
                                rawPrompt: draft.imagePromptFirst || sp.performance_action,
                                durationS,
                                lyricText,
                                performanceSubtype: activeScript.performance_subtype ?? "singing_and_dancing",
                              })
                            }
                          >
                            M4 优化与标签匹配
                          </Button>
                          <Button
                            size="small"
                            variant="outlined"
                            startIcon={<SaveIcon />}
                            disabled={isLoading}
                            onClick={() =>
                              void onSaveShotPrompt(sp.shot_prompt_id, {
                                image_prompt_first: draft.imagePromptFirst,
                                image_prompt_last: draft.imagePromptLast,
                                video_prompt_compiled: draft.videoPromptCompiled,
                              })
                            }
                          >
                            保存修改
                          </Button>
                          <Button
                            size="small"
                            variant="contained"
                            endIcon={<SendIcon />}
                            onClick={() => onGoToGeneration(sp.shot_prompt_id)}
                          >
                            去出图 / 出视频
                          </Button>
                        </Stack>
                      </Stack>

                      <Typography variant="body2" color="text.secondary">
                        表演调度：{sp.performance_action} · 运镜：{sp.camera_direction}
                        {lyricText ? ` · 歌词：「${lyricText}」` : ""}
                      </Typography>

                      {sp.matched_assets.length > 0 ? (
                        <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
                          {sp.matched_assets.map((binding) => (
                            <Chip
                              key={`${binding.asset_id}-${binding.placeholder}`}
                              size="small"
                              color="secondary"
                              variant="outlined"
                              label={`${binding.placeholder} ${binding.subject_tag || ""} → ${binding.role_hint} (${binding.retention})`}
                            />
                          ))}
                        </Stack>
                      ) : null}

                      <Grid container spacing={2}>
                        <Grid item xs={12} md={sp.shot_mode === "FL2VA" ? 6 : 12}>
                          <TextField
                            fullWidth
                            multiline
                            minRows={2}
                            size="small"
                            label="首帧生图提示词 (OpenAI Image)"
                            value={draft.imagePromptFirst}
                            onChange={(e) =>
                              updateDraft(
                                sp.shot_prompt_id,
                                { imagePromptFirst: e.target.value },
                                sp
                              )
                            }
                          />
                        </Grid>
                        {sp.shot_mode === "FL2VA" ? (
                          <Grid item xs={12} md={6}>
                            <TextField
                              fullWidth
                              multiline
                              minRows={2}
                              size="small"
                              label="尾帧生图提示词 (FL2VA Last Frame)"
                              value={draft.imagePromptLast}
                              onChange={(e) =>
                                updateDraft(
                                  sp.shot_prompt_id,
                                  { imagePromptLast: e.target.value },
                                  sp
                                )
                              }
                            />
                          </Grid>
                        ) : null}
                        <Grid item xs={12}>
                          <TextField
                            fullWidth
                            multiline
                            minRows={4}
                            size="small"
                            label="MiniMax H3 结构化视频提示词 (Studio IR 编译结果)"
                            value={draft.videoPromptCompiled}
                            onChange={(e) =>
                              updateDraft(
                                sp.shot_prompt_id,
                                { videoPromptCompiled: e.target.value },
                                sp
                              )
                            }
                          />
                        </Grid>
                      </Grid>
                    </Stack>
                  </CardContent>
                </Card>
              );
            })}
          </Stack>
        ) : null}
      </Stack>
    </SectionCard>
  );
}
