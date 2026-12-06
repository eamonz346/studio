"""AI MV 编剧、提示词匹配优化、Studio IR 编译、生图/生视频与全片合成服务包。

核心功能与职责：
- 导出 MV 分类注册表、表演类分块流式编剧、资产匹配与 Studio IR 编译器
- 导出单镜生图/生视频编排、DAG 批量队列管理器与 Stage 7 完整 MV 合成导出服务

关联功能文档：
- features/06-mv-script-writer-and-prompt-compiler.md
- features/07-image-video-generation-service.md
- features/08-batch-generation-queue.md
- features/09-mv-assembly-and-export.md
"""

from studio.ai.h3_prompt_compiler import compile_h3_prompt
from studio.ai.mv_categories import (
    MV_CATEGORY_REGISTRY,
    MvCategorySpec,
    ensure_category_implemented,
    list_mv_categories,
)

__all__ = [
    "MV_CATEGORY_REGISTRY",
    "MvCategorySpec",
    "compile_h3_prompt",
    "ensure_category_implemented",
    "list_mv_categories",
]
