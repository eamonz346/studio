"""远程 ComfyUI 视频生成供应商适配器（支持多鉴权模式与节点模板注入）。

核心功能与职责：
- 支持 `auto`/`basic`/`login_form`/`multi_user` 登录鉴权、媒体上传与工作流提交轮询
- 实现占位符变量渲染、空媒体 `LoadImage`/`LoadAudio` 节点自动剪枝与视频产物提取

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

from contextlib import closing
import json
import random
import re
import uuid
from urllib.parse import urlencode

import httpx

from studio.config import ComfyUIProviderConfig
from studio.providers.base import (
    ProviderConfigError,
    ProviderError,
    ProviderValidationError,
    VideoGenerationRequest,
    VideoMediaInput,
    VideoTaskStatus,
    VideoTaskSubmission,
)

_RESOLUTION_DIMENSIONS: dict[str, dict[str, tuple[int, int]]] = {
    "480P": {
        "16:9": (832, 480),
        "9:16": (480, 832),
        "1:1": (512, 512),
        "4:3": (640, 480),
        "3:4": (480, 640),
        "21:9": (896, 384),
        "adaptive": (832, 480),
    },
    "768P": {
        "16:9": (1344, 768),
        "9:16": (768, 1344),
        "1:1": (768, 768),
        "4:3": (1024, 768),
        "3:4": (768, 1024),
        "21:9": (1344, 576),
        "adaptive": (1344, 768),
    },
    "1080P": {
        "16:9": (1920, 1088),
        "9:16": (1088, 1920),
        "1:1": (1024, 1024),
        "4:3": (1440, 1088),
        "3:4": (1088, 1440),
        "21:9": (1920, 832),
        "adaptive": (1920, 1088),
    },
}

_EXACT_PLACEHOLDER_RE = re.compile(r"^\{\{([A-Za-z0-9_]+)\}\}$")
_INLINE_PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z0-9_]+)\}\}")


def resolve_comfyui_dimensions(resolution: str, aspect_ratio: str) -> tuple[int, int]:
    """Map resolution + aspect ratio into multiples-of-16 pixel dimensions for ComfyUI."""
    res_map = _RESOLUTION_DIMENSIONS.get(resolution.upper(), _RESOLUTION_DIMENSIONS["480P"])
    return res_map.get(aspect_ratio, res_map["16:9"])


def compute_h3_frame_count(duration_s: int, fps: int = 24) -> int:
    """Snap duration to MiniMax H3's 17n + 5 frame grid (e.g. 5s->124, 8s->192, 10s->243, 15s->362)."""
    raw = max(5, round(duration_s * fps))
    return raw + (5 - (raw % 17)) % 17


def _is_node_ref(value: object) -> str | None:
    if (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], str)
        and isinstance(value[1], int)
    ):
        return value[0]
    return None


def _prune_empty_media_nodes(workflow: dict[str, object]) -> dict[str, object]:
    """Drop empty LoadImage/LoadAudio loaders, pass-through scalers, and dangling optional links."""
    removed: set[str] = set()
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        cls = node.get("class_type")
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        if cls == "LoadImage" and str(inputs.get("image") or "").strip() == "":
            removed.add(node_id)
        elif cls == "LoadAudio" and str(inputs.get("audio") or "").strip() == "":
            removed.add(node_id)

    if not removed:
        return workflow

    # Propagate through single-image preprocessing nodes whose primary image input was removed.
    changed = True
    while changed:
        changed = False
        for node_id, node in workflow.items():
            if node_id in removed or not isinstance(node, dict):
                continue
            cls = node.get("class_type")
            inputs = node.get("inputs")
            if cls in ("ImageScaleToTotalPixels", "GetImageSize") and isinstance(inputs, dict):
                src = _is_node_ref(inputs.get("image"))
                if src is not None and src in removed:
                    removed.add(node_id)
                    changed = True

    cleaned: dict[str, object] = {}
    for node_id, node in workflow.items():
        if node_id in removed:
            continue
        if isinstance(node, dict) and isinstance(node.get("inputs"), dict):
            new_inputs = {
                k: v
                for k, v in node["inputs"].items()
                if (_is_node_ref(v) not in removed)
            }
            cleaned[node_id] = {**node, "inputs": new_inputs}
        else:
            cleaned[node_id] = node
    return cleaned


def _substitute_node_value(value: object, variables: dict[str, object]) -> object:
    if isinstance(value, dict):
        return {k: _substitute_node_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_node_value(item, variables) for item in value]
    if isinstance(value, str):
        exact = _EXACT_PLACEHOLDER_RE.match(value.strip())
        if exact is not None:
            key = exact.group(1)
            if key in variables and variables[key] is not None:
                return variables[key]
        return _INLINE_PLACEHOLDER_RE.sub(
            lambda m: str(variables[m.group(1)])
            if m.group(1) in variables and variables[m.group(1)] is not None
            else m.group(0),
            value,
        )
    return value


