"""winbridge command line entry point."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, models, paths
from .i18n import tr


def _looks_like_installer(path: Path) -> bool:
    from . import runtime

    return runtime.looks_like_installer(path)


def _interactive() -> bool:
    try:
        return sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False


def _notify(summary: str, body: str = "", error: bool = False) -> None:
    """Desktop notification when launched from a file manager / menu (no terminal to print to)."""
    if _interactive() or not shutil.which("notify-send"):
        return
    argv = ["notify-send", "--app-name=Winbridge", "--icon=wine"]
    if error:
        argv.append("--urgency=critical")
    argv += ["--", summary] + ([body] if body else [])
    try:
        subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def _do_setup(extras: bool = False) -> int:
    from . import installer, integration, runtime

    paths.ensure_dirs()
    if not installer.is_ready():
        print("Installing system packages (admin password needed once)...")
        if not installer.install_system_deps(extras=extras):
            # Keep going: umu/Proton-GE or an already installed wine may still work.
            print("System package install failed; continuing with what is available.", file=sys.stderr)
    umu = runtime.ensure_umu()
    proton = runtime.ensure_proton()
    if not (umu and proton):
        print("umu/Proton-GE unavailable; falling back to plain Wine.", file=sys.stderr)
    if not (umu and proton) and not (shutil.which("wine") or shutil.which("wine64")):
        print("No Windows runtime available (neither umu+Proton-GE nor wine).", file=sys.stderr)
        return 1
    integration.install_mime_handler()
    print("Ready. Double-click any .exe to run it.")
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    return _do_setup(extras=args.extras)


_SETUP_RETRY_SECONDS = 24 * 3600


def _needs_setup() -> bool:
    from . import installer, runtime

    return not installer.is_ready() or runtime.find_umu() is None or runtime.latest_proton() is None


def _display_available() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


def _gui_argv0() -> str:
    return sys.argv[0] if sys.argv else "winbridge"


def _open_wizard(open_path: Path | None = None, launch_id: str | None = None) -> int | None:
    """Hand first-run setup to the GUI wizard, which then opens/launches the requested program.

    Only without a terminal (double-click, menu entry) and with a usable display; returns None
    when no GUI can be shown, so the caller falls back to the silent background setup.
    """
    if _interactive() or not _display_available():
        return None
    try:
        from . import gui
    except (ImportError, ValueError):
        return None
    try:
        if not gui.can_show():
            return None
        return gui.run_gui([_gui_argv0()], open_path=str(open_path) if open_path else None,
                           launch_id=launch_id)
    except Exception as exc:  # a broken GUI must not stop the program from running
        print(f"winbridge: setup window failed: {exc}", file=sys.stderr)
        return None


def _ensure_ready(open_path: Path | None = None, launch_id: str | None = None) -> int | None:
    """First-run bootstrap: install whatever is missing, once per day at most after a failure.

    Returns an exit code when the GUI wizard took over the whole request, else None
    (setup done or skipped here; the caller runs the program itself).
    """
    marker = paths.DATA_DIR / ".setup-failed"
    try:
        if not _needs_setup():
            return None
        try:
            if time.time() - marker.stat().st_mtime < _SETUP_RETRY_SECONDS:
                return None
        except FileNotFoundError:
            pass
        rc = _open_wizard(open_path, launch_id)
        if rc is not None:
            return rc
        _notify(tr("notify.first_run.title"), tr("notify.first_run.body"))
        rc = _do_setup()
        paths.ensure_dirs()
        if rc == 0 and not _needs_setup():
            marker.unlink(missing_ok=True)
        else:
            marker.touch()
    except Exception as exc:  # setup must never block running the program
        print(f"winbridge: first-run setup failed: {exc}", file=sys.stderr)
    return None


def _report_quick_failure(proc: object, exe: Path) -> None:
    """Explain a program that dies right after launch with a desktop notification.

    Design: double-click/menu launches have no terminal, so a crash at start is otherwise
    silent. The program is already started (own session, stdout in its log file) before we get
    here, so nothing is delayed. This launcher process then simply stays alive for at most
    diagnose.QUICK_EXIT_SECONDS waiting on its own child: we keep the Popen object and thus the
    exact exit code, no extra thread or process is spawned, and when the window ends (or the
    program is still running) we exit and the program carries on detached, reparented to init.
    With a terminal we return at once instead, as before.
    """
    if _interactive():
        return
    from . import diagnose

    try:
        diag = diagnose.explain_exit(proc, exe)
    except Exception:  # diagnosis is best effort
        return
    if diag is None:
        return
    body = diag.body()
    log_path = getattr(proc, "log_path", None)
    if log_path:
        body += "\n" + tr("notify.log", path=log_path)
    _notify(diag.title, body, error=True)


def _cmd_status(_: argparse.Namespace) -> int:
    from . import installer, integration, runtime

    print(f"distro: {installer.detect_distro()}")
    for dep in installer.check_status():
        mark = "ok " if dep.ok else "MISSING"
        print(f"  [{mark}] {dep.name} {dep.detail}".rstrip())
    print(f"umu-run: {runtime.find_umu() or 'missing'}")
    print(f"proton-ge: {runtime.latest_proton() or 'missing'}")
    print(f"file association: {'yes' if integration.mime_handler_installed() else 'no'}")
    return 0 if installer.is_ready() else 1


def _report_empty_install(installer_path: Path) -> None:
    from . import diagnose

    try:
        diag = diagnose.explain_install(installer_path)
    except Exception:
        diag = None
    if diag is not None:
        _notify(diag.title, diag.body(), error=True)
    else:
        _notify(tr("notify.install_nothing.title", name=installer_path.name), tr("notify.install_nothing.body"))


def _progress(msg: str) -> None:
    """Runtime progress; WineASIO setup can take minutes on first launch, so surface it on the desktop."""
    print(msg)
    if "WineASIO" in msg:
        _notify("Winbridge", msg)


_WINDOWS_SUFFIXES = {".exe", ".msi", ".bat", ".cmd", ".com"}


def _is_windows_program(path: Path) -> bool:
    """Known suffix, or an MZ header (Windows programs without .exe, e.g. from some archives)."""
    if path.suffix.lower() in _WINDOWS_SUFFIXES:
        return True
    try:
        with path.open("rb") as f:
            return f.read(2) == b"MZ"
    except OSError:
        return False


def _cmd_open(args: argparse.Namespace) -> int:
    from . import runtime

    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"not a file: {path}", file=sys.stderr)
        _notify(tr("notify.not_file"), str(path), error=True)
        return 2
    path = path.resolve()
    if path.suffix.lower() == ".reg":
        return _open_reg(path)
    if not _is_windows_program(path):
        print(f"winbridge: not a Windows program: {path}", file=sys.stderr)
        _notify(tr("notify.not_windows", name=path.name), error=True)
        return 2

    handled = _ensure_ready(open_path=path)
    if handled is not None:
        return handled

    if _looks_like_installer(path):
        from . import adopt

        _notify(tr("notify.installing.title", name=path.name), tr("notify.installing.body"))
        apps = adopt.install_or_adopt(path, _progress)
        for app in apps:
            print(f"installed: {app.name}")
        if apps:
            _notify(tr("notify.installed.title", names=", ".join(a.name for a in apps)),
                    tr("notify.installed.body"))
        else:
            _report_empty_install(path)
        return 0
    proc = runtime.run_exe(path, progress=_progress)
    _report_quick_failure(proc, path)
    return 0


def _cmd_launch(args: argparse.Namespace) -> int:
    from . import runtime

    app = models.get_app(args.id)
    if app is None:
        print(f"unknown app: {args.id}", file=sys.stderr)
        return 2

    handled = _ensure_ready(launch_id=args.id)
    if handled is not None:
        return handled

    proc = runtime.launch_app(args.id, progress=_progress)
    _report_quick_failure(proc, Path(app.exe))
    return 0


def _cmd_list(_: argparse.Namespace) -> int:
    for app in models.load_apps().values():
        print(f"{app.id}\t{app.name}\t{app.exe}")
    return 0


def _cmd_remove(args: argparse.Namespace) -> int:
    from . import runtime

    app = models.get_app(args.id)
    if app is None:
        print(f"unknown app: {args.id}", file=sys.stderr)
        return 2
    if args.keep_prefix:
        from . import adopt

        adopt.remember_app(app)  # `adopt` must not bring it back from the kept prefix
    runtime.delete_app(args.id, purge_prefix=not args.keep_prefix)
    return 0


def _cmd_adopt(args: argparse.Namespace) -> int:
    from . import adopt

    apps = adopt.adopt_all(rescan=args.rescan)
    for app in apps:
        print(f"adopted: {app.name} ({app.id})")
    if not apps:
        print("No new programs found.")
    return 0


def _import_reg(path: Path, app: models.App | None = None, prefix: str | None = None) -> int:
    from . import regfile

    target = app.name if app else str(prefix)
    rc = regfile.import_reg(path, app=app, prefix=prefix)
    if rc == 0:
        print(f"imported {path.name} into {target}")
        _notify(tr("reg.done", file=path.name, name=target))
        return 0
    print(f"winbridge: regedit exited with code {rc}", file=sys.stderr)
    _notify(tr("reg.failed", file=path.name), tr("reg.failed.body", code=rc), error=True)
    return 1


def _reg_app_list(apps: list[models.App]) -> str:
    return "\n".join(f"  {a.id}\t{a.name}" for a in apps)


def _open_reg(path: Path) -> int:
    """`open file.reg`: one app -> its prefix; a GUI -> ask which app (and confirm); else error."""
    from . import regfile

    if not regfile.is_reg_file(path):
        print(f"winbridge: not a Windows registry file: {path}", file=sys.stderr)
        _notify(tr("reg.invalid", file=path.name), error=True)
        return 2
    apps = regfile.registered_apps()
    if not apps:
        print("winbridge: no installed program to import into; use `winbridge reg FILE --prefix PATH`",
              file=sys.stderr)
        _notify(tr("reg.no_apps", file=path.name), error=True)
        return 2
    rc = _open_wizard(open_path=path)  # the GUI asks which program and confirms the change
    if rc is not None:
        return rc
    if len(apps) == 1:
        return _import_reg(path, app=apps[0])
    print("winbridge: several programs are installed; choose one with "
          f"`winbridge reg {path} --app ID`:\n{_reg_app_list(apps)}", file=sys.stderr)
    _notify(tr("reg.choose.heading", file=path.name), tr("reg.use_cli"), error=True)
    return 2


def _cmd_reg(args: argparse.Namespace) -> int:
    from . import regfile

    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"not a file: {path}", file=sys.stderr)
        return 2
    path = path.resolve()
    if not regfile.is_reg_file(path):
        print(f"winbridge: not a Windows registry file (no REGEDIT4 / version 5.00 header): {path}",
              file=sys.stderr)
        return 2
    if args.app:
        app = models.get_app(args.app)
        if app is None:
            print(f"unknown app: {args.app}", file=sys.stderr)
            return 2
        return _import_reg(path, app=app)
    if args.prefix:
        return _import_reg(path, prefix=args.prefix)
    apps = regfile.registered_apps()
    if len(apps) == 1:
        return _import_reg(path, app=apps[0])
    if not apps:
        print("winbridge: no installed program; give a prefix with --prefix PATH", file=sys.stderr)
    else:
        print(f"winbridge: several programs are installed; choose one with --app ID:\n{_reg_app_list(apps)}",
              file=sys.stderr)
    return 2


def _get_app(app_id: str) -> models.App | None:
    app = models.get_app(app_id)
    if app is None:
        print(f"unknown app: {app_id} (see `winbridge list`)", file=sys.stderr)
    return app


def _cmd_add(args: argparse.Namespace) -> int:
    from . import runtime

    path = Path(args.file).expanduser()
    if not path.is_file() or not _is_windows_program(path):
        print(f"not a Windows program: {path}", file=sys.stderr)
        return 2
    app = runtime.add_portable(path, name=args.name, progress=print)
    print(f"added: {app.name} ({app.id})")
    return 0


def _parse_env(items: list[str]) -> dict[str, str]:
    env: dict[str, str] = {}
    for item in items:
        key, sep, val = item.partition("=")
        if not sep or not key or not key.replace("_", "a").isalnum():
            raise ValueError(f"expected NAME=VALUE, got {item!r}")
        env[key] = val
    return env


def _cmd_config(args: argparse.Namespace) -> int:
    import shlex

    from . import runtime

    app = _get_app(args.id)
    if app is None:
        return 2
    changes: dict[str, object] = {}
    if args.name:
        changes["name"] = args.name
    if args.runner:
        changes["runner"] = args.runner
    if args.args is not None:
        changes["args"] = shlex.split(args.args)
    if args.gamemode:
        changes["gamemode"] = args.gamemode == "on"
    if args.mangohud:
        changes["mangohud"] = args.mangohud == "on"
    if args.env or args.unset_env:
        env = dict(app.env)
        env.update(_parse_env(args.env or []))
        for key in args.unset_env or []:
            env.pop(key, None)
        changes["env"] = env
    if changes:
        app = runtime.update_app(app.id, **changes)
    print(f"id:       {app.id}\nname:     {app.name}\nexe:      {app.exe}\nprefix:   {app.prefix}")
    print(f"runner:   {app.runner}\nargs:     {shlex.join(app.args)}")
    print(f"gamemode: {'on' if app.gamemode else 'off'}\nmangohud: {'on' if app.mangohud else 'off'}")
    for k, v in sorted(app.env.items()):
        print(f"env:      {k}={v}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    from . import runtime

    app = _get_app(args.id)
    if app is None:
        return 2
    if args.program in runtime.TOOLS:
        runtime.run_tool(app, args.program)
        return 0
    proc = runtime.run_in_prefix(app, args.program, args.args)
    _report_quick_failure(proc, Path(args.program))
    return 0


def _cmd_tricks(args: argparse.Namespace) -> int:
    from . import runtime

    app = _get_app(args.id)
    if app is None:
        return 2
    failed = runtime.install_verbs(app, args.verbs, progress=print)
    if failed:
        print(f"winetricks failed: {' '.join(failed)} (log: {paths.LOG_DIR})", file=sys.stderr)
        return 1
    print("done")
    return 0


def _cmd_log(args: argparse.Namespace) -> int:
    from . import runtime

    app = _get_app(args.id)
    if app is None:
        return 2
    log_path = runtime.latest_app_log(app)
    if log_path is None:
        print("no log yet", file=sys.stderr)
        return 1
    print(log_path)
    return 0


def _human(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return str(size)


def _cmd_prune(args: argparse.Namespace) -> int:
    from . import runtime

    unused = runtime.unused_prefixes()
    if not unused:
        print("No unused prefixes.")
        return 0
    freed = 0
    for u in unused:
        if not u.removable:
            print(f"keep    {u.path.name}  {_human(u.size)}  used by {u.source}  (`winbridge add` puts it in the menu)")
            continue
        what = f"was {u.source}" if u.source else "no program"
        if args.yes:
            runtime.delete_prefix(u.path)
            freed += u.size
            print(f"deleted {u.path.name}  {_human(u.size)}  ({what})")
        else:
            print(f"unused  {u.path.name}  {_human(u.size)}  ({what})")
    if args.yes:
        print(f"Freed {_human(freed)}.")
    elif any(u.removable for u in unused):
        print("Delete the unused ones with `winbridge prune --yes` (saved games in them are lost).")
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    from . import integration, runtime

    if not args.yes:
        print("This removes all winbridge apps, prefixes and runtimes. Re-run with --yes.")
        return 1
    for app_id in list(models.load_apps()):
        runtime.delete_app(app_id, purge_prefix=True)
    integration.remove_mime_handler()
    shutil.rmtree(paths.DATA_DIR, ignore_errors=True)
    shutil.rmtree(paths.CACHE_HOME / "winbridge", ignore_errors=True)
    print("Removed. System packages were left installed.")
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    from . import updater

    return updater.run_cli(check_only=args.check)


def _cmd_gui(_: argparse.Namespace) -> int:
    try:
        from . import gui
    except (ImportError, ValueError) as exc:
        print(f"winbridge: GUI unavailable ({exc}). It needs PyGObject with GTK 4 and libadwaita; "
              "with pipx use `pipx install --system-site-packages`. CLI commands still work.",
              file=sys.stderr)
        return 1
    # Never forward our own argv: Gio would treat "gui" as a file to open.
    return gui.run_gui([sys.argv[0] if sys.argv else "winbridge"])


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="winbridge", description="Run Windows programs like native apps.")
    p.add_argument("--version", action="version", version=f"winbridge {__version__}")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("setup", help="install dependencies and file association")
    s.add_argument("--extras", action="store_true", help="also install Lutris and Bottles")
    s.set_defaults(fn=_cmd_setup)

    sub.add_parser("status", help="show what is installed").set_defaults(fn=_cmd_status)

    s = sub.add_parser("open", help="run or install an .exe/.msi")
    s.add_argument("file")
    s.set_defaults(fn=_cmd_open)

    s = sub.add_parser("launch", help="launch an installed app by id")
    s.add_argument("id")
    s.set_defaults(fn=_cmd_launch)

    sub.add_parser("list", help="list installed apps").set_defaults(fn=_cmd_list)

    s = sub.add_parser("remove", help="remove an app")
    s.add_argument("id")
    s.add_argument("--keep-prefix", action="store_true")
    s.set_defaults(fn=_cmd_remove)

    s = sub.add_parser("adopt", help="add programs already installed in winbridge prefixes to the menu")
    s.add_argument("--rescan", action="store_true", help="also re-add programs that were removed before")
    s.set_defaults(fn=_cmd_adopt)

    s = sub.add_parser("reg", help="import a .reg file into an installed program's prefix")
    s.add_argument("file")
    target = s.add_mutually_exclusive_group()
    target.add_argument("--app", metavar="ID", help="app id (see `winbridge list`)")
    target.add_argument("--prefix", metavar="PATH", help="existing Wine prefix directory")
    s.set_defaults(fn=_cmd_reg)

    s = sub.add_parser("add", help="add a program that needs no installer (game folder, portable tool) to the menu")
    s.add_argument("file")
    s.add_argument("--name", help="menu name (default: from the exe's version info)")
    s.set_defaults(fn=_cmd_add)

    s = sub.add_parser("config", help="show or change an app's launch options")
    s.add_argument("id")
    s.add_argument("--name")
    s.add_argument("--runner", choices=("auto", "proton", "wine"))
    s.add_argument("--args", metavar="'ARGS'", help="command line arguments, shell quoted; '' clears them")
    s.add_argument("--gamemode", choices=("on", "off"))
    s.add_argument("--mangohud", choices=("on", "off"))
    s.add_argument("--env", action="append", metavar="NAME=VALUE")
    s.add_argument("--unset-env", action="append", metavar="NAME")
    s.set_defaults(fn=_cmd_config)

    s = sub.add_parser("run", help="run another exe, or a Wine tool (winecfg, regedit, taskmgr, uninstaller, "
                                   "explorer, cmd), in an app's prefix")
    s.add_argument("id")
    s.add_argument("program")
    s.add_argument("args", nargs=argparse.REMAINDER)
    s.set_defaults(fn=_cmd_run)

    s = sub.add_parser("tricks", help="install winetricks components into an app's prefix")
    s.add_argument("id")
    s.add_argument("verbs", nargs="+", metavar="VERB")
    s.set_defaults(fn=_cmd_tricks)

    s = sub.add_parser("log", help="print the path of an app's newest log")
    s.add_argument("id")
    s.set_defaults(fn=_cmd_log)

    s = sub.add_parser("prune", help="list (or with --yes delete) prefixes no app uses")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=_cmd_prune)

    s = sub.add_parser("uninstall", help="remove all winbridge user data")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=_cmd_uninstall)

    s = sub.add_parser("update", help="update umu-launcher and GE-Proton")
    s.add_argument("--check", action="store_true", help="only report what is available")
    s.set_defaults(fn=_cmd_update)

    sub.add_parser("gui", help="open the graphical interface").set_defaults(fn=_cmd_gui)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "fn", None):
        return _cmd_gui(args)
    try:
        return args.fn(args)
    except (RuntimeError, KeyError, OSError, ValueError) as exc:
        print(f"winbridge: {exc}", file=sys.stderr)
        _notify(tr("notify.start_failed"), str(exc), error=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
