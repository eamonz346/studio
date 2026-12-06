/**
 * Stage 4 本地素材资产与标签同义词库管理面板组件。
 *
 * 核心功能与职责：
 * - 支持图片/视频/音频上传导入、角色分类打标、多条件筛选浏览与资产预览删除
 * - 提供规范标签（Canonical Tag）与多同义词别名（Alias）新建与维护交互
 *
 * 关联功能文档：
 * - features/04-asset-library-and-sqlite-ledger.md
 */

import { useState, type ReactElement } from "react";
import AddCircleOutlineIcon from "@mui/icons-material/AddCircleOutline";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";
import LocalOfferIcon from "@mui/icons-material/LocalOffer";
import PhotoLibraryIcon from "@mui/icons-material/PhotoLibrary";
import {
  Alert,
  Box,
  Button,
  Card,
  CardActions,
  CardContent,
  CardMedia,
  Chip,
  Divider,
  FormControl,
  Grid,
  IconButton,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  TextField,
  Tooltip,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import type {
  AssetOrigin,
  AssetRole,
  MediaAssetRecord,
  MediaType,
  TagCategory,
  TagRecord,
} from "../../types/studio";
import { FilePickerField } from "../shared/FilePickerField";
import { MetricCard } from "../shared/MetricCard";
import { SectionCard } from "../shared/SectionCard";
import { StatusChip } from "../shared/StatusChip";

export interface AssetLibraryPanelProps {
  readonly assets: readonly MediaAssetRecord[];
  readonly tags: readonly TagRecord[];
  readonly isLoading: boolean;
  readonly errorMessage: string | null;
  readonly onImportAsset: (params: {
    readonly file: File;
    readonly title: string;
    readonly description: string;
    readonly role: AssetRole;
    readonly tagNames: readonly string[];
  }) => Promise<void>;
  readonly onDeleteAsset: (assetId: string) => Promise<void>;
  readonly onCreateTag: (params: {
    readonly canonicalName: string;
    readonly category: TagCategory;
    readonly description: string;
    readonly aliases: readonly string[];
  }) => Promise<void>;
  readonly onAddAlias: (tagId: string, aliasName: string) => Promise<void>;
  readonly onRefresh: () => Promise<void>;
}

const ROLE_OPTIONS: readonly { readonly value: AssetRole; readonly label: string }[] = [
  { value: "character", label: "歌手 / 角色定妆 (character)" },
  { value: "scene", label: "舞台 / 场景参考 (scene)" },
  { value: "style", label: "画风 / 调色参考 (style)" },
  { value: "costume", label: "服装 / 造型 (costume)" },
  { value: "prop", label: "道具 (prop)" },
  { value: "reference_video", label: "参考动作视频 (reference_video)" },
  { value: "general", label: "通用素材 (general)" },
];

const TAG_CATEGORY_OPTIONS: readonly { readonly value: TagCategory; readonly label: string }[] = [
  { value: "character", label: "角色" },
  { value: "scene", label: "场景" },
  { value: "style", label: "画风" },
  { value: "action", label: "动作" },
  { value: "lighting", label: "灯光" },
  { value: "costume", label: "服装" },
  { value: "general", label: "通用" },
];

/** Stage 4 UI: SQLite media asset library (imported references + AI outputs) and tag synonyms. */
export function AssetLibraryPanel({
  assets,
  tags,
  isLoading,
  errorMessage,
  onImportAsset,
  onDeleteAsset,
  onCreateTag,
  onAddAlias,
  onRefresh,
}: AssetLibraryPanelProps): ReactElement {
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [title, setTitle] = useState<string>("");
  const [description, setDescription] = useState<string>("");
  const [role, setRole] = useState<AssetRole>("character");
  const [tagNamesInput, setTagNamesInput] = useState<string>("");

  const [newTagName, setNewTagName] = useState<string>("");
  const [newTagCategory, setNewTagCategory] = useState<TagCategory>("character");
  const [newTagAliases, setNewTagAliases] = useState<string>("");
  const [aliasTargetTagId, setAliasTargetTagId] = useState<string>("");
  const [aliasDraft, setAliasDraft] = useState<string>("");

  const [filterType, setFilterType] = useState<MediaType | "">("");
  const [filterOrigin, setFilterOrigin] = useState<AssetOrigin | "">("");
  const [searchQuery, setSearchQuery] = useState<string>("");

  const handleImportSubmit = (): void => {
    if (!selectedFile) {
      return;
    }
    const parsedTags = tagNamesInput
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter((s) => s.length > 0);
    void onImportAsset({
      file: selectedFile,
      title,
      description,
      role,
      tagNames: parsedTags,
    }).then(() => {
      setSelectedFile(null);
      setTitle("");
      setDescription("");
      setTagNamesInput("");
    });
  };

  const handleCreateTagSubmit = (): void => {
    const clean = newTagName.trim();
    if (!clean) {
      return;
    }
    const aliases = newTagAliases
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter((s) => s.length > 0);
    void onCreateTag({
      canonicalName: clean,
      category: newTagCategory,
      description: "",
      aliases,
    }).then(() => {
      setNewTagName("");
      setNewTagAliases("");
    });
  };

  const handleAddAliasSubmit = (): void => {
    if (!aliasTargetTagId || !aliasDraft.trim()) {
      return;
    }
    void onAddAlias(aliasTargetTagId, aliasDraft.trim()).then(() => {
      setAliasDraft("");
    });
  };

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const filteredAssets = assets.filter((asset) => {
    if (filterType && asset.media_type !== filterType) {
      return false;
    }
    if (filterOrigin && asset.origin !== filterOrigin) {
      return false;
    }
    if (normalizedQuery) {
      const inTitle = asset.title.toLowerCase().includes(normalizedQuery);
      const inDesc = asset.description.toLowerCase().includes(normalizedQuery);
      const inTags = asset.tags.some(
        (t) =>
          t.canonical_name.toLowerCase().includes(normalizedQuery) ||
          t.aliases.some((a) => a.alias_name.toLowerCase().includes(normalizedQuery))
      );
      if (!inTitle && !inDesc && !inTags) {
        return false;
      }
    }
    return true;
  });

  const importedCount = assets.filter((a) => a.origin === "imported").length;
  const generatedCount = assets.filter((a) => a.origin === "generated").length;

  return (
    <SectionCard
      stepNumber={4}
      title="SQLite 媒体资产与标签同义词库"
      subtitle="统一管理 AI 生成的图片/视频成片，以及导入的角色、舞台、动作参考素材与同义词标签（供 MiniMax M4 自动匹配）"
      action={
        <Button variant="outlined" size="small" onClick={() => void onRefresh()}>
          刷新资产库
        </Button>
      }
    >
      <Stack spacing={3}>
        <Grid container spacing={2}>
          <Grid item xs={6} sm={3}>
            <MetricCard label="数据库资产总数" value={`${assets.length}`} helperText="本地 SQLite 索引" />
          </Grid>
          <Grid item xs={6} sm={3}>
            <MetricCard label="导入参考素材" value={`${importedCount}`} helperText="SHA256 自动去重" />
          </Grid>
          <Grid item xs={6} sm={3}>
            <MetricCard label="AI 生成资产" value={`${generatedCount}`} helperText="图/视频落盘归档" />
          </Grid>
          <Grid item xs={6} sm={3}>
            <MetricCard label="规范标签数" value={`${tags.length}`} helperText="支持中英文同义词" />
          </Grid>
        </Grid>

        {isLoading ? <LinearProgress /> : null}
        {errorMessage ? <Alert severity="error">{errorMessage}</Alert> : null}

        <Card variant="outlined">
          <CardContent>
            <Stack spacing={2}>
              <Typography variant="subtitle1">导入本地参考图 / 参考视频</Typography>
              <FilePickerField
                label="选择参考图片或视频"
                accept="image/*,video/*"
                selectedFile={selectedFile}
                helperText="支持 PNG/JPG/WebP 图片或 MP4/MOV/WebM 参考视频；导入后自动探测宽高、帧率与时长"
                onFileSelect={setSelectedFile}
              />
              <Grid container spacing={2}>
                <Grid item xs={12} sm={4}>
                  <TextField
                    fullWidth
                    size="small"
                    label="素材名称"
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                    placeholder="例如：银色舞台主唱定妆照"
                  />
                </Grid>
                <Grid item xs={12} sm={4}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="asset-role-label">资产角色</InputLabel>
                    <Select
                      labelId="asset-role-label"
                      label="资产角色"
                      value={role}
                      onChange={(e: SelectChangeEvent<AssetRole>) =>
                        setRole(e.target.value as AssetRole)
                      }
                    >
                      {ROLE_OPTIONS.map((opt) => (
                        <MenuItem key={opt.value} value={opt.value}>
                          {opt.label}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                </Grid>
                <Grid item xs={12} sm={4}>
                  <TextField
                    fullWidth
                    size="small"
                    label="标签（逗号分隔，自动匹配同义词）"
                    value={tagNamesInput}
                    onChange={(e) => setTagNamesInput(e.target.value)}
                    placeholder="主唱, 霓虹舞台, 银色夹克"
                  />
                </Grid>
                <Grid item xs={12}>
                  <TextField
                    fullWidth
                    size="small"
                    label="画面/动作描述（辅助 LLM 语义召回）"
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="描述服装细节、发型、光影氛围或参考舞蹈动作特征"
                  />
                </Grid>
              </Grid>
              <Stack direction="row" justifyContent="flex-end">
                <Button
                  variant="contained"
                  startIcon={<PhotoLibraryIcon />}
                  disabled={!selectedFile || isLoading}
                  onClick={handleImportSubmit}
                >
                  导入并写入数据库
                </Button>
              </Stack>
            </Stack>
          </CardContent>
        </Card>

        <Card variant="outlined">
          <CardContent>
            <Stack spacing={2}>
              <Typography variant="subtitle1">标签与同义词管理（供 LLM 召回识别）</Typography>
              <Grid container spacing={2} alignItems="center">
                <Grid item xs={12} sm={3}>
                  <TextField
                    fullWidth
                    size="small"
                    label="规范标签名"
                    value={newTagName}
                    onChange={(e) => setNewTagName(e.target.value)}
                    placeholder="例如：女歌手"
                  />
                </Grid>
                <Grid item xs={12} sm={2}>
                  <FormControl fullWidth size="small">
                    <InputLabel id="tag-cat-label">分类</InputLabel>
                    <Select
                      labelId="tag-cat-label"
                      label="分类"
                      value={newTagCategory}
                      onChange={(e: SelectChangeEvent<TagCategory>) =>
                        setNewTagCategory(e.target.value as TagCategory)
                      }
                    >
                      {TAG_CATEGORY_OPTIONS.map((opt) => (
                        <MenuItem key={opt.value} value={opt.value}>
                          {opt.label}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                </Grid>
                <Grid item xs={12} sm={5}>
                  <TextField
                    fullWidth
                    size="small"
                    label="同义词 / 别名（逗号分隔）"
                    value={newTagAliases}
                    onChange={(e) => setNewTagAliases(e.target.value)}
                    placeholder="主唱, female vocalist, lead singer, 女主唱"
                  />
                </Grid>
                <Grid item xs={12} sm={2}>
                  <Button
                    fullWidth
                    variant="outlined"
                    startIcon={<LocalOfferIcon />}
                    disabled={!newTagName.trim() || isLoading}
                    onClick={handleCreateTagSubmit}
                  >
                    新建标签
                  </Button>
                </Grid>
              </Grid>

              {tags.length > 0 ? (
                <>
                  <Grid container spacing={2} alignItems="center">
                    <Grid item xs={12} sm={4}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="alias-target-label">给已有标签追加同义词</InputLabel>
                        <Select
                          labelId="alias-target-label"
                          label="给已有标签追加同义词"
                          value={aliasTargetTagId}
                          onChange={(e) => setAliasTargetTagId(e.target.value)}
                        >
                          {tags.map((tag) => (
                            <MenuItem key={tag.tag_id} value={tag.tag_id}>
                              {tag.canonical_name} ({tag.category})
                            </MenuItem>
                          ))}
                        </Select>
                      </FormControl>
                    </Grid>
                    <Grid item xs={12} sm={6}>
                      <TextField
                        fullWidth
                        size="small"
                        label="新增同义词"
                        value={aliasDraft}
                        onChange={(e) => setAliasDraft(e.target.value)}
                        placeholder="输入需要识别的同义词或英文表达"
                      />
                    </Grid>
                    <Grid item xs={12} sm={2}>
                      <Button
                        fullWidth
                        variant="text"
                        startIcon={<AddCircleOutlineIcon />}
                        disabled={!aliasTargetTagId || !aliasDraft.trim() || isLoading}
                        onClick={handleAddAliasSubmit}
                      >
                        追加别名
                      </Button>
                    </Grid>
                  </Grid>
                  <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                    {tags.map((tag) => (
                      <Chip
                        key={tag.tag_id}
                        size="small"
                        variant="outlined"
                        label={`${tag.canonical_name} (${tag.aliases.map((a) => a.alias_name).join(" / ") || "无别名"})`}
                      />
                    ))}
                  </Stack>
                </>
              ) : null}
            </Stack>
          </CardContent>
        </Card>

        <Divider />

        <Stack spacing={2}>
          <Grid container spacing={2} alignItems="center">
            <Grid item xs={12} sm={4}>
              <TextField
                fullWidth
                size="small"
                label="检索资产 / 标签 / 同义词"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="输入关键词、标签或同义词过滤..."
              />
            </Grid>
            <Grid item xs={6} sm={4}>
              <FormControl fullWidth size="small">
                <InputLabel id="filter-type-label">媒体类型</InputLabel>
                <Select
                  labelId="filter-type-label"
                  label="媒体类型"
                  value={filterType}
                  onChange={(e) => setFilterType(e.target.value as MediaType | "")}
                >
                  <MenuItem value="">全部类型</MenuItem>
                  <MenuItem value="image">图片 (image)</MenuItem>
                  <MenuItem value="video">视频 (video)</MenuItem>
                  <MenuItem value="audio">音频切片 (audio)</MenuItem>
                </Select>
              </FormControl>
            </Grid>
            <Grid item xs={6} sm={4}>
              <FormControl fullWidth size="small">
                <InputLabel id="filter-origin-label">来源</InputLabel>
                <Select
                  labelId="filter-origin-label"
                  label="来源"
                  value={filterOrigin}
                  onChange={(e) => setFilterOrigin(e.target.value as AssetOrigin | "")}
                >
                  <MenuItem value="">全部来源</MenuItem>
                  <MenuItem value="imported">手动导入参考 (imported)</MenuItem>
                  <MenuItem value="generated">AI 模型生成 (generated)</MenuItem>
                  <MenuItem value="derived">音轨切片派生 (derived)</MenuItem>
                </Select>
              </FormControl>
            </Grid>
          </Grid>

          {filteredAssets.length === 0 ? (
            <Alert severity="info">当前筛选条件下暂无媒体资产。</Alert>
          ) : (
            <Grid container spacing={2}>
              {filteredAssets.map((asset) => (
                <Grid item xs={12} sm={6} md={4} key={asset.asset_id}>
                  <Card variant="outlined" sx={{ height: "100%", display: "flex", flexDirection: "column" }}>
                    {asset.media_type === "image" ? (
                      <CardMedia
                        component="img"
                        height={180}
                        image={asset.file_url}
                        alt={asset.title}
                        sx={{ objectFit: "cover", bgcolor: "background.default" }}
                      />
                    ) : asset.media_type === "video" ? (
                      <Box
                        component="video"
                        controls
                        src={asset.file_url}
                        sx={{ width: "100%", height: 180, bgcolor: "background.default", objectFit: "cover" }}
                      />
                    ) : (
                      <Box sx={{ p: 2, bgcolor: "background.default" }}>
                        <Box component="audio" controls src={asset.file_url} sx={{ width: "100%" }} />
                      </Box>
                    )}
                    <CardContent sx={{ flexGrow: 1 }}>
                      <Stack spacing={1}>
                        <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
                          <StatusChip kind={asset.origin} />
                          <Chip size="small" variant="outlined" label={asset.role} />
                          {asset.aspect_ratio ? (
                            <Chip size="small" variant="outlined" label={asset.aspect_ratio} />
                          ) : null}
                        </Stack>
                        <Typography variant="subtitle2">{asset.title}</Typography>
                        {asset.description ? (
                          <Typography variant="caption" color="text.secondary">
                            {asset.description}
                          </Typography>
                        ) : null}
                        <Typography variant="caption" color="text.secondary">
                          {asset.width && asset.height ? `${asset.width}x${asset.height} · ` : ""}
                          {asset.duration_ms ? `${(asset.duration_ms / 1000).toFixed(2)}s · ` : ""}
                          {(asset.file_size_bytes / 1024).toFixed(1)} KB
                        </Typography>
                        {asset.tags.length > 0 ? (
                          <Stack direction="row" spacing={0.5} flexWrap="wrap" useFlexGap>
                            {asset.tags.map((t) => (
                              <Chip key={t.tag_id} size="small" label={t.canonical_name} />
                            ))}
                          </Stack>
                        ) : null}
                      </Stack>
                    </CardContent>
                    <CardActions sx={{ justifyContent: "space-between", px: 2, pb: 1.5 }}>
                      <Typography variant="caption" color="text.secondary">
                        {asset.model ?? asset.media_type}
                      </Typography>
                      <Tooltip title="从数据库和磁盘删除此资产">
                        <IconButton
                          size="small"
                          color="error"
                          onClick={() => void onDeleteAsset(asset.asset_id)}
                          aria-label={`删除 ${asset.title}`}
                        >
                          <DeleteOutlineIcon fontSize="small" />
                        </IconButton>
                      </Tooltip>
                    </CardActions>
                  </Card>
                </Grid>
              ))}
            </Grid>
          )}
        </Stack>
      </Stack>
    </SectionCard>
  );
}
