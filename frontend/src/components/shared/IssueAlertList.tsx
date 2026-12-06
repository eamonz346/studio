/**
 * 共享音频/校验问题警告列表组件（基于 MUI `Alert`）。
 *
 * 核心功能与职责：
 * - 按 `reject` / `warn` 严重程度渲染结构化错误码、实测值/阈值及修复建议
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import type { ReactElement } from "react";
import { Alert, AlertTitle, Stack, Typography } from "@mui/material";
import type { ValidationIssue } from "../../types/audio";

export interface IssueAlertListProps {
  readonly issues: readonly ValidationIssue[];
}

/** Shared diagnostic alert stack displaying Stage 1 rejections and warnings. */
export function IssueAlertList({ issues }: IssueAlertListProps): ReactElement | null {
  if (issues.length === 0) {
    return null;
  }

  return (
    <Stack spacing={1.5}>
      {issues.map((issue, idx) => (
        <Alert
          key={`${issue.code}-${idx}`}
          severity={issue.severity === "reject" ? "error" : "warning"}
          variant="outlined"
        >
          <AlertTitle>
            {issue.severity === "reject" ? "准入打回" : "质量提示"} · {issue.code}
          </AlertTitle>
          <Typography variant="body2">{issue.message}</Typography>
          <Typography variant="caption" color="text.secondary" sx={{ display: "block", mt: 0.5 }}>
            建议：{issue.suggestion}
            {issue.actual && issue.limit ? `（实测 ${issue.actual}，要求 ${issue.limit}）` : ""}
          </Typography>
        </Alert>
      ))}
    </Stack>
  );
}
