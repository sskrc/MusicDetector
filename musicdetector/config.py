r"""Small JSON settings file: %APPDATA%\MusicDetector\config.json (or ~/.config/musicdetector)."""

from __future__ import annotations

import json
import os
from typing import Optional


def config_path() -> str:
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "MusicDetector", "config.json")


def load() -> dict:
    try:
        with open(config_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def get(key: str, env: Optional[str] = None) -> Optional[str]:
    """Environment variable wins over the config file."""
    if env and os.environ.get(env):
        return os.environ[env]
    return load().get(key) or None


def set(key: str, value: str) -> str:
    data = load()
    data[key] = value
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    return path
