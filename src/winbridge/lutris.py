"""Lutris community installers -> winbridge recipes (read-only, whitelist conversion).

Real API shape (checked against lutris.net):
  GET /api/games?search=<q>      -> {"count","next","previous","results":[{"slug","name","year","platforms":[{"name"}],"aliases":[{"slug","name"}],...}]}
                                    (paginated, `next` is a full URL; we only read page 1)
  GET /api/games/<game-slug>     -> game dict with "installers": [installer, ...]  (404 if unknown)
  GET /api/installers/<inst-slug>-> {"count","next","previous","results":[installer]}
  (GET /api/installers?games=<slug> ignores the filter and lists every installer; do not use it.)
  installer: {"slug","game_slug","name","version","runner","user","notes","description","draft",
              "published","updated_at","script": <parsed JSON dict>, "content": <same as YAML text>}

The JSON `script` field means no YAML parsing is needed; anything that is not a dict is rejected.
Scripts are untrusted: only winetricks verbs, DLL overrides, a filtered env, dxvk/vkd3d toggles,
a wine version hint and simple set_regedit entries are converted. Everything else goes to
`skipped` for the UI and is never executed, downloaded or written anywhere.
"""
from __future__ import annotations

import hashlib
import json
import logging
import mmap
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import paths
from .recipes import Recipe

log = logging.getLogger(__name__)

API_BASE = "https://lutris.net/api"
SITE_BASE = "https://lutris.net"
USER_AGENT = "winbridge/0.1"
NET_TIMEOUT = 30
MAX_RESPONSE_BYTES = 4 << 20
CACHE_TTL = 7 * 24 * 3600
CACHE_DIR = paths.CACHE_HOME / "winbridge" / "lutris"
MAX_SKIPPED = 200
MAX_VERBS = 40

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,127}$")
_VERB_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_DENY_VERBS = {"annihilate"}  # winetricks verb that wipes the whole prefix
_DLL_RE = re.compile(r"^[A-Za-z0-9_+-][A-Za-z0-9_.+-]{0,63}$")
_OVERRIDE_MODES = {
    "n": "n", "native": "n", "b": "b", "builtin": "b",
    "n,b": "n,b", "native,builtin": "n,b", "b,n": "b,n", "builtin,native": "b,n",
    "d": "d", "disabled": "d", "disable": "d", "": "d",
}
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ENV_VALUE_RE = re.compile(r"^[A-Za-z0-9 _.,:;=+@%-]{0,256}$")  # no $, quotes, slashes, backticks
_ENV_DENY = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "IFS", "ENV", "BASH_ENV", "PS4", "TMPDIR", "TMP", "TEMP",
    "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "LANGUAGE_PATH",
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONINSPECT", "PERL5LIB", "PERL5OPT", "PERLLIB",
    "RUBYOPT", "RUBYLIB", "NODE_OPTIONS", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "GCONV_PATH",
    "WINE", "WINEPREFIX", "WINEARCH", "WINESERVER", "WINELOADER", "WINEDLLPATH", "WINEDLLOVERRIDES",
    "WINEDEBUG", "PROTONPATH", "PROTON_VERB", "GAMEID", "STORE", "SteamGameId", "SteamAppId",
    "ELECTRON_DISABLE_SANDBOX", "QTWEBENGINE_DISABLE_SANDBOX", "QTWEBENGINE_CHROMIUM_FLAGS",
    "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "MESA_LOADER_DRIVER_OVERRIDE", "LIBGL_DRIVERS_PATH",
    "VK_ICD_FILENAMES", "VK_DRIVER_FILES", "VK_LAYER_PATH", "VK_ADD_LAYER_PATH", "VK_INSTANCE_LAYERS",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT",
}
# Prefixes/suffixes that point at code, libraries, paths or other processes' plumbing.
_ENV_DENY_RE = re.compile(
    r"^(LD_|DYLD_|UMU_|STEAM_|XDG_|PRESSURE_VESSEL|__EGL_|GIO_|GTK_|QT_PLUGIN|GST_PLUGIN|PULSE_SERVER)"
    r"|(PATH|_DIR|_FILE|_FILES|_ROOT|_HOME|PRELOAD|_LIBS?|_RUNTIME)$"
    r"|PROXY", re.I)
