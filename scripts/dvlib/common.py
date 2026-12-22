from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import yaml


SKILL_ROOT = Path(__file__).resolve().parents[2]
ASSETS = SKILL_ROOT / "assets"
STYLE_PATH = ASSETS / "styles" / "tokens.json"
MASTER_STYLE_PATH = ASSETS / "styles" / "jianying-master.json"
PROJECT_FILE = "project.yaml"
STATE_DIR = ".demo-video"


class DVError(RuntimeError):
    exit_code = 2


class GateError(DVError):
    """A required approval, environment, or evidence gate is not satisfied."""


class TransientInfraError(DVError):
    """A retryable failure before a valid business result was obtained."""


class ProductBugError(DVError):
    """A product/system inconsistency that must stop and preserve evidence."""


class ScenarioMismatchError(DVError):
    """Observed business output falls outside the approved script contract."""


class EnvironmentDriftError(GateError):
    """The live capture environment contradicts the approved project contract."""


_LOCK_LOCAL = threading.local()


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def stamp_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def load_tokens() -> dict[str, Any]:
    return json.loads(STYLE_PATH.read_text(encoding="utf-8"))


def load_master_style() -> dict[str, Any]:
    data = json.loads(MASTER_STYLE_PATH.read_text(encoding="utf-8"))
    if data.get("schema") != 1:
        raise GateError("剪映母版样式快照 schema 必须为 1")
    roles = data.get("roles")
    if not isinstance(roles, dict):
        raise GateError("剪映母版样式快照缺少 roles")
    required_numeric = (
        "font_size",
        "scale_x",
        "scale_y",
        "transform_x",
        "transform_y",
        "frame_width",
        "frame_height",
        "frame_horizontal_offset_ui",
        "frame_vertical_offset_ui",
        "background_alpha",
        "background_round_radius",
        "text_alpha",
        "global_alpha",
    )
    for name in ("subtitle", "heading_1", "chapter", "heading_3", "review"):
        role = roles.get(name)
        if not isinstance(role, dict):
            raise GateError(f"剪映母版样式快照缺少 {name} 角色")
        for field in required_numeric:
            value = role.get(field)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise GateError(f"母版角色 {name}.{field} 必须是数字")
        for field in ("frame_horizontal_offset_ui", "frame_vertical_offset_ui"):
            if not 0.0 <= float(role[field]) <= 1.0:
                raise GateError(f"母版角色 {name}.{field} 必须在 0 到 1 之间")
        for field in (
            "text_color",
            "background",
        ):
            raw = role.get(field)
            if not isinstance(raw, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", raw):
                raise GateError(f"母版角色 {name}.{field} 必须是 #RRGGBB 颜色")
    return data


def export_background_offset(ui_offset: float) -> float:
    """Convert Jianying's UI 0..1 background offset to its exported -1..1 value."""
    return float(ui_offset) * 2.0 - 1.0


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stable_hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256_bytes(raw)


def style_hash() -> str:
    """Hash both renderer tokens and the locked Jianying master style."""
    return stable_hash({"tokens": load_tokens(), "master": load_master_style()})


def resolve_master_font() -> Path | None:
    """Resolve only the system CJK font referenced by the locked master snapshot."""
    master = load_master_style()
    font = master.get("font") or {}
    resource = str(font.get("resource") or "zh-hans.ttf")
    fallback = str(font.get("fallback_resource") or "msyh.ttc")
    local = os.environ.get("LOCALAPPDATA")
    candidates: list[Path] = []
    if local:
        apps = Path(local) / "JianyingPro" / "Apps"
        if apps.is_dir():
            candidates.extend(sorted(apps.glob(f"*/Resources/Font/SystemFont/{resource}")))
    windir = Path(os.environ.get("WINDIR", "C:/Windows"))
    candidates.append(windir / "Fonts" / fallback)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def require_master_font() -> Path:
    path = resolve_master_font()
    if path is None:
        raise GateError(
            "未找到母版所用系统中文字体（剪映 zh-hans.ttf 或 Windows 微软雅黑）；"
            "不得静默替换为 Noto。请先安装剪映专业版或中文字体并运行 preflight。"
        )
    return path


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with temp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path: Path, value: Any, *, compact: bool = False) -> None:
    if compact:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(value, ensure_ascii=False, indent=2)
    write_bytes_atomic(path, (text + "\n").encode("utf-8"))


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise DVError(f"文件必须是 YAML 映射：{path}")
    return data


def project_path(value: str | Path) -> Path:
    p = Path(value).expanduser().resolve()
    if p.is_file():
        if p.name.lower() != PROJECT_FILE.lower():
            raise DVError(f"项目文件必须名为 {PROJECT_FILE}：{p}")
        return p
    candidate = p / PROJECT_FILE
    if candidate.is_file():
        return candidate
    raise GateError(f"找不到项目文件：{candidate}")


def project_root(project: dict[str, Any] | Path) -> Path:
    return project.parent if isinstance(project, Path) else Path(project["_path"]).parent


def load_project(value: str | Path) -> dict[str, Any]:
    path = project_path(value)
    project = load_yaml(path)
    project["_path"] = str(path)
    project["_root"] = str(path.parent)
    return project


def state_dir(value: str | Path) -> Path:
    p = project_path(value)
    return p.parent / STATE_DIR


def load_state(value: str | Path) -> dict[str, Any]:
    path = state_dir(value) / "state.json"
    if path.is_file():
        return read_json(path)
    return {"status": "draft", "active_release": None, "events": [], "updated_at": now_utc()}


def save_state(value: str | Path, state: dict[str, Any], event: str | None = None) -> None:
    state["updated_at"] = now_utc()
    if event:
        state.setdefault("events", []).append({"at": state["updated_at"], "event": event})
        state["events"] = state["events"][-200:]
    write_json(state_dir(value) / "state.json", state)


@contextmanager
def project_lock(value: str | Path, *, timeout: float = 30.0) -> Iterator[None]:
    """Serialize mutating commands for one project without leaking a stale lock file."""
    path = project_path(value)
    key = str(path.resolve())
    held = getattr(_LOCK_LOCAL, "held", None)
    if held is None:
        held = {}
        _LOCK_LOCAL.held = held
    if key in held:
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
            if held[key] <= 0:
                held.pop(key, None)
        return

    lock_dir = path.parent / STATE_DIR
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / "project.lock"
    handle = lock_path.open("a+b")
    locked = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise GateError(
                        f"项目正在被另一个制作命令占用，{timeout:g} 秒内未取得执行锁：{path.parent}"
                    ) from exc
                time.sleep(0.1)
        handle.seek(0)
        handle.write(f"pid={os.getpid()}".encode("ascii"))
        handle.flush()
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
    finally:
        if locked:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def normalize_version_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def executable_on_path(name: str) -> str | None:
    import shutil

    return shutil.which(name)


def python_command() -> list[str]:
    return [sys.executable]
