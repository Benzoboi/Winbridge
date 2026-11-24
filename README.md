# winbridge

Run Windows `.exe`, `.msi` and `.bat` files on Linux with a double-click.
winbridge does not replace Wine. It sets up and drives existing tools:
[umu-launcher](https://github.com/Open-Wine-Components/umu-launcher) with
[GE-Proton](https://github.com/GloriousEggroll/proton-ge-custom) when available, and plain `wine`
when they are not. Each program gets its own Wine prefix. Known apps get fixes from a small
recipe database (winetricks verbs, DLL overrides). Installed programs show up in your
application menu with their own icon.

## Install

**One command** (installs prerequisites, winbridge and all runtimes; asks for sudo/admin password):

```sh
./install.sh
```

**Native packages** (pull every dependency through the package manager; recipes, `.desktop`
file and icon included). Build commands for each distro are in
[`packaging/README.md`](packaging/README.md). On Arch:

```sh
packaging/make-source.sh packaging/arch && cd packaging/arch && makepkg -si
```

Debian/Ubuntu (`.deb`) and Fedora/openSUSE (`.rpm`) recipes exist too but are untested.
After installing a package, open **Winbridge** from the application menu: the first run
finishes setup (runtimes, file association). The first `.exe` you open also triggers an
automatic first-time setup if anything is still missing.

Manual install:

Requires Python 3.10 or newer. The CLI uses only the standard library (plus `tomli` on 3.10).

```sh
pipx install --system-site-packages .   # recommended; --system-site-packages lets the GUI find PyGObject
# or
pip install --user .
```

The optional GUI needs PyGObject with GTK 4 and libadwaita from your distro
(`python-gobject`/`python3-gi`, `gtk4`, `libadwaita`).

Then run setup once:

```sh
winbridge setup            # add --extras to also install Lutris and Bottles
```

`setup` does three things:

1. Installs Wine, winetricks, 32-bit Vulkan/Mesa and helper tools with your package manager.
   It asks for the admin password once, through `pkexec`. Supported: Arch (it enables
   `[multilib]` if needed), Debian/Ubuntu, Fedora and openSUSE.
2. Downloads umu-launcher and the latest GE-Proton into `~/.local/share/winbridge/runtimes`.
   The GE-Proton download is checked against its published SHA-512.
3. Registers winbridge as the handler for `.exe`, `.msi` and `.bat` files.

If `~/.local/bin` is not on your `PATH`, the menu entries still work: they store the full
path to winbridge.

## Usage

Double-click a Windows file in your file manager, or use the command line:

```sh
winbridge open ~/Downloads/SomeSetup.exe   # installers: run in a fresh prefix, then add menu entries
winbridge open ~/Games/tool/tool.exe       # other programs: run directly
winbridge list                             # installed apps: id, name, exe
winbridge launch <id>                      # what the menu entry runs
winbridge remove <id> [--keep-prefix]      # remove the app, its menu entry, icon and prefix
winbridge status                           # dependency and runtime check
winbridge adopt                            # add programs already installed in winbridge prefixes to the menu
winbridge reg settings.reg --app <id>      # import a .reg file into an installed program (or --prefix PATH)
winbridge gui                              # graphical app grid and setup page (also: plain `winbridge`)
winbridge add ~/Games/Game/Game.exe        # put a program that needs no installer into the menu
winbridge config <id> --runner wine --gamemode on --args '-windowed'   # launch options (no options: show them)
winbridge run <id> winecfg                 # Wine tools in the app's prefix: winecfg, regedit, taskmgr, uninstaller, explorer, cmd
winbridge run <id> ~/Downloads/patch.exe   # another program (patch, mod tool) in the app's prefix
winbridge tricks <id> vcrun2022 d3dx9      # winetricks components into the app's prefix
winbridge log <id>                         # path of the app's newest log
winbridge prune [--yes]                    # list (delete) prefixes no app uses; portable games' prefixes are kept
```

Every new prefix gets the Microsoft core fonts (`winetricks corefonts`) once, because many
programs fail without Arial/Verdana (for example "Error loading font! (verdana.ttf)"). Switch it
off in the GUI (Setup → Storage) or with `"core_fonts": false` in `~/.config/winbridge/settings.json`.
In the GUI, each app's menu has **Settings…** with the same launch options, tools and components;
after running a program without an installer, a toast offers to add it to the menu.

A file counts as an installer when it is an `.msi`, when its name contains "setup" or
"install", or when its content shows an installer (Inno Setup, NSIS, InstallShield, WiX,
7-Zip/WinRAR self-extractor, or "setup"/"install" in its version info); uninstallers never do.
Programs installed by an installer that ran as a plain program are picked up by
`winbridge adopt`, which the GUI also runs at start. Opening a `.reg` file asks which installed
program it belongs to and imports it into that program's prefix only. Programs that already live inside a winbridge prefix
always run in that prefix. Logs go to `~/.cache/winbridge/logs`.

## Limits

- **Anti-cheat and kernel drivers do not work.** Games that need kernel-level anti-cheat
  (for example Vanguard, FACEIT, some EasyAntiCheat and BattlEye setups), and any software
  that installs a Windows driver, will not run.
- **Not every app works.** Compatibility is what Wine/Proton provide. Check
  [WineHQ AppDB](https://appdb.winehq.org) or [ProtonDB](https://www.protondb.com).
- **macOS apps are not supported.** winbridge runs Windows programs only.
- winbridge needs an x86-64 Linux desktop with working GPU drivers (Vulkan for DXVK/VKD3D).
- The first launch of a program can take a few minutes. During that time the Wine prefix
  (and, with umu, the Steam Linux Runtime) is set up.

## Uninstall

```sh
winbridge uninstall --yes   # removes all apps, prefixes, runtimes, menu entries and the file association
pipx uninstall winbridge    # or: pip uninstall winbridge
```

System packages such as wine are left installed. Remove them with your package manager if
you no longer need them.

## Development

```sh
PYTHONPATH=src python -m unittest discover -s tests -p 'test_*.py'
```
