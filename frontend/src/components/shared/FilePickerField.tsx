/**
 * 共享合规 MUI 文件选择器封装组件（替代原生文件输入框）。
 *
 * 核心功能与职责：
 * - 使用 MUI `Button` + 隐藏 `<input type="file">` 触发器与只读状态展示选中文件名及大小
 * - 统一各上传面板的选文件交互、格式过滤 (`accept`) 与清空能力
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import type { ChangeEvent, ReactElement } from "react";
import UploadFileIcon from "@mui/icons-material/UploadFile";
import { Box, Button, Chip, Stack, Typography } from "@mui/material";

export interface FilePickerFieldProps {
  readonly label: string;
  readonly accept: string;
  readonly selectedFile: File | null;
  readonly helperText?: string;
  readonly onFileSelect: (file: File | null) => void;
}

/** Single shared MUI file picker reused for both audio and lyrics uploads. */
export function FilePickerField({
  label,
  accept,
  selectedFile,
  helperText,
  onFileSelect,
}: FilePickerFieldProps): ReactElement {
  const handleChange = (event: ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0] ?? null;
    onFileSelect(file);
  };

  return (
    <Stack spacing={1}>
      <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
        <Button
          component="label"
          variant="outlined"
          startIcon={<UploadFileIcon />}
        >
          {label}
          <Box
            component="input"
            type="file"
            accept={accept}
            onChange={handleChange}
            sx={{ display: "none" }}
          />
        </Button>
        {selectedFile ? (
          <Chip
            label={`${selectedFile.name} (${(selectedFile.size / 1024).toFixed(1)} KB)`}
            onDelete={() => onFileSelect(null)}
            color="primary"
            variant="outlined"
          />
        ) : (
          <Typography variant="body2" color="text.secondary">
            尚未选择文件
          </Typography>
        )}
      </Stack>
      {helperText ? (
        <Typography variant="caption" color="text.secondary">
          {helperText}
        </Typography>
      ) : null}
    </Stack>
  );
}
