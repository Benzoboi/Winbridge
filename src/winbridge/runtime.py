"""Runtime management: umu-launcher + GE-Proton fetch, prefixes, running and installing exes.

Plain `wine` is the fallback whenever umu-run or a GE-Proton build is unavailable.
All subprocesses are started from argv lists (never a shell); downloads are verified.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import platform
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from collections.abc import Callable, Iterable
from typing import Any

from . import models, paths
from .models import App

log = logging.getLogger(__name__)

Progress = Callable[[str], None]

PROTON_RELEASES_URL = "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest"
UMU_RELEASES_URL = "https://api.github.com/repos/Open-Wine-Components/umu-launcher/releases/latest"
NET_TIMEOUT = 30
USER_AGENT = "winbridge/0.1 (+https://github.com/)"
CHUNK = 1 << 20

UNKNOWN_GAMEID = "umu-0"
BASE_DLLOVERRIDES = {"winemenubuilder.exe": "d"}
# Windows-side paths for umu: a bare "msiexec" would be resolved against umu-run's cwd.
UMU_MSIEXEC = "c:\\windows\\system32\\msiexec.exe"
UMU_CMD = "c:\\windows\\system32\\cmd.exe"

# Installed into every prefix once: many programs hard-code verdana.ttf/arial.ttf (MTA:SA, launchers)
# and show only a cryptic "Error loading font" without them. Setting `core_fonts` turns it off.
BASE_VERBS: tuple[str, ...] = ("corefonts",)
BASE_MARKER = ".winbridge-base"
BASE_RETRY_SECONDS = 24 * 3600
# Plain exe runs record their exe here, so unused prefixes can tell portable games from leftovers.
SOURCE_FILE = ".winbridge-source"
# Wine's own tools, run by Windows path (umu resolves bare names against its cwd).
TOOLS = {
    "winecfg": "c:\\windows\\system32\\winecfg.exe",
    "regedit": "c:\\windows\\regedit.exe",
    "taskmgr": "c:\\windows\\system32\\taskmgr.exe",
    "uninstaller": "c:\\windows\\system32\\uninstaller.exe",
    "explorer": "c:\\windows\\explorer.exe",
    "cmd": UMU_CMD,
}

PREFIX_INIT_TIMEOUT = 900
INSTALLER_TIMEOUT = 6 * 3600
WINETRICKS_TIMEOUT = 3600
KILL_TIMEOUT = 20
MAX_LOGS_PER_KEY = 10

# Names (lowercase, without extension) of executables that are never apps.
_SKIP_EXE_RE = re.compile(
    r"^(unins\d*|uninst.*|uninstall.*|.*uninstaller.*|vc_?redist.*|vcredist.*|dxsetup|dxwebsetup|"
    r"directx.*|dotnet(fx)?.*|ndp\d.*|netfx.*|physx.*|oalinst|xnafx.*|crash_?report.*|"
    r"crash_?handler.*|.*crashpad.*|.*bugreport.*|setup|install|installer|update|updater|"
    r"repair|helper|dxdiag|winecfg|regedit|notepad|wordpad|iexplore|wmplayer|explorer)$"
)
_SKIP_LNK_RE = re.compile(r"(uninstall|deinstall|remove |readme|manual|help|website|homepage|license)", re.I)
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_VERB_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.=-]*$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")

_proton_lock = threading.Lock()
_umu_lock = threading.Lock()
_registry_lock = threading.RLock()
_prefix_locks_guard = threading.Lock()
_prefix_locks: dict[str, threading.Lock] = {}


class DownloadError(RuntimeError):
    pass


class UnsafeArchiveError(RuntimeError):
    pass


def _mod(name: str) -> Any:
    """Import a sibling module lazily (recipes, lnk, icons, integration)."""
    return importlib.import_module(f"{__package__}.{name}")


def _prefix_lock(prefix: Path) -> threading.Lock:
    key = str(prefix)
    with _prefix_locks_guard:
        lock = _prefix_locks.get(key)
        if lock is None:
            lock = _prefix_locks[key] = threading.Lock()
        return lock


# --------------------------------------------------------------------------- network

def _http_get(url: str, accept: str = "application/octet-stream"):
    if not url.startswith("https://"):
        raise DownloadError(f"refusing non-https URL: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    resp = urllib.request.urlopen(req, timeout=NET_TIMEOUT)  # noqa: S310 (scheme checked)
    final = getattr(resp, "geturl", lambda: url)()
    if final and not str(final).startswith("https://"):
        resp.close()
        raise DownloadError(f"redirected to non-https URL: {final}")
    return resp


def _fetch_json(url: str) -> dict:
    with _http_get(url, accept="application/vnd.github+json") as resp:
        data = json.loads(resp.read(4 << 20).decode("utf-8"))
    if not isinstance(data, dict):
        raise DownloadError("unexpected release JSON")
    return data


def _fetch_text(url: str, limit: int = 64 << 10) -> str:
    with _http_get(url, accept="text/plain") as resp:
        return resp.read(limit).decode("utf-8", "replace")


@dataclass
class _Downloaded:
    path: Path
    sha512: str
    sha256: str


def _download(url: str, label: str, progress: Progress, expected_size: int | None = None) -> _Downloaded:
    """Stream url into a fresh temp file in DOWNLOAD_DIR, hashing on the fly."""
    paths.DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=paths.DOWNLOAD_DIR, prefix=".dl-", suffix=".part")
    h512, h256 = hashlib.sha512(), hashlib.sha256()
    done = 0
    try:
        with os.fdopen(fd, "wb") as out, _http_get(url) as resp:
            total = expected_size
            try:
                header = int(resp.headers.get("Content-Length", "") or 0)
            except (AttributeError, ValueError):
                header = 0
            total = total or header or None
            limit = (total + (1 << 20)) if total else None
            last_pct = -1
            last_mb = 0
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                done += len(chunk)
                if limit is not None and done > limit:
                    raise DownloadError(f"{label}: download larger than announced")
                out.write(chunk)
                h512.update(chunk)
                h256.update(chunk)
                if total:
                    pct = done * 100 // total
                    if pct >= last_pct + 5:
                        last_pct = pct - pct % 5
                        progress(f"Downloading {label}: {min(pct, 100)}%")
                elif done - last_mb >= (16 << 20):
                    last_mb = done
                    progress(f"Downloading {label}: {done >> 20} MiB")
        if total and done != total:
            raise DownloadError(f"{label}: incomplete download ({done}/{total} bytes)")
        return _Downloaded(Path(tmp), h512.hexdigest(), h256.hexdigest())
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _parse_sha512sum(text: str, asset_name: str) -> str | None:
    for line in text.splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        digest = parts[0].lower()
        if len(digest) != 128 or not _HEX_RE.match(digest):
            continue
        if len(parts) > 1 and parts[-1].lstrip("*").rsplit("/", 1)[-1] != asset_name:
            continue
        return digest
    return None


def _verify(dl: _Downloaded, sha512: str | None, github_digest: str | None) -> bool:
    """True when at least one published checksum matches and none mismatch."""
    checked = False
    if sha512:
        if dl.sha512 != sha512.lower():
            return False
        checked = True
    if github_digest and ":" in github_digest:
        algo, _, value = github_digest.partition(":")
        mine = {"sha256": dl.sha256, "sha512": dl.sha512}.get(algo.lower())
        if mine is not None:
            if mine != value.lower():
                return False
            checked = True
    return checked


# --------------------------------------------------------------------------- archives

def _check_member(m: tarfile.TarInfo) -> None:
    name = m.name
    if not name or name.startswith("/") or "\\" in name or "\x00" in name:
        raise UnsafeArchiveError(f"unsafe member name: {name!r}")
    norm = posixpath.normpath(name)
    if norm == ".." or norm.startswith("../") or "/../" in f"/{norm}/":
        raise UnsafeArchiveError(f"path traversal: {name!r}")
    if not (m.isfile() or m.isdir() or m.issym() or m.islnk()):
        raise UnsafeArchiveError(f"special file not allowed: {name!r}")
    if m.issym():
        target = m.linkname
        if not target or target.startswith("/"):
            raise UnsafeArchiveError(f"absolute symlink: {name!r} -> {target!r}")
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(norm), target))
        if resolved == ".." or resolved.startswith("../"):
            raise UnsafeArchiveError(f"symlink escapes archive: {name!r} -> {target!r}")
    if m.islnk():
        target = posixpath.normpath(m.linkname or "")
        if not m.linkname or m.linkname.startswith("/") or target == ".." or target.startswith("../"):
            raise UnsafeArchiveError(f"hardlink escapes archive: {name!r} -> {m.linkname!r}")


def _safe_extract(archive: Path, dest: Path) -> None:
    """Extract a tar archive into dest, rejecting traversal, absolute paths, links out and devices."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:*") as tf:
        members = tf.getmembers()
        for m in members:
            _check_member(m)
        if hasattr(tarfile, "data_filter"):
            tf.extractall(dest, members=members, filter="data")
            return
        root = os.path.realpath(dest)
        for m in members:
            target = os.path.realpath(os.path.join(root, m.name))
            if os.path.commonpath([root, target]) != root:
                raise UnsafeArchiveError(f"member escapes destination: {m.name!r}")
            if m.isfile() or m.isdir():
                m.mode &= 0o755  # drop setuid/setgid/sticky and group/other write
        tf.extractall(dest, members=members)  # noqa: S202 (members validated above)


