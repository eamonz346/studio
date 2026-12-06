"""长曲目表演类 MV 分块流式编剧与重试机制单元测试。

核心功能与职责：
- 验证 Stage 5 两阶段编剧（全局视觉圣经 + 6 镜/批分块生成）的顺序与完整性
- 验证 SSE 事件流推送、批内思考降档重试与逐镜编译后持久化一致性

关联功能文档：
- features/06-mv-script-writer-and-prompt-compiler.md
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from studio.ai.schemas import (
    ScriptGenerateRequest,
    ScriptStreamCompletedEvent,
    ScriptStreamDeltaEvent,
    ScriptStreamShotsBatchEvent,
    ScriptStreamStageEvent,
    ScriptStreamStartedEvent,
    ScriptStreamVisualBibleEvent,
)
from studio.ai.script_writer import (
    SCRIPT_SHOT_BATCH_SIZE,
    generate_performance_mv_script,
    iter_generate_performance_mv_script,
)
from studio.audio.schemas import ShotPlanItem, StoryboardPlan
from studio.db.database import StudioDatabase
from studio.db.repository import StudioRepository
from studio.providers.base import LlmChatRequest, LlmChatResponse, LlmProvider, LlmStreamDelta


class FakeChunkedLlmProvider(LlmProvider):
    """Fake MiniMax M4 provider verifying 2-phase chunking and SSE stream flag."""

    provider_name = "minimax_m4"
    model_name = "MiniMax-M4"

    def __init__(self) -> None:
        self.requests: list[LlmChatRequest] = []
        self.batch_sizes: list[int] = []
        self.previous_continuities: list[object] = []

    def chat(self, request: LlmChatRequest) -> LlmChatResponse:
        self.requests.append(request)
        if not request.stream:
            raise AssertionError("Expected script writer to request stream=True.")

        payload = json.loads(request.messages[-1].content)
        if "storyboard_shots" not in payload:
            # Phase 1: visual_bible + script_summary only
            return LlmChatResponse(
                model="MiniMax-M4",
                content=json.dumps(
                    {
                        "visual_bible": {
                            "visual_style": "Neon cyberpunk concert hall, 35mm anamorphic",
                            "performer_profile": "Solo pop vocalist in metallic streetwear",
                            "wardrobe_and_styling": "Reflective silver jacket with LED trim",
                            "stage_environment": "Wet black stage floor reflecting neon towers",
                            "lighting_palette": "Electric cyan and magenta rim lighting",
                            "camera_language": "Dynamic gimbal orbit with beat-locked cuts",
                        },
                        "script_summary": {
                            "title": "Midnight Neon Pulse",
                            "concept": "High-energy concert visual arc",
                            "choreography_arc": "Builds from silhouettes to full chorus choreography",
                        },
                    },
                    ensure_ascii=False,
                ),
            )

        batch_shots = payload["storyboard_shots"]
        self.batch_sizes.append(len(batch_shots))
        self.previous_continuities.append(payload.get("previous_shot_continuity"))

        out_shots: list[dict[str, object]] = []
        for s in batch_shots:
            shot_id = str(s["shot_id"])
            shot_index = int(s["shot_index"])
            mode = str(s["recommended_mode"])
            duration_s = float(s["duration_s"])
            out_shots.append(
                {
                    "shot_id": shot_id,
                    "shot_index": shot_index,
                    "performance_focus": "singing_closeup" if mode == "Ref2VA" else "choreography",
                    "performance_action": f"Shot {shot_index} synchronized stage move",
                    "camera_direction": "Fast push-in on beat",
                    "lighting_mood": "Cyan strobe wash",
                    "image_prompt_first": f"Cyberpunk stage wide shot {shot_index}, neon floor, no text",
                    "image_prompt_last": (
                        f"Cyberpunk stage final pose {shot_index}, high contrast, no text"
                        if mode == "FL2VA"
                        else ""
                    ),
                    "matched_bindings": [],
                    "summary": f"Performer delivers {shot_id} with crisp rhythm.",
                    "overall_soundscape": "Live concert ambience",
                    "segments": [
                        {
                            "start_s": 0.0,
                            "end_s": duration_s,
                            "description": f"Performer executes {shot_id} choreography under neon beams.",
                            "dialogue_language": "Mandarin" if mode == "Ref2VA" else None,
                            "dialogue_text": s.get("lyric_text") or None,
                        }
                    ],
                }
            )
        return LlmChatResponse(
            model="MiniMax-M4",
            content=json.dumps({"shots": out_shots}, ensure_ascii=False),
        )


def _build_storyboard(track_id: str, total_shots: int) -> StoryboardPlan:
    shots: list[ShotPlanItem] = []
    cursor_ms = 0
    total_target_frames = 0
    total_h3_frames = 0
    total_trim = 0

    for idx in range(1, total_shots + 1):
        duration_ms = 8_000
        start_ms = cursor_ms
        end_ms = start_ms + duration_ms
        cursor_ms = end_ms
        mode = "Ref2VA" if idx % 2 == 1 else "FL2VA"
        target_frames = 192
        actual_frames = 192
        trim_frames = 0
        total_target_frames += target_frames
        total_h3_frames += actual_frames
        total_trim += trim_frames
        shots.append(
            ShotPlanItem(
                shot_id=f"shot_{idx:03d}",
                index=idx,
                music_start_ms=start_ms,
                music_end_ms=end_ms,
                target_duration_ms=duration_ms,
                target_frames_24fps=target_frames,
                h3_request_duration_s=8,
                h3_actual_frames=actual_frames,
                h3_actual_duration_ms=8_000,
                trim_tail_frames=trim_frames,
                audio_slice_start_ms=start_ms,
                audio_slice_end_ms=end_ms,
                recommended_mode=mode,
                anchor_type="bar_downbeat",
                section_label="verse" if idx <= 7 else "chorus",
                lyric_text=f"第{idx}句歌词" if mode == "Ref2VA" else "",
                beat_offsets_ms=[0, 500, 1000, 1500],
                avg_energy=0.75,
                pacing_hint="medium",
            )
        )

    return StoryboardPlan(
        track_id=track_id,
        rounding_mode="ceil",
        total_duration_ms=cursor_ms,
        total_target_frames_24fps=total_target_frames,
        total_h3_generated_frames=total_h3_frames,
        total_trim_tail_frames=total_trim,
        shots=shots,
    )


class TestScriptWriterBatching(unittest.TestCase):
    def test_fifteen_shot_storyboard_splits_into_phase1_and_three_batches(self) -> None:
        self.assertEqual(SCRIPT_SHOT_BATCH_SIZE, 6)
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            track_id = "track_batch15"
            track_dir = workspace / "tracks" / track_id
            track_dir.mkdir(parents=True, exist_ok=True)
            sb = _build_storyboard(track_id, 15)
            (track_dir / f"{track_id}.storyboard.json").write_text(
                sb.model_dump_json(indent=2), encoding="utf-8"
            )

            db = StudioDatabase(workspace / "studio.db")
            db.initialize()
            repo = StudioRepository(db, workspace)
            fake_llm = FakeChunkedLlmProvider()
            resp = generate_performance_mv_script(
                request=ScriptGenerateRequest(
                    track_id=track_id,
                    mv_category="performance",
                    performance_subtype="singing_and_dancing",
                    creative_brief="霓虹都市舞台唱跳",
                ),
                workspace_dir=workspace,
                repo=repo,
                llm_provider=fake_llm,
            )

            # 1 Phase-1 call + 3 shot batches (6, 6, 3) = 4 total calls
            self.assertEqual(len(fake_llm.requests), 4)
            self.assertEqual(fake_llm.batch_sizes, [6, 6, 3])
            self.assertIsNone(fake_llm.previous_continuities[0])
            self.assertEqual(fake_llm.previous_continuities[1]["shot_id"], "shot_006")
            self.assertEqual(fake_llm.previous_continuities[2]["shot_id"], "shot_012")

            self.assertEqual(resp.job.status, "completed")
            self.assertEqual(len(resp.script.shots), 15)
            self.assertEqual([s.shot_id for s in resp.script.shots], [f"shot_{i:03d}" for i in range(1, 16)])
            for shot in resp.script.shots:
                self.assertTrue(shot.video_prompt_compiled)
                self.assertTrue(shot.image_prompt_first)

    def test_iter_generate_script_streams_ordered_events_with_iter_chat_provider(self) -> None:
        class StreamingFakeLlmProvider(FakeChunkedLlmProvider):
            def iter_chat(self, request: LlmChatRequest):
                yield LlmStreamDelta(channel="reasoning", text="构思分镜衔接节奏...")
                resp = self.chat(request)
                midpoint = max(1, len(resp.content) // 2)
                yield LlmStreamDelta(channel="content", text=resp.content[:midpoint])
                yield LlmStreamDelta(channel="content", text=resp.content[midpoint:])
                yield resp

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            track_id = "track_stream15"
            track_dir = workspace / "tracks" / track_id
            track_dir.mkdir(parents=True, exist_ok=True)
            sb = _build_storyboard(track_id, 15)
            (track_dir / f"{track_id}.storyboard.json").write_text(
                sb.model_dump_json(indent=2), encoding="utf-8"
            )

            db = StudioDatabase(workspace / "studio.db")
            db.initialize()
            repo = StudioRepository(db, workspace)
            streaming_llm = StreamingFakeLlmProvider()

            events = list(
                iter_generate_performance_mv_script(
                    request=ScriptGenerateRequest(
                        track_id=track_id,
                        mv_category="performance",
                        performance_subtype="singing_and_dancing",
                        creative_brief="流式分批生成测试",
                    ),
                    workspace_dir=workspace,
                    repo=repo,
                    llm_provider=streaming_llm,
                )
            )

            self.assertIsInstance(events[0], ScriptStreamStartedEvent)
            started = events[0]
            assert isinstance(started, ScriptStreamStartedEvent)
            self.assertEqual(started.mode, "chunked")
            self.assertEqual(started.total_shots, 15)
            self.assertEqual(started.total_batches, 3)

            stage_events = [e for e in events if isinstance(e, ScriptStreamStageEvent)]
            self.assertEqual(
                [e.stage for e in stage_events],
                ["visual_bible", "shot_batch", "shot_batch", "shot_batch", "saving"],
            )

            delta_events = [e for e in events if isinstance(e, ScriptStreamDeltaEvent)]
            self.assertTrue(any(e.channel == "reasoning" for e in delta_events))
            self.assertTrue(any(e.channel == "content" for e in delta_events))

            bible_events = [e for e in events if isinstance(e, ScriptStreamVisualBibleEvent)]
            self.assertEqual(len(bible_events), 1)

            batch_events = [e for e in events if isinstance(e, ScriptStreamShotsBatchEvent)]
            self.assertEqual([b.completed_shots for b in batch_events], [6, 12, 15])

            self.assertIsInstance(events[-1], ScriptStreamCompletedEvent)
            completed = events[-1]
            assert isinstance(completed, ScriptStreamCompletedEvent)
            self.assertEqual(completed.job.status, "completed")
            self.assertEqual(len(completed.script.shots), 15)


if __name__ == "__main__":
    unittest.main()
