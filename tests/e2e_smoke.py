from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SKILL_ROOT = Path(__file__).resolve().parents[1]
CLI = SKILL_ROOT / "scripts" / "dv.py"
FIXTURE = SKILL_ROOT / "tests" / "fixtures" / "smoke_project"


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def assert_ok(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def run(args: list[str], *, expected: int = 0) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    if result.returncode != expected:
        raise RuntimeError(
            f"Command returned {result.returncode}, expected {expected}: {' '.join(args)}\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    return result


def latest_verify(project: Path) -> dict[str, Any]:
    report_dir = project / "releases" / "r001" / "verification"
    reports = list(report_dir.glob("verify-*.json"))
    assert_ok(bool(reports), f"缺少自动验收报告：{report_dir}")

    def sort_key(path: Path) -> int:
        match = re.search(r"verify-(\d+)\.json$", path.name)
        return int(match.group(1)) if match else 0

    return read_json(sorted(reports, key=sort_key)[-1])


def record_voice_render_draft(
    project: Path,
    workspace: Path,
    *,
    draft_root_name: str,
    user_data_name: str,
) -> None:
    run(["validate", str(project)])
    run(["freeze", str(project), "--approved-by", "E2E Harness"])
    run(["record", str(project)])
    run(["voice", str(project)])
    run(["render", str(project)])
    run(
        [
            "draft",
            str(project),
            "--draft-root",
            str(workspace / draft_root_name),
            "--user-data",
            str(workspace / user_data_name),
        ]
    )


def check_standard_delivery(workspace: Path) -> None:
    project = workspace / "project"
    shutil.copytree(FIXTURE, project, ignore=shutil.ignore_patterns("project.lock", ".demo-video"))
    run(["preflight", str(project)])
    run(["validate", str(project)])
    run(["freeze", str(project), "--approved-by", "E2E Harness"])
    run(["record", str(project)])
    run(["voice", str(project)])
    run(["render", str(project)])

    # verify must reject a render that has no editable Jianying draft yet.
    run(["verify", str(project)], expected=4)
    report = latest_verify(project)
    assert_ok(report["automated_pass"] is False, "无草稿时 verify 不应通过")
    assert_ok(
        any("剪映草稿" in error for error in report["errors"]),
        "无草稿的失败原因必须明确指出剪映草稿门控",
    )

    run(
        [
            "draft",
            str(project),
            "--draft-root",
            str(workspace / "drafts"),
            "--user-data",
            str(workspace / "user_data"),
        ]
    )
    state = read_json(project / ".demo-video" / "state.json")
    draft_dir = Path(state["draft_dir"])
    manifest = read_json(draft_dir / "demo_video_draft_manifest.json")
    expected_counts = {"V1": 4, "V2": 9, "T1": 4, "T2": 1, "T3": 1, "A1": 4}
    assert_ok(
        manifest["expected_track_counts"] == expected_counts,
        f"草稿精确轨道数不符：{manifest['expected_track_counts']}",
    )
    actual_counts = {row["name"]: row["segments"] for row in manifest["tracks"]}
    assert_ok(actual_counts["V1 录屏"] == 4, "V1 应为 4 段")
    assert_ok(actual_counts["V2 着重框"] == 9, "V2 应为 9 段")
    assert_ok(actual_counts["T2 章节标题"] == 1, "T2 应仅在片头保留 1 段标题")
    assert_ok(actual_counts["T3 审校备注"] == 1, "T3 应仅保留 1 条审校备注")
    assert_ok(manifest["all_materials_inside_and_exist"] is True, "草稿素材必须全部在线")
    assert_ok(manifest["v1_clean_verified"] is True, "V1 必须使用干净底轨")
    assert_ok(len(manifest["v1_clean_assets"]) == 4, "应记录 4 个 V1 干净底轨")
    master_style = manifest.get("master_style_verification") or {}
    assert_ok(master_style.get("ok") is True, f"草稿必须继承锁定母版样式：{master_style}")
    assert_ok(
        (master_style.get("roles") or {}).get("subtitle", {}).get("ok") is True
        and (master_style.get("roles") or {}).get("chapter", {}).get("ok") is True,
        "T1/T2 必须逐字段通过母版样式核对",
    )
    assert_ok(
        sum(1 for row in manifest["v2_overlay_assets"] if row.get("kind") == "reframe") == 1,
        "V2 应包含 1 个再取景素材",
    )
    render_dir = Path(state["render_dir"])
    render_meta = read_json(render_dir / "render.json")
    assert_ok(render_meta["review_note_in_final"] is False, "T3 不得进入程序化成片")
    assert_ok(
        all(
            overlay.get("type") != "review"
            for segment in render_meta["segments"]
            for overlay in segment.get("overlays", [])
        ),
        "程序化成片叠加层不得包含 T3",
    )

    # Tampering with the timeline must be caught by hash and linkage checks.
    timeline_path = render_dir / "timeline.json"
    timeline_original = timeline_path.read_bytes()
    timeline_path.write_bytes(timeline_original + b"\n")
    try:
        run(["verify", str(project)], expected=4)
        failed = latest_verify(project)
        assert_ok(failed["automated_pass"] is False, "篡改 timeline 后 verify 应失败")
        assert_ok(
            any("渲染产物路径与哈希清单完整" in error for error in failed["errors"]),
            "时间线哈希篡改应命中渲染产物哈希检查",
        )
    finally:
        timeline_path.write_bytes(timeline_original)

    # Tampering with per-segment voice hashes must also fail verification.
    voice_manifest_path = render_dir / "voice_manifest.json"
    voice_original = voice_manifest_path.read_bytes()
    voice_data = json.loads(voice_original.decode("utf-8-sig"))
    voice_data["segments"][0]["wav_sha256"] = "0" * 64
    voice_manifest_path.write_text(
        json.dumps(voice_data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        run(["verify", str(project)], expected=4)
        failed = latest_verify(project)
        assert_ok(failed["automated_pass"] is False, "篡改配音清单后 verify 应失败")
        assert_ok(
            any("配音清单与时间线素材哈希一致" in error for error in failed["errors"]),
            "配音清单篡改应命中配音哈希检查",
        )
    finally:
        voice_manifest_path.write_bytes(voice_original)

    # Tampering with the output MP4 must fail the output hash and decode checks.
    output_mp4 = Path(render_meta["output_mp4"])
    mp4_original = output_mp4.read_bytes()
    output_mp4.write_bytes(mp4_original + b"\x00")
    try:
        run(["verify", str(project)], expected=4)
        failed = latest_verify(project)
        assert_ok(failed["automated_pass"] is False, "篡改成片后 verify 应失败")
        assert_ok(
            any("成片哈希一致" in error for error in failed["errors"]),
            "成片篡改应命中成片哈希检查",
        )
    finally:
        output_mp4.write_bytes(mp4_original)

    run(["verify", str(project)], expected=0)
    report = latest_verify(project)
    assert_ok(report["automated_pass"] is True, "完整链路的 verify 应通过")
    assert_ok(len(report["checks"]) >= 47, "自动验收检查项少于预期")
    assert_ok(all(check["ok"] for check in report["checks"]), "自动验收存在失败检查项")
    assert_ok(report["vfr"]["variable"] is False, "成片必须为 CFR")
    assert_ok(not report["black_intervals"], "成片不得含异常黑屏区间")
    media = report["media"]
    assert_ok(
        media["video_streams"] == 1
        and media["audio_streams"] == 1
        and media["subtitle_streams"] == 0
        and media["other_streams"] == 0,
        "成片必须为单视频流、单音频流、无字幕流和附加流",
    )
    for channel in ("r128_wav", "r128_mp4"):
        loudness = report["loudness"][channel]
        assert_ok(
            -30.0 <= loudness["integrated_lufs"] <= -12.0,
            f"{channel} 综合响度超出范围：{loudness}",
        )
        assert_ok(
            loudness["true_peak_db"] <= -1.0,
            f"{channel} 真峰值超出范围：{loudness}",
        )
    assert_ok(Path(report["contact_sheet_latest"]).is_file(), "审片联络表未生成")
    assert_ok(Path(report["checklist_path"]).is_file(), "人工验收清单未生成")
    advisory = report["quality_advisory"]
    assert_ok(advisory["blocking"] is False, "quality_advisory 必须是非阻断提示")
    assert_ok(advisory.get("scan_errors") == [], f"质量扫描不应失败：{advisory.get('scan_errors')}")
    assert_ok(advisory.get("limit"), "quality_advisory 缺少扫描局限说明")
    assert_ok(
        isinstance(report.get("quality_advisories"), list)
        and isinstance(report.get("static_intervals"), list)
        and isinstance(report.get("silence_intervals"), list),
        "验收报告缺少非阻断质量提示字段",
    )
    advisory_codes = {item.get("code") for item in report["quality_advisories"]}
    assert_ok(
        advisory_codes.issubset({"long_static_hold", "long_silence_gap", "unmapped_segment"}),
        f"出现未登记的非阻断提示类型：{advisory_codes}",
    )
    assert_ok(
        "自动扫描 0 命中不等于内容正确" in report.get("manual_review_note", ""),
        "人工验收说明缺少扫描局限提醒",
    )
    checklist_text = Path(report["checklist_path"]).read_text(encoding="utf-8")
    for expected_phrase in ("冷启动观看", "静音观看", "最早失效", "自动扫描只覆盖已实现规则"):
        assert_ok(expected_phrase in checklist_text, f"人工验收清单缺少：{expected_phrase}")
    if report["quality_advisories"]:
        assert_ok(
            "自动扫描提示（非阻断，需人工判断）" in checklist_text,
            "存在质量提示时，人工验收清单应列出非阻断提示",
        )
    assert_ok(report["voice_gate"]["confirmed"] is True, "Windows 音色门控应通过")
    assert_ok(
        report["programmatic_final_video_provisional"] is False,
        "Windows 终版音色不应标记为预览",
    )

    # approve-final must re-check output hash after verification.
    output_mp4.write_bytes(mp4_original + b"\x00")
    try:
        failed = run(
            ["approve-final", str(project), "--by", "E2E Harness"],
            expected=5,
        )
        assert_ok(
            "成片在验收后发生变化" in failed.stderr,
            "approve-final 未阻止验收后被改动的成片",
        )
    finally:
        output_mp4.write_bytes(mp4_original)

    run(["approve-final", str(project), "--by", "E2E Harness"])
    delivery_dir = project / "交付"
    actual_files = {path.name for path in delivery_dir.iterdir() if path.is_file()}
    assert_ok(
        actual_files == {"交付清单.json", "交付清单.md", "最终验收确认.json"},
        f"交付目录文件集合不符：{actual_files}",
    )
    assert_ok(not list(project.rglob("*.zip")), "交付目录不得压缩为 ZIP")
    delivery = read_json(delivery_dir / "交付清单.json")
    assert_ok(delivery["delivery_policy"]["zip"] is False, "交付策略必须禁用 ZIP")
    assert_ok(
        delivery["programmatic_final_video_provisional"] is False,
        "Windows 终版不应是预览成片",
    )
    assert_ok(
        all(artifact["exists"] for artifact in delivery["artifacts"]),
        "交付清单存在缺失文件",
    )
    assert_ok(
        read_json(project / ".demo-video" / "state.json")["status"] == "delivered",
        "最终状态应为 delivered",
    )


def check_jianying_voice_provisional_delivery(workspace: Path) -> None:
    project = workspace / "project_jianying"
    shutil.copytree(FIXTURE, project, ignore=shutil.ignore_patterns("project.lock", ".demo-video"))
    project_file = project / "project.yaml"
    project_file.write_text(
        project_file.read_text(encoding="utf-8").replace(
            "final_voice: windows", "final_voice: jianying", 1
        ),
        encoding="utf-8",
    )
    run(["preflight", str(project)])
    record_voice_render_draft(
        project,
        workspace,
        draft_root_name="drafts_jianying",
        user_data_name="user_data_jianying",
    )

    run(["verify", str(project)], expected=4)
    report = latest_verify(project)
    assert_ok(report["automated_pass"] is False, "未确认剪映音色时 verify 应失败")
    assert_ok(
        any("终版音色门控" in error for error in report["errors"]),
        "剪映音色未确认应命中终版音色门控",
    )

    run(
        [
            "native-voice-confirm",
            str(project),
            "--by",
            "E2E Voice Owner",
        ]
    )
    run(["verify", str(project)], expected=0)
    report = latest_verify(project)
    assert_ok(report["automated_pass"] is True, "确认剪映替换后 verify 应通过")
    assert_ok(report["voice_gate"]["confirmed"] is True, "剪映音色确认应有效")
    assert_ok(
        report["programmatic_final_video_provisional"] is True,
        "默认 TTS 程序化成片必须标记为预览",
    )
    assert_ok(
        "禁用 T3" in report["voice_gate"]["final_export_note"],
        "终版导出说明必须要求禁用 T3",
    )

    run(["approve-final", str(project), "--by", "E2E Voice Owner"])
    delivery = read_json(project / "交付" / "交付清单.json")
    assert_ok(
        delivery["programmatic_final_video_provisional"] is True,
        "交付清单必须标明程序化 MP4 仅为预览",
    )
    assert_ok("禁用 T3" in delivery["final_video_export_note"], "交付说明缺少禁用 T3")
    assert_ok(
        any(
            artifact["role"] == "程序化预览成片（默认TTS，非终版音色）"
            and artifact["exists"]
            for artifact in delivery["artifacts"]
        ),
        "交付清单未正确标记预览成片角色",
    )
    delivery_md = (project / "交付" / "交付清单.md").read_text(encoding="utf-8")
    assert_ok("禁用 T3" in delivery_md, "交付清单 Markdown 缺少禁用 T3 说明")


def main() -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    workspace = Path(tempfile.mkdtemp(prefix=f"dv_e2e_{stamp}_"))
    check_standard_delivery(workspace)
    check_jianying_voice_provisional_delivery(workspace)
    print(f"E2E passed: {workspace}")


if __name__ == "__main__":
    main()
