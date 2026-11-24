"""Update checks for the downloaded runtimes (umu-launcher, GE-Proton). No GUI imports.

System packages (wine, winetricks, lutris) are left to the system updater on purpose.
Settings live in CONFIG_HOME/winbridge/settings.json. Nothing here raises: failures end up in
the returned UpdateResult.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import paths, runtime

log = logging.getLogger(__name__)

CHECK_INTERVAL = 7 * 24 * 3600
RETRY_INTERVAL = 3600          # after a failed automatic attempt
ONLINE_HOST = ("api.github.com", 443)

COMP_UMU = "umu"
COMP_PROTON = "proton"
ALL_COMPONENTS = (COMP_UMU, COMP_PROTON)

UPDATED, CURRENT, AVAILABLE, SKIPPED, FAILED = "updated", "current", "available", "skipped", "failed"

Progress = Callable[[str], None]


# --------------------------------------------------------------------------- settings

def settings_file() -> Path:
    return paths.CONFIG_HOME / "winbridge" / "settings.json"


def load_settings() -> dict:
    data: dict = {}
    try:
        raw = json.loads(settings_file().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        pass
    auto = data.get("auto_update", True)
    out = dict(data)
    out["auto_update"] = auto if isinstance(auto, bool) else True
    for key in ("last_check", "last_attempt"):
        val = data.get(key, 0)
        out[key] = float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else 0.0
    return out


def save_settings(settings: dict) -> bool:
    f = settings_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=".settings-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(settings, out, indent=2, sort_keys=True)
            os.replace(tmp, f)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return True
    except OSError as e:
        log.warning("could not save %s: %s", f, e)
        return False


def auto_update_enabled() -> bool:
    return bool(load_settings()["auto_update"])


def set_auto_update(on: bool) -> bool:
    s = load_settings()
    s["auto_update"] = bool(on)
    return save_settings(s)


def core_fonts_enabled() -> bool:
    """Microsoft core fonts in every new prefix (runtime.BASE_VERBS); on unless switched off."""
    return load_settings().get("core_fonts", True) is not False


def set_core_fonts(on: bool) -> bool:
    s = load_settings()
    s["core_fonts"] = bool(on)
    return save_settings(s)


def last_check() -> float:
    return float(load_settings()["last_check"])


# --------------------------------------------------------------------------- results

@dataclass
class ComponentResult:
    name: str                 # COMP_*
    status: str               # updated | current | available | skipped | failed
    old: str | None = None
    new: str | None = None
    detail: str = ""


@dataclass
class UpdateResult:
    components: list[ComponentResult] = field(default_factory=list)
    offline: bool = False
    pruned: list[str] = field(default_factory=list)

    def _with(self, status: str) -> list[ComponentResult]:
        return [c for c in self.components if c.status == status]

    @property
    def updated(self) -> list[ComponentResult]:
        return self._with(UPDATED)

    @property
    def available(self) -> list[ComponentResult]:
        return self._with(AVAILABLE)

    @property
    def failed(self) -> list[ComponentResult]:
        return self._with(FAILED)

    @property
    def ok(self) -> bool:
        return not self.failed and not self.offline


# --------------------------------------------------------------------------- checks

def online(timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection(ONLINE_HOST, timeout=timeout):
            return True
    except OSError:
        return False


def _safe(fn: Callable[[], ComponentResult], name: str) -> ComponentResult:
    try:
        return fn()
    except Exception as e:  # network, fs, bad JSON: report, never raise
        log.warning("update step %s failed: %s", name, e)
        return ComponentResult(name, FAILED, detail=str(e))


def _umu(apply: bool, progress: Progress) -> ComponentResult:
    old = runtime.installed_umu_tag()
    if not apply:
        if runtime.shutil.which("umu-run"):
            return ComponentResult(COMP_UMU, SKIPPED, detail="managed by the system")
        if runtime.find_umu() is None:
            return ComponentResult(COMP_UMU, SKIPPED, detail="not installed")
        latest = runtime.latest_umu_tag()
        return ComponentResult(COMP_UMU, CURRENT if latest == old else AVAILABLE, old, latest)
    state, detail = runtime.update_umu_status(progress)
    if state == UPDATED:
        return ComponentResult(COMP_UMU, UPDATED, old, runtime.installed_umu_tag() or detail)
    if state == CURRENT:
        return ComponentResult(COMP_UMU, CURRENT, old, detail)
    return ComponentResult(COMP_UMU, state, old, detail=detail)


def _proton(apply: bool, progress: Progress) -> ComponentResult:
    newest = runtime.latest_proton()
    if newest is None:
        return ComponentResult(COMP_PROTON, SKIPPED, detail="not installed")
    old = newest.name
    if not apply:
        latest = runtime.latest_proton_tag()
        have = latest in runtime.installed_proton_tags()
        return ComponentResult(COMP_PROTON, CURRENT if have else AVAILABLE, old, latest)
    state, detail = runtime.update_proton_status(progress)
    if state == FAILED:
        return ComponentResult(COMP_PROTON, FAILED, old, detail=detail)
    return ComponentResult(COMP_PROTON, state, old, detail if state == UPDATED else old)


def check_now(progress: Progress = lambda _m: None, apply: bool = True,
              components: tuple[str, ...] = ALL_COMPONENTS) -> UpdateResult:
    """Look for newer umu-launcher / GE-Proton; install them when apply is True.

    A system umu-run is never replaced. Old GE-Proton builds are pruned after a successful update.
    Never raises.
    """
    result = UpdateResult()
    steps = {COMP_UMU: _umu, COMP_PROTON: _proton}
    for name in components:
        if name in steps:
            result.components.append(_safe(lambda n=name: steps[n](apply, progress), name))
    if apply and any(c.name == COMP_PROTON and c.status == UPDATED for c in result.components):
        try:
            result.pruned = runtime.prune_old_proton(progress=progress)
        except Exception as e:
            log.warning("pruning old GE-Proton failed: %s", e)
    if result.components and all(c.status == FAILED for c in result.components):
        result.offline = not online()
    return result


def is_due(now: float | None = None) -> bool:
    s = load_settings()
    now = time.time() if now is None else now
    if not s["auto_update"]:
        return False
    if now - s["last_check"] < CHECK_INTERVAL:
        return False
    return now - s["last_attempt"] >= RETRY_INTERVAL


def maybe_auto_update(progress: Progress = lambda _m: None, now: float | None = None) -> UpdateResult | None:
    """Weekly background check. None when not due, disabled or offline. Safe in a daemon thread."""
    try:
        now = time.time() if now is None else now
        if not is_due(now):
            return None
        if not online():
            return None
        s = load_settings()
        s["last_attempt"] = now
        save_settings(s)
        result = check_now(progress)
        if not result.failed:
            s = load_settings()
            s["last_check"] = now
            save_settings(s)
        return result
    except Exception as e:
        log.warning("automatic update check failed: %s", e)
        return None


def record_manual_check(now: float | None = None) -> None:
    """Manual checks count as the weekly check too."""
    s = load_settings()
    s["last_check"] = time.time() if now is None else now
    save_settings(s)


# --------------------------------------------------------------------------- CLI

def _line(c: ComponentResult) -> str:
    label = {COMP_UMU: "umu-launcher", COMP_PROTON: "GE-Proton"}.get(c.name, c.name)
    if c.status in (UPDATED, AVAILABLE):
        what = f"{c.old or '?'} -> {c.new or '?'}"
        return f"{label}: {'updated' if c.status == UPDATED else 'update available'} ({what})"
    if c.status == CURRENT:
        return f"{label}: up to date ({c.new or c.old or '?'})"
    return f"{label}: {c.status} ({c.detail})" if c.detail else f"{label}: {c.status}"


def run_cli(check_only: bool = False, out=None) -> int:
    """`winbridge update [--check]`: 0 when nothing failed, 1 otherwise."""
    out = out or sys.stdout
    paths.ensure_dirs()
    result = check_now(progress=lambda m: print(m, file=sys.stderr), apply=not check_only)
    for c in result.components:
        print(_line(c), file=out)
    for name in result.pruned:
        print(f"removed old {name}", file=out)
    if result.offline:
        print("no network connection", file=sys.stderr)
    if not result.failed and not check_only:
        record_manual_check()
    return 0 if result.ok else 1
