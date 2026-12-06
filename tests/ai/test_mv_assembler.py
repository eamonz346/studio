"""Stage 7 完整 MV 合成、Clean Master 缓存与 NLE 导出包测试套件。

核心功能与职责：
- 验证基于 `24fps` 的 `trim_tail_frames`/`pad_tail_frames` 拼接计划与分辨率预设
- 验证 Clean Master 指纹缓存命中、ASS 烧录及 FFmpeg 端到端合成与导出包

关联功能文档：
- features/09-mv-assembly-and-export.md
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from studio.ai.mv_assembler import (
    assemble_full_mv,
    build_ass_subtitles_from_lyrics,
    build_clip_normalize_vf,
    build_mv_assembly_plan,
    build_postprod_bundle_zip,
    format_ass_timestamp,
    preview_mv_assembly_readiness,
    resolve_output_dimensions,
)
from studio.ai.schemas import MvAssembleRequest
from studio.audio.schemas import (
    AudioTimeline,
    BeatEvent,
    LyricLine,
    SectionSegment,
    ShotPlanItem,
    StoryboardPlan,
    TrackMetadata,
)
from studio.db.database import StudioDatabase
from studio.db.media_probe import probe_av_file
from studio.db.repository import StudioRepository
from studio.db.schemas import ShotPromptUpdateRequest
from studio.subtitles.overlays import prepare_png_zip_sequence, save_track_overlay
from studio.subtitles.schemas import SubtitleStyleConfig


def _ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


class TestMvAssemblerPure(unittest.TestCase):
    def test_resolve_output_dimensions_presets_and_even_rounding(self) -> None:
        self.assertEqual(resolve_output_dimensions(833, 481, "native"), (832, 480))
        self.assertEqual(resolve_output_dimensions(832, 480, "720p"), (1280, 720))
        self.assertEqual(resolve_output_dimensions(480, 832, "1080p"), (1080, 1920))
        self.assertEqual(resolve_output_dimensions(640, 640, "720p"), (720, 720))

    def test_build_clip_normalize_vf_with_and_without_pad(self) -> None:
        vf_trim_only = build_clip_normalize_vf(
            target_frames=120,
            pad_tail_frames=0,
            width=832,
            height=480,
            fps=24,
        )
        self.assertFalse(vf_trim_only.startswith("tpad="))
        self.assertIn("trim=start_frame=0:end_frame=120", vf_trim_only)
        self.assertIn("scale=832:480:force_original_aspect_ratio=decrease", vf_trim_only)

        vf_padded = build_clip_normalize_vf(
            target_frames=120,
            pad_tail_frames=3,
            width=1280,
            height=720,
            fps=24,
        )
        self.assertTrue(vf_padded.startswith("tpad=stop_mode=clone:stop=3,"))
        self.assertIn("trim=start_frame=0:end_frame=120", vf_padded)

    def test_build_ass_subtitles_from_lyrics(self) -> None:
        self.assertEqual(format_ass_timestamp(0), "0:00:00.00")
        self.assertEqual(format_ass_timestamp(65_430), "0:01:05.43")
        ass_text = build_ass_subtitles_from_lyrics(
            [
                LyricLine(line_id="l1", start_ms=1000, end_ms=3500, text="霓虹{闪烁}\\夜空"),
                LyricLine(line_id="l2", start_ms=4000, end_ms=4100, text="  "),
            ],
            width=1280,
            height=720,
        )
        self.assertIn("PlayResX: 1280", ass_text)
        self.assertIn("PlayResY: 720", ass_text)
        self.assertIn(r"Dialogue: 0,0:00:01.00,0:00:03.50,Default,,0,0,0,,霓虹\{闪烁\}\\夜空", ass_text)
        self.assertNotIn("0:00:04.00", ass_text)

    def test_build_plan_detects_missing_and_short_clips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            db = StudioDatabase(ws / "studio.db")
            db.initialize()
            repo = StudioRepository(db, ws)
            script = repo.save_mv_script(
                track_id="track_plan",
                mv_category="performance",
                performance_subtype="singing",
                creative_brief="",
                visual_bible={},
                script_summary={},
                llm_model="MiniMax-M4",
                shot_drafts=[
                    {
                        "shot_id": "shot_001",
                        "shot_index": 1,
                        "shot_mode": "I2VA",
                        "image_prompt_first": "p1",
                        "video_prompt_compiled": "v1",
                    },
                    {
                        "shot_id": "shot_002",
                        "shot_index": 2,
                        "shot_mode": "I2VA",
                        "image_prompt_first": "p2",
                        "video_prompt_compiled": "v2",
                    },
                ],
            )
            sb = StoryboardPlan(
                track_id="track_plan",
                rounding_mode="ceil",
                total_duration_ms=10_000,
                total_target_frames_24fps=240,
                total_h3_generated_frames=248,
                total_trim_tail_frames=8,
                shots=[
                    ShotPlanItem(
                        shot_id="shot_001",
                        index=1,
                        music_start_ms=0,
                        music_end_ms=5000,
                        target_duration_ms=5000,
                        target_frames_24fps=120,
                        h3_request_duration_s=5,
                        h3_actual_frames=124,
                        h3_actual_duration_ms=5167,
                        trim_tail_frames=4,
                        audio_slice_start_ms=0,
                        audio_slice_end_ms=5167,
                        recommended_mode="I2VA",
                        anchor_type="beat",
                        section_label="verse",
                    ),
                    ShotPlanItem(
                        shot_id="shot_002",
                        index=2,
                        music_start_ms=5000,
                        music_end_ms=10000,
                        target_duration_ms=5000,
                        target_frames_24fps=120,
                        h3_request_duration_s=5,
                        h3_actual_frames=124,
                        h3_actual_duration_ms=5167,
                        trim_tail_frames=4,
                        audio_slice_start_ms=5000,
                        audio_slice_end_ms=10167,
                        recommended_mode="I2VA",
                        anchor_type="beat",
                        section_label="chorus",
                    ),
                ],
            )
            asset = repo.save_asset_bytes(
                data=b"\x00\x00\x00\x18ftypmp42FAKE",
                media_type="video",
                origin="generated",
                filename="short.mp4",
                role="shot_video",
                track_id="track_plan",
                shot_id="shot_001",
                deduplicate=False,
            )
            asset_short = asset.model_copy(update={"frame_count": 118, "width": 832, "height": 480})
            plan = build_mv_assembly_plan(
                script=script,
                storyboard=sb,
                video_assets_by_shot={"shot_001": asset_short},
                output_resolution="720p",
            )
            self.assertEqual(plan.output_width, 1280)
            self.assertEqual(plan.output_height, 720)
            self.assertEqual(plan.missing_shot_ids, ["shot_002"])
            self.assertEqual(plan.ready_shots, 1)
            self.assertEqual(plan.clips[0].pad_tail_frames, 2)
            self.assertEqual(len(plan.warnings), 1)


@unittest.skipUnless(_ffmpeg_available(), "ffmpeg/ffprobe required for integration test")
class TestMvAssemblerIntegration(unittest.TestCase):
    def test_assemble_full_mv_trims_h3_tail_frames_and_overlays_audio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            track_id = "track_asm01"
            track_dir = ws / "tracks" / track_id
            track_dir.mkdir(parents=True, exist_ok=True)

            # Generate 2 synthetic 124-frame (17n+5 for 5s) MP4 clips @ 24fps (832x480)
            clip_paths: list[Path] = []
            for idx, color in enumerate(("navy", "crimson"), start=1):
                clip_path = ws / f"synth_{idx}.mp4"
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=c={color}:s=832x480:r=24:d=5.166667",
                        "-frames:v",
                        "124",
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        str(clip_path),
                    ],
                    check=True,
                    shell=False,
                    timeout=30,
                )
                clip_paths.append(clip_path)

            # Generate 10.0s original lossless WAV + fallback CBR MP3
            orig_wav = track_dir / "source.wav"
            std_mp3 = track_dir / f"{track_id}.mp3"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:sample_rate=44100:duration=10.0",
                    "-ac",
                    "2",
                    str(orig_wav),
                ],
                check=True,
                shell=False,
                timeout=30,
            )
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(orig_wav),
                    "-acodec",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    str(std_mp3),
                ],
                check=True,
                shell=False,
                timeout=30,
            )

            sb = StoryboardPlan(
                track_id=track_id,
                rounding_mode="ceil",
                total_duration_ms=10_000,
                total_target_frames_24fps=240,
                total_h3_generated_frames=248,
                total_trim_tail_frames=8,
                shots=[
                    ShotPlanItem(
                        shot_id="shot_001",
                        index=1,
                        music_start_ms=0,
                        music_end_ms=5000,
                        target_duration_ms=5000,
                        target_frames_24fps=120,
                        h3_request_duration_s=5,
                        h3_actual_frames=124,
                        h3_actual_duration_ms=5167,
                        trim_tail_frames=4,
                        audio_slice_start_ms=0,
                        audio_slice_end_ms=5167,
                        recommended_mode="I2VA",
                        anchor_type="beat",
                        section_label="verse",
                    ),
                    ShotPlanItem(
                        shot_id="shot_002",
                        index=2,
                        music_start_ms=5000,
                        music_end_ms=10000,
                        target_duration_ms=5000,
                        target_frames_24fps=120,
                        h3_request_duration_s=5,
                        h3_actual_frames=124,
                        h3_actual_duration_ms=5167,
                        trim_tail_frames=4,
                        audio_slice_start_ms=5000,
                        audio_slice_end_ms=10167,
                        recommended_mode="I2VA",
                        anchor_type="beat",
                        section_label="chorus",
                    ),
                ],
            )
            (track_dir / f"{track_id}.storyboard.json").write_text(
                sb.model_dump_json(indent=2), encoding="utf-8"
            )

            db = StudioDatabase(ws / "studio.db")
            db.initialize()
            repo = StudioRepository(db, ws)
            script = repo.save_mv_script(
                track_id=track_id,
                mv_category="performance",
                performance_subtype="singing",
                creative_brief="",
                visual_bible={},
                script_summary={},
                llm_model="MiniMax-M4",
                shot_drafts=[
                    {
                        "shot_id": "shot_001",
                        "shot_index": 1,
                        "shot_mode": "I2VA",
                        "image_prompt_first": "p1",
                        "video_prompt_compiled": "v1",
                    },
                    {
                        "shot_id": "shot_002",
                        "shot_index": 2,
                        "shot_mode": "I2VA",
                        "image_prompt_first": "p2",
                        "video_prompt_compiled": "v2",
                    },
                ],
            )
            for idx, clip_path in enumerate(clip_paths):
                sp = script.shots[idx]
                vid_asset = repo.save_asset_bytes(
                    data=clip_path.read_bytes(),
                    media_type="video",
                    origin="generated",
                    filename=f"{sp.shot_id}.mp4",
                    role="shot_video",
                    track_id=track_id,
                    shot_id=sp.shot_id,
                    deduplicate=False,
                )
                repo.update_shot_prompt(
                    sp.shot_prompt_id,
                    ShotPromptUpdateRequest(selected_video_asset_id=vid_asset.asset_id),
                )

            readiness = preview_mv_assembly_readiness(
                script_id=script.script_id,
                workspace_dir=ws,
                repo=repo,
            )
            self.assertTrue(readiness.ready)
            self.assertTrue(readiness.original_audio_available)
            self.assertEqual(readiness.plan.total_target_frames, 240)
            self.assertEqual(readiness.plan.total_trimmed_frames, 8)

            res = assemble_full_mv(
                request=MvAssembleRequest(
                    script_id=script.script_id,
                    output_resolution="native",
                    audio_source="original",
                    burn_lyrics=False,
                ),
                workspace_dir=ws,
                repo=repo,
            )
            self.assertEqual(res.job.status, "completed")
            self.assertEqual(res.asset.role, "full_mv")
            self.assertEqual(res.audio_source_used, "original")

            out_file = repo.resolve_asset_path(res.asset)
            self.assertTrue(out_file.is_file())
            w, h, _ratio, dur_ms, fps, frame_count = probe_av_file(out_file)
            self.assertEqual((w, h), (832, 480))
            self.assertEqual(fps, 24.0)
            self.assertEqual(frame_count, 240)
            assert dur_ms is not None
            self.assertAlmostEqual(dur_ms, 10_000, delta=80)

            # Also confirm AAC audio stream exists in final MP4
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=codec_name,channels",
                    "-of",
                    "csv=p=0",
                    str(out_file),
                ],
                capture_output=True,
                text=True,
                shell=False,
                check=True,
                timeout=15,
            )
            self.assertIn("aac,2", probe.stdout.strip())

            # Write Stage 2 bilingual timeline for subtitle, Clean Master cache & overlay tests
            tl = AudioTimeline(
                track_meta=TrackMetadata(
                    track_id=track_id,
                    file_path=str(std_mp3),
                    sha256="d" * 64,
                    duration_ms=10_000,
                    sample_rate_hz=44_100,
                    channels=2,
                    bpm=120.0,
                ),
                beats=[
                    BeatEvent(time_ms=2_000, beat_index=1, bar_index=2, is_downbeat=True, strength=0.95),
                    BeatEvent(time_ms=6_000, beat_index=1, bar_index=4, is_downbeat=True, strength=0.98),
                ],
                sections=[
                    SectionSegment(section_id="s1", label="verse", start_ms=0, end_ms=5_000, avg_energy=0.5),
                    SectionSegment(section_id="s2", label="chorus", start_ms=5_000, end_ms=10_000, avg_energy=0.9),
                ],
                lyrics=[
                    LyricLine(
                        line_id="line_001",
                        start_ms=1_000,
                        end_ms=4_500,
                        text="夜色落进霓虹",
                        translated_text="Night falls into neon",
                    ),
                    LyricLine(
                        line_id="line_002",
                        start_ms=5_200,
                        end_ms=9_200,
                        text="舞台点亮整片星空",
                        translated_text="The stage lights up the sky",
                    ),
                ],
            )
            (track_dir / f"{track_id}.timeline.json").write_text(
                tl.model_dump_json(indent=2), encoding="utf-8"
            )

            # 2nd run: Clean Master cache hit + dynamic bilingual ASS burn-in with built-in font
            res_ass = assemble_full_mv(
                request=MvAssembleRequest(
                    script_id=script.script_id,
                    output_resolution="native",
                    audio_source="original",
                    use_master_cache=True,
                    subtitle_config=SubtitleStyleConfig(
                        render_mode="ass_burn_in",
                        preset="stage_chorus_boost",
                        font_id="smiley_sans",
                        show_translation=True,
                    ),
                ),
                workspace_dir=ws,
                repo=repo,
            )
            self.assertTrue(res_ass.used_master_cache)
            self.assertTrue(res_ass.burned_lyrics)
            self.assertEqual(res_ass.subtitle_mode_used, "ass_burn_in")
            _, _, _, _, _, ass_frames = probe_av_file(repo.resolve_asset_path(res_ass.asset))
            self.assertEqual(ass_frames, 240)

            # 3rd run: External JIZURA-style transparent PNG ZIP overlay (with front/ + __MACOSX + natural order)
            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w") as zf:
                zf.writestr("__MACOSX/._junk.png", b"junk")
                for idx in (10, 2, 1):
                    img = Image.new("RGBA", (320, 180), (0, 0, 0, 0))
                    img.putpixel((10 + idx, 10), (255, 255, 255, 220))
                    png_bytes = io.BytesIO()
                    img.save(png_bytes, format="PNG")
                    zf.writestr(f"front/frame_{idx}.png", png_bytes.getvalue())
                    zf.writestr(f"back/bg_{idx}.png", png_bytes.getvalue())
            ov_rec = save_track_overlay(
                ws,
                track_id=track_id,
                filename="jizura_front.zip",
                data=zip_buf.getvalue(),
                fps_hint=24.0,
            )
            seq_dir, seq_cnt = prepare_png_zip_sequence(
                ws / "tracks" / track_id / "overlays" / ov_rec.overlay_id / ov_rec.filename,
                ws / "tmp_ov_check",
            )
            self.assertEqual(seq_cnt, 3)
            self.assertTrue((seq_dir / "frame_000003.png").is_file())

            res_ov = assemble_full_mv(
                request=MvAssembleRequest(
                    script_id=script.script_id,
                    output_resolution="native",
                    audio_source="original",
                    use_master_cache=True,
                    subtitle_config=SubtitleStyleConfig(
                        render_mode="external_overlay",
                        overlay_id=ov_rec.overlay_id,
                        overlay_source_fps=24.0,
                    ),
                ),
                workspace_dir=ws,
                repo=repo,
            )
            self.assertTrue(res_ov.used_master_cache)
            self.assertEqual(res_ov.subtitle_mode_used, "external_overlay")
            _, _, _, _, _, ov_frames = probe_av_file(repo.resolve_asset_path(res_ov.asset))
            self.assertEqual(ov_frames, 240)

            # 4th run: Black-screen video overlay via blend=all_mode=screen
            black_ov_path = ws / "black_lyrics.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=832x480:r=24:d=2.0",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(black_ov_path),
                ],
                check=True,
                shell=False,
                timeout=30,
            )
            black_ov_rec = save_track_overlay(
                ws,
                track_id=track_id,
                filename="black_lyrics.mp4",
                data=black_ov_path.read_bytes(),
                kind_override="black_screen_video",
            )
            res_screen = assemble_full_mv(
                request=MvAssembleRequest(
                    script_id=script.script_id,
                    output_resolution="native",
                    audio_source="original",
                    use_master_cache=True,
                    subtitle_config=SubtitleStyleConfig(
                        render_mode="external_overlay",
                        overlay_id=black_ov_rec.overlay_id,
                    ),
                ),
                workspace_dir=ws,
                repo=repo,
            )
            self.assertEqual(res_screen.subtitle_mode_used, "external_overlay")
            _, _, _, _, _, scr_frames = probe_av_file(repo.resolve_asset_path(res_screen.asset))
            self.assertEqual(scr_frames, 240)

            # 5th check: Post-production bundle ZIP completeness
            bundle_zip = ws / "bundle.zip"
            build_postprod_bundle_zip(
                request=MvAssembleRequest(
                    script_id=script.script_id,
                    output_resolution="native",
                    audio_source="original",
                    subtitle_config=SubtitleStyleConfig(show_translation=True),
                ),
                workspace_dir=ws,
                repo=repo,
                dest_zip_path=bundle_zip,
            )
            self.assertTrue(bundle_zip.is_file())
            with zipfile.ZipFile(bundle_zip, "r") as zf:
                names = set(zf.namelist())
            self.assertIn(f"{track_id}_clean_master.mp4", names)
            self.assertIn(f"{track_id}.lrc", names)
            self.assertIn(f"{track_id}_word.lrc", names)
            self.assertIn(f"{track_id}.srt", names)
            self.assertIn(f"{track_id}.ass", names)
            self.assertIn(f"{track_id}_cuts.edl", names)
            self.assertIn(f"{track_id}.storyboard.json", names)
            self.assertIn(f"{track_id}.timeline.json", names)


if __name__ == "__main__":
    unittest.main()
