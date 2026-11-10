# winbridge architecture

Goal: install once, then double-click any `.exe`/`.msi` and it runs. No Wine knowledge needed.
We do NOT fork Wine/Proton/Lutris/Bottles. We orchestrate them.

Python >= 3.10, stdlib only for core (GUI uses PyGObject Gtk4 + libadwaita, already installed on dev box).
Every module must import cleanly with no GUI libs except gui.py.

## Modules and owners (do not edit files you do not own)

| file | purpose |
|---|---|
| paths.py, models.py | DONE. shared. Read-only for agents. |
| installer.py | distro detect + system package install/uninstall |
| runtime.py | umu/Proton-GE fetch, prefix mgmt, running exes, installer-run, recipes |
| recipes.py + data/recipes + src/winbridge/recipes/*.toml | per-app fixes db |
| integration.py + lnk.py + icons.py | MIME handler, .desktop entries, icon extraction, .lnk parsing |
| gui.py | GTK4/libadwaita app |
| pe_kind.py | installer detection from PE content (Inno, NSIS, InstallShield, WiX Burn, SFX, version info); read-only, bounded, never raises |
| adopt.py | register programs already installed in prefixes without an app (`winbridge adopt`, GUI start, after an empty install) |
| regfile.py | .reg validation and import into an existing app prefix (`winbridge reg`, `open x.reg`) |
| audio.py | WineASIO for recipes with `audio = "asio"`: find or build wineasio, WINEDLLPATH name fix, per-prefix .reg registration, pw-jack launch |
| cli.py | argparse entry point (owner: lead) |

## Contracts

### installer.py
```python
@dataclass
class Dep: name: str; ok: bool; detail: str = ""
def detect_distro() -> str            # "arch" | "debian" | "fedora" | "opensuse" | "unknown"  (os-release ID/ID_LIKE)
def check_status() -> list[Dep]       # wine, winetricks, 32-bit vulkan/mesa libs, cabextract, icoutils(wrestool), unzip/tar, vulkan, lutris(optional), bottles(optional flatpak)
def is_ready() -> bool                # all REQUIRED deps ok
def install_system_deps(progress: Callable[[str], None] = print, extras: bool = False) -> bool
    # ONE pkexec invocation running one generated shell script (single password prompt).
    # arch: enable [multilib] if missing in /etc/pacman.conf, then pacman -S --needed --noconfirm
    # debian/ubuntu: dpkg --add-architecture i386, apt-get update, apt-get install -y
    # fedora: dnf install -y ; opensuse: zypper -n in
    # extras=True also installs lutris + flatpak bottles (com.usebottles.bottles).
    # Never run anything without the caller having asked; returns True on success.
def remove_system_deps() -> None      # NOT implemented, deliberately. uninstall only removes user data (see cli).
```
Python-side commands are built as lists (no shell=True with user data). Script text is generated from fixed package tables only.

### runtime.py
```python
def find_umu() -> Path | None                     # PATH umu-run, else RUNTIMES_DIR/umu/umu-run
def ensure_umu(progress=print) -> Path | None     # download umu-launcher zipapp release from GitHub if missing; None on failure
def ensure_proton(progress=print) -> Path | None  # latest GE-Proton into RUNTIMES_DIR/proton-ge/<tag>; verify sha512 sidecar; None on failure
def latest_proton() -> Path | None                # newest installed GE-Proton dir
def new_prefix(name: str) -> Path                 # PREFIXES_DIR/<slug>-<hash>, created lazily by wine/umu
def build_command(app_or_exe, args) -> tuple[list[str], dict[str,str]]   # argv + env; uses umu-run+Proton if available (runner proton/auto) else `wine`
def run_exe(exe: str|Path, args=(), app: App|None=None, wait=False) -> subprocess.Popen | int
    # unknown exe not in registry: prefix per exe directory hash; apply recipes; log to LOG_DIR
def install_exe(installer: str|Path, progress=print) -> list[App]
    # fresh prefix, apply recipes, run installer (wait), then diff prefix for new .lnk (Start Menu/Desktop) and new .exe under drive_c/Program Files*;
    # use lnk.parse_lnk to resolve targets; register each as App via models.add_app; call integration.write_app_entry for each; return apps.
def launch_app(app_id: str) -> subprocess.Popen
def delete_app(app_id: str, purge_prefix: bool = True) -> None   # removes registry entry, desktop entry, icon, prefix if no other app uses it
def kill_prefix(app) -> None
```
.msi files run via `msiexec /i <path>`; `.bat` via `cmd /c`. File type decided by suffix, case-insensitive.

### recipes.py
```python
@dataclass
class Recipe: match: str; winetricks: list[str]; env: dict[str,str]; overrides: dict[str,str]; runner: str; notes: str
def load_recipes() -> list[Recipe]               # from package dir recipes/*.toml (tomllib)
def find_recipe(exe_path) -> Recipe | None       # match = case-insensitive fnmatch on exe basename
def apply_recipe(recipe, prefix, run_winetricks: Callable) -> None
```
Winetricks is the only thing used to install verbs; failures are logged, never fatal.

### integration.py (+ lnk.py, icons.py)
```python
# lnk.py
def parse_lnk(path) -> str | None     # pure python MS-SHLLINK parser; return Windows target path (e.g. C:\\Program Files\\X\\x.exe) or None
def win_to_host(prefix: Path, winpath: str) -> Path | None   # drive_c mapping, case-insensitive resolve
# icons.py
def extract_icon(exe: Path, out_png: Path) -> bool   # try wrestool+icotool (icoutils) -> png 256; else pure python PE resource -> ico -> png via embedded PNG icon entry; False if impossible
# integration.py
WINBRIDGE_MIMES: list[str]
def install_mime_handler() -> None    # write winbridge-open.desktop (Exec=winbridge open %f), xdg-mime default for each mime, update-desktop-database + update-mime-database(if exist), add *.exe/*.msi glob via ~/.local/share/mime/packages/winbridge.xml
def remove_mime_handler() -> None
def mime_handler_installed() -> bool
def write_app_entry(app: App) -> Path # ~/.local/share/applications/winbridge-<id>.desktop, Exec=winbridge launch <id>, Icon, StartupWMClass, Categories=Wine;Application
def remove_app_entry(app_id: str) -> None   # also removes icon file
```
Desktop file values must be escaped per Desktop Entry spec (Exec quoting, `%` -> `%%`).

### cli.py (lead)
`winbridge setup | status | open <file> | launch <id> | list | remove <id> | uninstall | gui`
`open` of an unknown exe: runs it directly (run_exe); if filename looks like an installer (setup, install, .msi) -> install_exe.

### gui.py
`def run_gui(argv=None) -> int` Adw.Application. Pages: Apps grid (icons, double-click launch, right-click remove), "Run / install .exe" button (Gtk.FileDialog), Setup/health page (check_status list + "Fix it" button calling installer.install_system_deps, runtime ensure_* with progress). All blocking work in threads; UI updates via GLib.idle_add. Never block main loop.

## Rules for all
- No `shell=True` with interpolated data. Use `subprocess` lists, timeouts on network (urllib, 30s), verify downloads (sha512 where published).
- Never write outside XDG dirs from user-level code. Only installer.py uses pkexec.
- Type hints, `from __future__ import annotations`, small functions, docstrings only where non-obvious, comments only for why.
- Unit tests in tests/ with pytest-free stdlib `unittest` (pytest may be absent); network and pkexec must be mockable. Run `python -m unittest discover -s tests` from repo root with `PYTHONPATH=src`.
- Do not run pkexec, pacman, or install anything on the host while testing. Mock.
