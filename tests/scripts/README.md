# Studio 测试脚本与辅助文件归档目录（`tests/scripts/`）

> 本目录依据 [AGENTS.md](../../AGENTS.md) 第 5.2 条强制红线设立。

## 保留与使用规范

1. **统一存放位置**：
   - 模块化单元测试与集成测试保留在 `tests/ai/`、`tests/audio/`、`tests/db/`、`tests/providers/`。
   - 临时/一次性探测脚本、接口冒烟脚本、故障复现脚本、ComfyUI 节点/历史检查脚本及其他测试辅助文件，必须统一存放在本目录（`tests/scripts/`）。
2. **严禁测试后删除**：
   - 任何测试脚本及测试辅助文件执行完毕后**禁止删除**，须长期保留在此目录中，便于后续回归测试与故障追溯。
3. **安全与仓库规范**：
   - 脚本中严禁硬编码 API Key、账号密码或内网 Cookie，一律从环境变量或 `studio.config.load_settings()` 动态读取。
   - 测试产生的临时大体积媒体文件（`.mp4` / `.wav` / `.png`）不要写入 `tests/`（请放至系统临时目录或 `.gitignore` 忽略目录）。
