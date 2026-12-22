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
from dvlib import capture, common, config as config_mod, contract as contract_mod, draft, environment, master_style, media, narrator, obs_setup, presets as presets_mod, project as project_mod, render, tls_pin  # noqa: E402
from dvlib.common import (  # noqa: E402
    DVError,
    EnvironmentDriftError,
    GateError,
    ProductBugError,
    ScenarioMismatchError,
    export_background_offset,
    load_master_style,
    load_project,
    load_state,
    load_tokens,
    project_lock,
    save_state,
    sha256_file,
    style_hash,
    write_json,
)
from dvlib.obs_setup import enumerate_monitors, render_obs_files  # noqa: E402
from dvlib.presets import build_asset_presets, install_presets  # noqa: E402
from dvlib.verify import (  # noqa: E402
    _quality_advisory,
    _sample_frames,
    _voice_confirmation_valid,
    approve_final,
    confirm_native_voice,
)


FIXTURE = SKILL_ROOT / "tests" / "fixtures" / "smoke_project"


def write_tone_wav(
    path: Path,
    *,
    seconds: float = 0.6,
    sample_rate: int = 48000,
    channels: int = 2,
    silent: bool = False,
    frequency: float = 440.0,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(seconds * sample_rate)
    payload = bytearray()
    for index in range(frames):
        sample = 0 if silent else int(9000 * math.sin(2 * math.pi * frequency * index / sample_rate))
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

    def test_explicit_three_level_titles_validate_and_default_stays_level2(self):
        p = self.make_project()
        data = load_project(p)
        default_titles = project_mod.resolve_titles(data)
        self.assertEqual(len(default_titles), 1)
        self.assertEqual(default_titles[0]["level"], 2)
        self.assertEqual(default_titles[0]["segment_id"], "S301-001")
        self.assertEqual(default_titles[0]["text"], "3.1  标准任务分派")

        data["titles"] = [
            {"level": 1, "text": "智能调度演示系统", "segment_id": "S301-001"},
            {"level": 2, "text": "3.1  标准任务分派", "segment_id": "S301-002"},
            {"level": 3, "text": "采场分配明细", "segment_id": "S302-001"},
        ]
        self.assertEqual(project_mod.validate_project(data), [])
        resolved = project_mod.resolve_titles(data)
        self.assertEqual([item["level"] for item in resolved], [1, 2, 3])
        self.assertEqual(
            [item["role"] for item in resolved],
            ["heading_1", "chapter", "heading_3"],
        )

        bad_level = copy.deepcopy(data)
        bad_level["titles"][0]["level"] = 4
        self.assertTrue(
            any("level 必须是 1、2 或 3" in e for e in project_mod.validate_project(bad_level))
        )

        bad_h2_format = copy.deepcopy(data)
        bad_h2_format["titles"][1]["text"] = "标准任务分派"
        self.assertTrue(
            any("二级标题必须采用" in e for e in project_mod.validate_project(bad_h2_format))
        )

        unknown_segment = copy.deepcopy(data)
        unknown_segment["titles"][2]["segment_id"] = "S999-001"
        self.assertTrue(
            any("不存在的 segment" in e for e in project_mod.validate_project(unknown_segment))
        )

        overlapping_title = copy.deepcopy(data)
        overlapping_title["titles"][1]["segment_id"] = "S301-001"
        self.assertTrue(
            any("同一段起点最多承载一个标题" in e for e in project_mod.validate_project(overlapping_title))
        )

        empty_titles = copy.deepcopy(data)
        empty_titles["titles"] = []
        self.assertTrue(
            any("titles 必须是非空列表" in e for e in project_mod.validate_project(empty_titles))
        )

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
        self.assertEqual(project_mod.validate_project(data), [])

        bad_scale = copy.deepcopy(data)
        bad_scale["chapters"][0]["segments"][1]["reframes"][0]["scale"] = 1.01
        self.assertTrue(
            any("scale 必须在" in e for e in project_mod.validate_project(bad_scale))
        )

        too_large = copy.deepcopy(data)
        too_large["chapters"][0]["segments"][1]["reframes"][0]["scale"] = 1.26
        self.assertTrue(
            any("scale 必须在 1.1 到 1.25" in e for e in project_mod.validate_project(too_large))
        )

        too_long = copy.deepcopy(data)
        too_long["chapters"][0]["segments"][1]["reframes"][0]["duration_seconds"] = 4.1
        self.assertTrue(
            any("不得超过 4.0 秒" in e for e in project_mod.validate_project(too_long))
        )

        over_limit = copy.deepcopy(data)
        over_limit["chapters"][0]["segments"][1]["reframes"].append({
            "center": [1240, 360],
            "scale": 1.2,
            "start_seconds": 4.0,
            "duration_seconds": 1.0,
        })
        self.assertTrue(
            any("再取景超过每段上限 1" in e for e in project_mod.validate_project(over_limit))
        )

        missing_type = copy.deepcopy(data)
        missing_type["chapters"][0]["segments"][1].pop("reframe_target_type")
        self.assertTrue(
            any("必须填写 reframe_target_type" in e for e in project_mod.validate_project(missing_type))
        )

        forbidden_type = copy.deepcopy(data)
        forbidden_type["chapters"][0]["segments"][1]["reframe_target_type"] = "input"
        self.assertTrue(
            any("允许值为" in e for e in project_mod.validate_project(forbidden_type))
        )

        missing_context = copy.deepcopy(data)
        missing_context["chapters"][0]["segments"][1].pop("reframe_context_rect")
        self.assertTrue(
            any("reframe_context_rect 必须是" in e for e in project_mod.validate_project(missing_context))
        )

        clipped_context = copy.deepcopy(data)
        clipped_context["chapters"][0]["segments"][1]["reframe_context_rect"] = [10, 10, 100, 100]
        self.assertTrue(
            any("会把必要上下文裁出画面" in e for e in project_mod.validate_project(clipped_context))
        )

        disabled = copy.deepcopy(data)
        disabled["reframe_enabled"] = False
        self.assertTrue(
            any("未显式设置 reframe_enabled" in e for e in project_mod.validate_project(disabled))
        )
        missing_flag = copy.deepcopy(data)
        missing_flag.pop("reframe_enabled")
        self.assertTrue(
            any("未显式设置 reframe_enabled" in e for e in project_mod.validate_project(missing_flag))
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

        too_many_segments = copy.deepcopy(data)
        second_segment = too_many_segments["chapters"][1]["segments"][0]
        second_segment["reframes"] = [{
            "center": [1240, 360],
            "scale": 1.2,
            "start_seconds": 2.5,
            "duration_seconds": 1.0,
        }]
        second_segment["reframe_target_type"] = "report_metric"
        second_segment["reframe_context_rect"] = [900, 200, 500, 200]
        self.assertTrue(
            any(
                "超过项目比例上限 25%" in e
                for e in project_mod.validate_project(too_many_segments)
            )
        )

        batch_timeline = copy.deepcopy(data)
        batch_segment = batch_timeline["chapters"][0]["segments"][1]
        batch_segment["narration"] = "甲。"
        batch_segment["reframes"] = [{
            "center": [1240, 360],
            "scale": 1.2,
            "start_seconds": 0.3,
            "duration_seconds": 4.0,
        }]
        voice_segments = [
            {
                "id": segment["id"],
                "duration": 0.4,
                "wav": str(p / f"{segment['id']}.wav"),
            }
            for chapter in batch_timeline["chapters"]
            for segment in chapter["segments"]
        ]
        with self.assertRaisesRegex(GateError, "批量全屏再取景"):
            narrator.build_timeline(batch_timeline, {"segments": voice_segments}, "r001")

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
                    "opening_title": True,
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
        self.assertTrue(first["opening_title"])
        self.assertNotIn("title_frames", timeline["segments"][1])
        self.assertFalse(timeline["segments"][1]["opening_title"])
        self.assertTrue(timeline["segments"][2]["chapter_first"])
        self.assertFalse(timeline["segments"][2]["opening_title"])
        self.assertNotIn("title_frames", timeline["segments"][2])

    def test_explicit_titles_schedule_on_segments_without_t2_overlap(self):
        p = self.make_project()
        data = load_project(p)
        data.pop("_root", None)
        data["titles"] = [
            {"level": 1, "text": "智能调度演示系统", "segment_id": "S301-001"},
            {"level": 2, "text": "3.1  标准任务分派", "segment_id": "S301-002"},
            {"level": 3, "text": "采场分配明细", "segment_id": "S302-001"},
        ]
        self.write_project(p, data)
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
        timeline = narrator.build_timeline(project, {"segments": voice_segments}, "r001")
        segments = timeline["segments"]
        self.assertEqual([s["id"] for s in segments], ["S301-001", "S301-002", "S302-001", "S302-002"])
        self.assertEqual([len(s["titles"]) for s in segments], [1, 1, 1, 0])
        self.assertEqual([s["titles"][0]["level"] for s in segments[:3]], [1, 2, 3])
        intervals = []
        for segment in segments[:3]:
            self.assertEqual(segment["titles"][0]["start_frame"], 0)
            self.assertEqual(segment["titles"][0]["duration_seconds"], 2.5)
            self.assertGreaterEqual(segment["duration_seconds"], 2.5)
            intervals.append(
                (
                    segment["start_seconds"],
                    segment["start_seconds"] + segment["titles"][0]["duration_seconds"],
                )
            )
        for previous, current in zip(intervals, intervals[1:]):
            self.assertGreaterEqual(current[0] + 1e-9, previous[1])
        self.assertFalse(segments[3]["has_title"])
        self.assertEqual(segments[3]["titles"], [])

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
            overrides["segments"]["S301-001"]["normalized_sha256"],
            sha256_file(imported_path),
        )
        self.assertEqual(
            overrides["segments"]["S301-001"]["text_sha256"],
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


    def test_actual_audio_timing_ignores_reading_floor(self):
        tokens = load_tokens()
        duration = narrator.segment_duration_seconds(
            "这是一个测试讲解词",
            audio_duration=0.3,
            units=10.0,
            hold_seconds=0.0,
            tokens=tokens,
            timing_source="actual_audio",
            lead_seconds=0.15,
            tail_seconds=0.15,
        )
        # actual_audio: max(0.3 + 0.15 + 0.15, 0.0) + 0.0 = 0.6
        self.assertAlmostEqual(duration, 0.6, places=6)
        # reading_floor formula would be: max(10/4.0+0.6, 0.6) + 0 = 3.1
        reading_duration = narrator.segment_duration_seconds(
            "这是一个测试讲解词",
            audio_duration=0.3,
            units=10.0,
            hold_seconds=0.0,
            tokens=tokens,
            timing_source="reading_floor",
        )
        self.assertAlmostEqual(reading_duration, 3.1, places=6)
        self.assertLess(duration, reading_duration)

    def test_actual_audio_timing_respects_visual_floor(self):
        tokens = load_tokens()
        duration = narrator.segment_duration_seconds(
            "短句",
            audio_duration=0.2,
            units=2.0,
            hold_seconds=0.0,
            tokens=tokens,
            visual_duration_seconds=5.0,
            timing_source="actual_audio",
            lead_seconds=0.15,
            tail_seconds=0.15,
        )
        self.assertAlmostEqual(duration, 5.0, places=6)

    def test_prepare_jianying_voice_writes_mapping_without_apply(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")

        # Create a fake textReading directory with clips named in generation order.
        draft_dir = p / "fake_draft"
        text_reading = draft_dir / "textReading"
        text_reading.mkdir(parents=True)
        project = load_project(p)
        for i, segment in enumerate(
            [s for c in project["chapters"] for s in c["segments"]]
        ):
            write_tone_wav(
                text_reading / f"{i + 1:02d}_{segment['id']}.wav",
                seconds=0.5 + i * 0.1,
                sample_rate=16000,
                channels=1,
                frequency=300.0 + i * 100.0,
            )

        from dvlib import voice_matcher
        result = voice_matcher.prepare_jianying_voice(
            p,
            draft_dir=str(draft_dir),
            voice_name="新闻女声",
        )
        self.assertEqual(result["status"], "draft")
        self.assertEqual(result["segment_count"], 4)
        mapping_path = p / ".demo-video" / "voice_mapping.json"
        self.assertTrue(mapping_path.is_file())
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        self.assertEqual(mapping["voice_name"], "新闻女声")
        self.assertEqual(len(mapping["segments"]), 4)
        seg_ids = [row["segment_id"] for row in mapping["segments"]]
        self.assertEqual(seg_ids, sorted(seg_ids))

    def test_prepare_jianying_voice_apply_rejects_missing_source(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        draft_dir = p / "fake_draft"
        text_reading = draft_dir / "textReading"
        text_reading.mkdir(parents=True)
        project = load_project(p)
        for i, segment in enumerate(
            [s for c in project["chapters"] for s in c["segments"]]
        ):
            write_tone_wav(
                text_reading / f"{i + 1:02d}_{segment['id']}.wav",
                seconds=0.5,
                sample_rate=16000,
                channels=1,
                frequency=300.0 + i * 100.0,
            )

        from dvlib import voice_matcher
        voice_matcher.prepare_jianying_voice(p, draft_dir=str(draft_dir))
        # Delete the source WAVs and verify apply fails because no candidates can be collected.
        for wav in text_reading.glob("*.wav"):
            wav.unlink()
        with self.assertRaisesRegex(GateError, "没有 WAV 文件"):
            voice_matcher.prepare_jianying_voice(
                p,
                draft_dir=str(draft_dir),
                apply=True,
                approved_by="Test Reviewer",
            )

    def test_prepare_jianying_voice_apply_requires_approved_by(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        draft_dir = p / "fake_draft"
        text_reading = draft_dir / "textReading"
        text_reading.mkdir(parents=True)
        project = load_project(p)
        for i, segment in enumerate(
            [s for c in project["chapters"] for s in c["segments"]]
        ):
            write_tone_wav(
                text_reading / f"{i + 1:02d}_{segment['id']}.wav",
                seconds=0.5,
                sample_rate=16000,
                channels=1,
                frequency=300.0 + i * 100.0,
            )

        from dvlib import voice_matcher
        voice_matcher.prepare_jianying_voice(p, draft_dir=str(draft_dir))
        with self.assertRaisesRegex(GateError, "approved-by"):
            voice_matcher.prepare_jianying_voice(
                p,
                draft_dir=str(draft_dir),
                apply=True,
                approved_by="",
            )

    def _make_reference_durations(self, p: Path, project: dict) -> dict[str, float]:
        """Create a reference_voice manifest with distinct per-segment durations."""
        matcher_dir = p / ".demo-video" / "jianying_voice" / "reference_voice"
        matcher_dir.mkdir(parents=True, exist_ok=True)
        durations: dict[str, float] = {}
        for i, segment in enumerate(
            [s for c in project["chapters"] for s in c["segments"]]
        ):
            dur = 4.0 + i * 0.5
            durations[segment["id"]] = dur
        write_json(
            matcher_dir / "manifest.json",
            {"schema": 1, "segments": [{"id": sid, "duration": d} for sid, d in durations.items()]},
        )
        return durations

    def test_prepare_jianying_voice_binds_by_duration_sort(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        draft_dir = p / "fake_draft"
        text_reading = draft_dir / "textReading"
        text_reading.mkdir(parents=True)
        project = load_project(p)
        flat = [s for c in project["chapters"] for s in c["segments"]]
        # Clip durations follow the same ascending order as reference durations.
        for i, _segment in enumerate(flat):
            write_tone_wav(
                text_reading / f"clip_{i}.wav",
                seconds=3.2 + i * 0.4,
                sample_rate=16000,
                channels=1,
                frequency=300.0 + i * 100.0,
            )
        self._make_reference_durations(p, project)
        from dvlib import voice_matcher
        result = voice_matcher.prepare_jianying_voice(
            p,
            draft_dir=str(draft_dir),
            binding="duration",
        )
        self.assertEqual(result["status"], "draft")
        self.assertEqual(result["segment_count"], 4)
        mapping = json.loads(
            (p / ".demo-video" / "voice_mapping.json").read_text(encoding="utf-8")
        )
        for row in mapping["segments"]:
            self.assertEqual(row["binding"], "duration_sort")
            self.assertIn("reference_duration", row)
            self.assertIn("ratio", row)
            # k-th shortest candidate maps to k-th shortest reference segment.
        self.assertEqual(
            mapping["segments"][0]["segment_id"], flat[0]["id"]
        )

    def test_prepare_jianying_voice_duration_sort_ratio_gate_blocks(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        draft_dir = p / "fake_draft"
        text_reading = draft_dir / "textReading"
        text_reading.mkdir(parents=True)
        project = load_project(p)
        flat = [s for c in project["chapters"] for s in c["segments"]]
        # First clip is far too short relative to the first reference duration.
        write_tone_wav(
            text_reading / "clip_0.wav",
            seconds=0.3,
            sample_rate=16000,
            channels=1,
            frequency=300.0,
        )
        for i, _segment in enumerate(flat[1:], start=1):
            write_tone_wav(
                text_reading / f"clip_{i}.wav",
                seconds=3.2 + i * 0.4,
                sample_rate=16000,
                channels=1,
                frequency=300.0 + i * 100.0,
            )
        self._make_reference_durations(p, project)
        from dvlib import voice_matcher
        with self.assertRaisesRegex(GateError, "时长比"):
            voice_matcher.prepare_jianying_voice(
                p,
                draft_dir=str(draft_dir),
                binding="duration",
            )

    def test_prepare_jianying_voice_prefers_order_over_duration_sort(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        draft_dir = p / "fake_draft"
        text_reading = draft_dir / "textReading"
        text_reading.mkdir(parents=True)
        project = load_project(p)
        flat = [s for c in project["chapters"] for s in c["segments"]]
        # Clips carry ordered filenames; durations are scrambled.
        for i, _segment in enumerate(flat):
            write_tone_wav(
                text_reading / f"{i + 1:02d}_{flat[i]['id']}.wav",
                seconds=3.2 + i * 0.4,
                sample_rate=16000,
                channels=1,
                frequency=300.0 + i * 100.0,
            )
        self._make_reference_durations(p, project)
        from dvlib import voice_matcher
        result = voice_matcher.prepare_jianying_voice(
            p,
            draft_dir=str(draft_dir),
        )
        mapping = json.loads(
            (p / ".demo-video" / "voice_mapping.json").read_text(encoding="utf-8")
        )
        self.assertEqual(result["binding"], "auto")
        self.assertEqual(mapping["segments"][0]["binding"], "order")

    def test_prepare_jianying_voice_duration_sort_tie_break_resolves(self):
        from dvlib import voice_matcher
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        project = load_project(p)
        flat = [s for c in project["chapters"] for s in c["segments"]]
        candidates = [
            {
                "normalized_path": f"candidate_{i}.wav",
                "duration": duration,
                "source_path": f"clip_{i}.wav",
                "source_sha256": f"src{i}",
                "normalized_sha256": f"norm{i}",
            }
            for i, duration in enumerate([3.2, 3.6, 4.0, 4.0])
        ]
        reference = {flat[i]["id"]: d for i, d in enumerate([4.0, 4.5, 5.0, 5.5])}
        mapping = voice_matcher.match_candidates_to_segments_by_duration(
            candidates,
            project,
            reference,
            ratio_min=0.6,
            ratio_max=0.95,
            tie_break={
                flat[2]["id"]: "candidate_2.wav",
                flat[3]["id"]: "candidate_3.wav",
            },
        )
        by_id = {row["segment_id"]: row for row in mapping}
        self.assertEqual(by_id[flat[2]["id"]]["candidate_path"], "candidate_2.wav")
        self.assertEqual(by_id[flat[3]["id"]]["candidate_path"], "candidate_3.wav")
        # Non-tied segments still bind by duration order.
        self.assertEqual(by_id[flat[0]["id"]]["candidate_path"], "candidate_0.wav")
        self.assertEqual(by_id[flat[1]["id"]]["candidate_path"], "candidate_1.wav")
        # Ties without an explicit tie-break must be rejected.
        with self.assertRaisesRegex(GateError, "tie-break"):
            voice_matcher.match_candidates_to_segments_by_duration(
                candidates,
                project,
                reference,
                ratio_min=0.6,
                ratio_max=0.95,
            )

    def test_prepare_jianying_voice_binds_by_explicit_order(self):
        p = self.make_project()
        project_mod.freeze_project(p, "Unit Test")
        draft_dir = p / "fake_draft"
        text_reading = draft_dir / "textReading"
        text_reading.mkdir(parents=True)
        project = load_project(p)
        flat = [s for c in project["chapters"] for s in c["segments"]]
        for i, _segment in enumerate(flat):
            write_tone_wav(
                text_reading / f"clip_{i}.wav",
                seconds=0.5 + i * 0.1,
                sample_rate=16000,
                channels=1,
                frequency=300.0 + i * 100.0,
            )
        from dvlib import voice_matcher
        order = [segment["id"] for segment in flat]
        result = voice_matcher.prepare_jianying_voice(
            p,
            draft_dir=str(draft_dir),
            order=order,
        )
        self.assertEqual(result["segment_count"], 4)
        mapping = json.loads(
            (p / ".demo-video" / "voice_mapping.json").read_text(encoding="utf-8")
        )
        # First clip binds to the first segment in generation order.
        self.assertEqual(mapping["segments"][0]["segment_id"], order[0])
        self.assertEqual(mapping["segments"][0]["binding"], "order")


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
        self.assertIn("手动对齐", confirmation["text"])
        self.assertIs(confirmation["alignment_confirmed"], True)
        self.assertEqual(load_state(p)["status"], "native_voice_confirmed")
        with self.assertRaisesRegex(GateError, "必须先对当前版本运行 verify"):
            approve_final(p, "Video Owner")

    def test_voice_confirmation_requires_alignment_confirmed_flag(self):
        p = self.make_project()
        path = p / "project.yaml"
        path.write_text(
            path.read_text(encoding="utf-8").replace("final_voice: windows", "final_voice: jianying"),
            encoding="utf-8",
        )
        project_mod.freeze_project(p, "Unit Test")
        state = load_state(p)
        render_dir = p / "releases" / "r001" / "renders" / "v01"
        draft_dir = p / "fake_draft"
        render_dir.mkdir(parents=True)
        draft_dir.mkdir()
        draft_manifest = draft_dir / "demo_video_draft_manifest.json"
        write_json(draft_manifest, {"release_id": "r001", "render_dir": str(render_dir)})
        state["render_dir"] = str(render_dir)
        state["draft_dir"] = str(draft_dir)

        def old_confirmation():
            return {
                "release_id": "r001",
                "render_dir": str(render_dir),
                "draft_dir": str(draft_dir),
                "draft_manifest_sha256": sha256_file(draft_manifest),
            }

        state["voice_confirmation"] = old_confirmation()
        save_state(p, state)
        self.assertFalse(_voice_confirmation_valid(state, "r001", render_dir, draft_dir, draft_manifest))

        state["voice_confirmation"] = {**old_confirmation(), "alignment_confirmed": True}
        save_state(p, state)
        self.assertTrue(_voice_confirmation_valid(state, "r001", render_dir, draft_dir, draft_manifest))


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

    def test_presets_lock_master_font_geometry_and_readonly_sources(self):
        out = Path(tempfile.mkdtemp(prefix="dv_presets_"))
        master = load_master_style()
        role_by_key = {
            "T1": "subtitle",
            "H1": "heading_1",
            "T2": "chapter",
            "H3": "heading_3",
            "T3": "review",
        }
        local = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
        drafts_root = Path(
            config_mod.get_value("DV_JIANYING_DRAFTS")
            or (local / "JianyingPro/User Data/Projects/com.lveditor.draft")
        ).expanduser()
        preset_dir = local / "JianyingPro/User Data/Presets/Text_V2"
        protected = [
            drafts_root / "00_母版草稿" / "draft_content.json",
            drafts_root / "00_母版草稿" / "draft_cover.jpg",
            preset_dir / "预设文本1.textpreset",
            preset_dir / "预设文本2.textpreset",
            preset_dir / "预设文本3.textpreset",
        ]
        before = {path: sha256_file(path) for path in protected if path.is_file()}
        manifest = build_asset_presets(out)
        self.assertEqual(
            {p["key"] for p in manifest["presets"]},
            {"T1", "H1", "T2", "H3", "T3"},
        )
        self.assertEqual(
            manifest["heading_levels"],
            {"1": "heading_1", "2": "chapter", "3": "heading_3"},
        )
        for item in manifest["presets"]:
            path = out / item["file"]
            payload = json.loads(path.read_text(encoding="utf-8"))
            cover = Path(payload["cover_image_path"])
            self.assertFalse(cover.is_absolute())
            self.assertEqual(cover.name, item["cover"])
            self.assertTrue((out / cover).is_file())
            style = payload["style"]
            role = master["roles"][role_by_key[item["key"]]]
            self.assertEqual(style["font_name"], master["font"]["family"])
            self.assertEqual(style["font_name"], "系统")
            self.assertEqual(style["font_resource_id"], "")
            self.assertEqual(style["font_size"], role["font_size"])
            self.assertEqual(style["scale_x"], role["scale_x"])
            self.assertEqual(style["scale_y"], role["scale_y"])
            self.assertEqual(style["transform_x"], role["transform_x"])
            self.assertEqual(style["transform_y"], role["transform_y"])
            self.assertEqual(style["color"], role["text_color"])
            self.assertEqual(style["frame_color"], role["background"])
            self.assertEqual(style["frame_alpha"], role["background_alpha"])
            self.assertEqual(style["frame_angle"], role["background_round_radius"])
            self.assertEqual(style["frame_width"], role["frame_width"])
            self.assertEqual(style["frame_height"], role["frame_height"])
            self.assertEqual(
                style["frame_horizontal_offset"],
                export_background_offset(role["frame_horizontal_offset_ui"]),
            )
            self.assertEqual(
                style["frame_vertical_offset"],
                export_background_offset(role["frame_vertical_offset_ui"]),
            )
        t1 = json.loads((out / "T1_主字幕.textpreset").read_text(encoding="utf-8"))["style"]
        h1 = json.loads((out / "H1_一级标题.textpreset").read_text(encoding="utf-8"))["style"]
        t2 = json.loads((out / "T2_章节标题.textpreset").read_text(encoding="utf-8"))["style"]
        h3 = json.loads((out / "H3_三级标题.textpreset").read_text(encoding="utf-8"))["style"]
        self.assertEqual(t1["font_size"], 6.0)
        self.assertEqual(t1["frame_vertical_offset"], 0.0)
        self.assertEqual(h1["font_size"], 9.0)
        self.assertEqual(t2["font_size"], 7.0)
        self.assertEqual(h3["font_size"], 6.0)
        self.assertLess(t2["transform_x"], -0.5)
        h1_anchor = master["roles"]["heading_1"]["placement"]
        h3_anchor = master["roles"]["heading_3"]["placement"]
        self.assertEqual(h1_anchor, {"mode": "top_center", "center_x_px": 960, "top_px": 30})
        self.assertEqual(h3_anchor, {"mode": "left_top", "left_px": 48, "top_px": 188})
        with self.assertRaisesRegex(GateError, "只读基准"):
            install_presets()
        after = {path: sha256_file(path) for path in before}
        self.assertEqual(before, after, "生成资产与禁用安装不得修改母版或用户原生预设")

    def test_master_visual_baseline_blocks_drift_and_changes_style_hash(self):
        baseline = master_style.verify_master_visual_baseline()
        self.assertTrue(baseline["ok"], baseline.get("errors"))
        self.assertTrue(baseline["samples"]["subtitle"]["ok"])
        self.assertTrue(baseline["samples"]["chapter"]["ok"])
        master = load_master_style()
        short_title = master_style.chapter_anchor_expected("3.1  发起调度")
        self.assertEqual(short_title["left_px"], 22)
        self.assertLess(
            short_title["transform_x"],
            master["roles"]["chapter"]["transform_x"] - 0.2,
        )
        short_box = master_style._text_layer("3.1  发起调度", "chapter").getbbox()
        self.assertIsNotNone(short_box)
        self.assertLessEqual(abs(short_box[0] - 22), 1)
        self.assertLessEqual(abs(short_box[1] - 93), 1)
        original_hash = style_hash()
        drifted = copy.deepcopy(load_master_style())
        drifted["roles"]["subtitle"]["transform_y"] = -0.6
        with mock.patch.object(master_style, "load_master_style", return_value=drifted):
            report = master_style.verify_master_visual_baseline()
        self.assertFalse(report["ok"])
        self.assertTrue(any("偏离母版封面基准" in e for e in report["errors"]))
        with mock.patch.object(common, "load_master_style", return_value=drifted):
            self.assertNotEqual(style_hash(), original_hash)

    def test_all_three_heading_levels_use_fixed_anchors_and_reject_drift(self):
        work = Path(tempfile.mkdtemp(prefix="dv_heading_anchor_"))
        cases = (
            (1, "【一级标题示例】 智能调度演示系统", "top_center", 960, 30),
            (2, "3.1  发起调度", "left_top", 22, 93),
            (3, "【三级标题示例】 采场分配与溜井库存明细", "left_top", 48, 188),
        )
        for level, text, mode, h_value, top in cases:
            expected = master_style.heading_anchor_expected(text, level)
            self.assertEqual(expected["anchor_mode"], mode)
            self.assertEqual(expected["top_px"], top)
            if mode == "top_center":
                self.assertEqual(expected["center_x_px"], h_value)
                self.assertAlmostEqual(
                    (expected["box"][0] + expected["box"][2]) / 2.0,
                    h_value,
                    delta=0.5,
                )
            else:
                self.assertEqual(expected["left_px"], h_value)
            target = work / f"heading_L{level}.png"
            master_style.make_heading_png(text, level, target)
            report = master_style.verify_heading_png_anchor(text, level, target)
            self.assertTrue(report["ok"], report.get("errors"))
            self.assertEqual(report["level"], level)
            self.assertEqual(report["anchor_mode"], mode)
            self.assertEqual(report["actual_box"][0], expected["box"][0])
            self.assertEqual(report["actual_box"][1], expected["box"][1])
            self.assertEqual(report["actual_box"][2], expected["box"][2])
            self.assertEqual(report["actual_box"][3], expected["box"][3])

        shifted = work / "heading_L3_shifted.png"
        original = Image.open(work / "heading_L3.png").convert("RGBA")
        moved = Image.new("RGBA", original.size, (0, 0, 0, 0))
        moved.alpha_composite(original, (18, 0))
        moved.save(shifted)
        report = master_style.verify_heading_png_anchor(cases[2][1], 3, shifted)
        self.assertFalse(report["ok"])
        self.assertTrue(any("偏离固定锚点" in e for e in report["errors"]))

        missing_anchor = copy.deepcopy(load_master_style())
        missing_anchor["roles"]["heading_1"].pop("placement")
        with mock.patch.object(master_style, "load_master_style", return_value=missing_anchor):
            errors = master_style.master_consistency_errors()
        self.assertTrue(any("1 级标题必须声明固定锚点" in e for e in errors))

        duplicate_anchor = copy.deepcopy(load_master_style())
        duplicate_anchor["roles"]["heading_3"]["placement"] = {
            "mode": "left_top",
            "left_px": 22,
            "top_px": 93,
        }
        with mock.patch.object(master_style, "load_master_style", return_value=duplicate_anchor):
            errors = master_style.master_consistency_errors()
        self.assertTrue(any("相同的固定锚点" in e for e in errors))

        out_of_canvas = copy.deepcopy(load_master_style())
        out_of_canvas["roles"]["heading_1"]["placement"]["center_x_px"] = 2000
        with mock.patch.object(master_style, "load_master_style", return_value=out_of_canvas):
            errors = master_style.master_consistency_errors()
        self.assertTrue(any("1 级标题 top_center 锚点超出画布" in e for e in errors))

    def test_master_style_json_verifier_rejects_t1_t2_field_drift(self):
        master = load_master_style()
        tokens = load_tokens()

        def rgb(hex_color: str) -> list[float]:
            return [int(hex_color[i : i + 2], 16) / 255.0 for i in (1, 3, 5)]

        def build_content() -> dict:
            materials = {"texts": []}
            tracks = []
            for track_key, role_name in (
                ("T1", "subtitle"),
                ("T2", "chapter"),
                ("T3", "review"),
            ):
                role = master["roles"][role_name]
                material_id = f"m_{track_key}"
                text = "3.1  发起调度" if track_key == "T2" else "示例"
                expected_clip = master_style.text_clip_settings(text, role_name)
                style = {
                    "size": role["font_size"],
                    "bold": bool(role["has_bold_width"]),
                    "italic": bool(role["italic_degree"]),
                    "underline": bool(role["has_underline"]),
                    "fill": {
                        "alpha": role["text_alpha"],
                        "content": {
                            "solid": {
                                "alpha": role["text_alpha"],
                                "color": rgb(role["text_color"]),
                            }
                        },
                    },
                }
                materials["texts"].append({
                    "id": material_id,
                    "content": json.dumps({"text": text, "styles": [style]}, ensure_ascii=False),
                    "font_path": common.require_master_font().resolve().as_posix(),
                    "font_name": master["font"]["family"],
                    "font_size": role["font_size"],
                    "text_size": int(round(float(role["font_size"]) * 6)),
                    "text_color": role["text_color"],
                    "text_alpha": role["text_alpha"],
                    "underline": bool(role["has_underline"]),
                    "italic_degree": int(role.get("italic_degree", 0)),
                    "alignment": role["alignment"],
                    "global_alpha": role["global_alpha"],
                    "letter_spacing": role["letter_spacing"],
                    "line_spacing": role["line_spacing"],
                    "background_style": role["background_style"],
                    "background_color": role["background"],
                    "background_alpha": role["background_alpha"],
                    "background_round_radius": role["background_round_radius"],
                    "background_width": role["frame_width"],
                    "background_height": role["frame_height"],
                    "background_horizontal_offset": export_background_offset(
                        role["frame_horizontal_offset_ui"]
                    ),
                    "background_vertical_offset": export_background_offset(
                        role["frame_vertical_offset_ui"]
                    ),
                })
                tracks.append({
                    "name": tokens["tracks"][track_key],
                    "type": "text",
                    "segments": [{
                        "material_id": material_id,
                        "clip": {
                            "transform": {
                                "x": expected_clip["transform_x"],
                                "y": expected_clip["transform_y"],
                            },
                            "scale": {
                                "x": expected_clip["scale_x"],
                                "y": expected_clip["scale_y"],
                            },
                            "rotation": role["rotation"],
                            "alpha": 1.0,
                        },
                    }],
                })
            return {"materials": materials, "tracks": tracks}

        self.assertTrue(draft.verify_master_text_styles(build_content())["ok"])

        shifted = build_content()
        shifted["materials"]["texts"][0]["background_vertical_offset"] = 0.16
        report = draft.verify_master_text_styles(shifted)
        self.assertFalse(report["ok"])
        self.assertTrue(any("background_vertical_offset" in e for e in report["errors"]))

        wrong_size = build_content()
        t1 = wrong_size["materials"]["texts"][0]
        parsed = json.loads(t1["content"])
        parsed["styles"][0]["size"] = 7.0
        t1["content"] = json.dumps(parsed, ensure_ascii=False)
        report = draft.verify_master_text_styles(wrong_size)
        self.assertFalse(report["ok"])
        self.assertTrue(any("字号应为 6.0" in e for e in report["errors"]))

        centered_chapter = build_content()
        centered_chapter["tracks"][1]["segments"][0]["clip"]["transform"]["x"] = 0.0
        report = draft.verify_master_text_styles(centered_chapter)
        self.assertFalse(report["ok"])
        self.assertTrue(any("transform.x" in e for e in report["errors"]))

        preset_centered_chapter = build_content()
        preset_centered_chapter["tracks"][1]["segments"][0]["clip"]["transform"]["x"] = (
            master["roles"]["chapter"]["transform_x"]
        )
        report = draft.verify_master_text_styles(preset_centered_chapter)
        self.assertFalse(report["ok"])
        self.assertTrue(any("transform.x" in e for e in report["errors"]))

        missing_font_size = build_content()
        del missing_font_size["materials"]["texts"][1]["font_size"]
        report = draft.verify_master_text_styles(missing_font_size)
        self.assertFalse(report["ok"])
        self.assertTrue(any("font_size 应为 7.0" in e for e in report["errors"]))

        wrong_text_color = build_content()
        wrong_text_color["materials"]["texts"][0]["text_color"] = "#FFFFFF"
        report = draft.verify_master_text_styles(wrong_text_color)
        self.assertFalse(report["ok"])
        self.assertTrue(any("text_color 应为 #fff3c4" in e for e in report["errors"]))

    def test_master_style_json_verifier_checks_all_heading_levels_on_t2(self):
        master = load_master_style()
        tokens = load_tokens()
        title_specs = [
            ("智能调度演示系统", "heading_1"),
            ("3.1  发起调度", "chapter"),
            ("采场分配明细", "heading_3"),
        ]

        def rgb(hex_color: str) -> list[float]:
            return [int(hex_color[i : i + 2], 16) / 255.0 for i in (1, 3, 5)]

        def material(material_id: str, text: str, role_name: str) -> dict:
            role = master["roles"][role_name]
            style = {
                "size": role["font_size"],
                "bold": bool(role["has_bold_width"]),
                "italic": bool(role["italic_degree"]),
                "underline": bool(role["has_underline"]),
                "fill": {
                    "alpha": role["text_alpha"],
                    "content": {
                        "solid": {
                            "alpha": role["text_alpha"],
                            "color": rgb(role["text_color"]),
                        }
                    },
                },
            }
            return {
                "id": material_id,
                "content": json.dumps({"text": text, "styles": [style]}, ensure_ascii=False),
                "font_path": common.require_master_font().resolve().as_posix(),
                "font_name": master["font"]["family"],
                "font_size": role["font_size"],
                "text_size": int(round(float(role["font_size"]) * 6)),
                "text_color": role["text_color"],
                "text_alpha": role["text_alpha"],
                "underline": bool(role["has_underline"]),
                "italic_degree": int(role.get("italic_degree", 0)),
                "alignment": role["alignment"],
                "global_alpha": role["global_alpha"],
                "letter_spacing": role["letter_spacing"],
                "line_spacing": role["line_spacing"],
                "background_style": role["background_style"],
                "background_color": role["background"],
                "background_alpha": role["background_alpha"],
                "background_round_radius": role["background_round_radius"],
                "background_width": role["frame_width"],
                "background_height": role["frame_height"],
                "background_horizontal_offset": export_background_offset(
                    role["frame_horizontal_offset_ui"]
                ),
                "background_vertical_offset": export_background_offset(
                    role["frame_vertical_offset_ui"]
                ),
            }

        def clip(text: str, role_name: str) -> dict:
            role = master["roles"][role_name]
            settings = master_style.text_clip_settings(text, role_name)
            return {
                "transform": {"x": settings["transform_x"], "y": settings["transform_y"]},
                "scale": {"x": settings["scale_x"], "y": settings["scale_y"]},
                "rotation": role["rotation"],
                "alpha": 1.0,
            }

        def build_content() -> dict:
            materials = {"texts": []}
            t2_segments = []
            for index, (text, role_name) in enumerate(title_specs, 1):
                mid = f"m_heading_{index}"
                materials["texts"].append(material(mid, text, role_name))
                t2_segments.append({
                    "material_id": mid,
                    "clip": clip(text, role_name),
                })
            for key, role_name in (("T1", "subtitle"), ("T3", "review")):
                mid = f"m_{key}"
                materials["texts"].append(material(mid, "示例", role_name))
                t2_segments.append({
                    "material_id": mid,
                    "clip": clip("示例", role_name),
                })
            return {
                "materials": materials,
                "tracks": [
                    {
                        "name": tokens["tracks"]["T1"],
                        "type": "text",
                        "segments": [t2_segments[3]],
                    },
                    {
                        "name": tokens["tracks"]["T2"],
                        "type": "text",
                        "segments": t2_segments[:3],
                    },
                    {
                        "name": tokens["tracks"]["T3"],
                        "type": "text",
                        "segments": [t2_segments[4]],
                    },
                ],
            }

        expected_roles = [
            {"text": text, "role": role_name}
            for text, role_name in title_specs
        ]
        content = build_content()
        report = draft.verify_master_text_styles(
            content, heading_text_roles=expected_roles
        )
        self.assertTrue(report["ok"], report.get("errors"))
        self.assertEqual(report["roles"]["heading_1"]["checked_segments"], 1)
        self.assertEqual(report["roles"]["chapter"]["checked_segments"], 1)
        self.assertEqual(report["roles"]["heading_3"]["checked_segments"], 1)
        self.assertTrue(draft.verify_master_text_styles(content)["ok"])

        drifted_h3 = build_content()
        drifted_h3["tracks"][1]["segments"][2]["clip"]["transform"]["x"] = 0.0
        report = draft.verify_master_text_styles(
            drifted_h3, heading_text_roles=expected_roles
        )
        self.assertFalse(report["ok"])
        self.assertTrue(any("transform.x" in e for e in report["errors"]))

        wrong_order = build_content()
        report = draft.verify_master_text_styles(
            wrong_order,
            heading_text_roles=[expected_roles[0], expected_roles[2], expected_roles[1]],
        )
        self.assertFalse(report["ok"])
        self.assertTrue(any("与冻结时间线第 2 条标题" in e for e in report["errors"]))

    def test_verify_draft_structure_rejects_v2_reframe_when_expected_zero(self):
        work = Path(tempfile.mkdtemp(prefix="dv_no_reframe_"))
        draft_dir = work / "draft"
        resources = draft_dir / "Resources"
        resources.mkdir(parents=True)
        tokens = load_tokens()
        track_names = tokens["tracks"]
        base_video = resources / "v1_S1.mp4"
        base_video.write_bytes(b"clean")
        reframe_video = resources / "v2_S1_reframe_1.mp4"
        reframe_video.write_bytes(b"reframe")
        content = {
            "materials": {
                "videos": [
                    {"id": "v1", "path": str(base_video), "material_name": base_video.name},
                    {"id": "v2r", "path": str(reframe_video), "material_name": reframe_video.name},
                ]
            },
            "tracks": [
                {"name": track_names["V1"], "type": "video", "segments": [{"material_id": "v1"}]},
                {"name": track_names["V2"], "type": "video", "segments": [{"material_id": "v2r"}]},
                {"name": track_names["T1"], "type": "text", "segments": [{}]},
                {"name": track_names["T2"], "type": "text", "segments": [{}]},
                {"name": track_names["T3"], "type": "text", "segments": []},
                {"name": track_names["A1"], "type": "audio", "segments": [{}]},
            ],
        }
        write_json(draft_dir / "draft_content.json", content)
        write_json(draft_dir / "draft_meta_info.json", {"draft_name": "test"})
        with self.assertRaisesRegex(GateError, "零再取景|再取景资源"):
            draft.verify_draft_structure(
                draft_dir,
                expected_counts={"V1": 1, "V2": 1, "T1": 1, "T2": 1, "T3": 0, "A1": 1},
                expected_reframes=0,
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
                "prepare-jianying-voice",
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

    def test_contract_declares_manual_alignment_gate(self):
        payload = contract_mod.build_contract()
        command = next(
            item for item in payload["commands"] if item["name"] == "native-voice-confirm"
        )
        self.assertIn("手动对齐", command["summary"])
        human_review = next(step for step in payload["fixed_flow"] if step["step"] == "human_review")
        self.assertIn("手动对齐", human_review["gate"])
        manual_replace = next(
            flow
            for flow in payload["conditional_flows"]
            if "native-voice-confirm" in flow["commands"]
        )
        self.assertIn("手动对齐", manual_replace["note"])
        redline = next(
            item for item in payload["immutable_redlines"] if item["id"] == "manual_gates"
        )
        self.assertIn("手动对齐", redline["text"])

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


class TlsPinTests(unittest.TestCase):
    @staticmethod
    def _tlv(tag: int, value: bytes) -> bytes:
        length = len(value)
        if length < 0x80:
            encoded = bytes([length])
        else:
            raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
            encoded = bytes([0x80 | len(raw)]) + raw
        return bytes([tag]) + encoded + value

    def _fake_certificate(self, not_before: bytes, not_after: bytes) -> tuple[bytes, bytes]:
        algorithm = self._tlv(
            0x30,
            self._tlv(0x06, bytes.fromhex("2a864886f70d01010b")) + self._tlv(0x05, b""),
        )
        name = self._tlv(
            0x30,
            self._tlv(0x31, self._tlv(0x30, self._tlv(0x06, bytes.fromhex("550403")) + self._tlv(0x0C, b"test"))),
        )
        validity = self._tlv(0x30, self._tlv(0x18, not_before) + self._tlv(0x18, not_after))
        spki = self._tlv(0x30, algorithm + self._tlv(0x03, b"\x00\x01\x02\x03"))
        tbs = self._tlv(
            0x30,
            self._tlv(0xA0, self._tlv(0x02, b"\x02"))
            + self._tlv(0x02, b"\x01")
            + algorithm
            + name
            + validity
            + name
            + spki,
        )
        cert = self._tlv(0x30, tbs + algorithm + self._tlv(0x03, b"\x00\x04"))
        return cert, spki

    def test_valid_pin_passes_and_wrong_or_expired_pin_blocks(self):
        import base64

        cert, spki = self._fake_certificate(b"20250101000000Z", b"20991231235959Z")
        pin = base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")
        info = tls_pin.verify_pinned_tls("https://100.64.0.11:5273/a", pin, cert_der=cert)
        self.assertEqual(info["spki_sha256"], pin)
        self.assertEqual(info["origin"], "https://100.64.0.11:5273")
        with self.assertRaisesRegex(EnvironmentDriftError, "SPKI"):
            tls_pin.verify_pinned_tls(
                "https://100.64.0.11:5273/a",
                base64.b64encode(b"\x01" * 32).decode("ascii"),
                cert_der=cert,
            )
        expired, expired_spki = self._fake_certificate(b"20200101000000Z", b"20210101000000Z")
        expired_pin = base64.b64encode(hashlib.sha256(expired_spki).digest()).decode("ascii")
        with self.assertRaisesRegex(EnvironmentDriftError, "有效期内"):
            tls_pin.verify_pinned_tls("https://100.64.0.11:5273/a", expired_pin, cert_der=expired)

    def test_project_validation_accepts_env_reference_only_for_https(self):
        self.assertEqual(tls_pin.validate_spki_config("${ENV:DEMO_TLS_PIN}", "https://host:5273/a"), [])
        self.assertTrue(
            any("https://" in e for e in tls_pin.validate_spki_config("${ENV:DEMO_TLS_PIN}", "http://host/a"))
        )
        self.assertTrue(tls_pin.validate_spki_config("not-base64", "https://host/a"))

    def test_launch_args_are_exact_pin_without_global_ignore_flag(self):
        import base64

        pin = base64.b64encode(hashlib.sha256(b"k" * 32).digest()).decode("ascii")
        project = {
            "environment": {
                "app_url": "https://100.64.0.11:5273/agent/ChatbotAgent",
                "tls_spki_sha256": "${ENV:DEMO_TLS_PIN}",
            }
        }
        with mock.patch.object(tls_pin, "get_value", return_value=pin):
            with mock.patch.object(tls_pin, "verify_pinned_tls", return_value={"ok": True}):
                args = tls_pin.browser_launch_args(project)
                self.assertIn("--ignore-certificate-errors-spki-list=" + pin, args)
                self.assertNotIn("--ignore-certificate-errors", args)
                with self.assertRaisesRegex(EnvironmentDriftError, "同一 origin"):
                    tls_pin.ensure_pinned_origin(project, "https://other.example/")


if __name__ == "__main__":
    unittest.main(verbosity=2)
