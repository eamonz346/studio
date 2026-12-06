/**
 * 共享语义状态胶囊徽章组件（基于 MUI `Chip`）。
 *
 * 核心功能与职责：
 * - 为生成模式（`Ref2VA`/`FL2VA`/`I2VA`）、任务/队列状态与就绪度提供统一语义配色与图标
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import type { ReactElement } from "react";
import { Chip, type ChipProps } from "@mui/material";

export type StatusKind =
  | "Ref2VA"
  | "FL2VA"
  | "I2VA"
  | "reject"
  | "warn"
  | "accepted"
  | "fast_cut"
  | "medium"
  | "slow"
  | "intro"
  | "verse"
  | "chorus"
  | "bridge"
  | "outro"
  | "short_gap"
  | "interlude"
  | "breath"
  | "vocal"
  | "performance"
  | "imported"
  | "generated"
  | "derived"
  | "submitted"
  | "running"
  | "completed"
  | "failed"
  | "pending"
  | "queued"
  | "waiting_dependency"
  | "polling"
  | "paused"
  | "skipped"
  | "cancelled"
  | "completed_with_errors"
  | "neutral";

export interface StatusChipProps {
  readonly kind: StatusKind | string;
  readonly label?: string;
  readonly size?: ChipProps["size"];
  readonly variant?: ChipProps["variant"];
}

function resolveColor(kind: string): ChipProps["color"] {
  switch (kind) {
    case "Ref2VA":
    case "chorus":
    case "vocal":
    case "performance":
    case "running":
    case "polling":
      return "primary";
    case "FL2VA":
    case "accepted":
    case "verse":
    case "completed":
    case "generated":
      return "success";
    case "I2VA":
    case "medium":
    case "bridge":
    case "imported":
    case "submitted":
      return "secondary";
    case "reject":
    case "fast_cut":
    case "failed":
    case "completed_with_errors":
      return "error";
    case "warn":
    case "short_gap":
    case "pending":
    case "paused":
    case "waiting_dependency":
      return "warning";
    case "slow":
    case "intro":
    case "outro":
    case "interlude":
    case "derived":
    case "queued":
      return "info";
    case "skipped":
    case "cancelled":
    default:
      return "default";
  }
}

/** Shared semantic M3 Chip reused for H3 modes, severities, pacing, and musical sections. */
export function StatusChip({
  kind,
  label,
  size = "small",
  variant = "filled",
}: StatusChipProps): ReactElement {
  return (
    <Chip
      size={size}
      variant={variant}
      color={resolveColor(kind)}
      label={label ?? kind}
    />
  );
}
