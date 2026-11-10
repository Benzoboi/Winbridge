"""Windows registry (.reg) files: validation and import into an existing program's prefix.

A .reg file only makes sense inside the Wine prefix of the program it configures, so it is
always imported into a registered app's prefix (or one given explicitly), never into a new one.
"""
from __future__ import annotations

import codecs
from pathlib import Path

from . import models, runtime
from .models import App

HEADERS = ("REGEDIT4", "Windows Registry Editor Version 5.00")
REG_TIMEOUT = 120
_HEAD_BYTES = 4096


def _decode_head(raw: bytes) -> str:
    if raw.startswith(codecs.BOM_UTF16_LE):
        return raw[2:].decode("utf-16-le", "ignore")
    if raw.startswith(codecs.BOM_UTF16_BE):
        return raw[2:].decode("utf-16-be", "ignore")
    if raw.startswith(codecs.BOM_UTF8):
        raw = raw[3:]
    return raw.decode("latin-1")  # REGEDIT4 files use the ANSI code page; only the header matters


def is_reg_file(path: str | Path) -> bool:
    """True when the first non-blank line is a REGEDIT4 / version 5.00 header."""
    try:
        with Path(path).open("rb") as f:
            text = _decode_head(f.read(_HEAD_BYTES))
    except OSError:
        return False
    for line in text.splitlines():
        line = line.strip().strip("\x00")
        if line:
            return line in HEADERS
    return False


def target_prefix(app: App | None = None, prefix: str | Path | None = None) -> Path:
    """The prefix to import into; it must already exist (we never create one for a .reg)."""
    if app is not None:
        p = Path(app.prefix)
    elif prefix is not None:
        p = Path(prefix).expanduser().absolute()
    else:
        raise ValueError("no target program given")
    if not runtime._prefix_initialized(p):
        raise ValueError(f"not an existing Wine prefix: {p}")
    return p


def import_reg(path: str | Path, app: App | None = None, prefix: str | Path | None = None) -> int:
    """Run `regedit /S file` in the app's (or the given) prefix; returns regedit's exit code."""
    reg = Path(path).expanduser().resolve()
    if not reg.is_file() or not is_reg_file(reg):
        raise ValueError(f"not a Windows registry file: {reg}")
    pfx = target_prefix(app, prefix)
    ctx = runtime._make_ctx(app, reg, None, prefix=pfx)
    argv = runtime._argv(ctx, reg, ())
    key = f"regedit-{app.id if app else pfx.name}"
    return runtime._run_logged(argv, ctx.env, pfx, key, REG_TIMEOUT)


def registered_apps() -> list[App]:
    return sorted(models.load_apps().values(), key=lambda a: a.name.lower())
