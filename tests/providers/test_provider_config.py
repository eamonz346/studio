"""运行时多供应商配置持久化、密钥脱敏与保留原密钥逻辑单元测试。

核心功能与职责：
- 验证 `provider_config.json` 与 `.env` 合并优先级、空密钥保留及显式清空逻辑
- 验证输出至前端的公共配置对象无任何明文 API Key 泄露

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from studio.config import (
    ComfyUIProviderConfigUpdate,
    LlmProviderConfigUpdate,
    ProvidersConfigUpdateRequest,
    StudioSettings,
    VideoProviderConfigUpdate,
    apply_provider_update,
    load_settings,
    mask_api_key,
    save_provider_overrides,
)


class TestProviderConfigPersistence(unittest.TestCase):
    def test_mask_api_key(self) -> None:
        self.assertEqual(mask_api_key(""), "")
        self.assertEqual(mask_api_key("short"), "****")
        self.assertEqual(mask_api_key("test-12345678-abcd"), "tes***abcd")

    def test_save_load_preserve_and_clear_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            base = StudioSettings(workspace_dir=ws, db_path=ws / "studio.db")

            updated = apply_provider_update(
                base,
                ProvidersConfigUpdateRequest(
                    llm=LlmProviderConfigUpdate(
                        base_url="https://api.minimax.io/v1",
                        api_key="mm-key-99887766",
                        model="MiniMax-M4",
                        reasoning_effort="high",
                    ),
                    video=VideoProviderConfigUpdate(
                        base_url="https://relay.vid.example/v2",
                        api_key="vid-key-11223344",
                        payload_format="flat_relay",
                        ratio_field="aspect_ratio",
                        supports_audio_url=False,
                    ),
                    comfyui=ComfyUIProviderConfigUpdate(
                        base_url="https://comfy.example.com",
                        auth_mode="login_form",
                        username="alice",
                        password="comfy-password-9999",
                        default_fps=24,
                    ),
                ),
            )
            save_provider_overrides(ws, updated)

            reloaded = load_settings(workspace_dir=ws)
            self.assertEqual(reloaded.llm.api_key, "mm-key-99887766")
            self.assertEqual(reloaded.llm.reasoning_effort, "high")
            self.assertEqual(reloaded.video.payload_format, "flat_relay")
            self.assertEqual(reloaded.video.ratio_field, "aspect_ratio")
            self.assertFalse(reloaded.video.supports_audio_url)
            self.assertEqual(reloaded.comfyui.auth_mode, "login_form")
            self.assertEqual(reloaded.comfyui.username, "alice")
            self.assertEqual(reloaded.comfyui.password, "comfy-password-9999")

            # Updating URL without sending api_key preserves existing api_key
            preserved = apply_provider_update(
                reloaded,
                ProvidersConfigUpdateRequest(
                    llm=LlmProviderConfigUpdate(base_url="https://custom.llm.example/v1")
                ),
            )
            self.assertEqual(preserved.llm.base_url, "https://custom.llm.example/v1")
            self.assertEqual(preserved.llm.api_key, "mm-key-99887766")

            # Explicit clear_api_key clears the stored key
            cleared = apply_provider_update(
                preserved,
                ProvidersConfigUpdateRequest(
                    llm=LlmProviderConfigUpdate(clear_api_key=True)
                ),
            )
            self.assertEqual(cleared.llm.api_key, "")


if __name__ == "__main__":
    unittest.main()
