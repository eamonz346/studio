"""MV 分类注册表与 Studio IR -> MiniMax H3 提示词编译器单元测试。

核心功能与职责：
- 验证 4 大 MV 分类状态及未启用分类的清晰阻断报错
- 验证 `FL2VA`/`I2VA` Base 与 6 段式 `Ref2VA`（含 `<d>` 口型与保留度）编译及告警

关联功能文档：
- features/06-mv-script-writer-and-prompt-compiler.md
"""

from __future__ import annotations

import unittest

from studio.ai.h3_prompt_compiler import compile_h3_prompt
from studio.ai.mv_categories import ensure_category_implemented, list_mv_categories
from studio.ai.schemas import MatchedReferenceBinding, StudioIr, StudioIrSegment


class TestH3PromptCompiler(unittest.TestCase):
    def test_mv_categories_only_performance_enabled(self) -> None:
        cats = list_mv_categories()
        self.assertEqual([c.category for c in cats], ["performance", "narrative", "scenery", "experimental"])
        self.assertTrue(ensure_category_implemented("performance").implemented)
        for unimplemented in ("narrative", "scenery", "experimental"):
            with self.assertRaises(NotImplementedError):
                ensure_category_implemented(unimplemented)  # type: ignore[arg-type]

    def test_compile_base_fl2va_prompt(self) -> None:
        ir = StudioIr(
            mode="FL2VA",
            master_visual_style="Anamorphic 35mm neon stage.",
            summary="Smooth push-in across stage lights.",
            segments=[
                StudioIrSegment(
                    start_s=0.0,
                    end_s=5.0,
                    description="Camera glides toward the stage silhouette.",
                )
            ],
            overall_soundscape="Subtle crowd murmur.",
            non_diegetic_music="N/A",
        )
        prompt, warnings = compile_h3_prompt(ir)
        self.assertEqual(warnings, [])
        self.assertIn("integrated_multimodal_description:", prompt)
        self.assertIn("overall_soundscape:", prompt)
        self.assertIn("non_diegetic_music:\nN/A", prompt)
        self.assertNotIn("subject_definitions:", prompt)

    def test_compile_ref2va_prompt_with_lip_sync_and_bindings(self) -> None:
        ir = StudioIr(
            mode="Ref2VA",
            master_visual_style="Crisp concert lighting.",
            summary="Lead vocalist sings chorus.",
            bindings=[
                MatchedReferenceBinding(
                    asset_id="asset_1",
                    media_type="image",
                    placeholder="<Picture 1>",
                    subject_tag="<Subject 1>",
                    role_hint="female vocalist in silver jacket",
                    retention="fully_preserved",
                ),
                MatchedReferenceBinding(
                    asset_id="asset_2",
                    media_type="audio",
                    placeholder="<Audio 1>",
                    subject_tag="",
                    role_hint="chorus vocal slice",
                    retention="fully_copy",
                ),
            ],
            segments=[
                StudioIrSegment(
                    start_s=0.0,
                    end_s=8.0,
                    description="<Subject 1> performs energetically on stage",
                    dialogue_language="Mandarin",
                    dialogue_text="夜色落进霓虹的街道",
                )
            ],
        )
        prompt, warnings = compile_h3_prompt(ir)
        self.assertEqual(warnings, [])
        self.assertIn("subject_definitions:", prompt)
        self.assertIn("summary:\n[reference generation]", prompt)
        self.assertIn("retention_analysis:", prompt)
        self.assertIn("<Subject 1>: fully_preserved", prompt)
        self.assertIn("<Audio 1>: fully_copy", prompt)
        self.assertIn("<d>[Mandarin] 夜色落进霓虹的街道</d>", prompt)


if __name__ == "__main__":
    unittest.main()
