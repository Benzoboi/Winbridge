"""First-run setup shared by the GUI wizard and the CLI. No GUI imports.

A setup is a list of step keys, each installing only what is missing:
  system  -> system packages (one pkexec prompt, only when installer.is_ready() is False)
  runtime -> umu-launcher and/or GE-Proton downloads
  mime    -> .exe/.msi/.bat file association
"""
from __future__ import annotations

import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import installer, integration, paths, runtime

log = logging.getLogger(__name__)

STEP_SYSTEM = "system"
STEP_RUNTIME = "runtime"
STEP_MIME = "mime"
ALL_STEPS = (STEP_SYSTEM, STEP_RUNTIME, STEP_MIME)
FAILED_RETRY_SECONDS = 24 * 3600

_PCT_RE = re.compile(r"(\d{1,3})%\s*$")


def failed_marker() -> Path:
    return paths.DATA_DIR / ".setup-failed"


def wizard_marker() -> Path:
    return paths.DATA_DIR / ".wizard-done"


def _touch(p: Path) -> None:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    except OSError:
        log.warning("could not write %s", p)


def mark_failed() -> None:
    _touch(failed_marker())


def clear_failed() -> None:
    failed_marker().unlink(missing_ok=True)


def recently_failed(now: float | None = None) -> bool:
    try:
        age = (time.time() if now is None else now) - failed_marker().stat().st_mtime
    except OSError:
        return False
    return age < FAILED_RETRY_SECONDS


def mark_wizard_done() -> None:
    _touch(wizard_marker())


def wizard_done() -> bool:
    return wizard_marker().is_file()


def runtime_missing() -> bool:
    return runtime.find_umu() is None or runtime.latest_proton() is None


def plan(include_mime: bool = True) -> list[str]:
    """Steps still needed, in run order. Slow-ish (package queries): call off the UI thread."""
    steps = []
    if not installer.is_ready():
        steps.append(STEP_SYSTEM)
    if runtime_missing():
        steps.append(STEP_RUNTIME)
    if include_mime and not integration.mime_handler_installed():
        steps.append(STEP_MIME)
    return steps


def percent(line: str) -> float | None:
    """0..1 from progress lines like 'Downloading GE-Proton10-4: 45%'."""
    m = _PCT_RE.search(line or "")
    return min(int(m.group(1)), 100) / 100 if m else None


def any_runtime() -> bool:
    return not runtime_missing() or bool(shutil.which("wine") or shutil.which("wine64"))


def _system(say: Callable[[str], None]) -> bool:
    return installer.is_ready() or bool(installer.install_system_deps(say))


def _runtime(say: Callable[[str], None]) -> bool:
    umu = runtime.find_umu() or runtime.ensure_umu(say)
    proton = runtime.latest_proton() or runtime.ensure_proton(say)
    return bool(umu and proton)


def _mime(_say: Callable[[str], None]) -> bool:
    integration.install_mime_handler()
    return integration.mime_handler_installed()


_RUNNERS: dict[str, Callable[[Callable[[str], None]], bool]] = {
    STEP_SYSTEM: _system, STEP_RUNTIME: _runtime, STEP_MIME: _mime,
}


@dataclass
class SetupResult:
    failed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed


def run_steps(steps: list[str], on_step: Callable[[int, str], None] = lambda _i, _k: None,
              on_line: Callable[[str], None] = lambda _m: None) -> SetupResult:
    """Run steps in order; a failing step never stops the next one (wine may still work)."""
    paths.ensure_dirs()
    result = SetupResult()
    for i, step in enumerate(steps):
        on_step(i, step)
        try:
            ok = _RUNNERS[step](on_line)
        except Exception as e:  # network, fs, pkexec: report and keep going
            log.warning("setup step %s failed: %s", step, e)
            on_line(f"error: {e}")
            ok = False
        if not ok:
            result.failed.append(step)
    if result.ok:
        clear_failed()
        mark_wizard_done()
    else:
        mark_failed()
    return result
