"""Low-latency ASIO audio for DAWs: wineasio build, per-prefix registration, JACK launch env.

Recipes opt in with `audio = "asio"`. Such apps run on system Wine (GE-Proton cannot load a
wineasio builtin), get WineASIO registered in their prefix before every launch (installers
like FL Studio's rewrite the registry), and start under pw-jack so WineASIO reaches PipeWire.

Wine 10.2+ (PE/Unix split) needs a split build: PE wineasio64.dll + unix wineasio64.so.
The legacy ELF build (wineasio64.dll.so, upstream 1.3.0) loads there but hangs in
jack_client_open, because its threads are not created through Wine's unix side.
"""
from __future__ import annotations

import functools
import importlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable
from typing import Any

from . import paths

log = logging.getLogger(__name__)

Progress = Callable[[str], None]


@dataclass(frozen=True)
class Source:
    version: str
    url: str
    sha256: str
    make: tuple[str, ...]
    out_dir: str              # build output dir inside the source tree
    tools: tuple[str, ...]


# Upstream has no Wine 11 support yet; giang17's fork does (its PRs upstream are unmerged).
# Pinned to a reviewed tag: only the control-panel button forks (wineasio-settings), no network.
SPLIT_SOURCE = Source(
    "1.6.3", "https://codeload.github.com/giang17/wineasio/tar.gz/refs/tags/v1.6.3",
    "fc0b2a6472f25292c2874a65e386872cff4a3afeec65866dd1d392b6072d775c",
    ("make", "-f", "Makefile.wine11", "64", "WINE_PREFIX=/usr"), "build_wine11",
    ("make", "gcc", "x86_64-w64-mingw32-gcc", "x86_64-w64-mingw32-dlltool"),
)
# Same digest the Arch AUR package verifies.
LEGACY_SOURCE = Source(
    "1.3.0", "https://github.com/wineasio/wineasio/releases/download/v1.3.0/wineasio-1.3.0.tar.gz",
    "f8bf74c871233f65e5befecc7b4f2629f2566f84e951e363af0ad51eae516a4c",
    ("make", "64"), "build64", ("make", "gcc", "winegcc", "winebuild"),
)
CLSID = "{48D0C522-BFCC-45CC-8B84-17F25F33E6E8}"

PE_NAME = "wineasio64.dll"
SPLIT_UNIX_NAME = "wineasio64.so"
LEGACY_UNIX_NAME = "wineasio64.dll.so"
SPLIT_WINE = (10, 2)
SYSTEM_WINE_LIBS = ("/usr/lib/wine", "/usr/lib64/wine", "/usr/lib/x86_64-linux-gnu/wine",
                    "/usr/local/lib/wine", "/opt/wine-stable/lib/wine", "/opt/wine-staging/lib/wine")
OWN_DIR = paths.DATA_DIR / "wineasio"
# Legacy only: its fake PE dll asks Wine for builtin "wineasio.dll", but the package ships
# wineasio64.dll.so; WINEDLLPATH pointing here with the expected name makes it load.
DLLPATH_DIR = OWN_DIR / "dllpath"

LINKED_ENV = {"WINEASIO_CONNECT_TO_HARDWARE": "0",
              "WINEASIO_NUMBER_INPUTS": "2", "WINEASIO_NUMBER_OUTPUTS": "2"}

BUILD_TIMEOUT = 600
REGEDIT_TIMEOUT = 120
VERSION_TIMEOUT = 15
JACK_HEADERS = ("/usr/include/jack/jack.h", "/usr/local/include/jack/jack.h")

REG_TEXT = f"""Windows Registry Editor Version 5.00

[HKEY_LOCAL_MACHINE\\Software\\ASIO\\WineASIO]
"CLSID"="{CLSID}"
"Description"="WineASIO Driver"

[HKEY_LOCAL_MACHINE\\Software\\Classes\\CLSID\\{CLSID}]
@="WineASIO Object"

[HKEY_LOCAL_MACHINE\\Software\\Classes\\CLSID\\{CLSID}\\InProcServer32]
@="wineasio64.dll"
"ThreadingModel"="Apartment"
"""


