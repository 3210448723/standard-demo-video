from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import io
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yaml
from PIL import Image


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import dv as dv_cli  # noqa: E402
from dvlib import capture, config as config_mod, contract as contract_mod, draft, environment, media, narrator, obs_setup, project as project_mod, render  # noqa: E402
from dvlib.common import (  # noqa: E402
    DVError,
    EnvironmentDriftError,
    GateError,
    ProductBugError,
    ScenarioMismatchError,
    load_project,
    load_state,
    load_tokens,
    project_lock,
    save_state,
    sha256_file,
    write_json,
)
from dvlib.obs_setup import enumerate_monitors, render_obs_files  # noqa: E402
from dvlib.presets import build_asset_presets  # noqa: E402
from dvlib.verify import _quality_advisory, _sample_frames, approve_final, confirm_native_voice  # noqa: E402


FIXTURE = SKILL_ROOT / "tests" / "fixtures" / "smoke_project"


def write_tone_wav(
    path: Path,
    *,
    seconds: float = 0.6,
    sample_rate: int = 48000,
    channels: int = 2,
    silent: bool = False,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(seconds * sample_rate)
    payload = bytearray()
    for index in range(frames):
        sample = 0 if silent else int(9000 * math.sin(2 * math.pi * 440 * index / sample_rate))
        packed = struct.pack("<h", sample)
        payload.extend(packed * channels)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(bytes(payload))
    return path


class TempProjectMixin:
    def make_project(self) -> Path:
        td = Path(tempfile.mkdtemp(prefix="dv_test_"))
        target = td / "project"
        shutil.copytree(FIXTURE, target, ignore=shutil.ignore_patterns("project.lock", ".demo-video"))
        return target

    def write_project(self, project: Path, data: dict) -> None:
        clean = {key: value for key, value in data.items() if not str(key).startswith("_")}
        (project / "project.yaml").write_text(
            yaml.safe_dump(clean, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )


class ValidationAndFreezeTests(TempProjectMixin, unittest.TestCase):
    def test_fixture_is_valid_and_freeze_is_hash_locked(self):
        p = self.make_project()
        data = load_project(p)
        self.assertEqual(project_mod.validate_project(data, require_approved=True), [])
        contract = project_mod.freeze_project(p, "Unit Test Reviewer")
        self.assertEqual(contract["release_id"], "r001")
        text_path = p / "project.yaml"
        text_path.write_text(text_path.read_text(encoding="utf-8").replace("任务分派演示 Skill 烟雾测试", "修改后标题"), encoding="utf-8")
        with self.assertRaisesRegex(GateError, "冻结后发生了变化"):
            project_mod.get_release(p)

    def test_draft_cannot_freeze(self):
        p = self.make_project()
        path = p / "project.yaml"
        path.write_text(path.read_text(encoding="utf-8").replace("status: approved", "status: draft"), encoding="utf-8")
        with self.assertRaisesRegex(GateError, "必须为 approved"):
            project_mod.freeze_project(p, "Nobody")

    def test_overlong_subtitle_and_missing_must_say_are_rejected(self):
        p = self.make_project()
        data = load_project(p)
        seg = data["chapters"][0]["segments"][0]
        seg["narration"] = "这是明显超过两行并且无法在一次屏幕阅读中完整容纳的超长字幕文本用来验证严格的字数与分行门控不会因为脚本长度而悄悄缩小字体或者直接裁切文字继续录制"
        seg["must_say"] = ["没有出现的术语"]
        errors = project_mod.validate_project(data)
        self.assertTrue(any("超过上限" in e or "超过" in e for e in errors))
        self.assertTrue(any("must_say" in e for e in errors))

    def test_plaintext_secret_is_rejected(self):
        p = self.make_project()
        data = load_project(p)
        data["environment"]["notes"] = "pass" + "word: demo-only"
        errors = project_mod.validate_project(data)
        self.assertTrue(any("明文凭据" in e for e in errors))

    def test_coverage_keyword_must_exist_in_linked_narration(self):
        p = self.make_project()
        data = load_project(p)
        data["coverage"][0]["keyword"] = "从未讲过的主题"
        errors = project_mod.validate_project(data)
        self.assertTrue(any("未出现在关联台词" in e for e in errors))

    def test_coverage_cannot_be_empty(self):
        p = self.make_project()
        data = load_project(p)
        data["coverage"] = []
        errors = project_mod.validate_project(data)
        self.assertTrue(any("coverage 至少包含一项" in e for e in errors))

        missing_key = load_project(p)
        missing_key.pop("coverage", None)
        missing_errors = project_mod.validate_project(missing_key)
        self.assertTrue(any("coverage 至少包含一项" in e for e in missing_errors))

    def test_reframe_and_cursor_conflicts_are_rejected(self):
        p = self.make_project()
        data = load_project(p)
        segment = data["chapters"][0]["segments"][1]

        bad_scale = copy.deepcopy(data)
        bad_scale["chapters"][0]["segments"][1]["reframes"][0]["scale"] = 1.01
        self.assertTrue(
            any("scale 必须在" in e for e in project_mod.validate_project(bad_scale))
        )

        overlap_reframe = copy.deepcopy(data)
        overlap_reframe["chapters"][0]["segments"][1]["reframes"].append({
            "center": [900, 500],
            "scale": 1.4,
            "start_seconds": 2.8,
            "duration_seconds": 1.0,
        })
        self.assertTrue(
            any("再取景 1 与再取景 2 时间重叠" in e for e in project_mod.validate_project(overlap_reframe))
        )

        overlap_annotation = copy.deepcopy(data)
        overlap_annotation["chapters"][0]["segments"][1]["reframes"][0]["start_seconds"] = 1.0
        overlap_annotation["chapters"][0]["segments"][1]["reframes"][0]["duration_seconds"] = 1.0
        self.assertTrue(
            any("重点框 1 与再取景 1 时间重叠" in e for e in project_mod.validate_project(overlap_annotation))
        )

        cursor_conflict = copy.deepcopy(data)
        cursor_conflict["chapters"][0]["segments"][1]["cursor"] = [100, 100]
        self.assertTrue(
            any("cursor 与 reframes 不能同时设置" in e for e in project_mod.validate_project(cursor_conflict))
        )
        segment["reframes"][0]["scale"] = 1.45

    def test_browser_steps_are_validated_before_freeze(self):
        p = self.make_project()
        data = load_project(p)
        segment = data["chapters"][0]["segments"][0]
        segment["adapter"] = "browser.steps"
        segment["params"] = {"steps": []}
        errors = project_mod.validate_project(data)
        self.assertTrue(any("params.steps 必须是非空列表" in e for e in errors))

        segment["params"] = {"steps": [{"action": "not-real"}]}
        errors = project_mod.validate_project(data)
        self.assertTrue(any("action 不受支持" in e for e in errors))

        segment["params"] = {
            "steps": [
                {"action": "fill", "label": "账号密码", "value": "plaintext"}
            ]
        }
        errors = project_mod.validate_project(data)
        self.assertTrue(any("不得写明文" in e for e in errors))

        segment["params"] = {
            "steps": [
                {"action": "fill", "label": "账号密码", "value": "${ENV:LOGIN_PASSWORD}"}
            ]
        }
        errors = project_mod.validate_project(data)
        self.assertFalse(any("LOGIN_PASSWORD" in e or "不得写明文" in e for e in errors))

        segment["params"] = {
            "steps": [
                {"action": "fill", "role": "textbox", "name": "访问令牌", "value": "plaintext"}
            ]
        }
        errors = project_mod.validate_project(data)
        self.assertTrue(any("不得写明文" in e for e in errors))

        segment["params"] = {
            "steps": [{"action": "click", "role": "button", "name": ""}]
        }
        errors = project_mod.validate_project(data)
        self.assertTrue(any(".name 必须是非空字符串" in e for e in errors))

    def test_session_modes_validate_and_resolve(self):
        self.assertEqual(project_mod.validate_session_config({}), [])
        self.assertTrue(
            any(
                "session.name" in error
                for error in project_mod.validate_session_config(
                    {"session": {"name": "bad/name", "mode": "isolated"}}
                )
            )
        )
        self.assertTrue(
            any(
                "session.mode" in error
                for error in project_mod.validate_session_config(
                    {"session": {"name": "ok", "mode": "forever"}}
                )
            )
        )
        p = self.make_project()
        project = load_project(p)
        isolated = project_mod.resolve_session_config(project, {})
        self.assertEqual(isolated["mode"], "isolated")
        self.assertFalse(isolated["load"])
        self.assertFalse(isolated["save"])
        self.assertIsNone(isolated["state_path"])
        persisted = project_mod.resolve_session_config(
            project, {"session": {"name": "owner", "mode": "persist"}}
        )
        self.assertTrue(persisted["load"])
        self.assertTrue(persisted["save"])
        self.assertFalse(persisted["require_existing"])
        self.assertEqual(
            Path(persisted["state_path"]),
            p / ".demo-video" / "sessions" / "owner.json",
        )
        reused = project_mod.resolve_session_config(
            project, {"session": {"name": "owner", "mode": "reuse"}}
        )
        self.assertTrue(reused["require_existing"])

    def test_file_manual_requires_existing_video_and_hashes_dependency(self):
        p = self.make_project()
        data = load_project(p)
        segment = data["chapters"][0]["segments"][0]
        segment["adapter"] = "file.manual"
        segment["params"] = {}
        self.assertTrue(
            any("params.video 必须" in e for e in project_mod.validate_project(data))
        )
        data["environment"]["app_url"] = "https://example.invalid/manual"
        clip = p / "imports" / "mock.mp4"
        clip.parent.mkdir(parents=True)
        clip.write_bytes(b"manual-video-placeholder")
        segment["params"] = {"video": "imports/mock.mp4"}
        self.assertEqual(project_mod.validate_project(data), [])
        self.write_project(p, data)
        project_mod.freeze_project(p, "Unit Test")
        clip.write_bytes(b"manual-video-changed")
        with self.assertRaisesRegex(GateError, "冻结版本依赖的文件已变化"):
            project_mod.get_release(p)

    def test_project_script_path_function_and_dependency_hash(self):
        p = self.make_project()
        data = load_project(p)
        segment = data["chapters"][0]["segments"][0]
        segment["adapter"] = "project.script"
        segment["params"] = {"script": "../outside.py", "function": "capture"}
        self.assertTrue(
            any("必须位于项目 adapters/ 目录内" in e for e in project_mod.validate_project(data))
        )
        segment["params"] = {"script": "adapters/capture.py", "function": "capture"}
        self.assertTrue(
            any("不存在" in e for e in project_mod.validate_project(data))
        )
        data["environment"]["app_url"] = "https://example.invalid/script"
        adapter_dir = p / "adapters"
        adapter_dir.mkdir()
        script = adapter_dir / "capture.py"
        script.write_text(
            "def capture(project, segment, take_dir):\n"
            "    return {'media': [{'kind': 'image', 'path': 'reference.jpg', 'seconds': 1.0}],"
            " 'visible_text_excerpt': '分派完成 执行计划明细'}\n",
            encoding="utf-8",
        )
        self.assertEqual(project_mod.validate_project(data), [])
        self.write_project(p, data)
        project_mod.freeze_project(p, "Unit Test")

        take_dir = p / "test_take"
        take_dir.mkdir()
        frozen = project_mod.get_release(p)[1]
        frozen_segment = frozen["chapters"][0]["segments"][0]
        result = capture._run_project_script(frozen, frozen_segment, take_dir)
        self.assertEqual(result["adapter"], "project.script")
        self.assertTrue(Path(result["media"][0]["path"]).is_file())
        capture._validate_capture_media(frozen, frozen_segment, result)

        frozen_segment["params"] = {"script": "adapters/capture.py", "function": "missing"}
        with self.assertRaisesRegex(GateError, "缺少可调用函数"):
            capture._run_project_script(frozen, frozen_segment, take_dir)
        script.write_text(script.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        with self.assertRaisesRegex(GateError, "冻结版本依赖的文件已变化"):
            project_mod.get_release(p)

    def test_project_lock_allows_same_process_reentry(self):
        p = self.make_project()
        with project_lock(p):
            with project_lock(p):
                self.assertTrue((p / ".demo-video" / "project.lock").is_file())


class MediaTests(unittest.TestCase):
    def test_vfr_detector_distinguishes_true_vfr_and_cfr_and_counts_frames(self):
        work = Path(tempfile.mkdtemp(prefix="dv_media_test_"))
        cfr = work / "cfr.mp4"
        media.run_ffmpeg(
            [
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=320x180:rate=30",
                "-t",
                "0.7",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-r",
                "30",
                "-fps_mode",
                "cfr",
                str(cfr),
            ]
        )
        self.assertFalse(media.vfr_info(cfr)["variable"])
        self.assertEqual(media.video_frame_count(cfr), 21)

        vfr = work / "vfr.mp4"
        media.run_ffmpeg(
            [
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=320x180:rate=30",
                "-vf",
                "trim=end_frame=7,settb=1/90000,setpts='"
                "(0.1*gte(N,1)+0.03*gte(N,2)+0.37*gte(N,3)+"
                "0.03*gte(N,4)+0.37*gte(N,5)+0.1*gte(N,6))/TB'",
                "-fps_mode",
                "vfr",
                "-video_track_timescale",
                "90000",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                str(vfr),
            ]
        )
        info = media.vfr_info(vfr)
        self.assertTrue(info["variable"])
        self.assertGreaterEqual(info["ratio"], 0.7)
        self.assertLessEqual(info["ratio"], 0.9)
        self.assertGreaterEqual(media.video_frame_count(vfr), 6)

    def test_compare_theme_rejects_inverted_dark_and_light(self):
        dark = {
            "class": "dark",
            "dark_fraction": 0.9,
            "light_fraction": 0.01,
            "mean_luma": 40.0,
        }
        light = {
            "class": "light",
            "dark_fraction": 0.01,
            "light_fraction": 0.9,
            "mean_luma": 220.0,
        }
        self.assertFalse(media.compare_theme(dark, light, "dark")["ok"])
        self.assertFalse(media.compare_theme(light, dark, "light")["ok"])
        self.assertTrue(media.compare_theme(dark, dict(dark), "dark")["ok"])

    def test_static_and_silence_scanners_return_advisory_candidates(self):
        work = Path(tempfile.mkdtemp(prefix="dv_scan_test_"))
        static_mp4 = work / "static_silent.mp4"
        media.run_ffmpeg(
            [
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=160x90:r=10:d=6.5",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=16000:cl=mono",
                "-t",
                "6.5",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(static_mp4),
            ]
        )
        static = media.static_intervals(static_mp4, minimum_duration=5.0)
        silence = media.silence_intervals(static_mp4, minimum_duration=5.0)
        self.assertTrue(static, "静止画面检测应命中长静止样本")
        self.assertGreaterEqual(max(item["duration"] for item in static), 5.0)
        self.assertTrue(silence, "静音检测应命中长静音样本")
        self.assertGreaterEqual(max(item["duration"] for item in silence), 5.0)
        for interval in static + silence:
            self.assertLessEqual(interval["start"], interval["end"])

        moving_mp4 = work / "moving_tone.mp4"
        media.run_ffmpeg(
            [
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=10",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=16000",
                "-t",
                "3.5",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(moving_mp4),
            ]
        )
        self.assertEqual(media.static_intervals(moving_mp4, minimum_duration=2.0), [])
        self.assertEqual(media.silence_intervals(moving_mp4, minimum_duration=2.0), [])

        advisory = _quality_advisory(
            {"coverage": [{"segments": ["S1"]}]},
            {
                "total_seconds": 6.5,
                "segments": [{"id": "S1"}, {"id": "S2"}],
            },
            static_mp4,
            {"static_hint_seconds": 5.0, "silence_hint_seconds": 5.0},
        )
        self.assertFalse(advisory["blocking"])
        self.assertEqual(advisory["scan_errors"], [])
        codes = {item["code"] for item in advisory["advisories"]}
        self.assertIn("long_static_hold", codes)
        self.assertIn("long_silence_gap", codes)
        self.assertIn("unmapped_segment", codes)

    def test_sample_frames_keeps_must_show_evidence_and_adds_boundaries(self):
        timeline = {
            "total_seconds": 30.0,
            "segments": [
                {
                    "id": "S1",
                    "start_seconds": 0.0,
                    "duration_seconds": 12.0,
                    "chapter_first": True,
                    "must_show": ["A", "B", "C"],
                    "annotations": [
                        {
                            "rect": [0, 0, 10, 10],
                            "start_seconds": 1.0,
                            "duration_seconds": 3.0,
                        }
                    ],
                    "reframes": [
                        {
                            "center": [960, 540],
                            "scale": 1.5,
                            "start_seconds": 5.0,
                            "duration_seconds": 2.0,
                        }
                    ],
                }
            ],
        }
        render_meta = {
            "output_mp4": "out.mp4",
            "segments": [
                {
                    "id": "S1",
                    "capture_windows": [
                        {
                            "start_seconds": 2.0,
                            "duration_seconds": 1.0,
                            "matched_must_show": ["A"],
                        },
                        {
                            "start_seconds": 4.0,
                            "duration_seconds": 1.0,
                            "matched_must_show": ["B"],
                        },
                        {
                            "start_seconds": 7.0,
                            "duration_seconds": 1.0,
                            "matched_must_show": ["C"],
                        },
                    ],
                }
            ],
        }
        evidence_reasons = {"章节标题", "再取景1", "必看1:A", "必看2:B", "必看3:C"}

        tight = _sample_frames(timeline, render_meta, max_frames=5)
        self.assertEqual(len(tight), 5)
        self.assertEqual({item["reason"] for item in tight}, evidence_reasons)

        one_boundary = _sample_frames(timeline, render_meta, max_frames=6)
        self.assertEqual(len(one_boundary), 6)
        self.assertTrue(evidence_reasons.issubset({item["reason"] for item in one_boundary}))
        boundary_reasons = {
            item["reason"] for item in one_boundary
        } - evidence_reasons
        self.assertEqual(len(boundary_reasons), 1)
        self.assertTrue(any("入点" in reason or "出点" in reason for reason in boundary_reasons))

        full = _sample_frames(timeline, render_meta, max_frames=12)
        full_reasons = {item["reason"] for item in full}
        for expected in (
            "重点框1入点",
            "重点框1出点",
            "再取景1入点",
            "再取景1出点",
        ):
            self.assertIn(expected, full_reasons)
        self.assertEqual(
            [item["seconds"] for item in full],
            sorted(item["seconds"] for item in full),
        )


class NarratorTests(TempProjectMixin, unittest.TestCase):
    def test_timeline_expands_for_full_image_sequence_and_chapter_title(self):
        p = self.make_project()
        project = load_project(p)
        voice_segments = [
            {
                "id": segment["id"],
                "duration": 0.4,
                "wav": str(p / f"{segment['id']}.wav"),
            }
            for chapter in project["chapters"]
            for segment in chapter["segments"]
        ]
        timeline = narrator.build_timeline(
            project,
            {"segments": voice_segments},
            "r001",
            visual_seconds_by_segment={"S301-001": 15.0},
        )
        first = timeline["segments"][0]
        self.assertAlmostEqual(first["visual_floor_seconds"], 15.0)
        self.assertGreaterEqual(first["duration_seconds"], 15.2)
        self.assertEqual(first["duration_frames"], 456)
        self.assertEqual(first["title_frames"], 75)
        self.assertNotIn("title_frames", timeline["segments"][1])

    def test_import_voice_requires_freeze_rejects_silence_and_detects_tamper(self):
        p = self.make_project()
        tone = write_tone_wav(Path(tempfile.mkdtemp(prefix="dv_voice_")) / "tone.wav")
        with self.assertRaisesRegex(GateError, "没有已冻结版本"):
            narrator.import_voice_segment(p, "S301-001", tone)

        project_mod.freeze_project(p, "Unit Test")
        silent = write_tone_wav(tone.with_name("silent.wav"), silent=True)
        with self.assertRaisesRegex(GateError, "疑似静音"):
            narrator.import_voice_segment(p, "S301-001", silent)

        imported = narrator.import_voice_segment(p, "S301-001", tone)
        imported_path = Path(imported["wav"])
        self.assertTrue(imported_path.is_file())
        overrides = json.loads(
            (p / ".demo-video" / "voice_overrides.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            overrides["S301-001"]["normalized_sha256"], sha256_file(imported_path)
        )
        self.assertEqual(
            overrides["S301-001"]["text_sha256"],
            hashlib.sha256(
                load_project(p)["chapters"][0]["segments"][0]["narration"].encode("utf-8")
            ).hexdigest(),
        )

        imported_path.write_bytes(imported_path.read_bytes() + b"\x00")
        fake_voice = {"name": "Fake Voice", "culture": "zh-CN", "gender": "Female"}
        with mock.patch.object(narrator, "select_voice", return_value=fake_voice):
            with self.assertRaisesRegex(GateError, "哈希不一致"):
                narrator.generate_voice(p)

    def test_import_voice_rejects_text_from_old_release(self):
        p = self.make_project()
        tone = write_tone_wav(Path(tempfile.mkdtemp(prefix="dv_voice_")) / "tone.wav")
        project_mod.freeze_project(p, "Unit Test")
        narrator.import_voice_segment(p, "S301-001", tone)
        path = p / "project.yaml"
        path.write_text(
            path.read_text(encoding="utf-8").replace("标准流程下", "新版流程下", 1),
            encoding="utf-8",
        )
        project_mod.freeze_project(p, "Unit Test v2")
        fake_voice = {"name": "Fake Voice", "culture": "zh-CN", "gender": "Female"}
        with mock.patch.object(narrator, "select_voice", return_value=fake_voice):
            with self.assertRaisesRegex(GateError, "旧台词"):
                narrator.generate_voice(p)

    def test_tts_cache_tamper_is_rejected(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        fake_voice = {"name": "Fake Voice", "culture": "zh-CN", "gender": "Female"}

        def fake_synth(text, output_wav, **kwargs):
            write_tone_wav(
                Path(output_wav),
                seconds=0.4,
                sample_rate=16000,
                channels=1,
            )

        with mock.patch.object(narrator, "select_voice", return_value=fake_voice), \
             mock.patch.object(narrator, "synthesize_raw", side_effect=fake_synth):
            manifest = narrator.generate_voice(p)
            first = Path(manifest["segments"][0]["wav"])
            first.write_bytes(first.read_bytes() + b"\x00")
            with self.assertRaisesRegex(GateError, "缓存 TTS 配音文件被改动"):
                narrator.generate_voice(p)


class FingerprintTests(TempProjectMixin, unittest.TestCase):
    def test_text_change_does_not_invalidate_capture_but_does_invalidate_render(self):
        project = load_project(self.make_project())
        seg = project["chapters"][0]["segments"][0]
        cap1 = project_mod.capture_fingerprint(project, seg)
        ren1 = project_mod.render_fingerprint(project, seg, {"name": "Voice"})
        seg["narration"] = "标准流程下完成对象匹配并生成任务计划，执行计划明细完整展示。"
        self.assertEqual(cap1, project_mod.capture_fingerprint(project, seg))
        self.assertNotEqual(ren1, project_mod.render_fingerprint(project, seg, {"name": "Voice"}))

    def test_parameter_change_invalidates_capture(self):
        project = load_project(self.make_project())
        seg = project["chapters"][0]["segments"][0]
        cap1 = project_mod.capture_fingerprint(project, seg)
        seg["params"]["view"] = "anomaly"
        self.assertNotEqual(cap1, project_mod.capture_fingerprint(project, seg))


class RetryAndGateTests(TempProjectMixin, unittest.TestCase):
    def test_browser_steps_adapter_executes_and_verifies_local_page(self):
        p = self.make_project()
        path = p / "project.yaml"
        uri = (SKILL_ROOT / "assets" / "fixtures" / "smoke" / "index.html").as_uri() + "?view=normal"
        original_text = path.read_text(encoding="utf-8")
        start = original_text.index('      - id: "S301-001"')
        end = original_text.index('      - id: "S301-002"')
        replacement = f'''      - id: "S301-001"
        narration: "标准流程下，系统完成对象匹配并生成任务计划，执行计划明细清晰列出各区域和执行单元任务。"
        adapter: "browser.steps"
        params:
          steps:
            - action: "goto"
              url: "{uri}"
            - action: "wait_for"
              selector: ".metrics"
            - action: "assert_text"
              text: "执行计划明细"
            - action: "screenshot"
              seconds: 1.0
        must_say: ["对象匹配", "执行计划明细"]
        must_show: ["分派完成", "执行计划明细"]
        annotations: []
        cursor: null
        allow_variation: []
        hold_seconds: 0
        optional: false
'''
        path.write_text(original_text[:start] + replacement + original_text[end:], encoding="utf-8")
        text = path.read_text(encoding="utf-8").replace('  app_url: ""', f'  app_url: "{uri}"', 1)
        path.write_text(text, encoding="utf-8")
        project_mod.freeze_project(p, "Unit Test")
        takes = capture.record_segments(p, only=["S301-001"])
        self.assertEqual(takes[0]["status"], "accepted")
        self.assertTrue(Path(takes[0]["media"][0]["path"]).is_file())
        self.assertEqual(takes[0]["session"]["mode"], "isolated")
        self.assertFalse(takes[0]["session"]["loaded"])
        self.assertFalse((p / ".demo-video" / "sessions").exists())

    def test_reuse_session_without_saved_state_is_blocked(self):
        p = self.make_project()
        project = load_project(p)
        segment = project["chapters"][0]["segments"][0]
        segment["adapter"] = "browser.steps"
        segment["params"] = {
            "steps": [{"action": "goto", "url": "https://example.invalid"}],
            "session": {"name": "missing_state", "mode": "reuse"},
        }
        with mock.patch.object(capture, "find_chrome", return_value=Path("chrome.exe")):
            with self.assertRaisesRegex(EnvironmentDriftError, "reuse"):
                capture._run_browser_steps(project, segment, p / "take")

    def test_visible_text_only_includes_current_viewport(self):
        if environment.find_chrome() is None:
            self.skipTest("No installed Chrome/Edge")
        p = self.make_project()
        html = p / "viewport.html"
        html.write_text(
            "<!doctype html><html><body style='margin:0'>"
            "<div style='height:1300px'>顶部</div>"
            "<div id='target' style='height:100px'>视口外事实</div>"
            "</body></html>",
            encoding="utf-8",
        )
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                executable_path=str(environment.find_chrome()),
            )
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            try:
                page.goto(html.as_uri(), wait_until="load")
                self.assertNotIn("视口外事实", capture._visible_text(page))
                page.evaluate("window.scrollTo(0, 500)")
                page.wait_for_timeout(50)
                self.assertIn("视口外事实", capture._visible_text(page))
            finally:
                browser.close()

    def test_validate_result_blocks_page_errors_forbidden_and_missing_facts(self):
        p = self.make_project()
        project = load_project(p)
        segment = project["chapters"][0]["segments"][0]
        project["environment"]["app_ready_text"] = "分派完成"
        project["environment"]["forbidden_text"] = ["调试浮层"]
        base = {
            "adapter": "browser.steps",
            "media": [{"kind": "image", "path": "frame.png"}],
            "observations": [
                {
                    "matched_must_show": list(segment["must_show"]),
                    "matched_app_ready_text": True,
                    "visible_text_excerpt": "分派完成 执行计划明细",
                }
            ],
            "visible_text_excerpt": "分派完成 执行计划明细",
        }
        capture._validate_result(project, segment, copy.deepcopy(base))

        with_page_error = copy.deepcopy(base)
        with_page_error["page_errors"] = ["TypeError: broken"]
        with self.assertRaisesRegex(ProductBugError, "未捕获脚本错误"):
            capture._validate_result(project, segment, with_page_error)

        forbidden = copy.deepcopy(base)
        forbidden["visible_text_excerpt"] += " 调试浮层"
        with self.assertRaisesRegex(EnvironmentDriftError, "禁止文字"):
            capture._validate_result(project, segment, forbidden)

        not_ready = copy.deepcopy(base)
        not_ready["observations"][0]["matched_app_ready_text"] = False
        not_ready["observations"][0]["visible_text_excerpt"] = "执行计划明细"
        not_ready["visible_text_excerpt"] = "执行计划明细"
        with self.assertRaisesRegex(EnvironmentDriftError, "app_ready_text"):
            capture._validate_result(project, segment, not_ready)

        missing = copy.deepcopy(base)
        missing["observations"][0]["matched_must_show"] = []
        with self.assertRaisesRegex(ScenarioMismatchError, "未验证到批准内容"):
            capture._validate_result(project, segment, missing)

    def test_capture_media_enforces_image_and_video_contracts(self):
        work = Path(tempfile.mkdtemp(prefix="dv_capture_media_"))
        bad_image = work / "bad.png"
        Image.new("RGB", (640, 360), "black").save(bad_image)
        project = load_project(FIXTURE)
        segment = project["chapters"][0]["segments"][0]
        with self.assertRaisesRegex(EnvironmentDriftError, "1920×1080"):
            capture._validate_capture_media(
                project,
                segment,
                {"media": [{"kind": "image", "path": str(bad_image)}]},
            )

        clip = work / "clip.mp4"
        clip.write_bytes(b"mock-video")
        good = {
            "width": 1920,
            "height": 1080,
            "rotation": 0.0,
            "fps": 30.0,
            "video_codec": "h264",
            "pix_fmt": "yuv420p",
            "color_range": "tv",
            "color_space": "bt709",
            "video_streams": 1,
            "duration": 1.0,
        }
        with mock.patch.object(capture, "media_summary", return_value=dict(good)), \
             mock.patch.object(capture, "vfr_info", return_value={"variable": False}):
            result = {"media": [{"kind": "video", "path": str(clip)}]}
            capture._validate_capture_media(project, segment, result)
            self.assertIn("probe", result["media"][0])

        bad = {
            **good,
            "width": 1280,
            "height": 720,
            "rotation": 90.0,
            "fps": 25.0,
            "video_codec": "vp9",
            "pix_fmt": "yuv444p",
            "color_range": "pc",
            "color_space": "bt601",
            "video_streams": 2,
            "duration": 0.2,
        }
        with mock.patch.object(capture, "media_summary", return_value=bad), \
             mock.patch.object(capture, "vfr_info", return_value={"variable": True, "raw": "0.8"}):
            with self.assertRaises(EnvironmentDriftError) as raised:
                capture._validate_capture_media(
                    project,
                    segment,
                    {"media": [{"kind": "video", "path": str(clip)}]},
                )
        message = str(raised.exception)
        for expected in (
            "分辨率",
            "旋转",
            "帧率",
            "VFR",
            "h264",
            "yuv420p",
            "色彩范围",
            "色彩空间",
            "视频流数量",
            "不少于 0.5 秒",
        ):
            self.assertIn(expected, message)

    def test_preflight_auth_expected_defers_only_login_body_checks(self):
        chrome = environment.find_chrome()
        if chrome is None:
            self.skipTest("No installed Chrome/Edge")

        class LoginHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = "<!doctype html><html><body>请登录</body></html>".encode("utf-8")
                self.send_response(403)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), LoginHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            project = load_project(FIXTURE)
            project["environment"]["app_url"] = (
                f"http://127.0.0.1:{server.server_port}/"
            )
            project["environment"]["app_ready_text"] = "任务工作台"
            project["environment"]["auth_expected"] = True
            probe = environment.probe_app_url(project, chrome=chrome)
            self.assertTrue(probe["ok"])
            self.assertTrue(probe["auth_deferred"])

            project["environment"]["auth_expected"] = False
            strict = environment.probe_app_url(project, chrome=chrome)
            self.assertFalse(strict["ok"])
            self.assertIn("HTTP 403", strict["error"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_transient_failure_retries_twice_and_preserves_each_take(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        original = capture.ADAPTERS["fixture.render"]
        attempts = {"n": 0}
        image = p / "reference.jpg"

        def flaky(project, segment, take_dir):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise capture.TransientInfraError("temporary browser startup failure")
            return {
                "media": [{"kind": "image", "path": str(image), "seconds": 1.0}],
                "visible_text_excerpt": "分派完成 执行计划明细",
                "adapter": "fixture.render",
            }

        capture.ADAPTERS["fixture.render"] = flaky
        try:
            takes = capture.record_segments(p, only=["S301-001"])
            self.assertEqual(len(takes), 1)
            self.assertEqual(attempts["n"], 3)
            take_dirs = list((p / "runs" / "r001" / "S301-001").iterdir())
            self.assertEqual(len(take_dirs), 3)
            statuses = [json.loads((d / "take.json").read_text(encoding="utf-8"))["status"] for d in take_dirs]
            self.assertEqual(statuses.count("retryable_failed"), 2)
            self.assertEqual(statuses.count("accepted"), 1)
            # Matching accepted take is reused and never overwritten.
            again = capture.record_segments(p, only=["S301-001"])
            self.assertEqual(again[0]["take_id"], takes[0]["take_id"])
            self.assertEqual(attempts["n"], 3)
        finally:
            capture.ADAPTERS["fixture.render"] = original

    def test_product_bug_stops_without_retry(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        original = capture.ADAPTERS["fixture.render"]
        calls = {"n": 0}

        def bug(project, segment, take_dir):
            calls["n"] += 1
            raise capture.ProductBugError("contradictory business state")

        capture.ADAPTERS["fixture.render"] = bug
        try:
            with self.assertRaises(ProductBugError):
                capture.record_segments(p, only=["S301-001"])
            self.assertEqual(calls["n"], 1)
            self.assertEqual(load_state(p)["status"], "blocked_product_bug")
        finally:
            capture.ADAPTERS["fixture.render"] = original

    def test_missing_must_show_requires_revision_not_retry(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        original = capture.ADAPTERS["fixture.render"]
        calls = {"n": 0}
        image = p / "reference.jpg"

        def mismatch(project, segment, take_dir):
            calls["n"] += 1
            return {
                "media": [{"kind": "image", "path": str(image), "seconds": 1.0}],
                "visible_text_excerpt": "错误结果",
                "adapter": "fixture.render",
            }

        capture.ADAPTERS["fixture.render"] = mismatch
        try:
            with self.assertRaises(ScenarioMismatchError):
                capture.record_segments(p, only=["S301-001"])
            self.assertEqual(calls["n"], 1)
            self.assertEqual(load_state(p)["status"], "revision_required")
        finally:
            capture.ADAPTERS["fixture.render"] = original

    def test_jianying_voice_requires_manual_confirmation_before_final_approval(self):
        p = self.make_project()
        path = p / "project.yaml"
        path.write_text(path.read_text(encoding="utf-8").replace("final_voice: windows", "final_voice: jianying"), encoding="utf-8")
        project_mod.freeze_project(p, "Unit Test")
        state = load_state(p)
        render_dir = p / "releases" / "r001" / "renders" / "v01"
        draft_dir = p / "fake_draft"
        render_dir.mkdir(parents=True)
        draft_dir.mkdir()
        write_json(
            draft_dir / "demo_video_draft_manifest.json",
            {"release_id": "r001", "render_dir": str(render_dir)},
        )
        state["render_dir"] = str(render_dir)
        state["draft_dir"] = str(draft_dir)
        save_state(p, state)
        confirmation = confirm_native_voice(p, "Video Owner")
        self.assertIn("手动", confirmation["text"])
        self.assertEqual(load_state(p)["status"], "native_voice_confirmed")
        with self.assertRaisesRegex(GateError, "必须先对当前版本运行 verify"):
            approve_final(p, "Video Owner")


class AssetTests(unittest.TestCase):
    def test_missing_environment_reports_exact_configuration_steps(self):
        p = Path(tempfile.mkdtemp(prefix="dv_preflight_test_"))
        shutil.copytree(FIXTURE, p / "project", ignore=shutil.ignore_patterns("project.lock", ".demo-video"))
        project = load_project(p / "project")
        with mock.patch.object(environment, "find_chrome", return_value=None), \
             mock.patch.object(environment, "find_jianying", return_value=None), \
             mock.patch.object(environment, "find_ffmpeg", return_value=None):
            report = environment.detect_environment(project)
        items = {x["item"] for x in report["missing"]}
        self.assertIn("Google Chrome 或 Microsoft Edge", items)
        self.assertIn("剪映专业版", items)
        self.assertIn("FFmpeg", items)
        self.assertFalse(report["ready"])
        text = environment.format_preflight(report)
        self.assertIn("配置：", text)
        self.assertIn("DV_CHROME", text)
        self.assertIn("本地配置：", text)

    def test_env_file_is_loaded_with_precedence_and_never_reported(self):
        work = Path(tempfile.mkdtemp(prefix="dv_config_"))
        env_file = work / "local.env"
        env_file.write_text(
            "# local config\n"
            "export TEST_TOOL_PATH = \"C:/Program Files/Demo/app.exe\"\n"
            "FILE_ONLY_SECRET=from-file # trailing comment\n"
            "FILE_WITH_HASH=\"a # b\"\n"
            "EMPTY_VALUE=\n",
            encoding="utf-8",
        )
        with mock.patch.dict(
            os.environ,
            {"DV_ENV_FILE": str(env_file), "PROCESS_SECRET": "from-process"},
            clear=False,
        ):
            self.assertEqual(config_mod.get_value("TEST_TOOL_PATH"), "C:/Program Files/Demo/app.exe")
            self.assertEqual(config_mod.get_value("FILE_ONLY_SECRET"), "from-file")
            self.assertEqual(config_mod.get_value("FILE_WITH_HASH"), "a # b")
            self.assertEqual(config_mod.get_value("PROCESS_SECRET"), "from-process")
            self.assertEqual(capture._resolve_value("${ENV:FILE_ONLY_SECRET}"), "from-file")
            self.assertEqual(capture._resolve_value("${ENV:PROCESS_SECRET}"), "from-process")
            description = config_mod.describe_config()
        self.assertTrue(description["exists"])
        self.assertIn("FILE_ONLY_SECRET", description["loaded_keys"])
        serialized = json.dumps(description, ensure_ascii=False)
        self.assertNotIn("from-file", serialized)
        self.assertNotIn("from-process", serialized)

    def test_ffmpeg_falls_back_to_imageio_without_local_binary(self):
        empty_assets = Path(tempfile.mkdtemp(prefix="dv_ffmpeg_"))
        with mock.patch.object(environment, "get_value", return_value=None), \
             mock.patch.object(environment, "ASSETS", empty_assets):
            path = environment.find_ffmpeg()
        self.assertIsNotNone(path)
        self.assertTrue(Path(path).is_file())

    def test_presets_define_bundled_font_and_three_roles(self):
        out = Path(tempfile.mkdtemp(prefix="dv_presets_"))
        manifest = build_asset_presets(out)
        self.assertEqual({p["key"] for p in manifest["presets"]}, {"T1", "T2", "T3"})
        tokens = load_tokens()
        for item in manifest["presets"]:
            path = out / item["file"]
            payload = json.loads(path.read_text(encoding="utf-8"))
            cover = Path(payload["cover_image_path"])
            self.assertFalse(cover.is_absolute())
            self.assertEqual(cover.name, item["cover"])
            self.assertTrue((out / cover).is_file())
            style = payload["style"]
            palette = tokens[{"T1": "subtitle", "T2": "chapter", "T3": "review"}[item["key"]]]
            self.assertEqual(style["font_name"], "Noto Sans CJK SC")
            self.assertEqual(style["font_resource_id"], "")
            self.assertEqual(style["font_size"], palette["jianying_font_size"])
            self.assertEqual(style["scale_x"], palette["jianying_scale"])
            self.assertEqual(style["scale_y"], palette["jianying_scale"])
            self.assertEqual(style["transform_y"], palette["jianying_transform_y"])
            self.assertEqual(style["frame_width"], palette["jianying_frame_width"])
            self.assertEqual(style["frame_height"], palette["jianying_frame_height"])
            self.assertEqual(
                style["frame_vertical_offset"],
                palette["jianying_frame_vertical_offset"],
            )

    def test_obs_scene_uses_local_monitor_and_preserves_aspect(self):
        monitors = enumerate_monitors()
        if not monitors:
            self.skipTest("No active display on test host")
        out = Path(tempfile.mkdtemp(prefix="dv_obs_test_"))
        report = render_obs_files(out, monitor=monitors[0], output_recording_dir=out / "rec")
        scene = json.loads((out / "scene.json").read_text(encoding="utf-8"))
        item = scene["sources"][0]["settings"]["items"][0]
        w, h = monitors[0]["width"], monitors[0]["height"]
        expected = min(1920 / w, 1080 / h)
        self.assertAlmostEqual(item["scale"]["x"], expected, places=5)
        self.assertEqual(scene["sources"][1]["settings"]["monitor_id"], monitors[0]["monitor_id"])
        basic = (out / "profile" / "basic.ini").read_text(encoding="utf-8")
        self.assertIn("RecTracks=1", basic)
        self.assertIn("BaseCX=1920", basic)
        self.assertIn("RecRBSize=512", basic)
        self.assertIn("RecSplitFileTime=15", basic)
        self.assertNotIn("F11", basic)

    def test_obs_apply_backs_up_existing_profile_and_same_name_scene(self):
        work = Path(tempfile.mkdtemp(prefix="dv_obs_apply_"))
        appdata = work / "appdata"
        profiles = appdata / "obs-studio" / "basic" / "profiles" / obs_setup.PROFILE_NAME
        scenes = appdata / "obs-studio" / "basic" / "scenes"
        profiles.mkdir(parents=True)
        scenes.mkdir(parents=True)
        (profiles / "basic.ini").write_text("original-profile", encoding="utf-8")
        old_scene = scenes / f"{obs_setup.SCENE_NAME}.json"
        old_scene.write_text('{"original": true}', encoding="utf-8")
        monitor = {
            "index": 0,
            "name": "Test Monitor",
            "device_name": "DISPLAY1",
            "monitor_id": "test-monitor-id",
            "primary": True,
            "width": 1920,
            "height": 1080,
            "position_x": 0,
            "position_y": 0,
        }
        out = work / "generated"
        fake_run = mock.Mock(return_value=mock.Mock(stdout="0"))
        with mock.patch.object(obs_setup, "enumerate_monitors", return_value=[monitor]), \
             mock.patch.object(obs_setup, "find_obs", return_value=Path("obs64.exe")), \
             mock.patch.object(obs_setup.subprocess, "run", fake_run), \
             mock.patch.dict(os.environ, {"APPDATA": str(appdata)}):
            report = obs_setup.setup_obs(out, apply=True)
        profile_backup = Path(report["applied"]["profile_backup"])
        scene_backup = Path(report["applied"]["scene_backup"])
        self.assertTrue(profile_backup.is_dir())
        self.assertEqual(
            (profile_backup / "basic.ini").read_text(encoding="utf-8"),
            "original-profile",
        )
        self.assertTrue(scene_backup.is_file())
        self.assertEqual(scene_backup.read_text(encoding="utf-8"), '{"original": true}')
        applied_scene = json.loads(old_scene.read_text(encoding="utf-8"))
        self.assertEqual(applied_scene["name"], obs_setup.SCENE_NAME)

    def test_draft_structure_rejects_missing_manifest_bad_track_and_clean_hash(self):
        work = Path(tempfile.mkdtemp(prefix="dv_draft_structure_"))
        draft_dir = work / "draft"
        resources = draft_dir / "Resources"
        resources.mkdir(parents=True)
        clean = resources / "v1_S301-001.mp4"
        clean.write_bytes(b"clean-video")
        tokens = load_tokens()
        track_names = tokens["tracks"]
        content = {
            "materials": {
                "videos": [
                    {
                        "path": str(clean),
                        "material_name": clean.name,
                    }
                ]
            },
            "tracks": [
                {"name": track_names["V1"], "type": "video", "segments": [{}]},
                {"name": track_names["V2"], "type": "video", "segments": []},
                {"name": track_names["T1"], "type": "text", "segments": [{}]},
                {"name": track_names["T2"], "type": "text", "segments": [{}]},
                {"name": track_names["T3"], "type": "text", "segments": []},
                {"name": track_names["A1"], "type": "audio", "segments": [{}]},
            ],
        }
        content_path = draft_dir / "draft_content.json"
        write_json(content_path, content)
        expected_clean = {clean.name: sha256_file(clean)}
        expected_counts = {"V1": 1, "T1": 1, "T2": 1, "T3": 0, "A1": 1}

        with self.assertRaisesRegex(GateError, "draft_meta_info.json"):
            draft.verify_draft_structure(
                draft_dir,
                content_path,
                expected_clean=expected_clean,
                expected_counts=expected_counts,
            )
        write_json(draft_dir / "draft_meta_info.json", {"draft_name": "test"})
        report = draft.verify_draft_structure(
            draft_dir,
            content_path,
            expected_clean=expected_clean,
            expected_counts=expected_counts,
        )
        self.assertTrue(report["all_materials_inside_and_exist"])

        wrong_type = copy.deepcopy(content)
        wrong_type["tracks"][2]["type"] = "video"
        write_json(content_path, wrong_type)
        with self.assertRaisesRegex(GateError, "类型应为 text"):
            draft.verify_draft_structure(
                draft_dir,
                content_path,
                expected_clean=expected_clean,
                expected_counts=expected_counts,
            )

        content["tracks"][2]["type"] = "text"
        write_json(content_path, content)
        with self.assertRaisesRegex(GateError, "哈希与渲染底轨不一致"):
            draft.verify_draft_structure(
                draft_dir,
                content_path,
                expected_clean={clean.name: "0" * 64},
                expected_counts=expected_counts,
            )


class ContractTests(unittest.TestCase):
    def test_contract_covers_parser_and_declares_boundaries(self):
        payload = contract_mod.build_contract()
        parser = dv_cli.build_parser()
        subparsers = next(
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        )
        parser_commands = set(subparsers.choices)
        contract_commands = {item["name"] for item in payload["commands"]}
        self.assertEqual(parser_commands, contract_commands)
        self.assertEqual(payload["schema"], contract_mod.CONTRACT_SCHEMA)
        self.assertEqual(payload["contract_version"], contract_mod.CONTRACT_VERSION)

        flat_flow: list[str] = []
        for step in payload["fixed_flow"]:
            flat_flow.extend(step["commands"])
        self.assertEqual(
            flat_flow,
            [
                "init",
                "validate",
                "preflight",
                "freeze",
                "record",
                "voice",
                "render",
                "draft",
                "verify",
                "approve-final",
            ],
        )

        env_ids = {item["id"] for item in payload["environment"]}
        self.assertTrue(
            {
                "os",
                "python",
                "python_packages",
                "ffmpeg",
                "chrome",
                "obs",
                "jianying",
                "fonts",
                "windows_tts",
            }.issubset(env_ids)
        )
        package_req = next(item for item in payload["environment"] if item["id"] == "python_packages")
        self.assertIn("Pillow==10.4.0", package_req["packages"])
        self.assertIn("playwright==1.52.0", package_req["packages"])
        self.assertIn("imageio-ffmpeg==0.6.0", package_req["packages"])
        config_contract = payload["configuration"]
        self.assertEqual(config_contract["env_file"], ".env")
        self.assertEqual(config_contract["template"], ".env.example")
        self.assertIs(config_contract["committed"], False)
        self.assertIn("DV_JIANYING_DRAFTS", config_contract["variables"])

        redline_ids = {item["id"] for item in payload["immutable_redlines"]}
        self.assertTrue(
            {
                "business_only",
                "native_theme",
                "clean_v1",
                "no_bug_masking",
                "no_overwrite",
                "no_secret_leak",
                "no_jianying_gui_or_bypass",
                "no_zip",
                "manual_gates",
                "external_tools_isolated",
                "revision_isolation",
            }.issubset(redline_ids)
        )

        advisory = payload["quality_advisory"]
        self.assertIs(advisory["blocking"], False)
        self.assertEqual(
            advisory["checks"],
            ["long_static_hold", "long_silence_gap", "unmapped_segment"],
        )
        self.assertGreater(float(advisory["static_hint_seconds"]), 0)
        self.assertGreater(float(advisory["silence_hint_seconds"]), 0)

        external = payload["external_skills"]
        self.assertIs(external["policy"]["runtime_dependency"], False)
        self.assertIs(external["policy"]["auto_install"], False)
        self.assertIs(external["policy"]["auto_network"], False)
        self.assertEqual(external["snapshot_date"], "2026-12-18")
        self.assertEqual(external["counts"]["total"], len(external["skills"]))
        self.assertGreaterEqual(external["counts"]["deep"], 7)
        self.assertTrue(Path(SKILL_ROOT / external["catalog"]).is_file())

        self.assertIs(payload["delivery_policy"]["zip"], False)
        self.assertIs(payload["delivery_policy"]["manual_review_required"], True)
        self.assertIs(payload["delivery_policy"]["jianying_gui_automation"], False)
        self.assertIs(payload["delivery_policy"]["jianying_encrypted_draft_rewrite"], False)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dv_cli.main(["contract", "--json"])
        self.assertEqual(code, 0)
        cli_payload = json.loads(out.getvalue())
        self.assertEqual(
            {item["name"] for item in cli_payload["commands"]},
            parser_commands,
        )

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dv_cli.main(["contract", "--list-external", "--json"])
        self.assertEqual(code, 0)
        listing = json.loads(out.getvalue())
        self.assertGreaterEqual(len(listing["skills"]), 15)
        self.assertFalse(listing["policy"]["runtime_dependency"])

        detail = contract_mod.external_skill_detail("ffmpeg-skill")
        self.assertEqual(detail["skill"]["id"], "ffmpeg-skill")
        self.assertFalse(detail["policy"]["runtime_dependency"])
        with self.assertRaises(DVError):
            contract_mod.external_skill_detail("definitely-not-registered")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                dv_cli.main(["contract", "--external", "definitely-not-registered"]),
                2,
            )

    def test_external_catalog_entries_are_complete_and_dated(self):
        catalog_path = SKILL_ROOT / "assets" / "research" / "external-skills.json"
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
        self.assertRegex(str(raw.get("snapshot_date")), r"^\d{4}-\d{2}-\d{2}$")
        policy = raw.get("policy") or {}
        self.assertIs(policy.get("runtime_dependency"), False)
        self.assertIs(policy.get("auto_install"), False)
        self.assertIs(policy.get("network_access_from_core"), False)
        self.assertEqual(policy.get("activation"), "explicit-user-request-only")
        self.assertTrue(policy.get("safe_workspace"))

        stage_keys = set(raw.get("stage_labels") or {})
        self.assertGreaterEqual(len(stage_keys), 5)
        required_fields = {
            "id",
            "name",
            "url",
            "stars",
            "license",
            "review_depth",
            "stages",
            "use_when",
            "strengths",
            "borrowed",
            "integrated_as",
            "optional_use",
            "limits",
            "copy_policy",
        }
        allowed_depths = {"deep", "overview", "link-only"}
        allowed_copy = {"concept-only", "link-only"}
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()
        deep_ids: set[str] = set()
        for skill in raw["skills"]:
            self.assertTrue(required_fields.issubset(skill.keys()), skill.get("id"))
            sid = str(skill["id"]).strip()
            url = str(skill["url"]).strip()
            self.assertNotIn(sid, seen_ids)
            self.assertNotIn(url, seen_urls)
            seen_ids.add(sid)
            seen_urls.add(url)
            self.assertTrue(url.startswith("https://github.com/"), url)
            self.assertTrue(str(skill["stars"]).strip())
            self.assertTrue(str(skill["license"]).strip())
            self.assertIn(skill["review_depth"], allowed_depths)
            self.assertIn(skill["copy_policy"], allowed_copy)
            self.assertTrue(skill["stages"])
            self.assertTrue(set(skill["stages"]).issubset(stage_keys))
            self.assertIsInstance(skill["strengths"], list)
            self.assertTrue(skill["strengths"])
            self.assertIsInstance(skill["borrowed"], list)
            self.assertTrue(skill["borrowed"])
            self.assertIsInstance(skill["integrated_as"], list)
            self.assertTrue(str(skill["use_when"]).strip())
            self.assertTrue(str(skill["optional_use"]).strip())
            self.assertTrue(str(skill["limits"]).strip())
            if skill["review_depth"] == "deep":
                deep_ids.add(sid)
                self.assertRegex(str(skill.get("commit") or ""), r"^[0-9a-f]{40}$")
                self.assertEqual(skill["copy_policy"], "concept-only")
                self.assertTrue(skill["integrated_as"])

        self.assertTrue(
            {
                "ffmpeg-skill",
                "video-recap-skills",
                "oil-studio-skill",
                "demo-director",
                "demo-video-playbook",
                "editing-videos",
                "capcut-mate",
            }.issubset(deep_ids)
        )
        self.assertGreaterEqual(len(raw["skills"]), 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
