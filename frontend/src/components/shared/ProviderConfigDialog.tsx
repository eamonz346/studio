/**
 * 全站多供应商配置管理与非破坏性冒烟诊断对话框组件。
 *
 * 核心功能与职责：
 * - 分标签页编辑 MiniMax M4、OpenAI Image、MiniMax H3、ComfyUI 与 FireRed 配置并持久化
 * - 支持一键连通性探测、按能力分类的模型下拉选择、密钥显式清空及结构化故障提示
 *
 * 关联功能文档：
 * - features/05-provider-config-and-adapters.md
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import { useState, type ReactElement } from "react";
import ClearIcon from "@mui/icons-material/Clear";
import LockOutlinedIcon from "@mui/icons-material/LockOutlined";
import PlayCircleOutlineIcon from "@mui/icons-material/PlayCircleOutline";
import SettingsIcon from "@mui/icons-material/Settings";
import VerifiedOutlinedIcon from "@mui/icons-material/VerifiedOutlined";
import VisibilityIcon from "@mui/icons-material/Visibility";
import VisibilityOffIcon from "@mui/icons-material/VisibilityOff";
import {
  Alert,
  Autocomplete,
  Button,
  Card,
  CardContent,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  FormControl,
  FormControlLabel,
  Grid,
  IconButton,
  InputAdornment,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  Switch,
  Tab,
  Tabs,
  TextField,
  Tooltip,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import type {
  ComfyUIAuthMode,
  LyricPuncBackend,
  ProviderSmokeTestRequest,
  ProviderSmokeTestResult,
  ProvidersConfigPublicResponse,
  ProvidersConfigUpdateRequest,
  ProvidersStatusResponse,
  SmokeTestMode,
  SmokeTestTarget,
} from "../../types/studio";
import { StatusChip } from "./StatusChip";

export interface ProviderConfigDialogProps {
  readonly open: boolean;
  readonly config: ProvidersConfigPublicResponse | null;
  readonly status: ProvidersStatusResponse | null;
  readonly isLoading: boolean;
  readonly isSaving: boolean;
  readonly errorMessage: string | null;
  readonly successMessage: string | null;
  readonly onClose: () => void;
  readonly onReload: () => void;
  readonly onSave: (payload: ProvidersConfigUpdateRequest) => Promise<void>;
  readonly onSmokeTest: (payload: ProviderSmokeTestRequest) => Promise<ProviderSmokeTestResult>;
}

interface ProviderConfigFormBodyProps {
  readonly config: ProvidersConfigPublicResponse;
  readonly status: ProvidersStatusResponse | null;
  readonly isSaving: boolean;
  readonly errorMessage: string | null;
  readonly successMessage: string | null;
  readonly onClose: () => void;
  readonly onSave: (payload: ProvidersConfigUpdateRequest) => Promise<void>;
  readonly onSmokeTest: (payload: ProviderSmokeTestRequest) => Promise<ProviderSmokeTestResult>;
}

type UiProviderTarget = "llm" | "image" | "comfyui" | "lyric_aligner";

const DEFAULT_MODEL_SUGGESTIONS: Readonly<Record<UiProviderTarget, readonly string[]>> = {
  llm: ["MiniMax-M4", "minimax/minimax-m4"],
  image: ["gpt-image-1", "gpt-image-1.5", "dall-e-3"],
  comfyui: ["wan2.1_t2v_1.3B_bf16.safetensors", "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors"],
  lyric_aligner: ["model_bs_roformer_ep_317_sdr_12.9755.ckpt"],
};

const SAVE_BUTTON_LABELS: Readonly<Record<UiProviderTarget, string>> = {
  llm: "保存 LLM 配置",
  image: "保存图片配置",
  comfyui: "保存 ComfyUI 配置",
  lyric_aligner: "保存 FireRed 配置",
};

const MINIMAX_CN_BASE_URL = "https://api.minimaxi.com/v1";
const MINIMAX_GLOBAL_BASE_URL = "https://api.minimax.io/v1";

type LlmRegionPreset = "cn" | "global" | "custom";

function resolveLlmRegionPreset(baseUrl: string): LlmRegionPreset {
  const clean = baseUrl.trim().replace(/\/+$/, "");
  if (clean === MINIMAX_CN_BASE_URL) {
    return "cn";
  }
  if (clean === MINIMAX_GLOBAL_BASE_URL) {
    return "global";
  }
  return "custom";
}

function ApiKeyInputField(props: {
  readonly label: string;
  readonly value: string;
  readonly clearRequested: boolean;
  readonly apiKeySet: boolean;
  readonly apiKeyMasked: string;
  readonly unsetHelperText?: string;
  readonly onChange: (val: string) => void;
  readonly onToggleClear: () => void;
}): ReactElement {
  const [visible, setVisible] = useState<boolean>(false);

  const helperText = props.clearRequested
    ? "已标记清除：保存后将清空已存 API Key"
    : props.apiKeySet
      ? `已保存 Key（${props.apiKeyMasked}）；留空可直接复用原 Key 进行冒烟测试`
      : (props.unsetHelperText ?? "尚未配置 API Key，请粘贴新 Key");

  return (
    <TextField
      fullWidth
      size="small"
      type={visible ? "text" : "password"}
      label={props.label}
      value={props.value}
      disabled={props.clearRequested}
      onChange={(e) => props.onChange(e.target.value)}
      placeholder={props.apiKeySet ? "留空则使用当前已存 Key" : "输入 API Key"}
      helperText={helperText}
      slotProps={{
        input: {
          endAdornment: (
            <InputAdornment position="end">
              <Tooltip title={visible ? "隐藏明文" : "显示明文"}>
                <IconButton
                  size="small"
                  onClick={() => setVisible((prev) => !prev)}
                  aria-label={`切换${props.label}可见性`}
                >
                  {visible ? <VisibilityOffIcon fontSize="small" /> : <VisibilityIcon fontSize="small" />}
                </IconButton>
              </Tooltip>
              {props.apiKeySet ? (
                <Tooltip title={props.clearRequested ? "取消清除" : "清除已存 Key"}>
                  <IconButton
                    size="small"
                    color={props.clearRequested ? "warning" : "default"}
                    onClick={props.onToggleClear}
                    aria-label={`清除${props.label}`}
                  >
                    <ClearIcon fontSize="small" />
                  </IconButton>
                </Tooltip>
              ) : null}
            </InputAdornment>
          ),
        },
      }}
    />
  );
}

function SmokeResultAlert({
  result,
}: {
  readonly result: ProviderSmokeTestResult;
}): ReactElement {
  return (
    <Alert severity={result.ok ? "success" : "error"}>
      <Stack spacing={1}>
        <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap alignItems="center">
          {!result.ok ? (
            <Chip
              size="small"
              color="error"
              label={result.error_label ?? result.error_type ?? "ERROR"}
            />
          ) : (
            <Chip size="small" color="success" label="冒烟通过" />
          )}
          {!result.ok && result.error_type ? (
            <Chip size="small" variant="outlined" color="error" label={result.error_type} />
          ) : null}
          {result.http_status !== null ? (
            <Chip size="small" variant="outlined" label={`HTTP ${result.http_status}`} />
          ) : null}
          <Chip size="small" variant="outlined" label={`耗时 ${result.latency_ms} ms`} />
          {result.available_models.length > 0 ? (
            <Chip
              size="small"
              variant="outlined"
              color="primary"
              label={`发现 ${result.available_models.length} 个模型`}
            />
          ) : null}
        </Stack>

        <Typography variant="body2">{result.summary}</Typography>

        {!result.ok && result.suggestion ? (
          <Typography variant="caption" color="text.secondary">
            建议排查：{result.suggestion}
          </Typography>
        ) : null}

        {Object.keys(result.details).length > 0 ? (
          <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
            {Object.entries(result.details).map(([k, v]) => (
              <Chip key={k} size="small" variant="outlined" label={`${k}: ${String(v)}`} />
            ))}
          </Stack>
        ) : null}
      </Stack>
    </Alert>
  );
}

function ProviderConfigFormBody({
  config,
  status,
  isSaving,
  errorMessage,
  successMessage,
  onClose,
  onSave,
  onSmokeTest,
}: ProviderConfigFormBodyProps): ReactElement {
  const [activeTab, setActiveTab] = useState<number>(0);
  const [testingKey, setTestingKey] = useState<string | null>(null);
  const [verifiedTargets, setVerifiedTargets] = useState<Record<UiProviderTarget, boolean>>({
    llm: false,
    image: false,
    comfyui: false,
    lyric_aligner: false,
  });
  const [step1Results, setStep1Results] = useState<
    Partial<Record<UiProviderTarget, ProviderSmokeTestResult>>
  >({});
  const [liveResults, setLiveResults] = useState<
    Partial<Record<UiProviderTarget, ProviderSmokeTestResult>>
  >({});

  // LLM (MiniMax M4)
  const [llmBaseUrl, setLlmBaseUrl] = useState<string>(config.llm.base_url);
  const [llmApiKey, setLlmApiKey] = useState<string>("");
  const [llmClearKey, setLlmClearKey] = useState<boolean>(false);
  const [llmModel, setLlmModel] = useState<string>(config.llm.model);
  const [llmReasoningEffort, setLlmReasoningEffort] = useState<string>(
    config.llm.reasoning_effort ?? ""
  );
  const [llmTimeoutS, setLlmTimeoutS] = useState<string>(String(config.llm.timeout_s));

  // Image (OpenAI Image Relay)
  const [imgBaseUrl, setImgBaseUrl] = useState<string>(config.image.base_url);
  const [imgApiKey, setImgApiKey] = useState<string>("");
  const [imgClearKey, setImgClearKey] = useState<boolean>(false);
  const [imgModel, setImgModel] = useState<string>(config.image.model);
  const [imgTimeoutS, setImgTimeoutS] = useState<string>(String(config.image.timeout_s));

  // Video (Remote ComfyUI with Account Login)
  const [comfyBaseUrl, setComfyBaseUrl] = useState<string>(config.comfyui.base_url);
  const [comfyAuthMode, setComfyAuthMode] = useState<ComfyUIAuthMode>(config.comfyui.auth_mode);
  const [comfyUsername, setComfyUsername] = useState<string>(config.comfyui.username);
  const [comfyPassword, setComfyPassword] = useState<string>("");
  const [comfyClearPassword, setComfyClearPassword] = useState<boolean>(false);
  const [comfyLoginPath, setComfyLoginPath] = useState<string>(config.comfyui.login_path);
  const [comfyModel, setComfyModel] = useState<string>(config.comfyui.model);
  const [comfyResolution, setComfyResolution] = useState<string>(
    config.comfyui.default_resolution
  );
  const [comfyFps, setComfyFps] = useState<string>(String(config.comfyui.default_fps));
  const [comfyWorkflowJson, setComfyWorkflowJson] = useState<string>(
    config.comfyui.workflow_template_json
  );
  const [comfyTimeoutS, setComfyTimeoutS] = useState<string>(String(config.comfyui.timeout_s));

  // Audio Separation & Lyric Alignment (Lyric Aligner FireRed v0.2.0)
  const [lyricBaseUrl, setLyricBaseUrl] = useState<string>(config.lyric_aligner.base_url);
  const [lyricApiKey, setLyricApiKey] = useState<string>("");
  const [lyricClearKey, setLyricClearKey] = useState<boolean>(false);
  const [lyricUvrModel, setLyricUvrModel] = useState<string>(config.lyric_aligner.uvr_model);
  const [lyricAsrBackend, setLyricAsrBackend] = useState<string>(config.lyric_aligner.asr_backend);
  const [lyricPuncBackend, setLyricPuncBackend] = useState<LyricPuncBackend>(
    config.lyric_aligner.punc_backend
  );
  const [lyricLanguage, setLyricLanguage] = useState<string>(config.lyric_aligner.language);
  const [lyricDevice, setLyricDevice] = useState<string>(config.lyric_aligner.device);
  const [lyricCorrectWithRef, setLyricCorrectWithRef] = useState<boolean>(
    config.lyric_aligner.correct_with_ref
  );
  const [lyricPollIntervalS, setLyricPollIntervalS] = useState<string>(
    String(config.lyric_aligner.poll_interval_s)
  );
  const [lyricTimeoutS, setLyricTimeoutS] = useState<string>(
    String(config.lyric_aligner.timeout_s)
  );

  const parseTimeout = (raw: string, fallback: number): number => {
    const parsed = Number.parseFloat(raw);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
  };

  const invalidateTargetVerification = (target: UiProviderTarget): void => {
    setVerifiedTargets((prev) => ({ ...prev, [target]: false }));
    setStep1Results((prev) => {
      const next = { ...prev };
      delete next[target];
      return next;
    });
    setLiveResults((prev) => {
      const next = { ...prev };
      delete next[target];
      return next;
    });
  };

  const buildTargetPayload = (
    target: UiProviderTarget,
    includeParameters: boolean
  ): ProvidersConfigUpdateRequest => {
    if (target === "llm") {
      return {
        llm: includeParameters
          ? {
              base_url: llmBaseUrl,
              api_key: llmApiKey.trim() ? llmApiKey.trim() : undefined,
              clear_api_key: llmClearKey,
              model: llmModel,
              reasoning_effort: llmReasoningEffort,
              timeout_s: parseTimeout(llmTimeoutS, config.llm.timeout_s),
            }
          : {
              base_url: llmBaseUrl,
              api_key: llmApiKey.trim() ? llmApiKey.trim() : undefined,
              clear_api_key: llmClearKey,
            },
      };
    }
    if (target === "image") {
      return {
        image: includeParameters
          ? {
              base_url: imgBaseUrl,
              api_key: imgApiKey.trim() ? imgApiKey.trim() : undefined,
              clear_api_key: imgClearKey,
              model: imgModel,
              timeout_s: parseTimeout(imgTimeoutS, config.image.timeout_s),
            }
          : {
              base_url: imgBaseUrl,
              api_key: imgApiKey.trim() ? imgApiKey.trim() : undefined,
              clear_api_key: imgClearKey,
            },
      };
    }
    if (target === "lyric_aligner") {
      return {
        lyric_aligner: includeParameters
          ? {
              base_url: lyricBaseUrl,
              api_key: lyricApiKey.trim() ? lyricApiKey.trim() : undefined,
              clear_api_key: lyricClearKey,
              uvr_model: lyricUvrModel,
              asr_backend: lyricAsrBackend,
              punc_backend: lyricPuncBackend,
              language: lyricLanguage,
              device: lyricDevice,
              correct_with_ref: lyricCorrectWithRef,
              poll_interval_s: Math.min(
                30,
                Math.max(0.2, parseTimeout(lyricPollIntervalS, config.lyric_aligner.poll_interval_s))
              ),
              timeout_s: parseTimeout(lyricTimeoutS, config.lyric_aligner.timeout_s),
            }
          : {
              base_url: lyricBaseUrl,
              api_key: lyricApiKey.trim() ? lyricApiKey.trim() : undefined,
              clear_api_key: lyricClearKey,
            },
      };
    }

    const parsedFps = Number.parseInt(comfyFps, 10);
    return {
      comfyui: includeParameters
        ? {
            base_url: comfyBaseUrl,
            auth_mode: comfyAuthMode,
            username: comfyUsername,
            password: comfyPassword.trim() ? comfyPassword.trim() : undefined,
            clear_password: comfyClearPassword,
            login_path: comfyLoginPath,
            model: comfyModel,
            default_resolution: comfyResolution,
            default_fps: Number.isFinite(parsedFps) && parsedFps > 0 ? parsedFps : config.comfyui.default_fps,
            workflow_template_json: comfyWorkflowJson,
            timeout_s: parseTimeout(comfyTimeoutS, config.comfyui.timeout_s),
          }
        : {
            base_url: comfyBaseUrl,
            auth_mode: comfyAuthMode,
            username: comfyUsername,
            password: comfyPassword.trim() ? comfyPassword.trim() : undefined,
            clear_password: comfyClearPassword,
            login_path: comfyLoginPath,
          },
    };
  };

  const activeTarget: UiProviderTarget =
    activeTab === 0
      ? "llm"
      : activeTab === 1
        ? "image"
        : activeTab === 2
          ? "comfyui"
          : "lyric_aligner";
  const isTargetVerified = verifiedTargets[activeTarget];
  const activeStep1Result = step1Results[activeTarget];
  const activeLiveResult = liveResults[activeTarget];

  const handleRunSmokeTest = (target: UiProviderTarget, mode: SmokeTestMode): void => {
    const key = `${target}:${mode}`;
    setTestingKey(key);
    const includeParams = mode === "live_generate";
    void onSmokeTest({
      target: target as SmokeTestTarget,
      mode,
      override: buildTargetPayload(target, includeParams),
    })
      .then((res) => {
        if (mode === "connectivity") {
          setStep1Results((prev) => ({ ...prev, [target]: res }));
          setVerifiedTargets((prev) => ({ ...prev, [target]: res.ok }));
          if (res.ok && res.available_models.length > 0) {
            if (target === "llm" && !res.available_models.includes(llmModel)) {
              setLlmModel(res.available_models[0] ?? llmModel);
            } else if (target === "image" && !res.available_models.includes(imgModel)) {
              setImgModel(res.available_models[0] ?? imgModel);
            } else if (target === "comfyui" && !res.available_models.includes(comfyModel)) {
              setComfyModel(res.available_models[0] ?? comfyModel);
            }
          }
        } else {
          setLiveResults((prev) => ({ ...prev, [target]: res }));
        }
      })
      .catch((err: unknown) => {
        const fallback: ProviderSmokeTestResult = {
          target: target as SmokeTestTarget,
          mode,
          ok: false,
          latency_ms: 0,
          provider: target,
          model: "-",
          http_status: null,
          error_type: "UNKNOWN_ERROR",
          error_label: "请求异常",
          suggestion: "请确认后端服务运行正常后重试。",
          summary: err instanceof Error ? err.message : "冒烟测试请求失败",
          available_models: [],
          details: {},
        };
        if (mode === "connectivity") {
          setStep1Results((prev) => ({ ...prev, [target]: fallback }));
          setVerifiedTargets((prev) => ({ ...prev, [target]: false }));
        } else {
          setLiveResults((prev) => ({ ...prev, [target]: fallback }));
        }
      })
      .finally(() => {
        setTestingKey(null);
      });
  };

  const handleSaveCurrentTarget = (): void => {
    void onSave(buildTargetPayload(activeTarget, true));
  };

  const buildModelOptions = (target: UiProviderTarget): string[] => {
    const discovered = step1Results[target]?.available_models ?? [];
    const merged = [...discovered, ...DEFAULT_MODEL_SUGGESTIONS[target]];
    return Array.from(new Set(merged.filter((m) => m.trim().length > 0)));
  };

  const clearRequestedForActive =
    activeTarget === "llm"
      ? llmClearKey
      : activeTarget === "image"
        ? imgClearKey
        : activeTarget === "lyric_aligner"
          ? lyricClearKey
          : comfyClearPassword;
  const apiKeySetForActive =
    activeTarget === "comfyui" ? config.comfyui.password_set : config[activeTarget].api_key_set;
  const activeSavedModelLabel =
    activeTarget === "lyric_aligner"
      ? `${config.lyric_aligner.asr_backend} / ${config.lyric_aligner.uvr_model}`
      : config[activeTarget].model;
  const canSaveActive =
    isTargetVerified || (clearRequestedForActive && apiKeySetForActive);

  return (
    <>
      <DialogContent dividers>
        <Stack spacing={2.5}>
          <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
            {status ? (
              <>
                <StatusChip
                  kind={status.llm.configured ? "accepted" : "warn"}
                  label={`LLM: ${status.llm.configured ? "已保存" : "未配置"}`}
                />
                <StatusChip
                  kind={status.image.configured ? "accepted" : "warn"}
                  label={`Image: ${status.image.configured ? "已保存" : "未配置"}`}
                />
                <StatusChip
                  kind={status.comfyui.configured ? "accepted" : "warn"}
                  label={`ComfyUI: ${status.comfyui.configured ? "已保存" : "未配置"}`}
                />
                <StatusChip
                  kind={status.lyric_aligner.configured ? "accepted" : "warn"}
                  label={`FireRed: ${status.lyric_aligner.configured ? "已保存" : "未配置"}`}
                />
              </>
            ) : null}
            <Typography variant="caption" color="text.secondary">
              持久化位置：{config.storage_file}（不入库 Git，保存即热生效）
            </Typography>
          </Stack>

          <Tabs
            value={activeTab}
            onChange={(_e, next: number) => setActiveTab(next)}
            variant="scrollable"
            scrollButtons="auto"
          >
            <Tab label="1. LLM（MiniMax M4）" />
            <Tab label="2. 图片（OpenAI Image）" />
            <Tab label="3. 视频（ComfyUI）" />
            <Tab label="4. 音频对齐（FireRed）" />
          </Tabs>

          {isSaving ? <LinearProgress /> : null}
          {errorMessage ? <Alert severity="error">{errorMessage}</Alert> : null}
          {successMessage ? <Alert severity="success">{successMessage}</Alert> : null}

          {/* STEP 1: Base URL + API Key -> Connectivity Smoke Test */}
          <Card variant="outlined">
            <CardContent>
              <Stack spacing={2}>
                <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1}>
                  <Typography variant="subtitle1">
                    第 1 步：填写 Base URL 与 API Key 并执行冒烟测试
                  </Typography>
                  {isTargetVerified ? (
                    <Chip
                      size="small"
                      color="success"
                      icon={<VerifiedOutlinedIcon />}
                      label="测试已通过 · 已解锁参数"
                    />
                  ) : (
                    <Chip
                      size="small"
                      variant="outlined"
                      icon={<LockOutlinedIcon />}
                      label="待测试解锁"
                    />
                  )}
                </Stack>

                {activeTarget === "llm" ? (
                  <Grid container spacing={2}>
                    <Grid item xs={12} sm={5}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="llm-region-label">MiniMax 区域 / M Plan 节点</InputLabel>
                        <Select
                          labelId="llm-region-label"
                          label="MiniMax 区域 / M Plan 节点"
                          value={resolveLlmRegionPreset(llmBaseUrl)}
                          onChange={(e) => {
                            const region = e.target.value as LlmRegionPreset;
                            if (region === "cn") {
                              setLlmBaseUrl(MINIMAX_CN_BASE_URL);
                              invalidateTargetVerification("llm");
                            } else if (region === "global") {
                              setLlmBaseUrl(MINIMAX_GLOBAL_BASE_URL);
                              invalidateTargetVerification("llm");
                            }
                          }}
                        >
                          <MenuItem value="cn">中国区 M Plan (api.minimaxi.com/v1)</MenuItem>
                          <MenuItem value="global">全球区 M Plan (api.minimax.io/v1)</MenuItem>
                          <MenuItem value="custom">自定义地址 / 第三方中转</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>
                    <Grid item xs={12} sm={7}>
                      <TextField
                        fullWidth
                        size="small"
                        label="Base URL（OpenAI 兼容接口根路径）"
                        value={llmBaseUrl}
                        onChange={(e) => {
                          setLlmBaseUrl(e.target.value);
                          invalidateTargetVerification("llm");
                        }}
                        placeholder="https://api.minimaxi.com/v1 或 https://api.minimax.io/v1"
                        helperText="中国区与全球区 M Plan 账号/Key 互不通用，请核对后选择"
                      />
                    </Grid>
                    <Grid item xs={12}>
                      <ApiKeyInputField
                        label="MiniMax M4 API Key"
                        value={llmApiKey}
                        clearRequested={llmClearKey}
                        apiKeySet={config.llm.api_key_set}
                        apiKeyMasked={config.llm.api_key_masked}
                        onChange={(val) => {
                          setLlmApiKey(val);
                          invalidateTargetVerification("llm");
                        }}
                        onToggleClear={() => {
                          setLlmClearKey((prev) => !prev);
                          setLlmApiKey("");
                          invalidateTargetVerification("llm");
                        }}
                      />
                    </Grid>
                  </Grid>
                ) : null}

                {activeTarget === "image" ? (
                  <Grid container spacing={2}>
                    <Grid item xs={12}>
                      <TextField
                        fullWidth
                        size="small"
                        label="OpenAI Image 中转站 Base URL（含 /v1）"
                        value={imgBaseUrl}
                        onChange={(e) => {
                          setImgBaseUrl(e.target.value);
                          invalidateTargetVerification("image");
                        }}
                        placeholder="https://your-relay.example.com/v1"
                      />
                    </Grid>
                    <Grid item xs={12}>
                      <ApiKeyInputField
                        label="Image 中转站 API Key"
                        value={imgApiKey}
                        clearRequested={imgClearKey}
                        apiKeySet={config.image.api_key_set}
                        apiKeyMasked={config.image.api_key_masked}
                        onChange={(val) => {
                          setImgApiKey(val);
                          invalidateTargetVerification("image");
                        }}
                        onToggleClear={() => {
                          setImgClearKey((prev) => !prev);
                          setImgApiKey("");
                          invalidateTargetVerification("image");
                        }}
                      />
                    </Grid>
                  </Grid>
                ) : null}

                {activeTarget === "lyric_aligner" ? (
                  <Grid container spacing={2}>
                    <Grid item xs={12}>
                      <TextField
                        fullWidth
                        size="small"
                        label="Lyric Aligner FireRed 服务 Base URL（无需加 /v1）"
                        value={lyricBaseUrl}
                        onChange={(e) => {
                          setLyricBaseUrl(e.target.value);
                          invalidateTargetVerification("lyric_aligner");
                        }}
                        placeholder="http://127.0.0.1:8088"
                        helperText="填写部署的 Lyric Aligner FireRed 服务地址（默认端口 8088），支持 BS-Roformer 人声分离与 FireRedASR2 字级歌词对齐"
                      />
                    </Grid>
                    <Grid item xs={12}>
                      <ApiKeyInputField
                        label="API Key（可选，对应服务端 LYRIC_API_KEY）"
                        value={lyricApiKey}
                        clearRequested={lyricClearKey}
                        apiKeySet={config.lyric_aligner.api_key_set}
                        apiKeyMasked={config.lyric_aligner.api_key_masked}
                        unsetHelperText="若服务端未设置 LYRIC_API_KEY（auth_required=false）可留空；点击冒烟测试将自动探测鉴权要求"
                        onChange={(val) => {
                          setLyricApiKey(val);
                          invalidateTargetVerification("lyric_aligner");
                        }}
                        onToggleClear={() => {
                          setLyricClearKey((prev) => !prev);
                          setLyricApiKey("");
                          invalidateTargetVerification("lyric_aligner");
                        }}
                      />
                    </Grid>
                  </Grid>
                ) : null}

                {activeTarget === "comfyui" ? (
                  <Grid container spacing={2}>
                    <Grid item xs={12} sm={8}>
                      <TextField
                        fullWidth
                        size="small"
                        label="远程 ComfyUI 服务地址 (Base URL)"
                        value={comfyBaseUrl}
                        onChange={(e) => {
                          setComfyBaseUrl(e.target.value);
                          invalidateTargetVerification("comfyui");
                        }}
                        placeholder="https://your-comfyui-server.example.com"
                      />
                    </Grid>
                    <Grid item xs={12} sm={4}>
                      <FormControl fullWidth size="small">
                        <InputLabel id="comfy-auth-label">登录鉴权方式</InputLabel>
                        <Select
                          labelId="comfy-auth-label"
                          label="登录鉴权方式"
                          value={comfyAuthMode}
                          onChange={(e: SelectChangeEvent<ComfyUIAuthMode>) => {
                            setComfyAuthMode(e.target.value as ComfyUIAuthMode);
                            invalidateTargetVerification("comfyui");
                          }}
                        >
                          <MenuItem value="auto">auto（自动探测 Basic / /login）</MenuItem>
                          <MenuItem value="basic">basic（HTTP Basic 弹窗/反代）</MenuItem>
                          <MenuItem value="login_form">login_form（/login 登录页面）</MenuItem>
                          <MenuItem value="multi_user">multi_user（Comfy-User 多用户）</MenuItem>
                        </Select>
                      </FormControl>
                    </Grid>
                    <Grid item xs={12} sm={5}>
                      <TextField
                        fullWidth
                        size="small"
                        label="登录账号 (Username)"
                        value={comfyUsername}
                        onChange={(e) => {
                          setComfyUsername(e.target.value);
                          invalidateTargetVerification("comfyui");
                        }}
                        placeholder="输入 ComfyUI 登录用户名"
                      />
                    </Grid>
                    <Grid item xs={12} sm={7}>
                      <ApiKeyInputField
                        label="登录密码 (Password)"
                        value={comfyPassword}
                        clearRequested={comfyClearPassword}
                        apiKeySet={config.comfyui.password_set}
                        apiKeyMasked={config.comfyui.password_masked}
                        onChange={(val) => {
                          setComfyPassword(val);
                          invalidateTargetVerification("comfyui");
                        }}
                        onToggleClear={() => {
                          setComfyClearPassword((prev) => !prev);
                          setComfyPassword("");
                          invalidateTargetVerification("comfyui");
                        }}
                      />
                    </Grid>
                    {comfyAuthMode === "login_form" || comfyAuthMode === "auto" ? (
                      <Grid item xs={12}>
                        <TextField
                          fullWidth
                          size="small"
                          label="登录接口路径 (login_path，仅 login_form / auto 回退时使用)"
                          value={comfyLoginPath}
                          onChange={(e) => {
                            setComfyLoginPath(e.target.value);
                            invalidateTargetVerification("comfyui");
                          }}
                          placeholder="/login"
                        />
                      </Grid>
                    ) : null}
                  </Grid>
                ) : null}

                <Stack direction="row" justifyContent="flex-end" spacing={1}>
                  <Button
                    variant="contained"
                    startIcon={<PlayCircleOutlineIcon />}
                    disabled={isSaving || testingKey !== null}
                    onClick={() => handleRunSmokeTest(activeTarget, "connectivity")}
                  >
                    {testingKey === `${activeTarget}:connectivity` ? "冒烟测试中..." : "开始冒烟测试"}
                  </Button>
                </Stack>

                {testingKey === `${activeTarget}:connectivity` ? <LinearProgress /> : null}
                {activeStep1Result ? <SmokeResultAlert result={activeStep1Result} /> : null}
              </Stack>
            </CardContent>
          </Card>

          {/* STEP 2: Unlocked ONLY after Step 1 smoke test passes */}
          <Card variant="outlined">
            <CardContent>
              <Stack spacing={2}>
                <Typography variant="subtitle1">
                  第 2 步：选择模型与配置参数
                </Typography>

                {!isTargetVerified ? (
                  <Alert severity="info">
                    请先完成第 1 步冒烟测试；测试通过后即可选择可用模型、配置参数并保存。
                    {apiKeySetForActive || config[activeTarget].base_url
                      ? `（当前已保存配置：${activeSavedModelLabel}；修改参数前需先验证连通性）`
                      : ""}
                  </Alert>
                ) : (
                  <Stack spacing={2}>
                    {activeTarget === "llm" ? (
                      <Grid container spacing={2}>
                        <Grid item xs={12} sm={5}>
                          <Autocomplete
                            freeSolo
                            options={buildModelOptions("llm")}
                            value={llmModel}
                            onChange={(_e, nextVal) => {
                              if (typeof nextVal === "string") {
                                setLlmModel(nextVal);
                              }
                            }}
                            onInputChange={(_e, nextInput) => setLlmModel(nextInput)}
                            renderInput={(params) => (
                              <TextField
                                {...params}
                                size="small"
                                label="选择或输入 LLM 模型"
                                placeholder="MiniMax-M4"
                              />
                            )}
                          />
                        </Grid>
                        <Grid item xs={12} sm={4}>
                          <FormControl fullWidth size="small">
                            <InputLabel id="llm-effort-label">推理强度 (reasoning_effort)</InputLabel>
                            <Select
                              labelId="llm-effort-label"
                              label="推理强度 (reasoning_effort)"
                              value={llmReasoningEffort}
                              onChange={(e) => setLlmReasoningEffort(e.target.value)}
                            >
                              <MenuItem value="">默认（不传递）</MenuItem>
                              <MenuItem value="low">low</MenuItem>
                              <MenuItem value="medium">medium</MenuItem>
                              <MenuItem value="high">high</MenuItem>
                              <MenuItem value="xhigh">xhigh</MenuItem>
                              <MenuItem value="max">max</MenuItem>
                            </Select>
                          </FormControl>
                        </Grid>
                        <Grid item xs={12} sm={3}>
                          <TextField
                            fullWidth
                            size="small"
                            type="number"
                            label="超时时间 (秒)"
                            value={llmTimeoutS}
                            onChange={(e) => setLlmTimeoutS(e.target.value)}
                          />
                        </Grid>
                      </Grid>
                    ) : null}

                    {activeTarget === "image" ? (
                      <Grid container spacing={2}>
                        <Grid item xs={12} sm={8}>
                          <Autocomplete
                            freeSolo
                            options={buildModelOptions("image")}
                            value={imgModel}
                            onChange={(_e, nextVal) => {
                              if (typeof nextVal === "string") {
                                setImgModel(nextVal);
                              }
                            }}
                            onInputChange={(_e, nextInput) => setImgModel(nextInput)}
                            renderInput={(params) => (
                              <TextField
                                {...params}
                                size="small"
                                label="选择或输入生图模型"
                                placeholder="gpt-image-1"
                              />
                            )}
                          />
                        </Grid>
                        <Grid item xs={12} sm={4}>
                          <TextField
                            fullWidth
                            size="small"
                            type="number"
                            label="超时时间 (秒)"
                            value={imgTimeoutS}
                            onChange={(e) => setImgTimeoutS(e.target.value)}
                          />
                        </Grid>
                      </Grid>
                    ) : null}

                    {activeTarget === "lyric_aligner" ? (
                      <Grid container spacing={2}>
                        <Grid item xs={12} sm={6}>
                          <Autocomplete
                            freeSolo
                            options={["model_bs_roformer_ep_317_sdr_12.9755.ckpt"]}
                            value={lyricUvrModel}
                            onChange={(_e, nextVal) => {
                              if (typeof nextVal === "string") {
                                setLyricUvrModel(nextVal);
                              }
                            }}
                            onInputChange={(_e, nextInput) => setLyricUvrModel(nextInput)}
                            renderInput={(params) => (
                              <TextField
                                {...params}
                                size="small"
                                label="UVR 人声分离模型 (uvr_model)"
                                placeholder="model_bs_roformer_ep_317_sdr_12.9755.ckpt"
                              />
                            )}
                          />
                        </Grid>
                        <Grid item xs={12} sm={3}>
                          <Autocomplete
                            freeSolo
                            options={["firered2", "firered"]}
                            value={lyricAsrBackend}
                            onChange={(_e, nextVal) => {
                              if (typeof nextVal === "string") {
                                setLyricAsrBackend(nextVal);
                              }
                            }}
                            onInputChange={(_e, nextInput) => setLyricAsrBackend(nextInput)}
                            renderInput={(params) => (
                              <TextField
                                {...params}
                                size="small"
                                label="ASR 识别后端"
                                placeholder="firered2"
                              />
                            )}
                          />
                        </Grid>
                        <Grid item xs={12} sm={3}>
                          <FormControl fullWidth size="small">
                            <InputLabel id="lyric-punc-label">标点切行后端</InputLabel>
                            <Select
                              labelId="lyric-punc-label"
                              label="标点切行后端"
                              value={lyricPuncBackend}
                              onChange={(e: SelectChangeEvent<LyricPuncBackend>) =>
                                setLyricPuncBackend(e.target.value as LyricPuncBackend)
                              }
                            >
                              <MenuItem value="funasr">funasr（推荐）</MenuItem>
                              <MenuItem value="firered">firered</MenuItem>
                              <MenuItem value="none">none（不加标点）</MenuItem>
                            </Select>
                          </FormControl>
                        </Grid>
                        <Grid item xs={6} sm={3}>
                          <FormControl fullWidth size="small">
                            <InputLabel id="lyric-lang-label">识别语种</InputLabel>
                            <Select
                              labelId="lyric-lang-label"
                              label="识别语种"
                              value={lyricLanguage}
                              onChange={(e) => setLyricLanguage(e.target.value)}
                            >
                              <MenuItem value="auto">auto（自动）</MenuItem>
                              <MenuItem value="zh">zh（中文）</MenuItem>
                              <MenuItem value="en">en（英文）</MenuItem>
                              <MenuItem value="ja">ja（日语）</MenuItem>
                              <MenuItem value="ko">ko（韩语）</MenuItem>
                            </Select>
                          </FormControl>
                        </Grid>
                        <Grid item xs={6} sm={3}>
                          <FormControl fullWidth size="small">
                            <InputLabel id="lyric-device-label">推理设备</InputLabel>
                            <Select
                              labelId="lyric-device-label"
                              label="推理设备"
                              value={lyricDevice}
                              onChange={(e) => setLyricDevice(e.target.value)}
                            >
                              <MenuItem value="cuda">cuda（GPU 推荐）</MenuItem>
                              <MenuItem value="cpu">cpu</MenuItem>
                            </Select>
                          </FormControl>
                        </Grid>
                        <Grid item xs={6} sm={3}>
                          <TextField
                            fullWidth
                            size="small"
                            type="number"
                            label="轮询间隔 (秒)"
                            value={lyricPollIntervalS}
                            onChange={(e) => setLyricPollIntervalS(e.target.value)}
                          />
                        </Grid>
                        <Grid item xs={6} sm={3}>
                          <TextField
                            fullWidth
                            size="small"
                            type="number"
                            label="总超时 (秒)"
                            value={lyricTimeoutS}
                            onChange={(e) => setLyricTimeoutS(e.target.value)}
                          />
                        </Grid>
                        <Grid item xs={12}>
                          <FormControlLabel
                            control={
                              <Switch
                                checked={lyricCorrectWithRef}
                                onChange={(e) => setLyricCorrectWithRef(e.target.checked)}
                              />
                            }
                            label="上传参考歌词时启用自动纠错与切行贴合 (correct_with_ref)"
                          />
                        </Grid>
                      </Grid>
                    ) : null}

                    {activeTarget === "comfyui" ? (
                      <Grid container spacing={2}>
                        <Grid item xs={12} sm={5}>
                          <Autocomplete
                            freeSolo
                            options={buildModelOptions("comfyui")}
                            value={comfyModel}
                            onChange={(_e, nextVal) => {
                              if (typeof nextVal === "string") {
                                setComfyModel(nextVal);
                              }
                            }}
                            onInputChange={(_e, nextInput) => setComfyModel(nextInput)}
                            renderInput={(params) => (
                              <TextField
                                {...params}
                                size="small"
                                label="选择或输入 ComfyUI 视频模型文件"
                                placeholder="wan2.1_t2v_1.3B_bf16.safetensors"
                              />
                            )}
                          />
                        </Grid>
                        <Grid item xs={12} sm={3}>
                          <FormControl fullWidth size="small">
                            <InputLabel id="comfy-res-label">默认分辨率</InputLabel>
                            <Select
                              labelId="comfy-res-label"
                              label="默认分辨率"
                              value={comfyResolution}
                              onChange={(e) => setComfyResolution(e.target.value)}
                            >
                              <MenuItem value="480P">480P</MenuItem>
                              <MenuItem value="768P">768P</MenuItem>
                              <MenuItem value="1080P">1080P</MenuItem>
                            </Select>
                          </FormControl>
                        </Grid>
                        <Grid item xs={6} sm={2}>
                          <TextField
                            fullWidth
                            size="small"
                            type="number"
                            label="默认 FPS"
                            value={comfyFps}
                            onChange={(e) => setComfyFps(e.target.value)}
                          />
                        </Grid>
                        <Grid item xs={6} sm={2}>
                          <TextField
                            fullWidth
                            size="small"
                            type="number"
                            label="超时 (秒)"
                            value={comfyTimeoutS}
                            onChange={(e) => setComfyTimeoutS(e.target.value)}
                          />
                        </Grid>
                        <Grid item xs={12}>
                          <TextField
                            fullWidth
                            multiline
                            minRows={6}
                            size="small"
                            label="ComfyUI API 工作流 JSON 模板（支持 {{prompt}} / {{width}} / {{height}} / {{frame_count}} / {{fps}} / {{seed}} / {{first_frame}} / {{model}}）"
                            value={comfyWorkflowJson}
                            onChange={(e) => setComfyWorkflowJson(e.target.value)}
                          />
                        </Grid>
                      </Grid>
                    ) : null}

                    <Divider />

                    <Stack
                      direction={{ xs: "column", sm: "row" }}
                      justifyContent="space-between"
                      alignItems={{ xs: "flex-start", sm: "center" }}
                      spacing={1}
                    >
                      <Typography variant="caption" color="text.secondary">
                        可选：选定模型和参数后，再发起一次真实生成请求验证端到端参数是否兼容。
                      </Typography>
                      <Button
                        size="small"
                        variant="outlined"
                        color="warning"
                        startIcon={<PlayCircleOutlineIcon />}
                        disabled={isSaving || testingKey !== null}
                        onClick={() => handleRunSmokeTest(activeTarget, "live_generate")}
                      >
                        {testingKey === `${activeTarget}:live_generate`
                          ? "实测中..."
                          : activeTarget === "llm"
                            ? "发送测试对话验证所选模型"
                            : activeTarget === "image"
                              ? "真实出图实测（1张图计费）"
                              : activeTarget === "lyric_aligner"
                                ? "发送 2s 测试音频验证全链路（UVR + FireRedASR2）"
                                : "免费校验工作流节点 (/object_info)"}
                      </Button>
                    </Stack>

                    {testingKey === `${activeTarget}:live_generate` ? <LinearProgress /> : null}
                    {activeLiveResult ? <SmokeResultAlert result={activeLiveResult} /> : null}
                  </Stack>
                )}
              </Stack>
            </CardContent>
          </Card>
        </Stack>
      </DialogContent>

      <DialogActions sx={{ px: 3, py: 2 }}>
        <Button onClick={onClose} disabled={isSaving}>
          关闭
        </Button>
        <Button
          variant="contained"
          onClick={handleSaveCurrentTarget}
          disabled={isSaving || testingKey !== null || !canSaveActive}
        >
          {isSaving ? "保存中..." : SAVE_BUTTON_LABELS[activeTarget]}
        </Button>
      </DialogActions>
    </>
  );
}

