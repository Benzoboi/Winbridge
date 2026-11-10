"""Desktop integration: MIME handler for .exe/.msi/.bat and per-app .desktop entries."""
from __future__ import annotations

import os
import re
import shutil
import site
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

from . import paths
from .icons import extract_icon
from .models import App

WINBRIDGE_MIMES: list[str] = [
    "application/x-ms-dos-executable",
    "application/vnd.microsoft.portable-executable",
    "application/x-msdownload",
    "application/x-msi",
    "application/x-ms-installer",
    "application/x-dosexec",
    "application/x-bat",
    # .reg: ours, plus the shared-mime-info name that also claims *.reg (either may win).
    "application/x-ms-regedit",
    "text/x-ms-regedit",
]

_SUBPROCESS_TIMEOUT = 20
_APP_PREFIX = "winbridge-"

_MIME_XML = """<?xml version="1.0" encoding="UTF-8"?>
<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">
  <mime-type type="application/x-ms-dos-executable">
    <comment>Windows executable</comment>
    <glob pattern="*.exe"/>
  </mime-type>
  <mime-type type="application/vnd.microsoft.portable-executable">
    <comment>Windows PE executable</comment>
    <alias type="application/x-msdownload"/>
    <alias type="application/x-dosexec"/>
    <glob pattern="*.exe"/>
  </mime-type>
  <mime-type type="application/x-msi">
    <comment>Windows Installer package</comment>
    <alias type="application/x-ms-installer"/>
    <glob pattern="*.msi"/>
  </mime-type>
  <mime-type type="application/x-bat">
    <comment>Windows batch file</comment>
    <glob pattern="*.bat"/>
  </mime-type>
  <mime-type type="application/x-ms-regedit">
    <comment>Windows registry file</comment>
    <sub-class-of type="text/plain"/>
    <glob pattern="*.reg"/>
  </mime-type>
</mime-info>
"""


# --- helpers -----------------------------------------------------------------

def _mime_dir() -> Path:
    return paths.DATA_HOME / "mime"


def _mime_xml_path() -> Path:
    return _mime_dir() / "packages" / "winbridge.xml"


def _mime_desktop_path() -> Path:
    return paths.APPLICATIONS_DIR / paths.MIME_DESKTOP_ID


def _mimeapps_path() -> Path:
    return paths.CONFIG_HOME / "mimeapps.list"


def _run_optional(argv: list[str]) -> bool:
    """Run a helper if installed. Never raises."""
    if shutil.which(argv[0]) is None:
        return False
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=_SUBPROCESS_TIMEOUT, check=False)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _atomic_write(dest: Path, text: str, mode: int = 0o644) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".wb-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _escape_value(text: str) -> str:
    """Desktop Entry `string` escaping; control chars cannot break out of the line."""
    text = text.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return re.sub(r"[\x00-\x1f\x7f]", " ", text)


_EXEC_SPECIAL = set(" \t\n\"'\\<>~|&;$*?#()`")


def quote_exec_arg(arg: str) -> str:
    """Quote one Exec argument per the Desktop Entry spec (before string-level escaping)."""
    arg = arg.replace("%", "%%")
    if arg and not any(c in _EXEC_SPECIAL for c in arg):
        return arg
    for ch in ("\\", '"', "`", "$"):
        arg = arg.replace(ch, "\\" + ch)
    return f'"{arg}"'


def _exec_line(args: list[str], trailing_codes: tuple[str, ...] = ()) -> str:
    line = " ".join([quote_exec_arg(a) for a in args] + list(trailing_codes))
    return _escape_value(line)


def _winbridge_argv() -> list[str]:
    """Absolute command for Exec=. Desktop sessions often lack ~/.local/bin or a venv on PATH,
    so a bare `winbridge` would silently fail to launch."""
    found = shutil.which("winbridge")
    if found:
        return [os.path.abspath(found)]
    for scheme in (None, f"{os.name}_user"):
        try:
            d = sysconfig.get_path("scripts", scheme) if scheme else sysconfig.get_path("scripts")
        except KeyError:
            continue
        cand = Path(d) / "winbridge"
        if cand.is_file() and os.access(cand, os.X_OK):
            return [str(cand)]
    argv = [sys.executable or "python3", "-m", "winbridge.cli"]
    pkg_root = str(Path(__file__).resolve().parent.parent)
    try:
        site_dirs = [*site.getsitepackages(), site.getusersitepackages()]
    except AttributeError:
        site_dirs = []
    default_paths = {os.path.realpath(p) for p in site_dirs}
    if os.path.realpath(pkg_root) not in default_paths:
        argv = ["env", f"PYTHONPATH={pkg_root}", *argv]  # running from a source checkout
    return argv


