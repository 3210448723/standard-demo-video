from __future__ import annotations

import os
import re
from pathlib import Path

from .common import SKILL_ROOT


ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def env_file_path() -> Path:
    raw = os.environ.get("DV_ENV_FILE", "").strip()
    if not raw:
        return SKILL_ROOT / ".env"
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (SKILL_ROOT / path).resolve()


def read_env_file(path: Path | None = None) -> dict[str, str]:
    target = Path(path) if path is not None else env_file_path()
    if not target.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in target.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not ENV_KEY_RE.fullmatch(key):
            continue
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        if value:
            values[key] = value
    return values


def load_into_environment() -> None:
    """Load the local .env without overriding variables supplied by the caller."""
    for key, value in read_env_file().items():
        if key != "DV_ENV_FILE":
            os.environ.setdefault(key, value)


def get_value(name: str, default: str | None = None) -> str | None:
    current = os.environ.get(name)
    if current:
        return current
    value = read_env_file().get(name)
    return value if value else default


def describe_config() -> dict[str, object]:
    path = env_file_path()
    values = read_env_file(path)
    return {
        "env_file": str(path),
        "exists": path.is_file(),
        "loaded_keys": sorted(values),
        "precedence": ["process", "env_file", "auto_detect"],
        "secret_reference": "${ENV:NAME}",
    }
