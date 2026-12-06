/**
 * 共享音频播放控制条组件（MUI Paper + Slider + 原曲/人声/伴奏源切换）。
 *
 * 核心功能与职责：
 * - 展示当前播放/总时长、拖动 Seek 进度条及播放/暂停/停止控制按钮
 * - 支持在标准原曲与 Stage 2 分离人声/伴奏间一键切换试听源
 *
 * 关联功能文档：
 * - features/02-timeline-and-lyric-alignment.md
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import type { ReactElement } from "react";
import PauseIcon from "@mui/icons-material/Pause";
import PlayArrowIcon from "@mui/icons-material/PlayArrow";
import StopIcon from "@mui/icons-material/Stop";
import { IconButton, Paper, Slider, Stack, Tooltip, Typography } from "@mui/material";
import { formatMsToTimestamp, type AudioPlaybackState } from "../../hooks/useAudioPlayback";

export interface AudioTransportBarProps {
  readonly trackId: string;
  readonly totalDurationMs: number;
  readonly playback: AudioPlaybackState;
}

/** Shared MUI audio transport bar synced with the standardized CBR MP3. */
export function AudioTransportBar({
  trackId,
  totalDurationMs,
  playback,
}: AudioTransportBarProps): ReactElement {
  const effectiveMaxMs = Math.max(1, playback.durationMs || totalDurationMs);

  const handleSeek = (_event: Event, value: number | number[]): void => {
    const nextMs = Array.isArray(value) ? (value[0] ?? 0) : value;
    playback.seekToMs(nextMs);
  };

  return (
    <Paper variant="outlined" sx={{ px: 2, py: 1.25, bgcolor: "background.default" }}>
      <Stack direction="row" spacing={1.5} alignItems="center">
        <Tooltip title={playback.isPlaying ? "暂停" : "播放"}>
          <IconButton color="primary" onClick={playback.togglePlay} aria-label="播放或暂停">
            {playback.isPlaying ? <PauseIcon /> : <PlayArrowIcon />}
          </IconButton>
        </Tooltip>
        <Tooltip title="停止归零">
          <IconButton onClick={playback.stop} aria-label="停止">
            <StopIcon />
          </IconButton>
        </Tooltip>
        <Typography variant="caption" color="text.secondary" sx={{ minWidth: 96 }}>
          {formatMsToTimestamp(playback.currentTimeMs)} / {formatMsToTimestamp(effectiveMaxMs)}
        </Typography>
        <Slider
          size="small"
          min={0}
          max={effectiveMaxMs}
          value={Math.min(playback.currentTimeMs, effectiveMaxMs)}
          onChange={handleSeek}
          aria-label={`音频进度 ${trackId}`}
        />
      </Stack>
    </Paper>
  );
}
