"""Adopt programs that are already installed in a winbridge prefix but have no registered app.

This happens when an installer ran as a plain program (its name gave no hint, e.g.
`flstudio_win64_21.1.1.3750.exe`): the program got installed, but nothing reached the menu.
We look for the same things install_exe looks for (Start Menu/Desktop shortcuts, else exes
under Program Files), skip what Wine itself ships, and register the rest.

Each prefix remembers which programs were already seen (`.winbridge-known` in the prefix), so
an app the user removed with --keep-prefix is not adopted again.
"""
from __future__ import annotations

import fcntl
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from . import models, paths, runtime
from .models import App

log = logging.getLogger(__name__)

Progress = Callable[[str], None]

KNOWN_FILE = ".winbridge-known"
# A prefix whose registry changed this recently may still be mid-install (install_exe registers
# its apps right after the installer's wineserver exits).
QUIET_SECONDS = 120

# Directories Wine/Proton create under Program Files*: never user programs.
_STOCK_DIRS = {
    "common files", "internet explorer", "windows media player", "windows nt", "windows defender",
    "windows mail", "windows photo viewer", "windows sidebar", "windows portable devices",
    "windows journal", "microsoft", "microsoft.net", "msbuild", "reference assemblies", "dotnet",
}
# Extra names (lowercase stem, searched) that are never the main program of an install.
_SKIP_NAME_RE = re.compile(
    r"(unins|uninst|deinst|setup|install|redist|update|crash|report|helper|service|elevat|"
    r"diagnos|microsoftedge|notepad|wordpad|iexplore|wmplayer)"
)


def wine_root(prefix: Path) -> Path | None:
    """The directory holding drive_c: the prefix itself (wine, umu with pfx -> .) or prefix/pfx
    (Proton compatdata layout)."""
    for root in (prefix, prefix / "pfx"):
        if (root / "drive_c").is_dir() and ((root / "system.reg").is_file() or (root / "user.reg").is_file()):
            return root
    return None


def _wineserver_running(root: Path) -> bool:
    """Wine keeps its socket at /tmp/.wine-<uid>/server-<dev>-<ino>/socket while a server runs."""
    try:
        st = os.stat(root)
    except OSError:
        return False
    sock = Path(f"/tmp/.wine-{os.getuid()}/server-{st.st_dev:x}-{st.st_ino:x}/socket")
    return sock.exists()


def prefix_busy(root: Path, now: float | None = None) -> bool:
    if _wineserver_running(root):
        return True
    now = time.time() if now is None else now
    for name in ("system.reg", "user.reg"):
        try:
            if now - (root / name).stat().st_mtime < QUIET_SECONDS:
                return True
        except OSError:
            continue
    return False


def _key(root: Path, exe: Path) -> str:
    """Stable id of an exe inside a prefix (survives moving the data dir)."""
    drive_c = os.path.realpath(root / "drive_c")
    return os.path.relpath(os.path.realpath(exe), drive_c).replace(os.sep, "/").lower()


def _known(prefix: Path) -> set[str]:
    try:
        return {ln.strip() for ln in (prefix / KNOWN_FILE).read_text(encoding="utf-8").splitlines() if ln.strip()}
    except (OSError, UnicodeDecodeError):
        return set()


def _remember(prefix: Path, keys: Iterable[str]) -> None:
    new = sorted(set(keys) - _known(prefix))
    if not new:
        return
    try:
        with (prefix / KNOWN_FILE).open("a", encoding="utf-8") as f:
            f.writelines(k + "\n" for k in new)
    except OSError:
        log.warning("could not write %s in %s", KNOWN_FILE, prefix)


def remember_app(app: App) -> None:
    """Mark an app's exe as seen, so removing the app but keeping its prefix does not re-adopt it."""
    prefix = Path(app.prefix)
    root = wine_root(prefix)
    if root is not None:
        _remember(prefix, [_key(root, Path(app.exe))])


def _is_stock(root: Path, exe: Path) -> bool:
    parts = Path(_key(root, exe)).parts
    if not parts or parts[0] in ("..", "windows"):
        return True
    return parts[0].startswith("program files") and len(parts) > 1 and parts[1] in _STOCK_DIRS