def render_comfyui_workflow(
    template_json: str,
    variables: dict[str, object],
) -> dict[str, object]:
    """Parse ComfyUI API workflow JSON and substitute typed placeholder values."""
    try:
        parsed = json.loads(template_json)
    except ValueError as exc:
        raise ProviderValidationError(f"ComfyUI 工作流模板不是合法 JSON: {exc}") from exc
    if not isinstance(parsed, dict) or not parsed:
        raise ProviderValidationError("ComfyUI 工作流模板必须是非空 JSON 对象。")
    rendered = _substitute_node_value(parsed, variables)
    assert isinstance(rendered, dict)
    return _prune_empty_media_nodes(rendered)


def _redact_password(text: str, password: str) -> str:
    clean = password.strip()
    if not clean:
        return text
    return text.replace(clean, "***REDACTED***")


def _perform_login_form(
    client: httpx.Client,
    config: ComfyUIProviderConfig,
) -> httpx.Response:
    base = config.base_url.rstrip("/")
    login_path = "/" + config.login_path.lstrip("/")
    login_url = f"{base}{login_path}"

    # Try standard HTML form POST first (used by ComfyUI-Login & reverse proxy login endpoints)
    resp = client.post(
        login_url,
        data={"username": config.username, "password": config.password},
        follow_redirects=False,
    )
    if resp.status_code in (400, 415, 422):
        # Retry with JSON payload (used by some ComfyUI auth wrappers / ComfyUI-Auth)
        resp = client.post(
            login_url,
            json={"username": config.username, "password": config.password},
            follow_redirects=False,
        )

    if resp.status_code in (401, 403):
        raise ProviderError("ComfyUI 登录失败 (HTTP 401/403)：账号或密码错误。")
    if resp.status_code >= 400 and resp.status_code not in (301, 302, 303, 307, 308):
        snippet = _redact_password(resp.text[:240], config.password)
        raise ProviderError(f"ComfyUI 登录端点返回 HTTP {resp.status_code}: {snippet}")

    # Extract optional bearer token if JSON login returned one
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        token = body.get("token") or body.get("access_token")
        if not token and isinstance(body.get("data"), dict):
            token = body["data"].get("token") or body["data"].get("access_token")
        if token:
            client.headers["Authorization"] = f"Bearer {token}"

    # Also keep Comfy-User header in case multi-user isolation is active alongside login
    if config.username.strip():
        client.headers["Comfy-User"] = config.username.strip()

    return resp


def _is_login_redirect_or_html(resp: httpx.Response) -> bool:
    if resp.status_code in (301, 302, 303, 307, 308):
        loc = (resp.headers.get("location") or "").lower()
        return "login" in loc or "auth" in loc or bool(loc)
    content_type = (resp.headers.get("content-type") or "").lower()
    if resp.status_code == 200 and "text/html" in content_type:
        return True
    if resp.status_code == 200 and resp.text.lstrip().startswith("<"):
        return True
    return False


def create_authenticated_comfyui_client(
    config: ComfyUIProviderConfig,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout_s: float | None = None,
) -> tuple[httpx.Client, str]:
    """Create an httpx.Client authenticated against the remote ComfyUI server."""
    resolved_timeout = timeout_s if timeout_s is not None else config.timeout_s
    mode = config.auth_mode

    if mode == "basic":
        client = httpx.Client(
            timeout=resolved_timeout,
            transport=transport,
            auth=httpx.BasicAuth(config.username, config.password),
        )
        return client, "basic"

    if mode == "multi_user":
        headers = {"Comfy-User": config.username.strip()} if config.username.strip() else {}
        auth = (
            httpx.BasicAuth(config.username, config.password)
            if config.username.strip() and config.password.strip()
            else None
        )
        client = httpx.Client(
            timeout=resolved_timeout,
            transport=transport,
            headers=headers,
            auth=auth,
        )
        return client, "multi_user"

    if mode == "login_form":
        client = httpx.Client(timeout=resolved_timeout, transport=transport)
        try:
            _perform_login_form(client, config)
        except Exception:
            client.close()
            raise
        return client, "login_form"

    # mode == "auto": try BasicAuth + Comfy-User first, fall back to /login if 401/403/redirect/HTML
    base = config.base_url.rstrip("/")
    headers = {"Comfy-User": config.username.strip()} if config.username.strip() else {}
    client = httpx.Client(
        timeout=resolved_timeout,
        transport=transport,
        headers=headers,
        auth=httpx.BasicAuth(config.username, config.password),
    )
    try:
        probe = client.get(f"{base}/system_stats", follow_redirects=False)
        if probe.status_code == 200 and not _is_login_redirect_or_html(probe):
            return client, "basic"

        if probe.status_code in (401, 403) or _is_login_redirect_or_html(probe):
            # Clear Basic auth header before form login so cookies/token can take over cleanly
            client.auth = None
            _perform_login_form(client, config)
            return client, "login_form"

        return client, "basic"
    except Exception:
        client.close()
        raise


