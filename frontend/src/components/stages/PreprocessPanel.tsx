/**
 * Stage 1 音频预处理与声学准入校验前端面板组件。
 *
 * 核心功能与职责：
 * - 提供歌曲音频与可选歌词文件选择、粘贴歌词输入与曲目 ID 配置表单
 * - 展示准入检查 `REJECT`/`WARN` 列表、原始探测参数及标准化 CBR MP3 输出指标
 *
 * 关联功能文档：
 * - features/01-audio-preprocess.md
 */

import { useState, type ReactElement } from "react";
import CheckCircleOutlineIcon from "@mui/icons-material/CheckCircleOutline";
import GraphicEqIcon from "@mui/icons-material/GraphicEq";
import {
  Alert,
  Button,
  FormControl,
  FormControlLabel,
  Grid,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  Switch,
  type SelectChangeEvent,
} from "@mui/material";
import type { AudioPlaybackState } from "../../hooks/useAudioPlayback";
import { formatMsToTimestamp } from "../../hooks/useAudioPlayback";
import type { PreprocessResult } from "../../types/audio";
import { AudioTransportBar } from "../shared/AudioTransportBar";
import { FilePickerField } from "../shared/FilePickerField";
import { IssueAlertList } from "../shared/IssueAlertList";
import { MetricCard } from "../shared/MetricCard";
import { SectionCard } from "../shared/SectionCard";
import { StatusChip } from "../shared/StatusChip";

export interface PreprocessPanelProps {
  readonly result: PreprocessResult | null;
  readonly isLoading: boolean;
  readonly errorMessage: string | null;
  readonly playback: AudioPlaybackState;
  readonly onSubmit: (params: {
    readonly file: File;
    readonly bitrateKbps: number;
    readonly allowVideoContainer: boolean;
  }) => Promise<void>;
  readonly onGoNextStage: () => void;
}

/** Stage 1 UI: admission check and standardized CBR MP3 transcoding. */
export function PreprocessPanel({
  result,
  isLoading,
  errorMessage,
  playback,
  onSubmit,
  onGoNextStage,
}: PreprocessPanelProps): ReactElement {
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [bitrateKbps, setBitrateKbps] = useState<number>(192);
  const [allowVideo, setAllowVideo] = useState<boolean>(false);

  const handleBitrateChange = (event: SelectChangeEvent<number>): void => {
    setBitrateKbps(Number(event.target.value));
  };

  const handleSubmit = (): void => {
    if (selectedFile === null) {
      return;
    }
    void onSubmit({
      file: selectedFile,
      bitrateKbps,
      allowVideoContainer: allowVideo,
    });
  };

  return (
    <SectionCard
      stepNumber={1}
      title="音频预处理与准入校验"
      subtitle="独立检查时长（4s~10min）、采样率、码率、静音/爆音规则；不合规直接打回，合规音频统一转为 CBR MP3"
      action={
        result ? (
          <StatusChip
            kind={result.accepted ? "accepted" : "reject"}
            label={result.accepted ? "准入通过 · 已转标准 MP3" : "未通过规则 · 已打回"}
          />
        ) : null
      }
    >
      <Stack spacing={2.5}>
        <FilePickerField
          label="选择歌曲音频文件"
          accept="audio/*,.mp3,.wav,.flac,.m4a,.aac,.ogg"
          selectedFile={selectedFile}
          helperText="支持 MP3 / WAV / FLAC / M4A / OGG；默认拦截视频容器文件、小于 4 秒或静音死轨音频。"
          onFileSelect={setSelectedFile}
        />

        <Grid container spacing={2} alignItems="center">
          <Grid item xs={12} sm={4} md={3}>
            <FormControl fullWidth size="small">
              <InputLabel id="cbr-bitrate-label">目标 CBR 码率</InputLabel>
              <Select
                labelId="cbr-bitrate-label"
                label="目标 CBR 码率"
                value={bitrateKbps}
                onChange={handleBitrateChange}
              >
                <MenuItem value={192}>192 kbps (推荐)</MenuItem>
                <MenuItem value={256}>256 kbps</MenuItem>
                <MenuItem value={320}>320 kbps (高保真)</MenuItem>
              </Select>
            </FormControl>
          </Grid>
          <Grid item xs={12} sm={5} md={5}>
            <FormControlLabel
              control={
                <Switch
                  checked={allowVideo}
                  onChange={(_e, checked) => setAllowVideo(checked)}
                />
              }
              label="允许从视频容器抽取音轨（关闭时误传 MP4 直接打回）"
            />
          </Grid>
          <Grid item xs={12} sm={3} md={4}>
            <Stack direction="row" justifyContent={{ xs: "flex-start", sm: "flex-end" }}>
              <Button
                variant="contained"
                startIcon={<GraphicEqIcon />}
                disabled={selectedFile === null || isLoading}
                onClick={handleSubmit}
              >
                {isLoading ? "校验转码中..." : "执行校验与转 MP3"}
              </Button>
            </Stack>
          </Grid>
        </Grid>

        {isLoading ? <LinearProgress /> : null}
        {errorMessage ? <Alert severity="error">{errorMessage}</Alert> : null}
        {result ? <IssueAlertList issues={result.issues} /> : null}

        {result?.accepted && result.audio ? (
          <Stack spacing={2}>
            <Grid container spacing={2}>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="Track ID"
                  value={result.audio.track_id}
                  helperText={`编码延迟 ${result.audio.encoder_delay_ms} ms`}
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="标准时长"
                  value={formatMsToTimestamp(result.audio.duration_ms)}
                  helperText={`${result.audio.duration_ms} ms`}
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="音频规格"
                  value={`${result.audio.sample_rate_hz} Hz`}
                  helperText={`${result.audio.channels} 声道 · ${result.audio.bitrate_kbps}k CBR`}
                />
              </Grid>
              <Grid item xs={6} sm={3}>
                <MetricCard
                  label="原始响度 / 静音"
                  value={
                    result.probe?.integrated_lufs !== null &&
                    result.probe?.integrated_lufs !== undefined
                      ? `${result.probe.integrated_lufs.toFixed(1)} LUFS`
                      : "—"
                  }
                  helperText={
                    result.probe?.silence_ratio !== null &&
                    result.probe?.silence_ratio !== undefined
                      ? `静音占比 ${(result.probe.silence_ratio * 100).toFixed(1)}%`
                      : undefined
                  }
                />
              </Grid>
            </Grid>

            <AudioTransportBar
              trackId={result.audio.track_id}
              totalDurationMs={result.audio.duration_ms}
              playback={playback}
            />

            <Stack direction="row" justifyContent="flex-end">
              <Button
                variant="contained"
                color="secondary"
                endIcon={<CheckCircleOutlineIcon />}
                onClick={onGoNextStage}
              >
                进入阶段 2：提取时间戳
              </Button>
            </Stack>
          </Stack>
        ) : null}
      </Stack>
    </SectionCard>
  );
}
