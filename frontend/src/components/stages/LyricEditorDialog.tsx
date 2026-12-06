/**
 * 逐句歌词正文、起止时间（毫秒）与双语译文交互式编辑对话框组件。
 *
 * 核心功能与职责：
 * - 允许编辑每句主歌词（支持 `*emphasis*`/`~whisper~`/`/` 标记）、译文与时间戳区间
 * - 保存后同步至后端持久化并按比例重算词级时间戳以保持字幕扫光连续
 *
 * 关联功能文档：
 * - features/10-dynamic-subtitles-fonts-and-overlays.md
 */

import { useCallback, useEffect, useState, type ReactElement } from "react";
import AutoFixHighIcon from "@mui/icons-material/AutoFixHigh";
import KeyboardIcon from "@mui/icons-material/Keyboard";
import SaveIcon from "@mui/icons-material/Save";
import {
  Alert,
  Box,
  Button,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from "@mui/material";
import { translateTrackLyrics, updateTrackLyrics } from "../../api/studioApi";
import { useAudioPlayback } from "../../hooks/useAudioPlayback";
import type { AudioTimeline } from "../../types/audio";
import type { LyricLinePatch } from "../../types/studio";
import { AudioTransportBar } from "../shared/AudioTransportBar";

export interface LyricEditorDialogProps {
  readonly open: boolean;
  readonly trackId: string | null;
  readonly timeline: AudioTimeline | null;
  readonly mediaUrl: string | null;
  readonly llmConfigured: boolean;
  readonly onClose: () => void;
  readonly onSaved: (updated: AudioTimeline) => void;
}

function toDraftPatches(timeline: AudioTimeline | null): readonly LyricLinePatch[] {
  if (!timeline) {
    return [];
  }
  return timeline.lyrics.map((line) => ({
    line_id: line.line_id,
    start_ms: line.start_ms,
    end_ms: line.end_ms,
    text: line.text,
    markup_text: line.markup_text ?? line.text,
    translated_text: line.translated_text ?? "",
    translation_lang: line.translation_lang ?? null,
  }));
}

/** MUI dialog for bilingual lyric editing, director markup (*emphasis* ~whisper~ /), and Tap-to-Sync. */
export function LyricEditorDialog({
  open,
  trackId,
  timeline,
  mediaUrl,
  llmConfigured,
  onClose,
  onSaved,
}: LyricEditorDialogProps): ReactElement {
  const playback = useAudioPlayback(open ? mediaUrl : null);
  const [drafts, setDrafts] = useState<readonly LyricLinePatch[]>(() => toDraftPatches(timeline));
  const [tapMode, setTapMode] = useState<boolean>(false);
  const [tapIndex, setTapIndex] = useState<number>(0);
  const [targetLang, setTargetLang] = useState<string>("en");
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [isTranslating, setIsTranslating] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [infoMsg, setInfoMsg] = useState<string | null>(null);

  const handleTapAdvance = useCallback(() => {
    setDrafts((prev) => {
      if (tapIndex < 0 || tapIndex >= prev.length) {
        return prev;
      }
      const nowMs = Math.max(0, Math.round(playback.currentTimeMs));
      return prev.map((item, idx) => {
        if (idx === tapIndex) {
          const duration = Math.max(400, item.end_ms - item.start_ms);
          return { ...item, start_ms: nowMs, end_ms: Math.max(nowMs + 400, nowMs + duration) };
        }
        if (idx === tapIndex - 1 && nowMs > item.start_ms + 200) {
          return { ...item, end_ms: Math.max(item.start_ms + 200, nowMs - 40) };
        }
        return item;
      });
    });
    setTapIndex((prev) => Math.min(drafts.length - 1, prev + 1));
  }, [drafts.length, playback.currentTimeMs, tapIndex]);

  useEffect(() => {
    if (!open || !tapMode) {
      return undefined;
    }
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.code !== "Space") {
        return;
      }
      const target = event.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea") {
        return;
      }
      event.preventDefault();
      handleTapAdvance();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [handleTapAdvance, open, tapMode]);

  const handleFieldChange = (
    lineId: string,
    patch: Partial<LyricLinePatch>
  ): void => {
    setDrafts((prev) =>
      prev.map((item) => (item.line_id === lineId ? { ...item, ...patch } : item))
    );
  };

  const handleSave = async (): Promise<void> => {
    if (!trackId) {
      return;
    }
    setErrorMsg(null);
    setInfoMsg(null);
    setIsSaving(true);
    try {
      const updated = await updateTrackLyrics(trackId, drafts);
      onSaved(updated);
      setInfoMsg("已保存歌词、导演标记与双语时间轴。");
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "保存歌词时间轴失败");
    } finally {
      setIsSaving(false);
    }
  };

  const handleTranslate = async (): Promise<void> => {
    if (!trackId) {
      return;
    }
    setErrorMsg(null);
    setInfoMsg(null);
    setIsTranslating(true);
    try {
      // Save current text edits first so translation operates on the latest lyrics.
      const savedBefore = await updateTrackLyrics(trackId, drafts);
      onSaved(savedBefore);
      const res = await translateTrackLyrics(trackId, {
        target_lang: targetLang,
        overwrite_existing: false,
      });
      const updatedTimeline: AudioTimeline = {
        ...savedBefore,
        lyrics: res.lyrics,
      };
      onSaved(updatedTimeline);
      setDrafts(toDraftPatches(updatedTimeline));
      const warnSuffix = res.warnings.length > 0 ? `（注意：${res.warnings[0]}）` : "";
      setInfoMsg(`已完成 ${res.translated_count} 句译文生成${warnSuffix}`);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "AI 翻译失败");
    } finally {
      setIsTranslating(false);
    }
  };

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="lg">
      <DialogTitle>歌词校对、导演标记与双语工作台</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2}>
          {errorMsg ? <Alert severity="error">{errorMsg}</Alert> : null}
          {infoMsg ? <Alert severity="success">{infoMsg}</Alert> : null}

          {mediaUrl && timeline ? (
            <AudioTransportBar
              trackId={timeline.track_meta.track_id}
              totalDurationMs={timeline.track_meta.duration_ms}
              playback={playback}
            />
          ) : null}

          <Stack
            direction={{ xs: "column", md: "row" }}
            justifyContent="space-between"
            alignItems={{ xs: "flex-start", md: "center" }}
            spacing={1.5}
          >
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
              <Chip size="small" label="*重点词* 高亮放大" variant="outlined" />
              <Chip size="small" label="~气声和声~ 柔化" variant="outlined" />
              <Chip size="small" label="/ 强制断行" variant="outlined" />
              <Button
                size="small"
                variant={tapMode ? "contained" : "outlined"}
                color={tapMode ? "secondary" : "primary"}
                startIcon={<KeyboardIcon />}
                onClick={() => setTapMode((v) => !v)}
              >
                {tapMode ? `敲点中（第 ${tapIndex + 1} 句，按空格打点）` : "开启空格 Tap-to-Sync"}
              </Button>
            </Stack>

            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
              <FormControl size="small" sx={{ minWidth: 150 }}>
                <InputLabel id="lyric-translate-lang-label">译文目标语言</InputLabel>
                <Select
                  labelId="lyric-translate-lang-label"
                  label="译文目标语言"
                  value={targetLang}
                  onChange={(e) => setTargetLang(e.target.value)}
                >
                  <MenuItem value="en">英文 (English)</MenuItem>
                  <MenuItem value="zh-CN">简体中文</MenuItem>
                  <MenuItem value="zh-TW">繁體中文</MenuItem>
                  <MenuItem value="ja">日语 (日本語)</MenuItem>
                  <MenuItem value="ko">韩语 (한국어)</MenuItem>
                </Select>
              </FormControl>
              <Button
                size="small"
                variant="outlined"
                startIcon={<AutoFixHighIcon />}
                disabled={!llmConfigured || isTranslating || isSaving || drafts.length === 0}
                onClick={() => void handleTranslate()}
              >
                {isTranslating ? "AI 翻译中..." : "按需 AI 生成双语译文"}
              </Button>
            </Stack>
          </Stack>

          {isTranslating || isSaving ? <LinearProgress /> : null}

          <TableContainer sx={{ maxHeight: 420 }}>
            <Table size="small" stickyHeader aria-label="歌词校对与双语编辑表">
              <TableHead>
                <TableRow>
                  <TableCell width={64}>#</TableCell>
                  <TableCell width={115}>开始 (ms)</TableCell>
                  <TableCell width={115}>结束 (ms)</TableCell>
                  <TableCell>原文 / 导演标记（支持 * ~ /）</TableCell>
                  <TableCell>译文（可选，默认不生成）</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {drafts.map((row, idx) => (
                  <TableRow
                    key={row.line_id}
                    selected={tapMode && idx === tapIndex}
                    onClick={() => {
                      if (tapMode) {
                        setTapIndex(idx);
                      }
                    }}
                  >
                    <TableCell>
                      <Typography variant="caption" color="text.secondary">
                        {idx + 1}
                      </Typography>
                    </TableCell>
                    <TableCell>
                      <TextField
                        size="small"
                        type="number"
                        value={row.start_ms}
                        onChange={(e) =>
                          handleFieldChange(row.line_id, {
                            start_ms: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <TextField
                        size="small"
                        type="number"
                        value={row.end_ms}
                        onChange={(e) =>
                          handleFieldChange(row.line_id, {
                            end_ms: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <TextField
                        fullWidth
                        size="small"
                        value={row.markup_text ?? row.text}
                        onChange={(e) =>
                          handleFieldChange(row.line_id, {
                            markup_text: e.target.value,
                            text: e.target.value,
                          })
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <TextField
                        fullWidth
                        size="small"
                        placeholder="留空则仅单语"
                        value={row.translated_text ?? ""}
                        onChange={(e) =>
                          handleFieldChange(row.line_id, {
                            translated_text: e.target.value,
                          })
                        }
                      />
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>

          <Box>
            <Typography variant="caption" color="text.secondary">
              提示：点击“开启空格 Tap-to-Sync”并播放歌曲，每唱到下一句起点时按下空格键即可快速校准时间轴；点击下方保存生效。
            </Typography>
          </Box>
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>关闭</Button>
        <Button
          variant="contained"
          startIcon={<SaveIcon />}
          disabled={isSaving || !trackId}
          onClick={() => void handleSave()}
        >
          {isSaving ? "保存中..." : "保存歌词修订"}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