def _mod(name: str) -> Any:
    return importlib.import_module(f"{__package__}.{name}")


def _runtime() -> Any:
    return _mod("runtime")


def wants_asio(recipe: Any) -> bool:
    return str(getattr(recipe, "audio", "") or "").lower() == "asio"


@functools.lru_cache(maxsize=1)
def wine_version() -> tuple[int, int] | None:
    wine = shutil.which("wine") or shutil.which("wine64")
    if not wine:
        return None
    try:
        out = subprocess.run([wine, "--version"], capture_output=True, text=True,
                             timeout=VERSION_TIMEOUT, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"wine-(\d+)\.(\d+)", out or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def split_wine() -> bool:
    v = wine_version()
    return v is None or v >= SPLIT_WINE  # unknown: assume current Wine


def _unix_name() -> str:
    return SPLIT_UNIX_NAME if split_wine() else LEGACY_UNIX_NAME


def find_wineasio() -> tuple[Path, Path, Path] | None:
    """(lib dir, unix .so, PE .dll) usable with the installed Wine: our build first, then a distro package."""
    for base in (OWN_DIR, *map(Path, SYSTEM_WINE_LIBS)):
        so, dll = base / "x86_64-unix" / _unix_name(), base / "x86_64-windows" / PE_NAME
        if so.is_file() and dll.is_file():
            return base, so, dll
    return None


def legacy_shadow() -> Path | None:
    """On split Wine, a system legacy wineasio is found before WINEDLLPATH and shadows our build."""
    if not split_wine():
        return None
    for base in map(Path, SYSTEM_WINE_LIBS):
        so = base / "x86_64-unix" / LEGACY_UNIX_NAME
        if so.is_file():
            return so
    return None


def _legacy_link(so: Path) -> Path | None:
    link = DLLPATH_DIR / "wineasio.dll.so"
    try:
        DLLPATH_DIR.mkdir(parents=True, exist_ok=True)
        if not (link.is_symlink() and os.readlink(link) == str(so)):
            link.unlink(missing_ok=True)
            link.symlink_to(so)
    except OSError as e:
        log.warning("could not prepare %s: %s", link, e)
        return None
    return DLLPATH_DIR


def apply_env(env: dict[str, str]) -> bool:
    """Make Wine find the wineasio builtin. False when no usable wineasio exists."""
    found = find_wineasio()
    if found is None or legacy_shadow() is not None:
        return False
    base, so, _dll = found
    if split_wine():
        extra = base if base == OWN_DIR else None  # distro dirs are already on Wine's path
    else:
        extra = _legacy_link(so)
        if extra is None:
            return False
    if extra is not None:
        old = env.get("WINEDLLPATH")
        env["WINEDLLPATH"] = str(extra) + (":" + old if old else "")
    if _mod("audiolink").available():
        # One stereo pair, wired to one device by audiolink instead of WineASIO's
        # connect-everything (which puts a laptop mic next to the interface: feedback).
        for k, v in LINKED_ENV.items():
            env.setdefault(k, v)
    return True


def start_linker(pid: int, env: dict[str, str]) -> None:
    """Detached audiolink watcher for the app's lifetime (only when apply_env disabled autoconnect)."""
    if env.get("WINEASIO_CONNECT_TO_HARDWARE") != "0":
        return
    try:
        subprocess.Popen([sys.executable, "-m", f"{__package__}.audiolink", str(pid)], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, start_new_session=True)
    except OSError as e:
        log.warning("could not start audiolink: %s", e)


def launch_wrapper() -> list[str]:
    """pw-jack makes libjack resolve to PipeWire on distros that keep real JACK as libjack."""
    pw = shutil.which("pw-jack")
    return [pw] if pw else []


# --------------------------------------------------------------------------- prefix

def is_registered(prefix: Path) -> bool:
    try:
        text = (prefix / "system.reg").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return CLSID.lower() in text.lower() and "\\\\ASIO\\\\WineASIO]" in text


def register(prefix: Path, wine: str, env: dict[str, str]) -> bool:
    """Copy the PE dll into system32 and write the driver's registry keys.

    A .reg import instead of regsvr32: regsvr32 loads the driver (and libjack), which can hang.
    """
    found = find_wineasio()
    sys32 = prefix / "drive_c" / "windows" / "system32"
    if found is None or not sys32.is_dir():
        return False
    target = sys32 / PE_NAME
    try:
        if not target.is_file() or target.read_bytes() != found[2].read_bytes():
            shutil.copyfile(found[2], target)
    except OSError as e:
        log.warning("could not copy %s into %s: %s", PE_NAME, sys32, e)
        return False
    if is_registered(prefix):
        return True
    rt = _runtime()
    reg = prefix / ".winbridge-wineasio.reg"
    try:
        reg.write_text(REG_TEXT, encoding="utf-8")
        run_env = dict(env)
        run_env["WINEPREFIX"] = str(prefix)
        rc = rt._run_logged([wine, "regedit", "/S", rt._to_windows_path(reg)], run_env, prefix,
                            f"wineasio-{prefix.name}", REGEDIT_TIMEOUT)
    finally:
        reg.unlink(missing_ok=True)
    if rc != 0:
        log.warning("wineasio registry import exited with %s", rc)
    return rc == 0


# --------------------------------------------------------------------------- build

def source() -> Source:
    return SPLIT_SOURCE if split_wine() else LEGACY_SOURCE


def build_tools_missing() -> list[str]:
    missing = [t for t in source().tools if shutil.which(t) is None]
    if not any(os.path.isfile(h) for h in JACK_HEADERS):
        missing.append("jack headers")
    return missing


def _build(progress: Progress) -> bool:
    rt = _runtime()
    src_info = source()
    progress(f"Downloading WineASIO {src_info.version}")
    try:
        dl = rt._download(src_info.url, "WineASIO", progress)
    except Exception as e:
        progress(f"WineASIO download failed: {e}")
        return False
    try:
        if dl.sha256 != src_info.sha256:
            progress("WineASIO download failed verification; not building it")
            return False
        with tempfile.TemporaryDirectory(dir=paths.DOWNLOAD_DIR, prefix=".wineasio-") as td:
            rt._safe_extract(dl.path, Path(td))
            src = Path(td) / f"wineasio-{src_info.version}"
            progress("Building WineASIO")
            rc = rt._run_logged(list(src_info.make), dict(os.environ), src, "wineasio-build", BUILD_TIMEOUT)
            out = src / src_info.out_dir
            so, dll = out / _unix_name(), out / PE_NAME
            if rc != 0 or not so.is_file() or not dll.is_file():
                progress("WineASIO build failed (see the wineasio-build log)")
                return False
            install(so, dll)
    except Exception as e:
        log.exception("wineasio build failed")
        progress(f"WineASIO build failed: {e}")
        return False
    finally:
        dl.path.unlink(missing_ok=True)
    progress("WineASIO ready")
    return True


def install(so: Path, dll: Path) -> None:
    """Copy a finished build into OWN_DIR in Wine's lib layout."""
    for f, sub, mode in ((so, "x86_64-unix", 0o755), (dll, "x86_64-windows", 0o644)):
        (OWN_DIR / sub).mkdir(parents=True, exist_ok=True)
        dest = OWN_DIR / sub / f.name
        shutil.copyfile(f, dest)
        dest.chmod(mode)


def ensure_wineasio(progress: Progress = print) -> bool:
    """A wineasio that works with the installed Wine, else build it into the user's data dir.

    Missing compilers/JACK headers are installed with one pkexec prompt (installer.py).
    """
    shadow = legacy_shadow()
    if shadow is not None:
        progress(f"Old WineASIO ({shadow}) does not work with this Wine and hides the new one; "
                 "remove its package (e.g. sudo pacman -R wineasio)")
        return False
    if find_wineasio() is not None:
        return True
    if build_tools_missing():
        progress("Installing build tools for WineASIO (authentication required)")
        installer = importlib.import_module(f"{__package__}.installer")
        installer.install_audio_build_deps(progress)
        missing = build_tools_missing()
        if missing:
            progress("Cannot build WineASIO, missing: " + ", ".join(missing))
            return False
    return _build(progress)