_ENV_OVERLAY_RE = re.compile(r"(^|_)HUD$|^MANGOHUD|^ENABLE_VKBASALT$|^VKBASALT", re.I)
_REG_ROOTS = ("HKEY_CURRENT_USER\\", "HKEY_LOCAL_MACHINE\\", "HKEY_CLASSES_ROOT\\", "HKEY_USERS\\")
_REG_TEXT_RE = re.compile(r"^[^\x00-\x1f\x7f$%`]{0,512}$")
_REG_PATH_RE = re.compile(r"^[^\x00-\x1f\x7f$%`\[\]\"]{1,512}$")
_HEX_RE = re.compile(r"^[0-9A-Fa-f]{1,8}$")
_WINE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_EXE_NAME_RE = re.compile(r"^[A-Za-z0-9 ._()+&',!-]{1,96}\.exe$", re.I)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# Lutris step/task names grouped into the categories the UI shows.
_TASK_CATEGORY = {
    "wineexec": "run-program", "dosexec": "run-program", "install_cab_component": "run-program",
    "winecfg": "run-program", "eject_disc": "interactive",
    "create_prefix": "housekeeping", "winekill": "housekeeping",
    "add_regedit": "registry", "import_regedit": "registry", "delete_registry_key": "registry",
}
_STEP_CATEGORY = {
    "execute": "command", "extract": "file-op", "move": "file-op", "copy": "file-op", "merge": "file-op",
    "rename": "file-op", "mkdir": "file-op", "chmodx": "file-op", "write_file": "file-op",
    "write_config": "file-op", "write_json": "file-op", "input_menu": "interactive",
    "insert-disc": "interactive", "insert_disc": "interactive",
}
_SYSTEM_COMMAND_KEYS = {"prelaunch_command", "postexit_command", "prefix_command", "manual_command",
                        "single_cpu", "limit_cpu_count", "exclude_processes", "include_processes"}


@dataclass
class Candidate:
    slug: str
    name: str
    year: int | None = None
    platforms: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)


@dataclass
class RegEdit:
    path: str
    key: str
    value: str
    type: str = "REG_SZ"   # REG_SZ or REG_DWORD (hex digits, as Lutris writes them)


@dataclass
class Skipped:
    category: str          # download, run-program, command, file-op, interactive, housekeeping, registry,
    detail: str            # winetricks, env, override, wine-option, system-option, game, dependency, unknown


@dataclass
class LutrisRecipe:
    game_slug: str
    installer_slug: str
    name: str
    winetricks: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    overrides: dict[str, str] = field(default_factory=dict)
    regedits: list[RegEdit] = field(default_factory=list)
    runner: str = "auto"               # winbridge runner hint: auto | proton | wine
    wine_version: str = ""             # Lutris wine.version, informational only
    dxvk: bool | None = None
    vkd3d: bool | None = None
    exe_names: list[str] = field(default_factory=list)   # basenames from game.exe, for matching
    notes: str = ""
    skipped: list[Skipped] = field(default_factory=list)
    source_url: str = ""

    def is_empty(self) -> bool:
        return not (self.winetricks or self.env or self.overrides or self.regedits
                    or self.dxvk is False or self.vkd3d is False)


# --------------------------------------------------------------------------- network + cache

def _cache_path(url: str) -> Path:
    return Path(CACHE_DIR) / (hashlib.sha256(url.encode("utf-8")).hexdigest()[:32] + ".json")


def _cache_read(url: str) -> tuple[bool, Any, float]:
    """(hit, data, age_seconds). data None is a cached 404."""
    try:
        blob = json.loads(_cache_path(url).read_text(encoding="utf-8"))
        if not isinstance(blob, dict) or blob.get("url") != url:
            return False, None, 0.0
        return True, blob.get("data"), max(0.0, time.time() - float(blob.get("fetched", 0)))
    except (OSError, ValueError, TypeError, RecursionError):
        return False, None, 0.0


