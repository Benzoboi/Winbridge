"""App model and JSON registry. Single source of truth for installed apps."""
from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import paths


@dataclass
class App:
    id: str                      # slug, unique, [a-z0-9-]+
    name: str                    # display name
    exe: str                     # absolute path to the .exe on the HOST fs
    prefix: str                  # absolute path to the wine prefix dir
    runner: str = "auto"         # "auto" | "proton" | "wine"
    args: list[str] = field(default_factory=list)
    icon: str = ""               # absolute path to png, or "" for default
    env: dict[str, str] = field(default_factory=dict)
    gamemode: bool = False       # run under gamemoderun (Feral GameMode) when installed
    mangohud: bool = False       # MANGOHUD=1 performance overlay

    @property
    def prefix_path(self) -> Path:
        return Path(self.prefix)


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "app"


_lock = threading.RLock()
_lock_depth = 0


@contextmanager
def registry_lock() -> Iterator[None]:
    """Reentrant lock over apps.json, also across processes (two `winbridge open` at once)."""
    global _lock_depth
    with _lock:
        if _lock_depth:
            _lock_depth += 1
            try:
                yield
            finally:
                _lock_depth -= 1
            return
        paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(paths.DATA_DIR / ".apps.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            _lock_depth = 1
            try:
                yield
            finally:
                _lock_depth = 0
        finally:
            os.close(fd)


def load_apps() -> dict[str, App]:
    try:
        raw = json.loads(paths.APPS_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    apps: dict[str, App] = {}
    for item in raw.get("apps", []):
        try:
            app = App(**item)
        except TypeError:
            continue
        apps[app.id] = app
    return apps


def save_apps(apps: dict[str, App]) -> None:
    paths.ensure_dirs()
    data = json.dumps({"apps": [asdict(a) for a in apps.values()]}, indent=2)
    fd, tmp = tempfile.mkstemp(dir=paths.DATA_DIR, prefix=".apps-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    os.replace(tmp, paths.APPS_FILE)


def unique_id(base: str, apps: dict[str, App]) -> str:
    base = slugify(base)
    if base not in apps:
        return base
    i = 2
    while f"{base}-{i}" in apps:
        i += 1
    return f"{base}-{i}"


def add_app(app: App) -> None:
    with registry_lock():
        apps = load_apps()
        apps[app.id] = app
        save_apps(apps)


def remove_app(app_id: str) -> App | None:
    with registry_lock():
        apps = load_apps()
        app = apps.pop(app_id, None)
        if app:
            save_apps(apps)
        return app


def get_app(app_id: str) -> App | None:
    return load_apps().get(app_id)
