"""Per-app settings dialog and the Setup tab's 'Storage' group (unused prefixes).

Kept out of gui.py like gui_updates.py. `win` is the MainWindow: it provides .toast(),
.refresh_apps() and ._open_location(). Blocking work runs in daemon threads.
"""
from __future__ import annotations

import glob
import shlex
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import models, runtime  # noqa: E402
from .i18n import tr  # noqa: E402

RUNNERS = ("auto", "proton", "wine")
TOOL_ROWS = ("winecfg", "regedit", "taskmgr", "uninstaller")


def has_gamemode() -> bool:
    return shutil.which("gamemoderun") is not None


def has_mangohud() -> bool:
    if shutil.which("mangohud"):
        return True
    return any(glob.glob(f"{d}/vulkan/implicit_layer.d/*[Mm]ango[Hh]ud*.json")
               for d in ("/usr/share", "/etc", "/usr/local/share"))


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _bg(fn: Callable[[], object], done: Callable[[object], None], fail: Callable[[Exception], None]) -> None:
    def run() -> None:
        try:
            res = fn()
        except Exception as e:  # shown to the user, never raised into GTK
            GLib.idle_add(fail, e)
            return
        GLib.idle_add(done, res)
    threading.Thread(target=run, daemon=True).start()


def _button_row(title: str, subtitle: str, label: str, on_click: Callable[[], None]) -> Adw.ActionRow:
    row = Adw.ActionRow(title=title, subtitle=subtitle)
    btn = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
    btn.connect("clicked", lambda *_: on_click())
    row.add_suffix(btn)
    row.set_activatable_widget(btn)
    return row


# --------------------------------------------------------------------------- app settings

def present_settings(win: Any, app_id: str) -> None:
    app = models.get_app(app_id)
    if app is None:
        win.refresh_apps()
        return
    dlg = Adw.PreferencesDialog(title=app.name)
    page = Adw.PreferencesPage()
    dlg.add(page)
    def say(msg: str) -> None:
        dlg.add_toast(Adw.Toast(title=GLib.markup_escape_text(str(msg)), timeout=5))

    def save(**changes: Any) -> None:
        def ok(new: object) -> None:
            if "name" in changes:
                win.refresh_apps()
            say(tr("cfg.saved"))
        _bg(lambda: runtime.update_app(app_id, **changes), ok, lambda e: say(tr("cfg.save_failed", error=e)))

    page.add(_launch_group(app, save, say))
    page.add(_tools_group(win, dlg, app, say))
    page.add(_tricks_group(app, say))
    dlg.present(win)


def _launch_group(app: models.App, save: Callable[..., None], say: Callable[[str], None]) -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup(title=tr("cfg.launch.title"))

    name = Adw.EntryRow(title=tr("cfg.name"), text=app.name, show_apply_button=True)
    name.connect("apply", lambda r: save(name=r.get_text().strip()) if r.get_text().strip() else None)
    group.add(name)

    runner = Adw.ComboRow(title=tr("cfg.runner"), subtitle=tr("cfg.runner.sub"),
                          model=Gtk.StringList.new([tr("cfg.runner.auto"), "Proton (GE)", "Wine"]))
    runner.set_selected(RUNNERS.index(app.runner) if app.runner in RUNNERS else 0)
    runner.connect("notify::selected", lambda r, _p: save(runner=RUNNERS[r.get_selected()]))
    group.add(runner)

    args = Adw.EntryRow(title=tr("cfg.args"), text=shlex.join(app.args), show_apply_button=True)

    def apply_args(r: Adw.EntryRow) -> None:
        try:
            save(args=shlex.split(r.get_text()))
        except ValueError as e:
            say(tr("cfg.args_invalid", error=e))
    args.connect("apply", apply_args)
    group.add(args)

    for key, title, available in (("gamemode", "GameMode", has_gamemode()),
                                  ("mangohud", "MangoHud", has_mangohud())):
        row = Adw.SwitchRow(title=title, subtitle=tr(f"cfg.{key}.sub" if available else f"cfg.{key}.missing"),
                            active=bool(getattr(app, key)), sensitive=available or bool(getattr(app, key)))
        row.connect("notify::active", lambda r, _p, k=key: save(**{k: r.get_active()}))
        group.add(row)
    return group