def _remove_tree(p: Path) -> None:
    if p.is_symlink() or p.is_file():
        p.unlink(missing_ok=True)
    elif p.exists():
        shutil.rmtree(p, ignore_errors=True)


# --------------------------------------------------------------------------- umu

def find_umu() -> Path | None:
    on_path = shutil.which("umu-run")
    if on_path:
        return Path(on_path)
    local = paths.RUNTIMES_DIR / "umu" / "umu-run"
    if local.is_file() and os.access(local, os.X_OK):
        return local
    return None


def ensure_umu(progress: Progress = print) -> Path | None:
    with _umu_lock:
        found = find_umu()
        if found:
            return found
        try:
            return _install_umu(progress)
        except Exception as e:  # network, archive, fs: report, never crash the caller
            log.warning("umu-launcher install failed: %s", e, exc_info=log.isEnabledFor(logging.DEBUG))
            progress(f"umu-launcher install failed: {e}")
            return None


def _install_umu(progress: Progress, rel: dict | None = None, replace: bool = False) -> Path | None:
    """Download + verify + unpack the zipapp. replace=True swaps an existing install and keeps it
    as umu.previous; a failure before the swap leaves the current install untouched."""
    if rel is None:
        progress("Looking up latest umu-launcher release")
        rel = _fetch_json(UMU_RELEASES_URL)
    assets = rel.get("assets") or []
    asset = next((a for a in assets if re.fullmatch(r"umu-launcher-[\w.+-]*-zipapp\.tar", str(a.get("name", "")))), None)
    if asset is None:
        progress("umu-launcher release has no zipapp asset")
        return None
    dl = _download(str(asset["browser_download_url"]), str(asset["name"]), progress, asset.get("size") or None)
    try:
        digest = asset.get("digest")
        if digest:
            if not _verify(dl, None, digest):
                progress("umu-launcher checksum mismatch, discarding download")
                return None
        else:
            # Upstream publishes no checksum sidecar; we rely on HTTPS.
            progress("umu-launcher: no published checksum, trusting HTTPS download")
        paths.RUNTIMES_DIR.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=paths.RUNTIMES_DIR, prefix=".staging-umu-"))
        try:
            progress("Extracting umu-launcher")
            _safe_extract(dl.path, staging)
            src = staging / "umu"
            run = src / "umu-run"
            if not run.is_file() or run.is_symlink():
                progress("umu-launcher archive does not contain umu/umu-run")
                return None
            run.chmod(0o755)
            _write_umu_version(src, str(rel.get("tag_name", "")))
            dest = paths.RUNTIMES_DIR / "umu"
            if replace and dest.is_dir() and not dest.is_symlink():
                _swap_dir(src, dest, paths.RUNTIMES_DIR / "umu.previous")
            else:
                if dest.exists() or dest.is_symlink():
                    _remove_tree(dest)  # an incomplete earlier install (find_umu found nothing usable)
                os.rename(src, dest)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    finally:
        dl.path.unlink(missing_ok=True)
    progress("umu-launcher installed")
    return find_umu()


# --------------------------------------------------------------------------- GE-Proton

def _proton_dirs() -> list[Path]:
    roots = [
        paths.RUNTIMES_DIR / "proton-ge",
        paths.HOME / ".steam" / "root" / "compatibilitytools.d",
        paths.DATA_HOME / "Steam" / "compatibilitytools.d",
    ]
    out: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for d in entries:
            if d.name.startswith(".") or "proton" not in d.name.lower() or not (d / "proton").is_file():
                continue
            key = os.path.realpath(d)
            if key not in seen:
                seen.add(key)
                out.append(d)
    return out


def _proton_version(d: Path) -> tuple:
    m = re.search(r"GE-Proton(\d+)-(\d+)", d.name)
    if m:
        return (1, int(m.group(1)), int(m.group(2)), d.name)
    m = re.search(r"Proton-(\d+)\.(\d+)-GE-(\d+)", d.name)  # pre-2022 naming
    if m:
        return (0, int(m.group(1)), int(m.group(2)), int(m.group(3)), d.name)
    return (-1, d.name)


def latest_proton() -> Path | None:
    dirs = [d for d in _proton_dirs() if "ge" in d.name.lower()]
    return max(dirs, key=_proton_version) if dirs else None


def _machine() -> str:
    m = platform.machine().lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(m, m)


def _pick_proton_asset(rel: dict) -> tuple[dict, dict | None] | None:
    tag = str(rel.get("tag_name", ""))
    assets = {str(a.get("name", "")): a for a in rel.get("assets") or []}
    arch = _machine()
    for name in (f"{tag}-{arch}.tar.gz", f"{tag}.tar.gz"):
        if name in assets:
            return assets[name], assets.get(name[: -len(".tar.gz")] + ".sha512sum")
    return None


def ensure_proton(progress: Progress = print) -> Path | None:
    """Latest GE-Proton into RUNTIMES_DIR/proton-ge/<tag>.

    If fetching/verifying fails, the newest already-installed build (or None) is returned.
    """
    with _proton_lock:
        try:
            installed = _install_proton(progress)
        except Exception as e:
            log.warning("GE-Proton install failed: %s", e, exc_info=log.isEnabledFor(logging.DEBUG))
            progress(f"GE-Proton install failed: {e}")
            installed = None
        return installed or latest_proton()


