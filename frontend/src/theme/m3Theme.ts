/**
 * Google Material Design 3 浅色 tonal MUI 主题与全局设计 Token 定义。
 *
 * 核心功能与职责：
 * - 定义 Primary/Secondary/Error/Warning/Success 语义色板、Surface 背景与 16dp 圆角
 * - 统一 Typography 字体栈及 MuiCard/MuiButton/MuiChip 等组件级主题覆写
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import { createTheme } from "@mui/material/styles";

/** Material Design 3 inspired light tonal theme for Studio MV Workbench. */
export const m3Theme = createTheme({
  palette: {
    mode: "light",
    primary: {
      main: "#4F46E5",
      light: "#818CF8",
      dark: "#3730A3",
      contrastText: "#FFFFFF",
    },
    secondary: {
      main: "#0D9488",
      light: "#2DD4BF",
      dark: "#115E59",
      contrastText: "#FFFFFF",
    },
    error: {
      main: "#BA1A1A",
      light: "#FFDAD6",
      dark: "#93000A",
      contrastText: "#FFFFFF",
    },
    warning: {
      main: "#B45309",
      light: "#FEF3C7",
      dark: "#78350F",
      contrastText: "#FFFFFF",
    },
    success: {
      main: "#15803D",
      light: "#DCFCE7",
      dark: "#14532D",
      contrastText: "#FFFFFF",
    },
    background: {
      default: "#F6F7FB",
      paper: "#FFFFFF",
    },
    text: {
      primary: "#1B1B1F",
      secondary: "#46464F",
    },
    divider: "#E2E2EC",
  },
  shape: {
    borderRadius: 16,
  },
  typography: {
    fontFamily: [
      "Inter",
      "-apple-system",
      "BlinkMacSystemFont",
      '"Segoe UI"',
      '"PingFang SC"',
      '"Microsoft YaHei"',
      "sans-serif",
    ].join(","),
    h5: {
      fontWeight: 700,
      letterSpacing: "-0.01em",
    },
    h6: {
      fontWeight: 600,
    },
    subtitle1: {
      fontWeight: 600,
    },
    button: {
      textTransform: "none",
      fontWeight: 600,
    },
  },
  components: {
    MuiCard: {
      defaultProps: {
        variant: "outlined",
      },
      styleOverrides: {
        root: ({ theme }) => ({
          borderColor: theme.palette.divider,
          backgroundImage: "none",
          boxShadow: "0 1px 3px rgba(15, 23, 42, 0.04)",
        }),
      },
    },
    MuiButton: {
      styleOverrides: {
        root: {
          borderRadius: 24,
          paddingLeft: 20,
          paddingRight: 20,
        },
      },
    },
    MuiChip: {
      styleOverrides: {
        root: {
          borderRadius: 8,
          fontWeight: 600,
        },
      },
    },
    MuiTableCell: {
      styleOverrides: {
        head: ({ theme }) => ({
          fontWeight: 700,
          backgroundColor: theme.palette.background.default,
        }),
      },
    },
  },
});
