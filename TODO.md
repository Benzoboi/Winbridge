# winbridge TODO

Start these once the GUI/diagnose agent has finished (it edits gui.py, cli.py, diagnose.py).

## Bugs found in live use
- [x] Installer detection from file content, not name. FL Studio (`flstudio-win64-...exe`) was run as a plain exe, so the app never reached the registry (`winbridge list` is empty). Detect Inno Setup, NSIS, InstallShield, MSI from the PE.
- [x] Adopt already-installed programs: scan existing prefixes under `~/.local/share/winbridge/prefixes/` (FL Studio, Minibus Simulator) for new Start Menu `.lnk`/exes and register them with menu entries and icons.
- [x] `.reg` files: add MIME association (`application/x-ms-regedit`, `*.reg`). Show a chooser "Import into which program?" listing registered apps, then run `regedit /S` in that prefix. Add `winbridge reg <file> --app <id>`. (The `regedit` argv itself is already fixed in `runtime._argv`.)

## Updates
- [x] `umu-run` is never updated once present: make `ensure_umu` check for newer release.
- [x] "Check for updates" button in GUI plus weekly automatic background check (GE-Proton, umu-run) on GUI start, sha512 verified, switch only after a successful download, keep previous version for rollback, switch to disable in settings.
- [x] System packages (wine, winetricks, lutris, bottles flatpak) stay with the package manager; "Fix everything" only installs what is missing. Decision: no "Update system components" action; the Setup tab shows a note that the system updater handles them.

## Packaging
- [x] Rename `winbridge.desktop` to `io.github.winbridge.desktop` (or set the GUI app id to `winbridge`) so the Wayland icon matches the window. Update PKGBUILD, debian, rpm files.
- [ ] Build `.deb` and `.rpm` on a machine with dpkg-deb/rpmbuild and test them. Install the Arch package in a VM and test the full flow.
- [ ] Add a LICENSE; replace placeholder license, maintainer and URL in PKGBUILD, debian/control, rpm spec.
- [ ] Keep version `0.1.0` in sync across pyproject.toml, PKGBUILD, debian/changelog, spec.

## Features
- [ ] Apply Lutris registry edits is done; still missing: GUI note for skipped Lutris steps and an "Apply Lutris fixes?" confirmation.
- [ ] ProtonDB ratings as information (unofficial endpoints, verify first).
- [ ] Hungarian UI strings (in progress with the GUI agent).
- [ ] Real-world tests: MSI, Inno/NSIS installers, GUI apps under a display, umu `createprefix` verb, notify-send under D-Bus.

## Usability (done)
- [x] Core fonts in every prefix (MTA:SA "Error loading font! (verdana.ttf)"); setting `core_fonts`.
- [x] Per-app settings (CLI `config`, GUI Settings…): name, runner, args, env, GameMode, MangoHud.
- [x] Wine tools, other exes and winetricks verbs in an app's prefix (`run`, `tricks`, GUI).
- [x] Portable programs into the menu (`add`, GUI toast and Storage group); unused prefix cleanup (`prune`).
- [x] "auto" runner keeps a Wine-built prefix on Wine; `open` refuses non-Windows files (.desktop).
- [ ] umu-database GAMEID lookup so protonfixes apply per game (needs network lookup + cache).

## Known limits (document, not fix)
- Anti-cheat games, kernel-driver software and macOS apps do not run.

## Audio (wineasio)
- [x] Built-in ASIO audio (audio.py, recipe `audio = "asio"`, recipes/fl-studio.toml): system Wine, WineASIO registered per prefix via .reg import (no regsvr32 hang), WINEDLLPATH link `wineasio.dll.so` (the fake PE dll asks for that builtin name, package ships wineasio64.dll.so; without it: "couldn't open WineASIO driver"), pw-jack launch, PIPEWIRE_QUANTUM 256/48000. Missing wineasio: built from pinned upstream tarball into ~/.local/share/winbridge/wineasio, build deps + realtime group via one pkexec.
- [x] Wine 10.2+/11: upstream wineasio 1.3.0 (ELF builtin) hangs in jack_client_open (pw_thread_loop_start: can't create thread). Fixed by building giang17/wineasio v1.6.3 (Makefile.wine11, PE + unix .so, needs mingw-w64-gcc) into ~/.local/share/winbridge/wineasio; verified ASIO init in the FL prefix (16in/16out 48 kHz 256). An installed legacy system wineasio shadows it: winbridge refuses ASIO and tells the user to remove it.
- [x] Routing: WineASIO autoconnect off (WINEASIO_CONNECT_TO_HARDWARE=0, 2 in/2 out); audiolink.py watcher links out_1/2 -> default sink, in_1/2 <- same device's capture (not the laptop mic), relinks while the app runs.
- [ ] Confirm audio in real FL Studio with WineASIO selected; switch to upstream once it merges Wine 11 support.
- [ ] More DAW recipes (REAPER, Ableton, Bitwig Windows builds).