def _install_proton(progress: Progress) -> Path | None:
    progress("Looking up latest GE-Proton release")
    rel = _fetch_json(PROTON_RELEASES_URL)
    tag = str(rel.get("tag_name", ""))
    if not _TAG_RE.match(tag) or tag in (".", ".."):
        raise DownloadError(f"suspicious release tag: {tag!r}")
    base = paths.RUNTIMES_DIR / "proton-ge"
    dest = base / tag
    if (dest / "proton").is_file():
        progress(f"{tag} already installed")
        return dest
    picked = _pick_proton_asset(rel)
    if picked is None:
        progress(f"{tag}: no tarball for {_machine()}")
        return None
    tar_asset, sum_asset = picked
    expected = _parse_sha512sum(_fetch_text(str(sum_asset["browser_download_url"])), str(tar_asset["name"])) \
        if sum_asset else None
    if not expected and not tar_asset.get("digest"):
        progress(f"{tag}: no checksum published, refusing to install")
        return None
    dl = _download(str(tar_asset["browser_download_url"]), tag, progress, tar_asset.get("size") or None)
    try:
        if not _verify(dl, expected, tar_asset.get("digest")):
            progress(f"{tag}: checksum mismatch, discarding download")
            return None
        progress(f"{tag}: checksum OK, extracting")
        base.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=base, prefix=".staging-"))
        try:
            _safe_extract(dl.path, staging)
            tops = [p for p in staging.iterdir() if p.is_dir() and not p.is_symlink() and (p / "proton").is_file()]
            if len(tops) != 1:
                progress(f"{tag}: unexpected archive layout")
                return None
            if dest.exists() or dest.is_symlink():
                _remove_tree(dest)  # incomplete leftover: it has no proton script
            try:
                os.rename(tops[0], dest)
            except OSError:
                if not (dest / "proton").is_file():
                    raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    finally:
        dl.path.unlink(missing_ok=True)
    progress(f"{tag} installed")
    return dest


def _proton_bin(proton: Path, name: str) -> Path | None:
    for sub in ("files/bin", "dist/bin"):
        p = proton / sub / name
        if p.is_file():
            return p
    return None


# --------------------------------------------------------------------------- prefixes

def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:10]


def new_prefix(name: str, key: str | None = None) -> Path:
    """PREFIXES_DIR/<slug>-<hash>. Not created: wine/umu do that lazily.

    `key` (default: name) feeds the hash, so distinct keys never share a prefix.
    """
    return paths.PREFIXES_DIR / f"{models.slugify(name)[:40].strip('-') or 'app'}-{_short_hash(key or name)}"


def containing_prefix(exe: Path) -> Path | None:
    """The wine prefix whose drive_c holds exe (e.g. a game's own launcher), else None."""
    for anc in Path(os.path.abspath(exe)).parents:
        if anc.name.lower() == "drive_c" and _prefix_initialized(anc.parent):
            return anc.parent
    return None


def prefix_for_exe(exe: Path) -> Path:
    """Prefix used for exes not in the registry: the prefix they already live in,
    else one per containing directory."""
    inside = containing_prefix(exe)
    if inside is not None:
        return inside
    parent = Path(os.path.abspath(exe)).parent
    return new_prefix(parent.name or "root", key=str(parent))


_INSTALLER_RE = re.compile(r"(setup|install)", re.IGNORECASE)
_NOT_INSTALLER_RE = re.compile(r"(unins|uninst|deinst)", re.IGNORECASE)


def looks_like_installer(path: str | Path) -> bool:
    """Heuristic for `open`: .msi, setup/install in the name, or an .exe whose content shows an
    installer framework (pe_kind: Inno, NSIS, InstallShield, WiX Burn, SFX, version info);
    but never an uninstaller and never an exe that already lives inside an installed prefix."""
    p = Path(path)
    if p.suffix.lower() == ".msi":
        return True
    if _NOT_INSTALLER_RE.search(p.stem):
        return False
    if not _INSTALLER_RE.search(p.stem) and (p.suffix.lower() != ".exe" or not _mod("pe_kind").is_installer(p)):
        return False
    return containing_prefix(p) is None


def _prefix_initialized(prefix: Path) -> bool:
    return (prefix / "system.reg").is_file() or (prefix / "pfx" / "system.reg").is_file()


def prefix_runner(prefix: Path) -> str | None:
    """Which runner built an existing prefix: "proton" (umu/Proton layout), "wine", or None (new).

    Running the other one in it upgrades or rewrites the prefix, so "auto" sticks to its builder.
    """
    if (prefix / "config_info").is_file() or (prefix / "pfx").exists():
        return "proton"
    if (prefix / "system.reg").is_file():
        return "wine"
    return None


def _within(child: Path, parent: Path) -> bool:
    try:
        c, p = os.path.realpath(child), os.path.realpath(parent)
    except OSError:
        return False
    return c != p and os.path.commonpath([c, p]) == p


# --------------------------------------------------------------------------- recipes

def _find_recipe(exe: Path, allow_network: bool = False) -> Any | None:
    """Local recipe first; Lutris community data only as fallback.

    Network is allowed only from install_exe so double-click launches never wait on it.
    """
    try:
        recipe = _mod("recipes").find_recipe(exe)
    except Exception:
        log.exception("recipe lookup failed for %s", exe)
        return None
    if recipe is not None:
        return recipe
    try:
        return _mod("lutris").lookup_for_exe(exe, allow_network=allow_network)
    except Exception:
        log.exception("lutris lookup failed for %s", exe)
        return None


def _recipe_env(recipe: Any) -> dict[str, str]:
    """recipe env incl. WINEDLLOVERRIDES built from recipe.overrides."""
    if recipe is None:
        return {}
    try:
        return {str(k): str(v) for k, v in _mod("recipes").recipe_env(recipe).items()}
    except Exception:
        log.exception("recipe_env failed for %r", getattr(recipe, "match", recipe))
        return dict(getattr(recipe, "env", None) or {})


def _apply_recipe(recipe: Any, prefix: Path, ctx: "_Ctx", progress: Progress) -> None:
    """Install the recipe's winetricks verbs; recipes.py records finished verbs in the prefix,
    so repeated calls only retry what failed. Failures are never fatal."""
    if recipe is None:
        return
    regedits = list(getattr(recipe, "regedits", None) or [])
    if not getattr(recipe, "winetricks", None) and not regedits:
        return
    with _prefix_lock(prefix):
        progress(f"Applying fixes for {getattr(recipe, 'match', 'app')}")
        try:
            prefix.mkdir(parents=True, exist_ok=True)
            _mod("recipes").apply_recipe(recipe, prefix, _winetricks_runner(ctx, prefix))
        except Exception:
            log.exception("applying recipe %r failed", getattr(recipe, "match", recipe))
        if regedits:
            _import_regedits(regedits, prefix, ctx)


def _import_regedits(regedits: list[Any], prefix: Path, ctx: "_Ctx") -> None:
    """Import validated registry entries once per distinct set; failures are logged, never fatal."""
    try:
        text = _mod("lutris").reg_file_text(regedits)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        marker = prefix / ".winbridge-regedits"
        if marker.is_file() and digest in marker.read_text(encoding="utf-8").split():
            return
        reg = prefix / f".winbridge-{digest[:12]}.reg"
        reg.write_text(text, encoding="utf-8")
        head = [str(ctx.umu), "regedit"] if ctx.mode == "proton" else [str(ctx.wine), "regedit"]
        env = dict(ctx.env)
        env["WINEPREFIX"] = str(prefix)
        rc = _run_logged([*head, "/S", _to_windows_path(reg)], env, prefix, f"regedit-{prefix.name}", 120)
        reg.unlink(missing_ok=True)
        if rc == 0:
            with marker.open("a", encoding="utf-8") as f:
                f.write(digest + "\n")
        else:
            log.warning("regedit import exited with %s", rc)
    except Exception:
        log.exception("registry import failed in %s", prefix)