def _cache_write(url: str, data: Any) -> None:
    target = _cache_path(url)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"url": url, "fetched": time.time(), "data": data}, f)
        os.replace(tmp, target)
    except (OSError, TypeError, ValueError):
        log.debug("lutris cache write failed for %s", url, exc_info=True)


class _NotFound(Exception):
    pass


def _http_json(url: str) -> Any:
    if not url.startswith(API_BASE + "/"):
        raise ValueError(f"refusing URL outside {API_BASE}: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        resp = urllib.request.urlopen(req, timeout=NET_TIMEOUT)  # noqa: S310 (https checked)
    except urllib.error.HTTPError as e:
        e.close()
        if e.code == 404:
            raise _NotFound(url) from None
        raise
    with resp:
        final = str(getattr(resp, "geturl", lambda: url)() or url)
        if urllib.parse.urlsplit(final).scheme != "https" or urllib.parse.urlsplit(final).hostname != "lutris.net":
            raise ValueError(f"redirected off lutris.net: {final}")
        body = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError(f"response too large: {url}")
    return json.loads(body.decode("utf-8"))


def _get_json(url: str, allow_network: bool = True) -> Any:
    """Cached GET. Fresh cache wins; on network failure stale cache is used. Never raises."""
    hit, data, age = _cache_read(url)
    if hit and age < CACHE_TTL:
        return data
    if not allow_network:
        return data if hit else None
    try:
        fresh = _http_json(url)
    except _NotFound:
        _cache_write(url, None)
        return None
    except Exception as e:  # network, TLS, JSON, size: never propagate
        log.info("lutris fetch failed (%s): %s", url, e)
        return data if hit else None
    _cache_write(url, fresh)
    return fresh


# --------------------------------------------------------------------------- helpers

def _clean(text: Any, limit: int = 200) -> str:
    s = " ".join(_CTRL_RE.sub(" ", str(text)).split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _scalar(v: Any) -> str | None:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return v
    return None


def _as_bool(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "yes", "1", "false", "no", "0"):
        return v.strip().lower() in ("true", "yes", "1")
    return None


class _Converter:
    def __init__(self) -> None:
        self.verbs: list[str] = []
        self.env: dict[str, str] = {}
        self.overrides: dict[str, str] = {}
        self.regedits: list[RegEdit] = []
        self.skipped: list[Skipped] = []

    def skip(self, category: str, detail: Any) -> None:
        if len(self.skipped) < MAX_SKIPPED:
            self.skipped.append(Skipped(category, _clean(detail)))

    def add_verbs(self, app: Any) -> None:
        if not isinstance(app, str):
            self.skip("winetricks", f"non-text verb list: {app!r}")
            return
        for verb in app.split():
            if not _VERB_RE.match(verb) or verb in _DENY_VERBS:
                self.skip("winetricks", f"rejected verb {verb!r}")
            elif len(self.verbs) >= MAX_VERBS:
                self.skip("winetricks", f"too many verbs, dropped {verb!r}")
            elif verb not in self.verbs:
                self.verbs.append(verb)

    def add_override(self, dlls: Any, mode: Any) -> None:
        m = _scalar(mode)
        mapped = _OVERRIDE_MODES.get(m.strip().lower().replace(" ", "")) if m is not None else None
        names = [d.strip() for d in str(dlls).split(",")] if isinstance(dlls, str) else []
        if mapped is None or not names or not all(_DLL_RE.match(n) for n in names):
            self.skip("override", f"{dlls}={mode}")
            return
        for n in names:
            self.overrides[n.lower()] = mapped

    def add_override_string(self, text: str) -> None:
        for part in text.split(";"):
            if part.strip():
                dlls, sep, mode = part.partition("=")
                if sep:
                    self.add_override(dlls, mode)
                else:
                    self.skip("override", part)

    def add_env(self, name: Any, value: Any) -> None:
        val = _scalar(value)
        if not isinstance(name, str) or not _ENV_NAME_RE.match(name):
            self.skip("env", f"invalid name {name!r}")
        elif name == "WINEDLLOVERRIDES" and val is not None:
            self.add_override_string(val)
        elif name in _ENV_DENY or _ENV_DENY_RE.search(name):
            self.skip("env", f"{name} not allowed")
        elif _ENV_OVERLAY_RE.search(name):
            self.skip("env", f"{name} (overlay/debug output, not a fix)")
        elif val is None or not _ENV_VALUE_RE.match(val):
            self.skip("env", f"{name}={_clean(value, 60)} (unsafe value or Lutris variable)")
        else:
            self.env[name] = val

    def add_regedit(self, task: dict) -> None:
        path, key = task.get("path"), task.get("key", "")
        value = _scalar(task.get("value", ""))
        rtype = str(task.get("type") or "REG_SZ").upper()
        desc = f"{path}\\{key}"
        if not isinstance(path, str) or not isinstance(key, str) or value is None:
            self.skip("registry", f"malformed set_regedit {desc}")
            return
        path = path.rstrip("\\")
        if (not path.upper().startswith(_REG_ROOTS) or not _REG_PATH_RE.match(path)
                or not _REG_TEXT_RE.match(key) or not _REG_TEXT_RE.match(value)):
            self.skip("registry", f"unsafe set_regedit {desc}")
        elif rtype == "REG_DWORD" and not _HEX_RE.match(value.strip()):
            self.skip("registry", f"bad DWORD {desc}={value}")
        elif rtype not in ("REG_SZ", "REG_DWORD"):
            self.skip("registry", f"unsupported {rtype} {desc}")
        else:
            self.regedits.append(RegEdit(path, key, value.strip() if rtype == "REG_DWORD" else value, rtype))

    def step(self, step: Any) -> None:
        if not isinstance(step, dict) or len(step) != 1:
            self.skip("unknown", f"malformed step {step!r}")
            return
        kind, body = next(iter(step.items()))
        if kind != "task":
            self.skip(_STEP_CATEGORY.get(kind, "unknown"), f"{kind}: {_describe(body)}")
            return
        if not isinstance(body, dict):
            self.skip("unknown", f"malformed task {body!r}")
            return
        name = body.get("name")
        if name == "winetricks":
            self.add_verbs(body.get("app"))
        elif name == "set_regedit":
            self.add_regedit(body)
        else:
            self.skip(_TASK_CATEGORY.get(str(name), "unknown"), f"task {name}: {_describe(body)}")


def _describe(body: Any) -> str:
    if isinstance(body, dict):
        for k in ("description", "command", "executable", "file", "src", "dst", "url"):
            if isinstance(body.get(k), str) and body[k].strip():
                return _clean(body[k], 120)
        return ", ".join(sorted(str(k) for k in body))[:120]
    return _clean(body, 120)


def _exe_basename(exe: Any) -> str | None:
    if not isinstance(exe, str):
        return None
    base = re.split(r"[\\/]", exe)[-1].strip()
    return base if _EXE_NAME_RE.match(base) else None


def convert_installer(inst: dict) -> LutrisRecipe | None:
    """Whitelist-convert one installer dict from the API. None if unusable (non-wine, bad script)."""
    if not isinstance(inst, dict) or inst.get("runner") != "wine" or not isinstance(inst.get("script"), dict):
        return None
    game_slug = str(inst.get("game_slug") or "")
    inst_slug = str(inst.get("slug") or "")
    if not _SLUG_RE.match(game_slug) or not _SLUG_RE.match(inst_slug):
        return None
    script: dict = inst["script"]
    c = _Converter()
    wine_version = ""
    dxvk = vkd3d = None
    exe_names: list[str] = []

    for top, val in script.items():
        if top == "installer":
            for st in val if isinstance(val, list) else [val]:
                c.step(st)
        elif top == "files":
            for f in val if isinstance(val, list) else [val]:
                ident = next(iter(f), "?") if isinstance(f, dict) and f else "?"
                c.skip("download", f"file {ident!r} not fetched")
        elif top == "wine" and isinstance(val, dict):
            for k, v in val.items():
                if k == "overrides" and isinstance(v, dict):
                    for dlls, mode in v.items():
                        c.add_override(dlls, mode)
                elif k == "overrides" and v is None:
                    continue
                elif k in ("dxvk", "vkd3d") and _as_bool(v) is not None:
                    if k == "dxvk":
                        dxvk = _as_bool(v)
                    else:
                        vkd3d = _as_bool(v)
                elif k == "version" and isinstance(v, str) and _WINE_VERSION_RE.match(v.strip()):
                    wine_version = v.strip()
                else:
                    c.skip("wine-option", f"{k}={_clean(v, 60)}")
        elif top == "system" and isinstance(val, dict):
            for k, v in val.items():
                if k == "env" and isinstance(v, dict):
                    for name, value in v.items():
                        c.add_env(name, value)
                else:
                    c.skip("command" if k in _SYSTEM_COMMAND_KEYS else "system-option", f"{k}={_clean(v, 80)}")
        elif top == "game" and isinstance(val, dict):
            base = _exe_basename(val.get("exe"))
            if base:
                exe_names.append(base)
            for k in ("args", "working_dir", "launch_configs"):
                if val.get(k):
                    c.skip("game", f"{k}={_clean(val[k], 80)}")
        elif top in ("requires", "extends", "require-binaries"):
            c.skip("dependency", f"{top}={_clean(val, 80)}")
        else:
            c.skip("unknown", f"section {top!r}")

    runner = "proton" if "proton" in wine_version.lower() else "auto"
    name = _clean(inst.get("name") or game_slug, 120)
    version = _clean(inst.get("version") or "", 60)
    notes = f"From Lutris installer '{name}{' - ' + version if version else ''}' by {_clean(inst.get('user') or '?', 40)}."
    extra = _clean(inst.get("notes") or inst.get("description") or "", 300)
    if extra:
        notes += " " + extra
    return LutrisRecipe(
        game_slug=game_slug, installer_slug=inst_slug, name=name, winetricks=c.verbs, env=c.env,
        overrides=c.overrides, regedits=c.regedits, runner=runner, wine_version=wine_version,
        dxvk=dxvk, vkd3d=vkd3d, exe_names=exe_names, notes=notes, skipped=c.skipped,
        source_url=f"{SITE_BASE}/games/{game_slug}/",
    )


_PREFERRED_VERSION_RE = re.compile(r"\b(standard|latest|official|default|stable)\b", re.I)


def _rank_installers(insts: list[dict]) -> list[dict]:
    """Standalone (no requires/extends) first, then 'standard/latest/...' labels, then newest."""
    def key(inst: dict) -> tuple[bool, bool]:
        script = inst["script"]
        addon = bool(script.get("requires") or script.get("extends"))
        label = f"{inst.get('version') or ''} {inst.get('slug') or ''}".replace("-", " ")
        return addon, not _PREFERRED_VERSION_RE.search(label)
    newest = sorted(insts, key=lambda i: str(i.get("updated_at") or ""), reverse=True)
    return sorted(newest, key=key)


def _usable(inst: Any) -> bool:
    return (isinstance(inst, dict) and inst.get("runner") == "wine" and inst.get("published") is not False
            and not inst.get("draft") and isinstance(inst.get("script"), dict))


# --------------------------------------------------------------------------- public API

def search(name: str, allow_network: bool = True) -> list[Candidate]:
    """Lutris game search (first page only). [] on any error."""
    try:
        q = _clean(name, 100)
        if len(q) < 2:
            return []
        data = _get_json(f"{API_BASE}/games?search={urllib.parse.quote(q)}", allow_network)
        results = data.get("results") if isinstance(data, dict) else None
        out: list[Candidate] = []
        for r in results if isinstance(results, list) else []:
            if not isinstance(r, dict) or not isinstance(r.get("slug"), str) or not _SLUG_RE.match(r["slug"]):
                continue
            year = r.get("year") if isinstance(r.get("year"), int) else None
            plats = [_clean(p.get("name"), 40) for p in r.get("platforms") or [] if isinstance(p, dict) and p.get("name")]
            aliases = [_clean(a.get("name"), 120) for a in r.get("aliases") or [] if isinstance(a, dict) and a.get("name")]
            out.append(Candidate(r["slug"], _clean(r.get("name") or r["slug"], 120), year, plats, aliases))
        return out
    except Exception:
        log.exception("lutris search failed for %r", name)
        return []


def fetch_recipe(slug: str, installer: str | None = None, allow_network: bool = True) -> LutrisRecipe | None:
    """Best wine installer of game `slug` (or the installer slug itself) converted. None if unavailable."""
    try:
        if not isinstance(slug, str) or not _SLUG_RE.match(slug):
            return None
        if installer is not None and not _SLUG_RE.match(installer):
            return None
        game = _get_json(f"{API_BASE}/games/{slug}", allow_network)
        insts = game.get("installers") if isinstance(game, dict) else None
        if not isinstance(insts, list):
            single = _get_json(f"{API_BASE}/installers/{installer or slug}", allow_network)
            res = single.get("results") if isinstance(single, dict) else None
            insts = res if isinstance(res, list) else []
        usable = [i for i in insts if _usable(i)]
        if installer:
            usable = [i for i in usable if i.get("slug") == installer]
        for inst in _rank_installers(usable):
            lr = convert_installer(inst)
            if lr is not None:
                return lr
        return None
    except Exception:
        log.exception("lutris fetch_recipe failed for %r", slug)
        return None


def _fnmatch_escape(name: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", name)


def to_recipe(lr: LutrisRecipe, match: str | None = None) -> Recipe:
    """Plain winbridge Recipe. dxvk/vkd3d=False become Proton env toggles; regedits are carried along for runtime to import."""
    env = dict(lr.env)
    if lr.dxvk is False:
        env["PROTON_USE_WINED3D"] = "1"
    if lr.vkd3d is False:
        env["PROTON_NO_D3D12"] = "1"
    if match is None:
        match = _fnmatch_escape(lr.exe_names[0].lower()) if lr.exe_names else f"{lr.game_slug}.exe"
    notes = [lr.notes, f"Source: {lr.source_url}"]
    if lr.wine_version:
        notes.append(f"Lutris suggested wine: {lr.wine_version}.")
    if lr.skipped:
        notes.append(f"{len(lr.skipped)} Lutris step(s) skipped for safety.")
    return Recipe(match=match, winetricks=list(lr.winetricks), env=env, overrides=dict(lr.overrides),
                  runner=lr.runner if lr.runner in ("auto", "proton", "wine") else "auto",
                  notes=" ".join(n for n in notes if n), regedits=list(lr.regedits))


def reg_file_text(regedits: list[RegEdit]) -> str:
    """REGEDIT4 text for `wine regedit /S file.reg`; values were validated in conversion."""
    def q(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')
    lines = ["REGEDIT4", ""]
    for r in regedits:
        name = f'"{q(r.key)}"' if r.key else "@"
        val = f"dword:{int(r.value, 16):08x}" if r.type == "REG_DWORD" else f'"{q(r.value)}"'
        lines += [f"[{r.path}]", f"{name}={val}", ""]
    return "\r\n".join(lines) + "\r\n"


# --------------------------------------------------------------------------- exe -> name guess

_GENERIC_WORDS = {"setup", "install", "installer", "launcher", "launch", "game", "app", "application",
                  "client", "update", "updater", "patch", "program", "main", "start", "run", "bin",
                  "win32", "win64", "x64", "x86", "amd64", "windows", "full", "portable", "online",
                  "offline", "web", "release", "final", "en", "us", "multi", "retail", "msi", "exe"}
_GENERIC_PRODUCTS = {"microsoftwindowsoperatingsystem", "windowsinstaller", "innosetup", "nullsoftinstallsystem",
                     "installshield", "setupfactory", "advancedinstaller", "wixtoolset", "7zipsfx", "winrarsfx",
                     "selfextractingarchive", "selfextractingstub", "selfextractor", "squirrel", "nsis",
                     "installer", "setup", "unknown", "wine", "microsoft", "microsoftcorporation",
                     "microsoftoperatingsystem", "operatingsystem"}


def _compact(s: str) -> str:
    s = s.lower().replace("&", "and")
    return re.sub(r"[^a-z0-9]+", "", s)


def _clean_stem(stem: str) -> str:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", stem)
    s = re.sub(r"[_\-+]+", " ", s)
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    words = [w for w in s.split() if w.lower() not in _GENERIC_WORDS
             and not re.fullmatch(r"v?\d+([._]\d+)*[a-z]?", w.lower())]
    return " ".join(words).strip(" .")


def _version_strings(blob: bytes) -> dict[str, str]:
    """ProductName/FileDescription from a VS_VERSIONINFO resource blob (StringFileInfo entries)."""
    out: dict[str, str] = {}
    for key in ("ProductName", "FileDescription"):
        needle = (key + "\0").encode("utf-16-le")
        pos = blob.find(needle)
        if pos < 0:
            continue
        start = pos + len(needle)
        start += (-start) % 4   # values are 32-bit aligned relative to the resource start
        end = start
        while end + 1 < len(blob) and blob[end:end + 2] != b"\0\0" and end - start < 512:
            end += 2
        text = blob[start:end].decode("utf-16-le", "replace").strip()
        if text:
            out[key] = _clean(text, 120)
    return out


def _pe_version_strings(exe: Path) -> dict[str, str]:
    try:
        from . import icons
        with open(exe, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            blobs = icons._PE(mm).resources(16)  # RT_VERSION
    except Exception:
        return {}
    return _version_strings(blobs[0][1]) if blobs else {}


def _guess_names(exe: Path) -> list[str]:
    names: list[str] = []
    if exe.suffix.lower() == ".exe" and exe.is_file():
        info = _pe_version_strings(exe)
        names += [_clean_stem(info[k]) for k in ("ProductName", "FileDescription") if k in info]
    names.append(_clean_stem(exe.stem))
    seen: set[str] = set()
    out = []
    for n in names:
        n = re.sub(r"[™®©]", "", n).strip()
        c = _compact(n)
        if len(c) < 4 or c in seen or c in _GENERIC_PRODUCTS or c in _GENERIC_WORDS:
            continue
        seen.add(c)
        out.append(n)
    return out


def _exact_match(query: str, cands: list[Candidate]) -> Candidate | None:
    q = _compact(query)
    hits = {}
    for c in cands:
        if c.platforms and "Windows" not in c.platforms:
            continue
        if q in {_compact(c.name), c.slug.replace("-", ""), *(_compact(a) for a in c.aliases)}:
            hits[c.slug] = c
    return next(iter(hits.values())) if len(hits) == 1 else None


def lookup_for_exe(exe_path, allow_network: bool = True) -> Recipe | None:
    """Recipe from Lutris for an exe, only on an unambiguous exact name match; else None. Never raises."""
    try:
        exe = Path(exe_path)
        base = re.split(r"[\\/]", str(exe_path))[-1]
        for name in _guess_names(exe):
            cand = _exact_match(name, search(name, allow_network))
            if cand is None:
                continue
            lr = fetch_recipe(cand.slug, allow_network=allow_network)
            if lr is None or lr.is_empty():
                return None
            return to_recipe(lr, match=_fnmatch_escape(base.lower()) if base else None)
        return None
    except Exception:
        log.exception("lutris lookup failed for %s", exe_path)
        return None
