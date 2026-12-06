/**
 * 实时播放器动态双语字幕与透明艺术字叠层预览组件。
 *
 * 核心功能与职责：
 * - 动态加载内置开源或自定义字体 `@font-face`，随音频播放进度毫秒同步渲染逐字高亮
 * - 模拟副歌放大发光与重拍脉冲动效，支持内联导演标记及透明视频/序列预览叠加
 *
 * 关联功能文档：
 * - features/10-dynamic-subtitles-fonts-and-overlays.md
 */

import { useEffect, useMemo, type ReactElement } from "react";
import { Box, Typography } from "@mui/material";
import type { AudioTimeline, LyricLine } from "../../types/audio";
import type { FontRecord, SubtitleStyleConfig } from "../../types/studio";

export interface SubtitlePreviewOverlayProps {
  readonly timeline: AudioTimeline | null;
  readonly currentTimeMs: number;
  readonly config: SubtitleStyleConfig;
  readonly fonts: readonly FontRecord[];
  readonly frameWidth: number;
  readonly frameHeight: number;
  readonly songTitle?: string;
}

interface ParsedInlineSpan {
  readonly id: string;
  readonly text: string;
  readonly style: "normal" | "emphasis" | "whisper";
  readonly breakBefore: boolean;
}

function parseMarkupPreview(rawText: string): readonly ParsedInlineSpan[] {
  const normalized = rawText.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const lines = normalized.split("\n");
  const spans: ParsedInlineSpan[] = [];

  lines.forEach((line, lineIdx) => {
    const parts = line.split("/");
    parts.forEach((part, partIdx) => {
      const breakBefore = (lineIdx > 0 && partIdx === 0) || partIdx > 0;
      let idx = 0;
      let buf = "";
      let firstInPart = true;

      const pushSpan = (text: string, style: "normal" | "emphasis" | "whisper"): void => {
        if (!text) {
          return;
        }
        spans.push({
          id: `${spans.length}-${style}-${text.slice(0, 8)}`,
          text,
          style,
          breakBefore: breakBefore && firstInPart,
        });
        firstInPart = false;
      };

      while (idx < part.length) {
        const ch = part[idx];
        if (ch === "*" || ch === "~") {
          const closeIdx = part.indexOf(ch, idx + 1);
          if (closeIdx > idx + 1) {
            pushSpan(buf, "normal");
            buf = "";
            pushSpan(part.slice(idx + 1, closeIdx), ch === "*" ? "emphasis" : "whisper");
            idx = closeIdx + 1;
            continue;
          }
        }
        buf += ch;
        idx += 1;
      }
      pushSpan(buf, "normal");
    });
  });

  return spans;
}

function isChorusLine(timeline: AudioTimeline, line: LyricLine): boolean {
  const midMs = Math.floor((line.start_ms + line.end_ms) / 2);
  for (const sec of timeline.sections) {
    if (sec.start_ms <= midMs && midMs <= sec.end_ms) {
      const lower = sec.label.toLowerCase();
      return (
        lower.includes("chorus") ||
        lower.includes("bridge") ||
        lower.includes("drop") ||
        lower.includes("副歌") ||
        lower.includes("高潮")
      );
    }
  }
  return false;
}

function findActiveLine(
  timeline: AudioTimeline | null,
  currentTimeMs: number,
  offsetMs: number
): LyricLine | null {
  if (!timeline) {
    return null;
  }
  const shiftedCursor = currentTimeMs;
  for (const line of timeline.lyrics) {
    if (!line.text.trim()) {
      continue;
    }
    const startMs = Math.max(0, line.start_ms + offsetMs);
    const endMs = Math.max(startMs + 200, line.end_ms + offsetMs);
    if (shiftedCursor >= startMs && shiftedCursor <= endMs) {
      return line;
    }
  }
  return null;
}

function findActiveIntroCard(
  timeline: AudioTimeline | null,
  currentTimeMs: number,
  config: SubtitleStyleConfig
): boolean {
  if (!timeline || !config.enable_intro_card) {
    return false;
  }
  const intro = timeline.gaps.find((g) => g.kind === "intro" && g.duration_ms >= 3000);
  if (!intro) {
    return false;
  }
  const start = Math.min(intro.end_ms - 800, intro.start_ms + 500);
  const end = Math.max(start + 1500, intro.end_ms - 250);
  return currentTimeMs >= start && currentTimeMs <= end;
}

