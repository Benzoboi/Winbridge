"""Per-application fixes database (winetricks verbs, env, DLL overrides)."""
from __future__ import annotations

import fnmatch
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

try:
    import tomllib
except ImportError:  # Python 3.10
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

RECIPES_DIR = Path(__file__).resolve().parent / "recipes"
APPLIED_MARKER = ".winbridge-recipes.json"
_RUNNERS = {"auto", "proton", "wine"}
_AUDIO = {"", "asio"}
_VERB_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")


@dataclass
class Recipe:
    match: str
    winetricks: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    overrides: dict[str, str] = field(default_factory=dict)
    runner: str = "auto"
    notes: str = ""
    regedits: list = field(default_factory=list)  # objects with path/key/value/type (lutris.RegEdit)
    audio: str = ""  # "asio": system Wine + WineASIO + pw-jack (see audio.py)


def _recipe_from_dict(d: dict) -> Recipe | None:
    match = d.get("match")
    if not isinstance(match, str) or not match.strip():
        return None
    verbs = [v for v in d.get("winetricks", []) if isinstance(v, str) and _VERB_RE.match(v)]
    env = {str(k): str(v) for k, v in dict(d.get("env", {})).items()}
    overrides = {str(k): str(v) for k, v in dict(d.get("overrides", {})).items()}
    runner = d.get("runner", "auto")
    if runner not in _RUNNERS:
        runner = "auto"
    audio = str(d.get("audio", "")).lower()
    return Recipe(match.strip(), verbs, env, overrides, runner, str(d.get("notes", "")).strip(),
                  audio=audio if audio in _AUDIO else "")


def _parse_file(path: Path) -> list[Recipe]:
    if tomllib is None:
        return []
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, ValueError) as exc:
        log.warning("bad recipe file %s: %s", path, exc)
        return []
    items = [data] if "match" in data else []
    nested = data.get("recipe", [])
    if isinstance(nested, list):
        items += [x for x in nested if isinstance(x, dict)]
    try:
        return [r for r in (_recipe_from_dict(i) for i in items) if r]
    except (TypeError, ValueError, AttributeError) as exc:
        log.warning("bad recipe in %s: %s", path, exc)
        return []


def load_recipes() -> list[Recipe]:
    if not RECIPES_DIR.is_dir():
        return []
    out: list[Recipe] = []
    for f in sorted(RECIPES_DIR.glob("*.toml")):
        out.extend(_parse_file(f))
    return out


def find_recipe(exe_path) -> Recipe | None:
    """Case-insensitive fnmatch on the basename; literal patterns beat wildcards, then longer wins."""
    name = re.split(r"[\\/]", str(exe_path))[-1].lower()
    if not name:
        return None
    hits = [r for r in load_recipes() if fnmatch.fnmatchcase(name, r.match.lower())]
    if not hits:
        return None
    hits.sort(key=lambda r: (bool(re.search(r"[*?\[]", r.match)), -len(r.match)))
    return hits[0]


def recipe_env(recipe: Recipe) -> dict[str, str]:
    """recipe.env plus WINEDLLOVERRIDES built from recipe.overrides (n, b, n,b, b,n, d, or "")."""
    env = dict(recipe.env)
    if recipe.overrides:
        parts = [f"{dll}={mode}" for dll, mode in sorted(recipe.overrides.items())]
        existing = env.get("WINEDLLOVERRIDES")
        env["WINEDLLOVERRIDES"] = ";".join(([existing] if existing else []) + parts)
    return env


def _read_marker(prefix: Path) -> set[str]:
    try:
        return set(json.loads((prefix / APPLIED_MARKER).read_text(encoding="utf-8")).get("winetricks", []))
    except (OSError, ValueError, AttributeError):
        return set()


def _write_marker(prefix: Path, verbs: set[str]) -> None:
    try:
        (prefix / APPLIED_MARKER).write_text(json.dumps({"winetricks": sorted(verbs)}), encoding="utf-8")
    except OSError:
        pass


def _failed(result) -> bool:
    if result is False:
        return True
    return isinstance(result, int) and not isinstance(result, bool) and result != 0


def apply_recipe(recipe: Recipe, prefix, run_winetricks: Callable) -> None:
    """Install each verb via run_winetricks(prefix: Path, [verb]); skip verbs recorded as done.

    A falsy-failure return (False or nonzero int) or an exception is logged and skipped.
    """
    prefix = Path(prefix)
    done = _read_marker(prefix)
    changed = False
    for verb in recipe.winetricks:
        if verb in done:
            continue
        try:
            result = run_winetricks(prefix, [verb])
        except Exception as exc:
            log.warning("winetricks %s failed: %s", verb, exc)
            continue
        if _failed(result):
            log.warning("winetricks %s returned %r", verb, result)
            continue
        done.add(verb)
        changed = True
    if changed and prefix.is_dir():
        _write_marker(prefix, done)
