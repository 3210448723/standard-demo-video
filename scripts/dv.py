#!/usr/bin/env python
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from dvlib.common import (  # noqa: E402
    DVError,
    GateError,
    load_project,
    print_json,
    project_lock,
    project_path,
    read_json,
    write_json,
)
from dvlib.project import command_status, freeze_project, get_release, init_project, require_valid  # noqa: E402
from dvlib.environment import detect_environment, format_preflight  # noqa: E402
from dvlib.capture import record_segments  # noqa: E402
from dvlib.narrator import generate_voice, import_voice_segment  # noqa: E402
from dvlib.render import render_release  # noqa: E402
from dvlib.draft import make_draft  # noqa: E402
from dvlib.verify import approve_final, confirm_native_voice, verify_release  # noqa: E402
from dvlib.obs_setup import enumerate_monitors, setup_obs  # noqa: E402
from dvlib.presets import build_asset_presets, install_presets  # noqa: E402
from dvlib.voice_matcher import prepare_jianying_voice  # noqa: E402
from dvlib.contract import (  # noqa: E402
    PROJECT_LOCKED_COMMANDS,
    build_contract,
    external_skill_detail,
    format_contract,
    format_external_list,
    list_external_skills,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dv",
        description="规范化演示视频制作 Skill 的默认命令入口",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="创建项目书")
    p.add_argument("project")
    p.add_argument("--title")

    p = sub.add_parser("preflight", help="检测环境；缺项时给出配置方法")
    p.add_argument("project")
    p.add_argument("--list-voices", action="store_true")
    p.add_argument("--save", action="store_true", help="将检查报告写入项目 .demo-video/preflight.json")

    p = sub.add_parser("validate", help="校验项目书")
    p.add_argument("project")

    p = sub.add_parser("freeze", help="在人工批准后冻结发布版本")
    p.add_argument("project")
    p.add_argument("--approved-by", required=True)

    p = sub.add_parser("record", help="按冻结版本分段录制，成功 take 不覆盖")
    p.add_argument("project")
    p.add_argument("--release")
    p.add_argument("--segments", help="只重录指定 segment，逗号分隔")
    p.add_argument("--force", action="store_true", help="即使已有匹配 take 也生成新 take")

    p = sub.add_parser("voice", help="生成或复用 Windows TTS 配音")
    p.add_argument("project")
    p.add_argument("--release")

    p = sub.add_parser("import-voice", help="导入剪映人工替换后导出的单段 WAV，并重新计时")
    p.add_argument("project")
    p.add_argument("--segment", required=True)
    p.add_argument("--wav", required=True)
    p.add_argument("--voice-name", default="剪映导出音色")

    p = sub.add_parser("prepare-jianying-voice", help="采集剪映导出的终版音色，按生成顺序或时长排序绑定到各段，审阅后写入配音覆盖")
    p.add_argument("project")
    p.add_argument("--draft", help="剪映草稿目录（含 textReading/ 子目录）")
    p.add_argument("--voice-dir", help="手动导出的 WAV 目录")
    p.add_argument("--voice-name", default="新闻女声")
    p.add_argument("--order", help="按生成顺序指定 segment_id，逗号分隔（如 S401-001,S401-002,...）")
    p.add_argument("--binding", choices=["auto", "order", "duration"], default="auto", help="绑定方式：auto 优先顺序否则时长排序；order 强制顺序；duration 强制时长排序")
    p.add_argument("--tie-break", help="时长排序遇到时长相同片段时，显式指定歧义段对应片段：SID:candidate文件名，逗号分隔（如 S402-001:candidate_xxx.wav,S403-007:candidate_yyy.wav）")
    p.add_argument("--apply", action="store_true", help="审阅通过后写入配音覆盖（需配合 --approved-by）")
    p.add_argument("--approved-by", default="")

    p = sub.add_parser("render", help="合成成片、字幕、完整 WAV 和分轨资源")
    p.add_argument("project")
    p.add_argument("--release")

    p = sub.add_parser("draft", help="生成可在剪映继续编辑的草稿")
    p.add_argument("project")
    p.add_argument("--release")
    p.add_argument("--draft-root")
    p.add_argument("--user-data")

    p = sub.add_parser("verify", help="执行自动验收；人工通看关卡仍需批准")
    p.add_argument("project")
    p.add_argument("--release")

    p = sub.add_parser(
        "native-voice-confirm",
        help="记录用户已在剪映替换音色并手动对齐音视频与字幕",
    )
    p.add_argument("project")
    p.add_argument("--by", required=True)

    p = sub.add_parser("approve-final", help="人工通看后批准最终交付")
    p.add_argument("project")
    p.add_argument("--by", required=True)

    p = sub.add_parser("status", help="查看当前流程状态")
    p.add_argument("project")

    p = sub.add_parser("obs-setup", help="生成适配当前显示器的 OBS Profile 与 Scene 工程")
    p.add_argument("output_dir")
    p.add_argument("--monitor", type=int)
    p.add_argument("--recordings")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--list-monitors", action="store_true")

    p = sub.add_parser("presets", help="生成随 Skill 分发的文本预设资产（只读基准，不写入剪映）")
    p.add_argument("--install", action="store_true", help="已禁用；原生预设只读，运行会被门控拒绝")

    p = sub.add_parser("contract", help="输出由代码与测试维护的机器可读契约与外部 Skill 目录")
    p.add_argument("--json", action="store_true", help="输出完整 JSON 契约")
    p.add_argument("--external", metavar="ID", help="只输出指定外部 Skill 的登记信息")
    p.add_argument("--list-external", action="store_true", help="列出已登记的外部 Skill")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command in PROJECT_LOCKED_COMMANDS and hasattr(args, "project"):
            with project_lock(args.project):
                return _dispatch(parser, args)
        return _dispatch(parser, args)
    except GateError as exc:
        print(f"[门控未通过] {exc}", file=sys.stderr)
        return 5
    except DVError as exc:
        print(f"[执行失败] {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"[文件缺失] {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"[未预期错误] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


def _dispatch(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if args.command == "init":
            path = init_project(args.project, title=args.title)
            print(f"已创建项目书：{path}")
            print("请填写讲解文字、覆盖项与审批状态；执行清单审阅通过后再 freeze。")
            return 0
    if args.command == "preflight":
            project = load_project(args.project)
            report = detect_environment(project)
            if args.save:
                root = Path(project["_root"]) / ".demo-video"
                root.mkdir(exist_ok=True)
                write_json(root / "preflight.json", report)
            print(format_preflight(report))
            if args.list_voices:
                print("\n已安装 Windows 语音：")
                for voice in report["voices"]:
                    print(f"- {voice['name']} | {voice['culture']} | {voice['gender']}")
            return 0 if report["ready"] else 3
    if args.command == "validate":
            project = load_project(args.project)
            require_valid(project)
            print("项目书校验通过。")
            return 0
    if args.command == "freeze":
            contract = freeze_project(args.project, args.approved_by)
            print_json(contract)
            return 0
    if args.command == "record":
            only = [x.strip() for x in args.segments.split(",") if x.strip()] if args.segments else None
            takes = record_segments(args.project, args.release, only=only, force=args.force)
            root = project_path(args.project).parent
            segment_rows = []
            for t in takes:
                pointer = read_json(root / ".demo-video" / "accepted" / t["segment_id"] / "current.json")
                segment_rows.append({
                    "id": t["segment_id"],
                    "take_id": t["take_id"],
                    "dir": pointer["take_dir"],
                })
            print_json({
                "accepted": len(takes),
                "segments": segment_rows,
            })
            return 0
    if args.command == "voice":
            manifest = generate_voice(args.project, args.release)
            print_json({
                "release": manifest["release_id"],
                "voice": manifest["voice"]["actual"],
                "segments": len(manifest["segments"]),
                "note": "Windows TTS 已生成。若 final_voice=jianying，它只是可替换 A1，不是终版音色。",
            })
            return 0
    if args.command == "import-voice":
            result = import_voice_segment(args.project, args.segment, args.wav, voice_name=args.voice_name)
            print_json(result)
            return 0
    if args.command == "prepare-jianying-voice":
        order = [x.strip() for x in args.order.split(",") if x.strip()] if args.order else None
        tie_break: dict[str, str] | None = None
        if args.tie_break:
            tie_break = {}
            for pair in args.tie_break.split(","):
                pair = pair.strip()
                if not pair or ":" not in pair:
                    raise GateError(
                        f"--tie-break 格式错误：{pair!r}；应为 SID:candidate文件名。"
                    )
                sid, _, name = pair.partition(":")
                tie_break[sid.strip()] = name.strip()
        result = prepare_jianying_voice(
            args.project,
            draft_dir=args.draft,
            voice_dir=args.voice_dir,
            voice_name=args.voice_name,
            apply=args.apply,
            approved_by=args.approved_by,
            order=order,
            binding=args.binding,
            tie_break=tie_break,
        )
        print_json(result)
        return 0
    if args.command == "render":
            result = render_release(args.project, args.release)
            print_json(result)
            return 0
    if args.command == "draft":
            result = make_draft(
                args.project,
                args.release,
                draft_root=args.draft_root,
                user_data=args.user_data,
            )
            print_json(result)
            return 0
    if args.command == "verify":
            report = verify_release(args.project, args.release)
            print_json(report)
            return 0 if report["automated_pass"] else 4
    if args.command == "native-voice-confirm":
            print_json(confirm_native_voice(args.project, args.by))
            return 0
    if args.command == "approve-final":
            print_json(approve_final(args.project, args.by))
            return 0
    if args.command == "status":
            return command_status(args.project)
    if args.command == "obs-setup":
            if args.list_monitors:
                print_json(enumerate_monitors())
                return 0
            result = setup_obs(
                args.output_dir,
                monitor_index=args.monitor,
                recording_dir=args.recordings,
                apply=args.apply,
            )
            print_json(result)
            return 0
    if args.command == "presets":
            result = install_presets() if args.install else build_asset_presets()
            print_json(result)
            return 0
    if args.command == "contract":
            if args.external:
                print_json(external_skill_detail(args.external))
                return 0
            if args.list_external:
                payload = list_external_skills()
                if args.json:
                    print_json(payload)
                else:
                    print(format_external_list(payload))
                return 0
            contract = build_contract()
            if args.json:
                print_json(contract)
            else:
                print(format_contract(contract))
            return 0
    raise DVError(f"未知命令：{args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