/** Real-time video-synced subtitle preview overlay matching backend ASS style & safe areas. */
export function SubtitlePreviewOverlay({
  timeline,
  currentTimeMs,
  config,
  fonts,
  frameWidth,
  frameHeight,
  songTitle,
}: SubtitlePreviewOverlayProps): ReactElement | null {
  const activeFont = useMemo(
    () => fonts.find((f) => f.font_id === config.font_id && f.available) ?? null,
    [fonts, config.font_id]
  );

  const previewFontCssFamily = activeFont
    ? `StudioPreview_${activeFont.font_id.replace(/[^a-zA-Z0-9_-]/g, "_")}`
    : "sans-serif";

  useEffect(() => {
    if (!activeFont || !activeFont.file_url || typeof FontFace === "undefined") {
      return undefined;
    }
    let cancelled = false;
    const face = new FontFace(previewFontCssFamily, `url(${activeFont.file_url})`);
    void face
      .load()
      .then((loaded) => {
        if (!cancelled) {
          document.fonts.add(loaded);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      document.fonts.delete(face);
    };
  }, [activeFont, previewFontCssFamily]);

  if (config.render_mode === "none") {
    return null;
  }

  if (config.render_mode === "external_overlay") {
    return (
      <Box
        sx={{
          position: "absolute",
          inset: 0,
          pointerEvents: "none",
          display: "flex",
          alignItems: "flex-end",
          justifyContent: "center",
          pb: 2,
        }}
      >
        <Typography
          variant="caption"
          sx={{
            px: 1.5,
            py: 0.5,
            borderRadius: 1,
            bgcolor: "rgba(15, 23, 42, 0.72)",
            color: "common.white",
          }}
        >
          {config.overlay_id
            ? `已挂载外部透明动效层 (${config.overlay_id}) — 将在合成导出时按 24fps 精确合流`
            : "外部透明动效层模式（请上传并选择一个透明图层包）"}
        </Typography>
      </Box>
    );
  }

  const activeLine = findActiveLine(timeline, currentTimeMs, config.offset_ms);
  const showIntro = !activeLine && findActiveIntroCard(timeline, currentTimeMs, config);

  if (!activeLine && !showIntro) {
    return null;
  }

  const isPortrait = frameWidth / Math.max(1, frameHeight) < 0.85;
  const verticalMarginPct =
    config.safe_margin_ratio !== null && config.safe_margin_ratio !== undefined
      ? config.safe_margin_ratio * 100
      : config.position === "bottom"
        ? isPortrait
          ? 16
          : 7
        : config.position === "lower_third"
          ? isPortrait
            ? 22
            : 14
          : config.position === "top"
            ? 8
            : 0;

  const isChorus = activeLine && timeline && config.enable_chorus_boost
    ? isChorusLine(timeline, activeLine)
    : false;
  const baseRem = 1.08 * config.font_size_scale * (isChorus ? 1.18 : 1.0);
  const transRem = baseRem * config.translation_scale;
  const boxAlpha = Math.max(0, Math.min(0.9, config.box_opacity));
  const outlineShadow =
    boxAlpha > 0
      ? "none"
      : `0 2px 6px ${config.outline_color}, -1px -1px 0 ${config.outline_color}, 1px -1px 0 ${config.outline_color}, -1px 1px 0 ${config.outline_color}, 1px 1px 0 ${config.outline_color}`;

  const rawText = activeLine ? (activeLine.markup_text || activeLine.text) : "";
  const spans = parseMarkupPreview(rawText);
  const lineStart = activeLine ? Math.max(0, activeLine.start_ms + config.offset_ms) : 0;
  const lineEnd = activeLine ? Math.max(lineStart + 200, activeLine.end_ms + config.offset_ms) : 1;
  const progressPct = activeLine
    ? Math.max(0, Math.min(100, ((currentTimeMs - lineStart) / (lineEnd - lineStart)) * 100))
    : 0;

  const positionSx =
    config.position === "top"
      ? { top: `${verticalMarginPct}%`, bottom: "auto" }
      : config.position === "center"
        ? { top: "50%", transform: "translateY(-50%)" }
        : { bottom: `${verticalMarginPct}%`, top: "auto" };

  return (
    <Box
      sx={{
        position: "absolute",
        inset: 0,
        pointerEvents: "none",
        overflow: "hidden",
      }}
    >
      {showIntro ? (
        <Box
          sx={{
            position: "absolute",
            top: "50%",
            left: "8%",
            right: "8%",
            transform: "translateY(-50%)",
            textAlign: "center",
          }}
        >
          <Typography
            sx={{
              fontFamily: previewFontCssFamily,
              fontWeight: 700,
              fontSize: `${1.35 * config.font_size_scale}rem`,
              color: config.highlight_color,
              textShadow: outlineShadow,
            }}
          >
            {(config.intro_title || songTitle || timeline?.track_meta.track_id || "").trim()}
          </Typography>
          {config.intro_subtitle.trim() ? (
            <Typography
              sx={{
                fontFamily: previewFontCssFamily,
                fontSize: `${0.88 * config.font_size_scale}rem`,
                color: config.primary_color,
                textShadow: outlineShadow,
                mt: 0.5,
              }}
            >
              {config.intro_subtitle.trim()}
            </Typography>
          ) : null}
        </Box>
      ) : activeLine ? (
        <Box
          sx={{
            position: "absolute",
            left: "6%",
            right: "6%",
            textAlign: "center",
            ...positionSx,
          }}
        >
          <Box
            sx={{
              display: "inline-block",
              px: boxAlpha > 0 ? 1.5 : 0.5,
              py: boxAlpha > 0 ? 0.6 : 0,
              borderRadius: 1,
              bgcolor: boxAlpha > 0 ? `rgba(11, 15, 25, ${boxAlpha})` : "transparent",
            }}
          >
            <Typography
              component="div"
              sx={{
                fontFamily: previewFontCssFamily,
                fontWeight: 700,
                fontStyle: config.preset === "kinetic_punch" ? "italic" : "normal",
                fontSize: `${baseRem}rem`,
                lineHeight: 1.32,
                color: config.primary_color,
                textShadow: outlineShadow,
                filter: isChorus ? `drop-shadow(0 0 8px ${config.highlight_color})` : "none",
              }}
            >
              {spans.map((span) => (
                <Box
                  key={span.id}
                  component="span"
                  sx={{
                    color:
                      span.style === "emphasis"
                        ? config.highlight_color
                        : span.style === "whisper"
                          ? "rgba(255,255,255,0.72)"
                          : isChorus
                            ? config.highlight_color
                            : config.primary_color,
                    fontSize:
                      span.style === "emphasis"
                        ? "1.14em"
                        : span.style === "whisper"
                          ? "0.85em"
                          : "1em",
                    fontStyle: span.style === "whisper" ? "italic" : "inherit",
                  }}
                >
                  {span.breakBefore ? <Box component="br" /> : null}
                  {span.text}
                </Box>
              ))}
            </Typography>

            {config.enable_karaoke && (config.preset === "pop_karaoke" || config.preset === "stage_chorus_boost" || config.preset === "kinetic_punch") ? (
              <Box
                sx={{
                  mt: 0.4,
                  height: 2,
                  borderRadius: 1,
                  bgcolor: "rgba(255,255,255,0.22)",
                  overflow: "hidden",
                }}
              >
                <Box
                  sx={{
                    height: "100%",
                    width: `${progressPct}%`,
                    bgcolor: config.highlight_color,
                  }}
                />
              </Box>
            ) : null}

            {config.show_translation && activeLine.translated_text ? (
              <Typography
                sx={{
                  mt: 0.35,
                  fontFamily: previewFontCssFamily,
                  fontWeight: 500,
                  fontSize: `${transRem}rem`,
                  lineHeight: 1.25,
                  color: config.translation_color,
                  textShadow: outlineShadow,
                }}
              >
                {activeLine.translated_text}
              </Typography>
            ) : null}
          </Box>
        </Box>
      ) : null}
    </Box>
  );
}
