/**
 * 共享核心数值指标卡片组件（遵循 Material Design 3 排版层级）。
 *
 * 核心功能与职责：
 * - 在各阶段面板顶部统一展示时长、BPM、总帧数、尾帧裁剪等单值摘要指标
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import type { ReactElement } from "react";
import { Paper, Stack, Typography } from "@mui/material";

export interface MetricCardProps {
  readonly label: string;
  readonly value: string;
  readonly helperText?: string;
}

/** Shared M3 tonal metric tile reused across Preprocess, Timeline, and Storyboard panels. */
export function MetricCard({
  label,
  value,
  helperText,
}: MetricCardProps): ReactElement {
  return (
    <Paper
      variant="outlined"
      sx={{
        p: 1.75,
        bgcolor: "background.default",
        height: "100%",
      }}
    >
      <Stack spacing={0.5}>
        <Typography variant="caption" color="text.secondary" fontWeight={600}>
          {label}
        </Typography>
        <Typography variant="h6" color="text.primary">
          {value}
        </Typography>
        {helperText ? (
          <Typography variant="caption" color="text.secondary">
            {helperText}
          </Typography>
        ) : null}
      </Stack>
    </Paper>
  );
}