def _wanted(root: Path, exe: Path) -> bool:
    return not (_is_stock(root, exe) or runtime._skip_exe(exe) or _SKIP_NAME_RE.search(exe.stem.lower()))


def _nice_name(exe: Path) -> str:
    strings = runtime._mod("pe_kind").version_strings(exe)
    for key in ("ProductName", "FileDescription"):
        val = (strings.get(key) or "").strip()
        if val and not val.lower().startswith(("microsoft", "wine")) and len(val) <= 60:
            return val
    return exe.stem


def find_programs(prefix: Path) -> list[tuple[str, Path]]:
    """(display name, host exe) of user programs installed in a prefix, best first."""
    root = wine_root(prefix)
    if root is None:
        return []
    lnks, exes = runtime._snapshot(root)
    found = [(n, e) for n, e in runtime._lnk_candidates(root, lnks) if _wanted(root, e)]
    if found:
        return found
    cands = runtime._exe_candidates([e for e in exes if _wanted(root, Path(e))])
    return [(_nice_name(e), e) for _n, e in cands]


def _registered_prefixes(apps: Iterable[App]) -> set[str]:
    out: set[str] = set()
    for a in apps:
        for p in (Path(a.prefix), Path(a.prefix) / "pfx"):
            try:
                out.add(os.path.realpath(p))
            except (OSError, ValueError):
                continue
    return out


def _prefixes() -> list[Path]:
    try:
        entries = sorted(paths.PREFIXES_DIR.iterdir())
    except OSError:
        return []
    return [p for p in entries if not p.name.startswith(".") and p.is_dir() and not p.is_symlink()]


def adopt_prefix(prefix: Path, progress: Progress = lambda _m: None, rescan: bool = False) -> list[App]:
    """Register the programs of one prefix that are neither registered nor already seen."""
    root = wine_root(prefix)
    if root is None:
        return []
    known = set() if rescan else _known(prefix)
    found = find_programs(prefix)
    adopted: list[App] = []
    for name, exe in found:
        if _key(root, exe) in known or runtime._find_registered(exe) is not None:
            continue
        progress(f"Found {name} in {prefix.name}")
        app = runtime._register(name, exe, prefix, progress)
        if app is not None:
            adopted.append(app)
    _remember(prefix, (_key(root, e) for _n, e in found))
    return adopted


def adopt_all(progress: Progress = lambda _m: None, rescan: bool = False) -> list[App]:
    """Adopt programs from every prefix under PREFIXES_DIR that has no registered app.

    Safe to call concurrently (GUI start, CLI): a second caller returns [] at once.
    """
    if not paths.PREFIXES_DIR.is_dir():
        return []
    paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(paths.DATA_DIR / ".adopt.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return []
        adopted: list[App] = []
        apps = list(models.load_apps().values())
        taken = _registered_prefixes(apps)
        for prefix in _prefixes():
            try:
                root = wine_root(prefix)
                if root is None:
                    continue
                if os.path.realpath(prefix) in taken or os.path.realpath(root) in taken:
                    # Remember what the registered apps point at, for a later remove --keep-prefix.
                    _remember(prefix, (_key(root, Path(a.exe)) for a in apps
                                       if os.path.realpath(a.prefix) in (os.path.realpath(prefix),
                                                                         os.path.realpath(root))))
                    continue
                if prefix_busy(root):
                    log.info("skipping busy prefix %s", prefix)
                    continue
                adopted += adopt_prefix(prefix, progress, rescan=rescan)
            except Exception:  # one broken prefix must not stop the others
                log.exception("adopting from %s failed", prefix)
        return adopted
    finally:
        os.close(fd)


def install_or_adopt(installer: str | Path, progress: Progress | None = None) -> list[App]:
    """install_exe; when it registered nothing, look for programs that landed elsewhere
    (an installer that relaunched itself, or programs installed earlier as plain runs)."""
    apps = runtime.install_exe(installer) if progress is None else runtime.install_exe(installer, progress)
    if apps:
        return apps
    try:
        return adopt_all(progress or (lambda _m: None))
    except Exception:
        log.exception("adopt after empty install failed")
        return []
