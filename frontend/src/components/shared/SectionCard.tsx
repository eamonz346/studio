/**
 * 共享 M3 区块卡片容器组件（统一标题、副标题、状态芯片与右侧操作槽位）。
 *
 * 核心功能与职责：
 * - 为全站 7 个工作台阶段面板提供一致的 Outlined 卡片边框、8dp 间距与标题区布局
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import type { ReactElement, ReactNode } from "react";
import { Box, Card, CardContent, Chip, Stack, Typography } from "@mui/material";

export interface SectionCardProps {
  readonly stepNumber: number;
  readonly title: string;
  readonly subtitle: string;
  readonly action?: ReactNode;
  readonly children: ReactNode;
}

/** Shared Material Design 3 section card used across all pipeline stages. */
export function SectionCard({
  stepNumber,
  title,
  subtitle,
  action,
  children,
}: SectionCardProps): ReactElement {
  return (
    <Card>
      <CardContent sx={{ p: { xs: 2.5, md: 3 } }}>
        <Stack
          direction={{ xs: "column", sm: "row" }}
          justifyContent="space-between"
          alignItems={{ xs: "flex-start", sm: "center" }}
          spacing={2}
          sx={{ mb: 2.5 }}
        >
          <Stack direction="row" spacing={1.5} alignItems="center">
            <Chip label={`阶段 ${stepNumber}`} color="primary" size="small" />
            <Box>
              <Typography variant="h6">{title}</Typography>
              <Typography variant="body2" color="text.secondary">
                {subtitle}
              </Typography>
            </Box>
          </Stack>
          {action ? <Box>{action}</Box> : null}
        </Stack>
        {children}
      </CardContent>
    </Card>
  );
}
