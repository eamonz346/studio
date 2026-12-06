/**
 * Stage 5 SSE 流式编剧实时进度、分批状态与模型输出日志面板组件。
 *
 * 核心功能与职责：
 * - 实时可视化展示视觉圣经生成及逐批分镜编剧进度、重试状态与耗时统计
 * - 折叠/展开展示大模型实时流式输出正文与推理过程字符流
 *
 * 关联功能文档：
 * - features/06-mv-script-writer-and-prompt-compiler.md
 */

import { useEffect, useRef, useState, type ReactElement } from "react";
import CloseIcon from "@mui/icons-material/Close";
import ExpandLessIcon from "@mui/icons-material/ExpandLess";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import StopCircleIcon from "@mui/icons-material/StopCircle";
import {
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Collapse,
  Divider,
  LinearProgress,
  Stack,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from "@mui/material";
import type { ScriptStreamState } from "../../types/studio";
import { StatusChip } from "../shared/StatusChip";

export interface ScriptStreamProgressProps {
  readonly streamState: ScriptStreamState;
  readonly onCancel: () => void;
  readonly onDismiss?: () => void;
}

type StreamViewMode = "auto" | "content" | "reasoning";

function computeProgressPercent(streamState: ScriptStreamState): number {
  if (streamState.status === "completed") {
    return 100;
  }
  if (streamState.totalShots > 0 && streamState.completedShots > 0) {
    const ratio = streamState.completedShots / streamState.totalShots;
    return Math.min(96, Math.max(12, Math.round(ratio * 92) + 4));
  }
  if (streamState.totalSteps > 0 && streamState.stepIndex > 0) {
    return Math.min(90, Math.max(8, Math.round((streamState.stepIndex / streamState.totalSteps) * 45)));
  }
  return 6;
}

function resolveStatusChipProps(status: ScriptStreamState["status"]): {
  readonly kind: string;
  readonly label: string;
} {
  switch (status) {
    case "streaming":
      return { kind: "running", label: "流式生成中" };
    case "completed":
      return { kind: "completed", label: "流式生成完成" };
    case "cancelled":
      return { kind: "warn", label: "已取消" };
    case "error":
      return { kind: "failed", label: "生成失败" };
    default:
      return { kind: "neutral", label: "空闲" };
  }
}

/** Live SSE progress, token stream monitor, and cancel controls for MiniMax M4 script generation. */
export function ScriptStreamProgress({
  streamState,
  onCancel,
  onDismiss,
}: ScriptStreamProgressProps): ReactElement {
  const [viewMode, setViewMode] = useState<StreamViewMode>("auto");
  const [streamExpanded, setStreamExpanded] = useState<boolean>(true);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);

  const isStreaming = streamState.status === "streaming";

  useEffect(() => {
    if (!isStreaming) {
      return undefined;
    }
    setNowMs(Date.now());
    const timerId = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
    return () => {
      window.clearInterval(timerId);
    };
  }, [isStreaming]);

  const effectiveChannel: "content" | "reasoning" =
    viewMode === "auto"
      ? streamState.activeChannel === "reasoning" && streamState.reasoningText.length > 0
        ? "reasoning"
        : streamState.contentText.length > 0
          ? "content"
          : streamState.reasoningText.length > 0
            ? "reasoning"
            : "content"
      : viewMode;

  const displayedText =
    effectiveChannel === "reasoning" ? streamState.reasoningText : streamState.contentText;

  useEffect(() => {
    if (!isStreaming || !streamExpanded) {
      return undefined;
    }
    const el = scrollContainerRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
    return undefined;
  }, [displayedText, isStreaming, streamExpanded]);

  const elapsedSeconds =
    streamState.startedAtMs !== null
      ? Math.max(
          0,
          Math.floor(
            ((isStreaming ? nowMs : streamState.finishedAtMs ?? nowMs) -
              streamState.startedAtMs) /
              1000
          )
        )
      : 0;

  const progressPct = computeProgressPercent(streamState);
  const statusInfo = resolveStatusChipProps(streamState.status);

  return (
    <Card variant="outlined">
      <CardContent>
        <Stack spacing={1.5}>
          <Stack
            direction={{ xs: "column", sm: "row" }}
            justifyContent="space-between"
            alignItems={{ xs: "flex-start", sm: "center" }}
            spacing={1}
          >
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
              <StatusChip kind={statusInfo.kind} label={statusInfo.label} />
              <Typography variant="subtitle2">
                {streamState.stageLabel || "等待模型响应..."}
              </Typography>
            </Stack>

            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
              {streamState.totalSteps > 0 ? (
                <Chip
                  size="small"
                  variant="outlined"
                  label={`步骤 ${Math.min(streamState.stepIndex, streamState.totalSteps)} / ${streamState.totalSteps}`}
                />
              ) : null}
              {streamState.totalShots > 0 ? (
                <Chip
                  size="small"
                  color="primary"
                  variant="outlined"
                  label={`已完成 ${streamState.completedShots} / ${streamState.totalShots} 镜`}
                />
              ) : null}
              <Chip size="small" variant="outlined" label={`已耗时 ${elapsedSeconds}s`} />
              {streamState.model ? (
                <Chip size="small" variant="outlined" label={streamState.model} />
              ) : null}
              {isStreaming ? (
                <Button
                  size="small"
                  color="error"
                  variant="outlined"
                  startIcon={<StopCircleIcon />}
                  onClick={onCancel}
                >
                  停止生成
                </Button>
              ) : onDismiss ? (
                <Button
                  size="small"
                  variant="text"
                  startIcon={<CloseIcon />}
                  onClick={onDismiss}
                >
                  收起进度
                </Button>
              ) : null}
            </Stack>
          </Stack>

          <LinearProgress
            variant={
              isStreaming && streamState.completedShots === 0 && streamState.contentText.length === 0 && streamState.reasoningText.length === 0
                ? "indeterminate"
                : "determinate"
            }
            value={progressPct}
          />

          <Stack
            direction={{ xs: "column", sm: "row" }}
            justifyContent="space-between"
            alignItems={{ xs: "flex-start", sm: "center" }}
            spacing={1}
          >
            <ToggleButtonGroup
              size="small"
              exclusive
              value={viewMode}
              onChange={(_e, next: StreamViewMode | null) => {
                if (next !== null) {
                  setViewMode(next);
                }
              }}
            >
              <ToggleButton value="auto">自动跟随</ToggleButton>
              <ToggleButton value="content">
                {`模型 JSON 输出 (${streamState.contentText.length})`}
              </ToggleButton>
              <ToggleButton value="reasoning">
                {`思考过程 (${streamState.reasoningText.length})`}
              </ToggleButton>
            </ToggleButtonGroup>

            <Button
              size="small"
              variant="text"
              endIcon={streamExpanded ? <ExpandLessIcon /> : <ExpandMoreIcon />}
              onClick={() => setStreamExpanded((prev) => !prev)}
            >
              {streamExpanded ? "折叠实时输出" : "展开实时输出"}
            </Button>
          </Stack>

          <Collapse in={streamExpanded}>
            <Box
              ref={scrollContainerRef}
              sx={{
                maxHeight: 240,
                overflowY: "auto",
                p: 1.5,
                borderRadius: 2,
                bgcolor: "background.default",
                border: 1,
                borderColor: "divider",
                fontFamily: "monospace",
                fontSize: "0.8rem",
                lineHeight: 1.55,
                whiteSpace: "pre-wrap",
                wordBreak: "break-word",
                color: displayedText ? "text.primary" : "text.secondary",
              }}
            >
              {displayedText ||
                (isStreaming
                  ? "已连接 MiniMax M4，正在等待首字节 token 输出..."
                  : "暂无文本输出")}
            </Box>
          </Collapse>

          {streamState.logs.length > 0 ? (
            <>
              <Divider />
              <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
                {streamState.logs.slice(-8).map((entry) => (
                  <Chip
                    key={entry.id}
                    size="small"
                    variant="outlined"
                    color={
                      entry.severity === "error"
                        ? "error"
                        : entry.severity === "warning"
                          ? "warning"
                          : entry.severity === "success"
                            ? "success"
                            : "default"
                    }
                    label={entry.text}
                  />
                ))}
              </Stack>
            </>
          ) : null}
        </Stack>
      </CardContent>
    </Card>
  );
}