def _winetricks_runner(ctx: "_Ctx", prefix: Path) -> Callable[..., bool]:
    """Callable passed to recipes.apply_recipe as run_winetricks(prefix, [verbs]) -> bool.

    Also tolerates run(verbs) and run(*verbs); prefix arguments are ignored (it is bound here).
    """
    def run(*args: Any, **kwargs: Any) -> bool:
        verbs: list[str] = []
        items: list[Any] = list(args)
        if "verbs" in kwargs:
            items.append(kwargs["verbs"])
        for a in items:
            if isinstance(a, Path) or (isinstance(a, str) and os.path.abspath(a) == str(prefix)):
                continue
            if isinstance(a, str):
                verbs.extend(a.split())
            elif isinstance(a, Iterable):
                verbs.extend(str(v) for v in a)
        bad = [v for v in verbs if not _VERB_RE.match(v)]
        if bad:
            log.warning("ignoring invalid winetricks verbs: %s", bad)
        verbs = [v for v in verbs if _VERB_RE.match(v)]
        if not verbs:
            return True
        if ctx.mode == "proton":
            argv = [str(ctx.umu), "winetricks", "-q", *verbs]
        else:
            wt = shutil.which("winetricks")
            if not wt:
                log.warning("winetricks not installed; skipping %s", verbs)
                return False
            argv = [wt, "-q", *verbs]
        env = dict(ctx.env)
        env["WINEPREFIX"] = str(prefix)
        rc = _run_logged(argv, env, prefix if prefix.is_dir() else None, f"winetricks-{prefix.name}", WINETRICKS_TIMEOUT)
        if rc != 0:
            log.warning("winetricks %s exited with %s", verbs, rc)
        return rc == 0

    return run


# --------------------------------------------------------------------------- commands

@dataclass
class _Ctx:
    mode: str                 # "proton" | "wine"
    prefix: Path
    env: dict[str, str]
    umu: Path | None = None
    proton: Path | None = None
    wine: str | None = None
    asio: bool = False        # WineASIO env applied; launch under pw-jack
    wrap: list[str] = field(default_factory=list)  # e.g. gamemoderun, in front of everything


def _merge_overrides(*sources: dict[str, str] | str | None) -> str:
    merged: dict[str, str] = {}
    for src in sources:
        if not src:
            continue
        if isinstance(src, str):
            for part in src.split(";"):
                if "=" in part:
                    k, _, v = part.partition("=")
                    if k.strip():
                        merged[k.strip()] = v.strip()
        else:
            for k, v in src.items():
                merged[str(k)] = str(v)
    return ";".join(f"{k}={v}" for k, v in merged.items())


def _to_windows_path(p: Path) -> str:
    # Wine and Proton prefixes map Z: to the host root.
    return "Z:" + os.path.abspath(p).replace("/", "\\")


def _find_registered(exe: Path) -> App | None:
    target = os.path.realpath(exe)
    for app in models.load_apps().values():
        try:
            if os.path.realpath(app.exe) == target:
                return app
        except (OSError, ValueError):
            continue
    return None


def _resolve(app_or_exe: App | str | Path) -> tuple[App | None, Path]:
    if isinstance(app_or_exe, App):
        return app_or_exe, Path(app_or_exe.exe)
    exe = Path(os.path.abspath(Path(app_or_exe).expanduser()))
    return _find_registered(exe), exe


def _make_ctx(app: App | None, exe: Path, recipe: Any, prefix: Path | None = None) -> _Ctx:
    prefix = prefix or (Path(app.prefix) if app else prefix_for_exe(exe))
    # wine creates the prefix dir itself but not its parents ("wine: chdir to ... No such file").
    prefix.parent.mkdir(parents=True, exist_ok=True)
    requested = (app.runner if app else "auto") or "auto"
    recipe_runner = str(getattr(recipe, "runner", "") or "").lower()
    if requested == "auto" and recipe_runner in ("proton", "wine"):
        requested = recipe_runner
    if requested == "auto" and prefix_runner(prefix) == "wine":
        requested = "wine"
    # An explicit proton app or a Proton-layout prefix (pfx/) cannot take system Wine's wineasio.
    asio = (_mod("audio").wants_asio(recipe) and (app is None or app.runner != "proton")
            and not (prefix / "pfx").is_dir())
    if asio:
        requested = "wine"

    env = dict(os.environ)
    for k in ("WINEPREFIX", "WINEARCH", "PROTONPATH", "GAMEID", "PROTON_VERB"):
        env.pop(k, None)  # inherited values must never redirect us to another prefix/runtime
    env["WINEPREFIX"] = str(prefix)
    env.setdefault("WINEDEBUG", "-all")

    umu = proton = None
    if requested in ("auto", "proton"):
        umu, proton = find_umu(), latest_proton()
    if umu and proton:
        ctx = _Ctx("proton", prefix, env, umu=umu, proton=proton)
        env["GAMEID"] = UNKNOWN_GAMEID
        env["PROTONPATH"] = str(proton)
        env["PROTON_VERB"] = "waitforexitandrun"
    else:
        if requested == "proton":
            log.warning("proton runner requested but umu-run/GE-Proton missing; using wine")
        wine = shutil.which("wine") or shutil.which("wine64")
        if not wine:
            raise RuntimeError("No Wine runtime found. Run `winbridge setup` first.")
        ctx = _Ctx("wine", prefix, env, wine=wine)
        if not _prefix_initialized(prefix):
            env["WINEARCH"] = "win64"

    recipe_env = _recipe_env(recipe)
    app_env = dict(app.env) if app else {}
    for src in (recipe_env, app_env):
        for k, v in src.items():
            env[str(k)] = str(v)
    # Later sources win per DLL; winemenubuilder stays disabled unless explicitly re-enabled.
    env["WINEDLLOVERRIDES"] = _merge_overrides(
        BASE_DLLOVERRIDES, os.environ.get("WINEDLLOVERRIDES"),
        recipe_env.get("WINEDLLOVERRIDES"), app_env.get("WINEDLLOVERRIDES"),
    )
    env["WINEPREFIX"] = str(prefix)
    if asio and ctx.mode == "wine":
        ctx.asio = _mod("audio").apply_env(env)
    if app is not None:
        if app.gamemode and shutil.which("gamemoderun"):
            ctx.wrap = [shutil.which("gamemoderun") or "gamemoderun"]
        if app.mangohud:
            env["MANGOHUD"] = "1"  # Vulkan layer: covers DXVK/VKD3D games, also inside pressure-vessel
    return ctx


def _argv(ctx: _Ctx, exe: Path, args: Iterable[str]) -> list[str]:
    suffix = exe.suffix.lower()
    extra = [str(a) for a in args]
    if ctx.mode == "proton":
        head = [*ctx.wrap, str(ctx.umu)]
        if suffix == ".msi":
            return head + [UMU_MSIEXEC, "/i", _to_windows_path(exe), *extra]
        if suffix in (".bat", ".cmd"):
            return head + [UMU_CMD, "/c", _to_windows_path(exe), *extra]
        if suffix == ".reg":
            return head + ["regedit", "/S", _to_windows_path(exe), *extra]
        return head + [str(exe), *extra]
    head = [*ctx.wrap, *(_mod("audio").launch_wrapper() if ctx.asio else []), str(ctx.wine)]
    if suffix == ".msi":
        return head + ["msiexec", "/i", _to_windows_path(exe), *extra]
    if suffix in (".bat", ".cmd"):
        return head + ["cmd", "/c", _to_windows_path(exe), *extra]
    if suffix == ".reg":
        return head + ["regedit", "/S", _to_windows_path(exe), *extra]
    return head + [str(exe), *extra]


