"""可扩展的四大 MV 创作分类元数据注册表与准入守卫。

核心功能与职责：
- 定义 `performance`（表演类，已实现）与 `narrative`/`scenery`/`experimental` 预留分类
- 提供 `list_mv_categories` 与 `ensure_category_implemented` 供编剧与接口层校验

关联功能文档：
- features/06-mv-script-writer-and-prompt-compiler.md
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from studio.db.schemas import MvCategory, PerformanceSubtype


class MvCategorySpec(BaseModel):
    """Metadata and implementation status for a top-level MV category."""

    category: MvCategory
    label_zh: str
    description: str
    implemented: bool
    subtypes: list[PerformanceSubtype] = Field(default_factory=list)


MV_CATEGORY_REGISTRY: dict[MvCategory, MvCategorySpec] = {
    "performance": MvCategorySpec(
        category="performance",
        label_zh="表演类（唱歌 / 跳舞）",
        description="围绕歌手演唱口型、舞台调度、乐队演绎与舞蹈卡点构建分镜脚本与提示词。",
        implemented=True,
        subtypes=["singing", "dancing", "singing_and_dancing"],
    ),
    "narrative": MvCategorySpec(
        category="narrative",
        label_zh="剧情类（故事）",
        description="围绕角色冲突、起承转合剧情线与对话演出构建分镜（后续版本开放）。",
        implemented=False,
    ),
    "scenery": MvCategorySpec(
        category="scenery",
        label_zh="风景类",
        description="围绕自然/城市空镜、光影流转与空间蒙太奇构建分镜（后续版本开放）。",
        implemented=False,
    ),
    "experimental": MvCategorySpec(
        category="experimental",
        label_zh="实验类（情绪引导）",
        description="围绕抽象视觉意象、色彩脉冲与情绪隐喻构建分镜（后续版本开放）。",
        implemented=False,
    ),
}


def list_mv_categories() -> list[MvCategorySpec]:
    """Return all 4 MV categories in canonical display order."""
    return [
        MV_CATEGORY_REGISTRY["performance"],
        MV_CATEGORY_REGISTRY["narrative"],
        MV_CATEGORY_REGISTRY["scenery"],
        MV_CATEGORY_REGISTRY["experimental"],
    ]


def ensure_category_implemented(category: MvCategory) -> MvCategorySpec:
    """Validate that the requested MV category is currently supported."""
    spec = MV_CATEGORY_REGISTRY[category]
    if not spec.implemented:
        raise NotImplementedError(
            f"MV 分类 '{spec.label_zh}' 尚未启用；当前版本优先支持表演类（唱歌 / 跳舞）。"
        )
    return spec
