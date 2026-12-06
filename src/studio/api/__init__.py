"""Studio FastAPI 后端服务包导出入口。

核心功能与职责：
- 对外统一导出全局 `app` 实例、应用工厂函数 `create_app` 与 `run_server` 启动入口

关联功能文档：
- features/12-platform-app-bootstrap-and-governance.md
"""

from studio.api.app import app, create_app, run_server

__all__ = ["app", "create_app", "run_server"]