def build_command(app_or_exe: App | str | Path, args: Iterable[str] = ()) -> tuple[list[str], dict[str, str]]:
    """argv + full environment for running an exe/msi/bat. Never downloads anything."""
    app, exe = _resolve(app_or_exe)
    ctx = _make_ctx(app, exe, _find_recipe(exe))
    return _argv(ctx, exe, args), ctx.env


# --------------------------------------------------------------------------- processes

def _open_log(key: str):
    paths.LOG_DIR.mkdir(parents=True, exist_ok=True)
    safe = models.slugify(key)[:60] or "run"
    _prune_logs(safe)
    name = f"{safe}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.log"
    fd = os.open(paths.LOG_DIR / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    f = os.fdopen(fd, "wb")
    f.winbridge_path = paths.LOG_DIR / name  # type: ignore[attr-defined]  # read by run_exe
    return f


def _prune_logs(safe: str) -> None:
    try:
        logs = sorted(paths.LOG_DIR.glob(f"{safe}-2*.log"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return
    for old in logs[: max(0, len(logs) - MAX_LOGS_PER_KEY + 1)]:
        old.unlink(missing_ok=True)


def _run_logged(argv: list[str], env: dict[str, str], cwd: Path | None, key: str, timeout: float) -> int:
    with _open_log(key) as logf:
        logf.write(("$ " + " ".join(argv) + "\n").encode("utf-8", "replace"))
        logf.flush()
        try:
            return subprocess.run(
                argv, env=env, cwd=str(cwd) if cwd else None, stdin=subprocess.DEVNULL,
                stdout=logf, stderr=subprocess.STDOUT, timeout=timeout, check=False,
            ).returncode
        except subprocess.TimeoutExpired:
            log.warning("%s timed out after %ss", argv[0], timeout)
            return -1
        except OSError as e:
            log.warning("could not run %s: %s", argv[0], e)
            return -1


def run_exe(exe: str | Path, args: Iterable[str] = (), app: App | None = None, wait: bool = False,
            progress: Progress = lambda _m: None) -> subprocess.Popen | int:
    exe_path = Path(app.exe) if app else Path(os.path.abspath(Path(exe).expanduser()))
    if not exe_path.is_file():
        raise FileNotFoundError(str(exe_path))
    if app is None:
        app = _find_registered(exe_path)
    recipe = _find_recipe(exe_path)
    _ensure_asio(recipe, progress)
    ctx = _make_ctx(app, exe_path, recipe)
    if app is None and containing_prefix(exe_path) is None:
        _record_source(ctx.prefix, exe_path)
    _apply_base(ctx, progress)
    _apply_recipe(recipe, ctx.prefix, ctx, progress)
    _register_asio(ctx, progress)
    proc = _spawn(_argv(ctx, exe_path, args), ctx, exe_path.parent, app.id if app else exe_path.stem, wait)
    if ctx.asio:
        _mod("audio").start_linker(proc.pid, ctx.env)
    if wait:
        return proc.wait()
    return proc


def _spawn(argv: list[str], ctx: _Ctx, cwd: Path, key: str, wait: bool = False) -> subprocess.Popen:
    with _open_log(key) as logf:
        logf.write(("$ " + " ".join(argv) + "\n").encode("utf-8", "replace"))
        logf.flush()
        proc = subprocess.Popen(
            argv, env=ctx.env, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=logf, stderr=subprocess.STDOUT, close_fds=True, start_new_session=not wait,
        )
    try:
        proc.log_path = logf.winbridge_path  # lets callers (diagnose) read why a launch failed
    except AttributeError:
        pass
    return proc


def launch_app(app_id: str, progress: Progress = lambda _m: None) -> subprocess.Popen:
    app = models.get_app(app_id)
    if app is None:
        raise KeyError(f"unknown app: {app_id}")
    return run_exe(app.exe, app.args, app=app, wait=False, progress=progress)  # type: ignore[return-value]


def _wineservers(include_proton: bool) -> list[list[str]]:
    cands: list[str] = []
    if include_proton:
        proton = latest_proton()
        if proton:
            ws = _proton_bin(proton, "wineserver")
            if ws:
                cands.append(str(ws))
    sys_ws = shutil.which("wineserver")
    if sys_ws:
        cands.append(sys_ws)
    else:
        for p in ("/usr/lib/wine/wineserver64", "/usr/lib/wine/wineserver", "/usr/lib64/wine/wineserver"):
            if os.path.isfile(p) and os.access(p, os.X_OK):
                cands.append(p)
                break
    return [[c] for c in dict.fromkeys(cands)]


def kill_prefix(app: App | str | Path) -> None:
    """Kill every Windows process running in the app's prefix (wineserver -k)."""
    prefix = Path(app.prefix) if isinstance(app, App) else Path(app)
    if not prefix.is_dir():
        return
    env = dict(os.environ)
    env["WINEPREFIX"] = str(prefix)
    # A prefix may have been used by both runners; wineserver of the wrong version just fails.
    for ws in _wineservers(not (isinstance(app, App) and app.runner == "wine")):
        try:
            subprocess.run([*ws, "-k"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=KILL_TIMEOUT, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("wineserver -k failed for %s: %s", prefix, e)


def _wait_wineserver(ctx: _Ctx) -> None:
    """Wine mode: installers often exit before their children finish; wait for the prefix to go idle."""
    if ctx.mode != "wine":
        return  # umu/pressure-vessel already waits for all descendants
    for ws in _wineservers(include_proton=False):
        try:
            subprocess.run([*ws, "-w"], env=ctx.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=INSTALLER_TIMEOUT, check=False)
            return
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("wineserver -w failed: %s", e)


# --------------------------------------------------------------------------- ASIO audio

def _ensure_asio(recipe: Any, progress: Progress) -> None:
    """Build WineASIO on first use; without it the app still runs, just without ASIO."""
    audio = _mod("audio")
    if not audio.wants_asio(recipe):
        return
    try:
        if not audio.ensure_wineasio(progress):
            progress("WineASIO unavailable; starting without low-latency audio")
    except Exception:
        log.exception("wineasio setup failed")


def _register_asio(ctx: _Ctx, progress: Progress) -> None:
    if not ctx.asio or not ctx.wine:
        return
    with _prefix_lock(ctx.prefix):
        try:
            if not _prefix_initialized(ctx.prefix):
                _init_prefix(ctx, progress)
            if not _mod("audio").register(ctx.prefix, ctx.wine, ctx.env):
                log.warning("WineASIO registration failed in %s", ctx.prefix)
        except Exception:
            log.exception("WineASIO registration failed in %s", ctx.prefix)


# --------------------------------------------------------------------------- install

def _snapshot(prefix: Path) -> tuple[set[str], set[str]]:
    """(.lnk files under Start Menu/Desktop, .exe files under Program Files*) in a prefix."""
    lnks: set[str] = set()
    exes: set[str] = set()
    drive_c = prefix / "drive_c"
    if not drive_c.is_dir():
        return lnks, exes
    for root in (drive_c / "users", drive_c / "ProgramData"):
        for dirpath, _dirs, files in os.walk(root, followlinks=False):
            low = dirpath.lower()
            if "start menu" not in low and "desktop" not in low:
                continue
            for f in files:
                if f.lower().endswith(".lnk"):
                    lnks.add(os.path.join(dirpath, f))
    try:
        pf_roots = [p for p in drive_c.iterdir() if p.name.lower().startswith("program files") and p.is_dir()]
    except OSError:
        pf_roots = []
    for root in pf_roots:
        for dirpath, _dirs, files in os.walk(root, followlinks=False):
            for f in files:
                if f.lower().endswith(".exe"):
                    exes.add(os.path.join(dirpath, f))
    return lnks, exes


def _skip_exe(exe: Path) -> bool:
    return bool(_SKIP_EXE_RE.match(exe.stem.lower()))


def _lnk_candidates(prefix: Path, new_lnks: Iterable[str]) -> list[tuple[str, Path]]:
    lnk = _mod("lnk")
    out: list[tuple[str, Path]] = []
    seen: set[str] = set()
    # Start Menu entries first: their names are usually the most descriptive.
    for path in sorted(new_lnks, key=lambda p: ("start menu" not in p.lower(), p)):
        name = Path(path).stem.strip()
        if not name or _SKIP_LNK_RE.search(name):
            continue
        try:
            win = lnk.parse_lnk(path)
            host = lnk.win_to_host(prefix, win) if win else None
        except Exception:
            log.exception("could not parse %s", path)
            continue
        if host is None:
            continue
        host = Path(host)
        if host.suffix.lower() != ".exe" or not host.is_file() or _skip_exe(host):
            continue
        key = os.path.realpath(host)
        if key in seen:
            continue
        seen.add(key)
        out.append((name, host))
    return out


def _exe_candidates(new_exes: Iterable[str], limit: int = 3) -> list[tuple[str, Path]]:
    """Fallback when the installer made no shortcuts: shallowest new exes, biggest first."""
    cands = [Path(e) for e in new_exes if not _skip_exe(Path(e))]
    if not cands:
        return []
    depth = min(len(p.parts) for p in cands)
    top = [p for p in cands if len(p.parts) == depth]
    top.sort(key=lambda p: (-(p.stat().st_size if p.exists() else 0), p.name))
    return [(p.stem, p) for p in top[:limit]]


def _reserve_prefix(stem: str, installer: Path) -> Path:
    paths.PREFIXES_DIR.mkdir(parents=True, exist_ok=True)
    while True:
        p = new_prefix(stem, key=f"{installer}:{uuid.uuid4().hex}")
        try:
            p.mkdir()
            return p
        except FileExistsError:
            continue


def _init_prefix(ctx: _Ctx, progress: Progress) -> None:
    progress("Preparing Windows environment (first run can take a few minutes)")
    if ctx.mode == "proton":
        argv = [str(ctx.umu), "createprefix"]
    else:
        argv = [str(ctx.wine), "wineboot", "--init"]
    rc = _run_logged(argv, ctx.env, ctx.prefix, f"prefix-{ctx.prefix.name}", PREFIX_INIT_TIMEOUT)
    if rc != 0:
        log.warning("prefix init exited with %s", rc)
    if ctx.mode == "wine":
        _wait_wineserver(ctx)


def _register(name: str, exe: Path, prefix: Path, progress: Progress) -> App | None:
    icons = _mod("icons")
    with _registry_lock, models.registry_lock():
        apps = models.load_apps()
        app = App(id=models.unique_id(name, apps), name=name, exe=str(exe), prefix=str(prefix))
        models.add_app(app)  # reserve the id before the slow icon step
    paths.ICONS_DIR.mkdir(parents=True, exist_ok=True)
    out_png = paths.ICONS_DIR / f"winbridge-{app.id}.png"
    try:
        if icons.extract_icon(exe, out_png) and out_png.is_file():
            app.icon = str(out_png)
    except Exception:
        log.exception("icon extraction failed for %s", exe)
    with _registry_lock:
        models.add_app(app)
    try:
        _mod("integration").write_app_entry(app)
    except Exception:
        log.exception("desktop entry failed for %s", app.id)
        progress(f"Could not create menu entry for {name}")
    progress(f"Installed {name}")
    return app


def install_exe(installer: str | Path, progress: Progress = print) -> list[App]:
    installer = Path(installer).expanduser().resolve(strict=True)
    if not installer.is_file():
        raise FileNotFoundError(str(installer))
    paths.ensure_dirs()
    prefix = _reserve_prefix(installer.stem, installer)
    recipe = _find_recipe(installer, allow_network=True)
    _ensure_asio(recipe, progress)
    ctx = _make_ctx(None, installer, recipe, prefix=prefix)
    _init_prefix(ctx, progress)
    _apply_base(ctx, progress)
    _apply_recipe(recipe, prefix, ctx, progress)
    _register_asio(ctx, progress)

    before_lnk, before_exe = _snapshot(prefix)
    progress(f"Running installer {installer.name}")
    rc = _run_logged(_argv(ctx, installer, ()), ctx.env, installer.parent, f"install-{installer.stem}",
                     INSTALLER_TIMEOUT)
    _wait_wineserver(ctx)
    if rc != 0:
        progress(f"Installer exited with code {rc}")
    _register_asio(ctx, progress)  # installers may rewrite the registry
    after_lnk, after_exe = _snapshot(prefix)

    found = _lnk_candidates(prefix, after_lnk - before_lnk) or _exe_candidates(after_exe - before_exe)
    apps = [a for a in (_register(n, e, prefix, progress) for n, e in found) if a]
    if not apps:
        progress("No programs found after install; removing the empty environment")
        kill_prefix(prefix)
        if _within(prefix, paths.PREFIXES_DIR):
            shutil.rmtree(prefix, ignore_errors=True)
    return apps


def delete_app(app_id: str, purge_prefix: bool = True) -> None:
    with _registry_lock, models.registry_lock():
        app = models.remove_app(app_id)
        others = models.load_apps().values()
        prefix_shared = bool(app) and any(
            os.path.realpath(o.prefix) == os.path.realpath(app.prefix) for o in others  # type: ignore[union-attr]
        )
    try:
        _mod("integration").remove_app_entry(app_id)
    except Exception:
        log.exception("removing desktop entry for %s failed", app_id)
    icon = paths.ICONS_DIR / f"winbridge-{app_id}.png"
    if icon.is_file() and not icon.is_symlink():
        icon.unlink(missing_ok=True)
    if app is None or not purge_prefix or prefix_shared:
        return
    prefix = Path(app.prefix)
    # Only ever delete prefixes we created; a hand-edited registry must not wipe arbitrary dirs.
    if prefix.is_symlink() or not _within(prefix, paths.PREFIXES_DIR):
        log.warning("not deleting prefix outside %s: %s", paths.PREFIXES_DIR, prefix)
        return
    kill_prefix(app)
    with _prefix_lock(prefix):
        shutil.rmtree(prefix, ignore_errors=True)


# --------------------------------------------------------------------------- base fonts

def _base_enabled() -> bool:
    try:
        return _mod("updater").core_fonts_enabled()
    except Exception:
        return True


def _base_done(prefix: Path) -> set[str]:
    try:
        return set((prefix / BASE_MARKER).read_text(encoding="utf-8").split())
    except OSError:
        return set()


def _apply_base(ctx: _Ctx, progress: Progress) -> None:
    """Install BASE_VERBS once per prefix. Offline or failing: retried a day later, never fatal."""
    if not BASE_VERBS or not _base_enabled():
        return
    prefix = ctx.prefix
    missing = [v for v in BASE_VERBS if v not in _base_done(prefix)]
    if not missing:
        return
    failed = prefix / (BASE_MARKER + "-failed")
    try:
        if time.time() - failed.stat().st_mtime < BASE_RETRY_SECONDS:
            return
    except OSError:
        pass
    with _prefix_lock(prefix):
        progress("Installing Windows fonts (one time, about a minute)")
        prefix.mkdir(parents=True, exist_ok=True)
        run = _winetricks_runner(ctx, prefix)
        done = _base_done(prefix) | {v for v in missing if run([v])}
        (prefix / BASE_MARKER).write_text("\n".join(sorted(done)) + "\n", encoding="utf-8")
        if set(BASE_VERBS) <= done:
            failed.unlink(missing_ok=True)
        else:
            failed.touch()


# --------------------------------------------------------------------------- per-app tools

def _app_ctx(app: App) -> _Ctx:
    """Context of an app's own launch (runner, ASIO, env), for running other things in its prefix."""
    exe = Path(app.exe)
    return _make_ctx(app, exe, _find_recipe(exe))


def run_tool(app: App, tool: str) -> subprocess.Popen:
    """Start one of Wine's tools (TOOLS) in the app's prefix, detached."""
    if tool not in TOOLS:
        raise ValueError(f"unknown tool: {tool}")
    ctx = _app_ctx(app)
    ctx.wrap = []
    if ctx.mode == "proton":
        argv = [str(ctx.umu), TOOLS[tool]]
    else:
        argv = [str(ctx.wine), TOOLS[tool].rsplit("\\", 1)[-1].removesuffix(".exe")]
    return _spawn(argv, ctx, ctx.prefix if ctx.prefix.is_dir() else paths.HOME, f"{tool}-{app.id}")


def run_in_prefix(app: App, exe: str | Path, args: Iterable[str] = ()) -> subprocess.Popen:
    """Run another program (a patch, a mod tool, a second launcher) in the app's prefix with its settings."""
    exe = Path(os.path.abspath(Path(exe).expanduser()))
    if not exe.is_file():
        raise FileNotFoundError(str(exe))
    return run_exe(exe, args, app=replace(app, exe=str(exe), args=[]))  # type: ignore[return-value]


def install_verbs(app: App, verbs: Iterable[str], progress: Progress = lambda _m: None) -> list[str]:
    """winetricks verbs into the app's prefix (recorded like recipe verbs). Returns the failed ones."""
    verbs = [str(v) for v in verbs]
    bad = [v for v in verbs if not _VERB_RE.match(v)]
    if bad:
        raise ValueError(f"invalid winetricks verbs: {' '.join(bad)}")
    ctx = _app_ctx(app)
    rec = _mod("recipes")
    failed: list[str] = []

    def run(prefix: Path, vs: list[str]) -> bool:
        ok = _winetricks_runner(ctx, prefix)(vs)
        if not ok:
            failed.extend(vs)
        return ok

    with _prefix_lock(ctx.prefix):
        progress(f"winetricks {' '.join(verbs)}")
        ctx.prefix.mkdir(parents=True, exist_ok=True)
        rec.apply_recipe(rec.Recipe(match=app.id, winetricks=verbs), ctx.prefix, run)
    return failed


def update_app(app_id: str, **changes: Any) -> App:
    """Change stored launch options (runner, args, env, gamemode, mangohud, name)."""
    allowed = {"name", "runner", "args", "env", "gamemode", "mangohud"}
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"cannot change: {', '.join(sorted(unknown))}")
    if changes.get("runner", "auto") not in ("auto", "proton", "wine"):
        raise ValueError(f"unknown runner: {changes['runner']}")
    with _registry_lock, models.registry_lock():
        app = models.get_app(app_id)
        if app is None:
            raise KeyError(f"unknown app: {app_id}")
        app = replace(app, **changes)
        models.add_app(app)
    if "name" in changes:
        try:
            _mod("integration").write_app_entry(app)
        except Exception:
            log.exception("desktop entry failed for %s", app.id)
    return app


def latest_app_log(app: App) -> Path | None:
    return _mod("diagnose").latest_log(app.id)


# --------------------------------------------------------------------------- portable programs

def _record_source(prefix: Path, exe: Path) -> None:
    try:
        prefix.mkdir(parents=True, exist_ok=True)
        (prefix / SOURCE_FILE).write_text(str(exe) + "\n", encoding="utf-8")
    except OSError as e:
        log.warning("could not record source of %s: %s", prefix, e)


def prefix_source(prefix: Path) -> Path | None:
    """The exe a plain-run prefix belongs to: its SOURCE_FILE, else found in old run logs."""
    try:
        text = (prefix / SOURCE_FILE).read_text(encoding="utf-8").strip()
        if text:
            return Path(text)
    except OSError:
        pass
    return _source_from_logs(prefix)


_LOGGED_EXE_END_RE = re.compile(r"\.(?:exe|bat|cmd)(?= |$)", re.I)


def _logged_exes(line: str) -> Iterable[Path]:
    """Host exe paths in a logged argv line. Paths may contain spaces, so try every ' /' start."""
    for start in (i + 1 for i in range(len(line) - 1) if line[i] == " " and line[i + 1] == "/"):
        m = _LOGGED_EXE_END_RE.search(line, start)
        if m:
            yield Path(line[start:m.end()])


def _source_from_logs(prefix: Path) -> Path | None:
    """Older runs left no SOURCE_FILE; their logs start with the argv, and prefix_for_exe is a pure
    function of the exe's directory, so a logged exe matches only if it maps to this exact prefix."""
    try:
        logs = sorted(paths.LOG_DIR.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for lg in logs:
        try:
            with lg.open("rb") as f:
                first = f.readline(8192).decode("utf-8", "replace").rstrip("\n")
        except OSError:
            continue
        if not first.startswith("$ "):
            continue
        for exe in _logged_exes(first):
            if prefix_for_exe(exe) == prefix:
                return exe
    return None


def add_portable(exe: str | Path, name: str | None = None, progress: Progress = lambda _m: None) -> App:
    """Register a program that needs no installer (a game folder, a portable tool) as an app with a
    menu entry, in the same prefix its plain runs already use (saves and settings stay)."""
    exe = Path(os.path.abspath(Path(exe).expanduser()))
    if not exe.is_file():
        raise FileNotFoundError(str(exe))
    existing = _find_registered(exe)
    if existing is not None:
        return existing
    prefix = prefix_for_exe(exe)
    if not name:
        try:
            name = _mod("adopt")._nice_name(exe)
        except Exception:
            name = exe.stem
    app = _register(name or exe.stem, exe, prefix, progress)
    if app is None:
        raise RuntimeError(f"could not register {exe}")
    if containing_prefix(exe) is None:
        _record_source(prefix, exe)
    return app


# --------------------------------------------------------------------------- unused prefixes

@dataclass
class UnusedPrefix:
    path: Path
    size: int                  # bytes on disk
    source: Path | None        # exe of a plain run (portable game), if known
    source_exists: bool

    @property
    def removable(self) -> bool:
        """Safe to suggest deleting: no live program uses it (a portable game keeps its saves here)."""
        return not self.source_exists


def _disk_usage(root: Path) -> int:
    total = 0
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        for name in files + dirs:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            total += getattr(st, "st_blocks", 0) * 512
    return total


def unused_prefixes(with_size: bool = True) -> list[UnusedPrefix]:
    """Prefixes under PREFIXES_DIR that no registered app uses."""
    try:
        entries = sorted(paths.PREFIXES_DIR.iterdir())
    except OSError:
        return []
    used = {os.path.realpath(a.prefix) for a in models.load_apps().values()}
    out: list[UnusedPrefix] = []
    for p in entries:
        if p.name.startswith(".") or p.is_symlink() or not p.is_dir() or os.path.realpath(p) in used:
            continue
        src = prefix_source(p)
        out.append(UnusedPrefix(p, _disk_usage(p) if with_size else 0, src, bool(src and src.is_file())))
    return out


def delete_prefix(prefix: str | Path) -> None:
    """Delete one unused prefix of ours (never one a registered app uses)."""
    prefix = Path(prefix)
    if prefix.is_symlink() or not _within(prefix, paths.PREFIXES_DIR) or prefix.parent != paths.PREFIXES_DIR:
        raise ValueError(f"not a winbridge prefix: {prefix}")
    if any(os.path.realpath(a.prefix) == os.path.realpath(prefix) for a in models.load_apps().values()):
        raise ValueError(f"prefix is used by an installed app: {prefix.name}")
    kill_prefix(prefix)
    with _prefix_lock(prefix):
        shutil.rmtree(prefix, ignore_errors=True)


# --------------------------------------------------------------------------- updates

UMU_VERSION_FILE = "VERSION.json"
PROTON_KEEP = 2


def _swap_dir(new: Path, dest: Path, previous: Path) -> None:
    """dest -> previous, new -> dest. Two renames (no exchange primitive in Python): on failure the
    old dest is put back, so the install is never left half-swapped."""
    _remove_tree(previous)
    os.rename(dest, previous)
    try:
        os.rename(new, dest)
    except OSError:
        os.rename(previous, dest)
        raise


def _write_umu_version(umu_dir: Path, tag: str) -> None:
    data = {"tag": tag if _TAG_RE.match(tag) else "", "installed_at": int(time.time())}
    try:
        (umu_dir / UMU_VERSION_FILE).write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        log.warning("could not record umu version in %s", umu_dir)


def umu_managed() -> bool:
    """True when umu-run is our own download (never when a system package provides it)."""
    return shutil.which("umu-run") is None and find_umu() is not None


def installed_umu_tag() -> str | None:
    try:
        data = json.loads((paths.RUNTIMES_DIR / "umu" / UMU_VERSION_FILE).read_text(encoding="utf-8"))
        tag = str(data.get("tag", ""))
    except (OSError, ValueError, AttributeError):
        return None
    return tag if _TAG_RE.match(tag) else None


def latest_umu_tag() -> str:
    tag = str(_fetch_json(UMU_RELEASES_URL).get("tag_name", ""))
    if not _TAG_RE.match(tag):
        raise DownloadError(f"suspicious release tag: {tag!r}")
    return tag


def latest_proton_tag() -> str:
    tag = str(_fetch_json(PROTON_RELEASES_URL).get("tag_name", ""))
    if not _TAG_RE.match(tag) or tag in (".", ".."):
        raise DownloadError(f"suspicious release tag: {tag!r}")
    return tag


def installed_proton_tags() -> set[str]:
    """Names of GE-Proton builds that winbridge itself downloaded."""
    base = paths.RUNTIMES_DIR / "proton-ge"
    try:
        return {d.name for d in base.iterdir() if not d.name.startswith(".") and (d / "proton").is_file()}
    except OSError:
        return set()


def update_umu_status(progress: Progress = print) -> tuple[str, str]:
    """('updated'|'current'|'skipped'|'failed', detail). detail is the tag, or the reason.

    A system umu-run (on PATH) is never touched. The new build is verified and unpacked into
    staging first; only then does it replace the old one, which stays as umu.previous.
    """
    with _umu_lock:
        if shutil.which("umu-run"):
            return "skipped", "managed by the system"
        if find_umu() is None:
            return "skipped", "not installed"
        last: list[str] = []

        def say(msg: str) -> None:
            last.append(msg)
            progress(msg)

        try:
            say("Checking for a newer umu-launcher")
            rel = _fetch_json(UMU_RELEASES_URL)
            tag = str(rel.get("tag_name", ""))
            if not _TAG_RE.match(tag):
                raise DownloadError(f"suspicious release tag: {tag!r}")
            if tag == installed_umu_tag():
                say(f"umu-launcher {tag} is up to date")
                return "current", tag
            if _install_umu(say, rel=rel, replace=True) is None:
                return "failed", last[-1] if last else "install failed"
            return "updated", tag
        except Exception as e:
            log.warning("umu-launcher update failed: %s", e, exc_info=log.isEnabledFor(logging.DEBUG))
            return "failed", str(e)


def update_umu(progress: Progress = print) -> bool:
    """True when a newer umu-launcher was installed. Never raises."""
    return update_umu_status(progress)[0] == "updated"


def rollback_umu() -> bool:
    """Swap umu.previous back in (the broken build becomes umu.previous). False if none."""
    with _umu_lock:
        dest, prev = paths.RUNTIMES_DIR / "umu", paths.RUNTIMES_DIR / "umu.previous"
        if not (prev / "umu-run").is_file() or prev.is_symlink():
            return False
        if dest.is_dir() and not dest.is_symlink():
            tmp = paths.RUNTIMES_DIR / "umu.rollback-tmp"
            _remove_tree(tmp)
            os.rename(dest, tmp)
            os.rename(prev, dest)
            os.rename(tmp, prev)
        else:
            _remove_tree(dest)
            os.rename(prev, dest)
        return True


def update_proton_status(progress: Progress = print) -> tuple[str, str]:
    """('updated'|'current'|'failed', tag or reason). The newest build is installed beside the
    old ones; apps already running keep the build they started with."""
    with _proton_lock:
        before = installed_proton_tags()
        last: list[str] = []

        def say(msg: str) -> None:
            last.append(msg)
            progress(msg)

        try:
            dest = _install_proton(say)
        except Exception as e:
            log.warning("GE-Proton update failed: %s", e, exc_info=log.isEnabledFor(logging.DEBUG))
            return "failed", str(e)
        if dest is None:
            return "failed", last[-1] if last else "install failed"
        return ("current" if dest.name in before else "updated"), dest.name


def _proton_proc_blobs() -> Iterable[bytes]:
    """environ + cmdline of our own processes (best effort), to see which builds are running."""
    me = os.getuid()
    try:
        pids = [p for p in Path("/proc").iterdir() if p.name.isdigit()]
    except OSError:
        return
    for p in pids:
        try:
            if p.stat().st_uid != me:
                continue
            yield (p / "environ").read_bytes() + b"\0" + (p / "cmdline").read_bytes()
        except OSError:
            continue


def _proton_tags_in_use() -> set[str]:
    """Builds that a registered app's prefix was last used with (Proton's `version` file),
    plus builds referenced by a running process."""
    used: set[str] = set()
    for app in models.load_apps().values():
        prefix = Path(app.prefix)
        for f in (prefix / "version", prefix.parent / "version" if prefix.name == "pfx" else prefix / "pfx" / "version"):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")[:200]
            except OSError:
                continue
            used.update(re.findall(r"GE-Proton\d+-\d+|Proton-\d+\.\d+-GE-\d+", text))
    base = paths.RUNTIMES_DIR / "proton-ge"
    names = installed_proton_tags()
    needles = {n: str(base / n).encode() for n in names}
    for blob in _proton_proc_blobs():
        used.update(n for n, needle in needles.items() if needle in blob)
    return used


def prune_old_proton(keep: int = PROTON_KEEP, progress: Progress = lambda _m: None) -> list[str]:
    """Delete old GE-Proton builds from RUNTIMES_DIR/proton-ge, newest `keep` stay.

    Never removes the newest build, a build used by a registered app or a running process,
    and never anything outside our own directory (Steam's compatibilitytools.d is not touched).
    """
    keep = max(1, keep)
    base = paths.RUNTIMES_DIR / "proton-ge"
    with _proton_lock:
        dirs = [d for d in _proton_dirs() if d.parent == base and not d.is_symlink()]
        if len(dirs) <= keep:
            return []
        ranked = sorted(dirs, key=_proton_version, reverse=True)
        used = _proton_tags_in_use()
        removed: list[str] = []
        for d in ranked[keep:]:
            if d.name in used or not _within(d, base):
                continue
            _remove_tree(d)
            removed.append(d.name)
            progress(f"Removed old {d.name}")
        return removed
