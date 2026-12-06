"""SQLite 素材仓储、SHA256 去重、标签同义词与任务账本单元测试。

核心功能与职责：
- 验证数据库迁移初始化、资产导入同指纹去重与多条件过滤查询
- 验证规范标签与别名（Alias）同义词召回及任务账本 CRUD 一致性

关联功能文档：
- features/04-asset-library-and-sqlite-ledger.md
"""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from studio.db.database import StudioDatabase
from studio.db.repository import StudioRepository
from studio.db.schemas import MediaAssetUpdateRequest, ShotPromptUpdateRequest


def _make_png_bytes(color: tuple[int, int, int] = (240, 80, 120), size: tuple[int, int] = (320, 180)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestStudioRepository(unittest.TestCase):
    def test_asset_import_dedup_tag_aliases_and_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            db = StudioDatabase(ws / "studio.db")
            db.initialize()
            repo = StudioRepository(db, ws)

            tag = repo.create_tag(
                "女歌手",
                category="character",
                description="Lead female singer",
                aliases=["主唱", "female vocalist"],
            )
            self.assertEqual(tag.canonical_name, "女歌手")
            self.assertEqual(len(tag.aliases), 2)

            png_bytes = _make_png_bytes()
            asset1 = repo.save_asset_bytes(
                data=png_bytes,
                media_type="image",
                origin="imported",
                filename="singer.png",
                title="银色舞台主唱",
                description="Cyberpunk silver jacket vocalist",
                role="character",
                tag_names=["主唱", "霓虹舞台"],
            )
            self.assertEqual(asset1.width, 320)
            self.assertEqual(asset1.height, 180)
            self.assertEqual(asset1.aspect_ratio, "16:9")
            # '主唱' should resolve to canonical tag '女歌手' instead of creating a duplicate
            tag_names = {t.canonical_name for t in asset1.tags}
            self.assertIn("女歌手", tag_names)
            self.assertIn("霓虹舞台", tag_names)

            # Duplicate import with same SHA256 deduplicates and merges new tag
            asset2 = repo.save_asset_bytes(
                data=png_bytes,
                media_type="image",
                origin="imported",
                filename="singer_copy.png",
                role="character",
                tag_names=["银色夹克"],
            )
            self.assertEqual(asset1.asset_id, asset2.asset_id)
            self.assertIn("银色夹克", {t.canonical_name for t in asset2.tags})

            # Search via synonym alias
            recalled = repo.find_assets_by_terms(["female vocalist"])
            self.assertEqual(len(recalled), 1)
            self.assertEqual(recalled[0].asset_id, asset1.asset_id)

            # Update & delete
            updated = repo.update_asset(
                asset1.asset_id,
                MediaAssetUpdateRequest(title="更新主唱图", role="style"),
            )
            self.assertEqual(updated.title, "更新主唱图")
            self.assertEqual(updated.role, "style")

            stored_path = repo.resolve_asset_path(updated)
            self.assertTrue(stored_path.exists())
            self.assertTrue(repo.delete_asset(asset1.asset_id, delete_file=True))
            self.assertFalse(stored_path.exists())
            self.assertIsNone(repo.get_asset(asset1.asset_id))

    def test_script_shot_prompts_and_job_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            db = StudioDatabase(ws / "studio.db")
            db.initialize()
            repo = StudioRepository(db, ws)

            script = repo.save_mv_script(
                track_id="track_demo",
                mv_category="performance",
                performance_subtype="singing_and_dancing",
                creative_brief="Neon performance",
                visual_bible={"visual_style": "35mm film"},
                script_summary={"title": "Demo"},
                llm_model="MiniMax-M4",
                shot_drafts=[
                    {
                        "shot_id": "shot_001",
                        "shot_index": 1,
                        "shot_mode": "Ref2VA",
                        "performance_focus": "singing_closeup",
                        "performance_action": "主歌对口型特写",
                        "image_prompt_first": "close up neon singer",
                        "video_prompt_compiled": "subject_definitions:\n...",
                    }
                ],
            )
            self.assertEqual(len(script.shots), 1)
            sp = script.shots[0]
            updated_sp = repo.update_shot_prompt(
                sp.shot_prompt_id,
                ShotPromptUpdateRequest(selected_first_frame_asset_id="asset_123"),
            )
            self.assertEqual(updated_sp.selected_first_frame_asset_id, "asset_123")

            job = repo.create_job(
                job_type="video_generate",
                provider="minimax_h3_relay",
                model="MiniMax-H3",
                status="submitted",
                track_id="track_demo",
                shot_id="shot_001",
                script_id=script.script_id,
                remote_task_id="remote_001",
                request_payload={
                    "api_key": "secret-should-not-persist",
                    "image": "data:image/png;base64,AAAAABBBBBCCCCCDDDDD",
                },
            )
            self.assertEqual(job.request_payload["api_key"], "<redacted>")
            self.assertIn("<omitted:", str(job.request_payload["image"]))


if __name__ == "__main__":
    unittest.main()