class ComfyUIVideoProvider:
    """VideoProvider adapter targeting a remote password-protected ComfyUI server."""

    provider_name = "comfyui"

    def __init__(
        self,
        config: ComfyUIProviderConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.model_name = config.model or "ComfyUI-Workflow"
        self._transport = transport

    def _ensure_configured(self) -> None:
        if not self.config.is_configured:
            raise ProviderConfigError(
                "ComfyUI 远程视频服务尚未配置完整：请填写 Base URL、登录账号与密码。"
            )

    def _upload_image_if_needed(
        self,
        client: httpx.Client,
        media: VideoMediaInput,
    ) -> str:
        if not media.file_path.exists():
            raise ProviderValidationError(f"上传到 ComfyUI 的素材文件不存在: {media.file_path.name}")
        base = self.config.base_url.rstrip("/")
        resp = client.post(
            f"{base}/upload/image",
            files={"image": (media.file_path.name, media.file_path.read_bytes(), media.mime_type)},
            data={"overwrite": "true"},
        )
        if resp.status_code >= 400:
            snippet = _redact_password(resp.text[:240], self.config.password)
            raise ProviderError(f"ComfyUI 上传参考图失败 HTTP {resp.status_code}: {snippet}")
        try:
            body = resp.json()
            name = body.get("name") if isinstance(body, dict) else None
            if name:
                return str(name)
        except ValueError:
            pass
        return media.file_path.name

    def submit_video(self, request: VideoGenerationRequest) -> VideoTaskSubmission:
        self._ensure_configured()
        resolution = request.resolution or self.config.default_resolution
        width, height = resolve_comfyui_dimensions(resolution, request.aspect_ratio)
        fps = self.config.default_fps
        frame_count = max(1, request.duration_s * fps)
        seed = request.seed if request.seed is not None else random.randint(1, 2_147_483_647)

        first_frame_name = ""
        last_frame_name = ""
        ref_image_names: list[str] = []

        try:
            client, auth_used = create_authenticated_comfyui_client(
                self.config, transport=self._transport
            )
            with closing(client):
                for item in request.media_inputs:
                    if item.role in ("first_frame", "last_frame", "reference_image"):
                        uploaded = self._upload_image_if_needed(client, item)
                        if item.role == "first_frame" and not first_frame_name:
                            first_frame_name = uploaded
                        elif item.role == "last_frame" and not last_frame_name:
                            last_frame_name = uploaded
                        else:
                            ref_image_names.append(uploaded)

                if not first_frame_name and ref_image_names:
                    first_frame_name = ref_image_names[0]

                workflow = render_comfyui_workflow(
                    self.config.workflow_template_json,
                    {
                        "prompt": request.prompt,
                        "duration_s": request.duration_s,
                        "fps": fps,
                        "frame_count": frame_count,
                        "h3_frame_count": compute_h3_frame_count(request.duration_s, fps),
                        "width": width,
                        "height": height,
                        "seed": seed,
                        "model": self.config.model or "",
                        "first_frame": first_frame_name,
                        "last_frame": last_frame_name,
                    },
                )

                client_id = f"studio_{uuid.uuid4().hex[:12]}"
                base = self.config.base_url.rstrip("/")
                prompt_payload = {"prompt": workflow, "client_id": client_id}
                resp = client.post(f"{base}/prompt", json=prompt_payload)

                if resp.status_code in (401, 403):
                    raise ProviderError("ComfyUI 鉴权失败 (HTTP 401/403)：请核对账号与密码。")
                if resp.status_code >= 400:
                    snippet = _redact_password(resp.text[:300], self.config.password)
                    raise ProviderError(f"ComfyUI 提交任务失败 HTTP {resp.status_code}: {snippet}")

                try:
                    body = resp.json()
                except ValueError as exc:
                    raise ProviderError("ComfyUI /prompt 返回了非 JSON 响应。") from exc

                prompt_id = body.get("prompt_id") if isinstance(body, dict) else None
                if not prompt_id:
                    raise ProviderError("ComfyUI /prompt 响应缺少 prompt_id。")

                return VideoTaskSubmission(
                    provider=self.provider_name,
                    model=self.model_name,
                    remote_task_id=str(prompt_id),
                    status="submitted",
                    raw_request={
                        "client_id": client_id,
                        "auth_strategy": auth_used,
                        "duration_s": request.duration_s,
                        "frame_count": frame_count,
                        "width": width,
                        "height": height,
                    },
                    raw_response=body if isinstance(body, dict) else {},
                )
        except httpx.HTTPError as exc:
            raise ProviderError(
                _redact_password(f"ComfyUI 请求网络异常: {exc}", self.config.password)
            ) from exc

    def _extract_output_video_url(self, history_entry: dict[str, object]) -> str | None:
        outputs = history_entry.get("outputs")
        if not isinstance(outputs, dict):
            return None
        base = self.config.base_url.rstrip("/")
        video_exts = (".mp4", ".webm", ".mov", ".mkv", ".gif")
        for node_out in outputs.values():
            if not isinstance(node_out, dict):
                continue
            is_animated = bool(node_out.get("animated"))
            # VHS_VideoCombine outputs MP4 under "gifs"/"videos"; built-in SaveVideo uses "images"
            for key in ("videos", "gifs", "images"):
                items = node_out.get(key)
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict) or not item.get("filename"):
                        continue
                    filename = str(item["filename"])
                    metadata = item.get("metadata")
                    is_video_meta = (
                        isinstance(metadata, dict) and metadata.get("kind") == "video"
                    )
                    if key == "images" and not (
                        filename.lower().endswith(video_exts) or is_video_meta or is_animated
                    ):
                        continue
                    query = urlencode(
                        {
                            "filename": filename,
                            "subfolder": str(item.get("subfolder") or ""),
                            "type": str(item.get("type") or "output"),
                        }
                    )
                    return f"{base}/view?{query}"
        return None

    def query_video_task(self, remote_task_id: str) -> VideoTaskStatus:
        self._ensure_configured()
        base = self.config.base_url.rstrip("/")
        try:
            client, _auth = create_authenticated_comfyui_client(
                self.config, transport=self._transport
            )
            with closing(client):
                hist_resp = client.get(f"{base}/history/{remote_task_id}")
                if hist_resp.status_code in (401, 403):
                    raise ProviderError("ComfyUI 查询鉴权失败 (HTTP 401/403)。")
                if hist_resp.status_code >= 400:
                    snippet = _redact_password(hist_resp.text[:240], self.config.password)
                    raise ProviderError(
                        f"ComfyUI 查询 /history HTTP {hist_resp.status_code}: {snippet}"
                    )

                hist_body = hist_resp.json()
                entry = (
                    hist_body.get(remote_task_id)
                    if isinstance(hist_body, dict)
                    else None
                )
                if isinstance(entry, dict):
                    status_obj = entry.get("status")
                    status_str = (
                        str(status_obj.get("status_str") or "")
                        if isinstance(status_obj, dict)
                        else ""
                    ).lower()
                    if status_str == "error":
                        return VideoTaskStatus(
                            remote_task_id=remote_task_id,
                            status="failed",
                            error_message="ComfyUI 工作流执行失败，请检查节点参数与模型文件。",
                            raw_response=entry,
                        )
                    video_url = self._extract_output_video_url(entry)
                    if video_url:
                        return VideoTaskStatus(
                            remote_task_id=remote_task_id,
                            status="completed",
                            video_url=video_url,
                            raw_response=entry,
                        )
                    if status_obj and isinstance(status_obj, dict) and status_obj.get("completed"):
                        return VideoTaskStatus(
                            remote_task_id=remote_task_id,
                            status="failed",
                            error_message="ComfyUI 任务已结束，但输出节点未产出视频文件 (videos/gifs)。",
                            raw_response=entry,
                        )

                # Not yet in history: inspect /queue
                queue_resp = client.get(f"{base}/queue")
                if queue_resp.status_code == 200:
                    q_body = queue_resp.json()
                    if isinstance(q_body, dict):
                        for item in q_body.get("queue_running") or []:
                            if isinstance(item, list) and len(item) > 1 and str(item[1]) == remote_task_id:
                                return VideoTaskStatus(
                                    remote_task_id=remote_task_id,
                                    status="running",
                                    raw_response={"queue": "running"},
                                )
                        return VideoTaskStatus(
                            remote_task_id=remote_task_id,
                            status="submitted",
                            raw_response={"queue": "pending"},
                        )

                return VideoTaskStatus(
                    remote_task_id=remote_task_id,
                    status="running",
                    raw_response={},
                )
        except httpx.HTTPError as exc:
            raise ProviderError(
                _redact_password(f"ComfyUI 查询状态网络异常: {exc}", self.config.password)
            ) from exc

    def download_video(self, url: str) -> bytes:
        self._ensure_configured()
        try:
            client, _auth = create_authenticated_comfyui_client(
                self.config, transport=self._transport
            )
            with closing(client):
                resp = client.get(url)
                resp.raise_for_status()
                return resp.content
        except httpx.HTTPError as exc:
            raise ProviderError(
                _redact_password(f"下载 ComfyUI 视频成片失败: {exc}", self.config.password)
            ) from exc