def _tools_group(win: Any, dlg: Adw.PreferencesDialog, app: models.App,
                 say: Callable[[str], None]) -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup(title=tr("cfg.tools.title"), description=tr("cfg.tools.desc"))

    def tool(name: str) -> None:
        _bg(lambda: runtime.run_tool(app, name), lambda _p: say(tr("cfg.tool_started")),
            lambda e: say(tr("cfg.tool_failed", error=e)))

    for name in TOOL_ROWS:
        group.add(_button_row(tr(f"cfg.tool.{name}"), tr(f"cfg.tool.{name}.sub"), tr("cfg.open"),
                              lambda n=name: tool(n)))

    def pick_exe() -> None:
        flt = Gtk.FileFilter(name=tr("filechooser.filter"))
        for s in ("exe", "msi", "bat"):
            flt.add_suffix(s)
            flt.add_suffix(s.upper())
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        fd = Gtk.FileDialog(title=tr("cfg.run_other"), filters=filters, default_filter=flt)

        def chosen(d: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return
            if f and f.get_path():
                path = f.get_path()
                _bg(lambda: runtime.run_in_prefix(app, path),
                    lambda proc: (say(tr("toast.starting", name=Path(path).name)), win.watch(proc, Path(path))),
                    lambda e: say(tr("toast.run_failed") + f": {e}"))
        fd.open(win, None, chosen)

    group.add(_button_row(tr("cfg.run_other"), tr("cfg.run_other.sub"), tr("cfg.choose"), pick_exe))

    def open_log() -> None:
        log_path = runtime.latest_app_log(app)
        if log_path is None:
            say(tr("cfg.no_log"))
        else:
            win._open_location(log_path)
    group.add(_button_row(tr("btn.open_log"), tr("cfg.log.sub"), tr("cfg.open"), open_log))
    group.add(_button_row(tr("menu.open_prefix"), app.prefix, tr("cfg.open"),
                          lambda: win.open_prefix(app.id)))
    return group


def _tricks_group(app: models.App, say: Callable[[str], None]) -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup(title=tr("cfg.tricks.title"), description=tr("cfg.tricks.desc"))
    entry = Adw.EntryRow(title=tr("cfg.tricks.entry"), show_apply_button=True)
    spinner = Gtk.Spinner(valign=Gtk.Align.CENTER, visible=False)
    entry.add_suffix(spinner)

    def busy(on: bool) -> None:
        entry.set_sensitive(not on)
        spinner.set_visible(on)
        spinner.set_spinning(on)

    def finished(failed: object) -> None:
        busy(False)
        if failed:
            say(tr("cfg.tricks.failed", verbs=" ".join(failed)))  # type: ignore[arg-type]
        else:
            entry.set_text("")
            say(tr("cfg.tricks.done"))

    def apply(r: Adw.EntryRow) -> None:
        verbs = r.get_text().split()
        if not verbs:
            return
        busy(True)
        say(tr("cfg.tricks.running", verbs=" ".join(verbs)))
        _bg(lambda: runtime.install_verbs(app, verbs), finished,
            lambda e: (busy(False), say(tr("cfg.tricks.failed", verbs=str(e)))))
    entry.connect("apply", apply)
    group.add(entry)
    return group


# --------------------------------------------------------------------------- storage (setup tab)

class StorageGroup:
    """Unused prefixes: portable games get 'Add to menu', leftovers get 'Delete'."""

    def __init__(self, win: Any):
        self.win = win
        self.group = Adw.PreferencesGroup(title=tr("store.title"), description=tr("store.desc"))
        self.fonts = Adw.SwitchRow(title=tr("store.fonts"), subtitle=tr("store.fonts.sub"))
        self.fonts.set_active(runtime._base_enabled())
        self.fonts.connect("notify::active", self._fonts_toggled)
        self.group.add(self.fonts)
        self.rows: list[Gtk.Widget] = []

    def _fonts_toggled(self, row: Adw.SwitchRow, _p: object) -> None:
        if not runtime._mod("updater").set_core_fonts(row.get_active()):
            self.win.toast(tr("toast.upd_auto_failed"))

    def refresh(self) -> None:
        _bg(runtime.unused_prefixes, self._fill, lambda e: self.win.toast(tr("toast.status_failed")))

    def _fill(self, unused: object) -> None:
        for r in self.rows:
            self.group.remove(r)
        self.rows = []
        items = list(unused)  # type: ignore[call-overload]
        if not items:
            self._add(Adw.ActionRow(title=tr("store.none")))
            return
        for u in items:
            if u.removable:
                title = u.source.stem if u.source else u.path.name
                sub = tr("store.leftover", size=human_size(u.size))
                row = _button_row(title, sub, tr("btn.remove"), lambda u=u: self._confirm_delete(u))
                row.get_activatable_widget().add_css_class("destructive-action")
            else:
                sub = tr("store.portable", size=human_size(u.size), path=str(u.source))
                row = _button_row(u.source.stem, sub, tr("btn.add_to_menu"), lambda u=u: self._add_app(u))
            self._add(row)

    def _add(self, row: Gtk.Widget) -> None:
        self.group.add(row)
        self.rows.append(row)

    def _add_app(self, u: runtime.UnusedPrefix) -> None:
        def done(app: object) -> None:
            self.win.refresh_apps()
            self.win.toast(tr("toast.added", name=app.name))  # type: ignore[attr-defined]
            self.refresh()
        _bg(lambda: runtime.add_portable(u.source), done, lambda e: self.win.toast(f"{tr('toast.add_failed')}: {e}"))

    def _confirm_delete(self, u: runtime.UnusedPrefix) -> None:
        dlg = Adw.AlertDialog(heading=tr("store.delete.heading", name=u.path.name),
                              body=tr("store.delete.body", size=human_size(u.size)))
        dlg.add_response("cancel", tr("btn.cancel"))
        dlg.add_response("remove", tr("btn.remove"))
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def resp(_d: Adw.AlertDialog, r: str) -> None:
            if r != "remove":
                return
            _bg(lambda: runtime.delete_prefix(u.path),
                lambda _r: (self.win.toast(tr("store.deleted", size=human_size(u.size))), self.refresh()),
                lambda e: self.win.toast(f"{tr('toast.remove_failed')}: {e}"))
        dlg.connect("response", resp)
        dlg.present(self.win)