def _desktop_text(entries: list[tuple[str, str]]) -> str:
    return "[Desktop Entry]\n" + "".join(f"{k}={v}\n" for k, v in entries)


def _refresh_databases() -> None:
    _run_optional(["update-desktop-database", str(paths.APPLICATIONS_DIR)])


# --- MIME handler ------------------------------------------------------------

def install_mime_handler() -> None:
    paths.ensure_dirs()
    _atomic_write(_mime_xml_path(), _MIME_XML)
    _run_optional(["update-mime-database", str(_mime_dir())])
    entries = [
        ("Type", "Application"),
        ("Version", "1.0"),
        ("Name", "Winbridge"),
        ("Comment", _escape_value("Run Windows programs")),
        ("Exec", _exec_line([*_winbridge_argv(), "open"], ("%f",))),
        ("Icon", "wine"),
        ("Terminal", "false"),
        ("NoDisplay", "true"),
        ("Categories", "Utility;"),
        ("MimeType", ";".join(WINBRIDGE_MIMES) + ";"),
    ]
    _atomic_write(_mime_desktop_path(), _desktop_text(entries), 0o755)
    _refresh_databases()
    # xdg-mime cannot create mimeapps.list in a missing config dir and still exits 0.
    _mimeapps_path().parent.mkdir(parents=True, exist_ok=True)
    for mime in WINBRIDGE_MIMES:
        _run_optional(["xdg-mime", "default", paths.MIME_DESKTOP_ID, mime])


def _strip_defaults(text: str) -> str:
    """Drop our desktop id from every mimeapps.list association line."""
    out = []
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith(("#", "[")):
            key, _, val = line.partition("=")
            ids = [v for v in val.split(";") if v]
            if paths.MIME_DESKTOP_ID in ids:
                ids = [v for v in ids if v != paths.MIME_DESKTOP_ID]
                if not ids:
                    continue
                line = f"{key}={';'.join(ids)};"
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def remove_mime_handler() -> None:
    for p in (_mime_desktop_path(), _mime_xml_path()):
        try:
            p.unlink()
        except OSError:
            pass
    mimeapps = _mimeapps_path()
    try:
        text = mimeapps.read_text(encoding="utf-8")
        new = _strip_defaults(text)
        if new != text:
            _atomic_write(mimeapps, new)
    except (OSError, UnicodeDecodeError):
        pass
    _run_optional(["update-mime-database", str(_mime_dir())])
    _refresh_databases()


def mime_handler_installed() -> bool:
    return _mime_desktop_path().is_file() and _mime_xml_path().is_file()


# --- per-app entries ---------------------------------------------------------

def _entry_path(app_id: str) -> Path:
    return paths.APPLICATIONS_DIR / f"{_APP_PREFIX}{app_id}.desktop"


def _icon_path(app_id: str) -> Path:
    return paths.ICONS_DIR / f"{_APP_PREFIX}{app_id}.png"


def _check_id(app_id: str) -> str:
    if not re.fullmatch(r"[a-z0-9-]+", app_id):
        raise ValueError(f"invalid app id: {app_id!r}")
    return app_id


def _wm_class(exe: str) -> str:
    return re.split(r"[\\/]", exe)[-1].lower()


def _resolve_icon(app: App) -> str:
    if app.icon and Path(app.icon).is_file():
        return app.icon
    dest = _icon_path(app.id)
    if app.exe and extract_icon(Path(app.exe), dest):
        return str(dest)
    return "wine"


def write_app_entry(app: App) -> Path:
    _check_id(app.id)
    entries = [
        ("Type", "Application"),
        ("Version", "1.0"),
        ("Name", _escape_value(app.name or app.id)),
        ("Comment", "Windows application (Winbridge)"),
        ("Exec", _exec_line([*_winbridge_argv(), "launch", app.id])),
        ("Icon", _escape_value(_resolve_icon(app))),
        ("Terminal", "false"),
        ("Categories", "Utility;X-Wine;"),
        ("StartupNotify", "true"),
        ("X-Winbridge-Id", app.id),
    ]
    wm = _wm_class(app.exe)
    if wm:
        entries.insert(8, ("StartupWMClass", _escape_value(wm)))
    dest = _entry_path(app.id)
    _atomic_write(dest, _desktop_text(entries), 0o755)
    _refresh_databases()
    return dest


def remove_app_entry(app_id: str) -> None:
    try:
        _check_id(app_id)
    except ValueError:
        return
    for p in (_entry_path(app_id), _icon_path(app_id)):
        try:
            p.unlink()
        except OSError:
            pass
    _refresh_databases()