/** Shared Material Design 3 Dialog with 2-step smoke-test-gated API configuration. */
export function ProviderConfigDialog({
  open,
  config,
  status,
  isLoading,
  isSaving,
  errorMessage,
  successMessage,
  onClose,
  onReload,
  onSave,
  onSmokeTest,
}: ProviderConfigDialogProps): ReactElement {
  return (
    <Dialog
      open={open}
      onClose={isSaving ? undefined : onClose}
      maxWidth="md"
      fullWidth
      aria-labelledby="provider-config-dialog-title"
    >
      <DialogTitle id="provider-config-dialog-title">
        <Stack direction="row" spacing={1} alignItems="center">
          <SettingsIcon color="primary" />
          <Typography variant="h6">AI 模型与第三方中转站 API 配置</Typography>
        </Stack>
      </DialogTitle>

      {open && config ? (
        <ProviderConfigFormBody
          key={open ? `open-${config.storage_file}` : "closed"}
          config={config}
          status={status}
          isSaving={isSaving}
          errorMessage={errorMessage}
          successMessage={successMessage}
          onClose={onClose}
          onSave={onSave}
          onSmokeTest={onSmokeTest}
        />
      ) : open && isLoading ? (
        <>
          <DialogContent dividers>
            <Stack spacing={2}>
              <LinearProgress />
              <Typography variant="body2" color="text.secondary">
                正在读取后端 API 配置...
              </Typography>
            </Stack>
          </DialogContent>
          <DialogActions sx={{ px: 3, py: 2 }}>
            <Button onClick={onClose}>关闭</Button>
          </DialogActions>
        </>
      ) : (
        <>
          <DialogContent dividers>
            <Stack spacing={2}>
              <Alert severity="error">
                {errorMessage || "无法加载模型 API 配置"}
              </Alert>
              <Typography variant="body2" color="text.secondary">
                若后端服务是在更新代码前启动的，请重启后端 uvicorn 服务以加载最新的 /api/providers/config 接口。
              </Typography>
            </Stack>
          </DialogContent>
          <DialogActions sx={{ px: 3, py: 2 }}>
            <Button onClick={onClose}>关闭</Button>
            <Button variant="contained" onClick={onReload}>
              重新加载
            </Button>
          </DialogActions>
        </>
      )}
    </Dialog>
  );
}
