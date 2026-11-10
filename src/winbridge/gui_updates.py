"""Setup-tab 'Updates' group and the weekly background check for the GTK window.

Kept out of gui.py so the window code only needs a few hook lines. `win` is the MainWindow:
it provides .toast(), .busy and .wiz_running.
"""
from __future__ import annotations

import threading
import time
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from . import updater  # noqa: E402
from .i18n import tr  # noqa: E402

AUTO_CHECK_DELAY_SECONDS = 5


def _when(ts: float) -> str:
    if ts <= 0:
        return tr("upd.never")
    return tr("upd.last", when=time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)))


def names(comps: list[updater.ComponentResult]) -> str:
    return ", ".join(tr(f"upd.comp.{c.name}") for c in comps)


def summary_toast(res: updater.UpdateResult) -> str:
    """One toast line for a finished check."""
    if res.failed:
        return tr("toast.upd_failed", names=names(res.failed))
    if res.offline:
        return tr("toast.upd_offline")
    if res.updated:
        return tr("toast.upd_done", names=names(res.updated))
    return tr("toast.upd_current")


def build_group(win: Any) -> Adw.PreferencesGroup:
    """'Updates' group: check button with progress text, auto-update switch, system-components note."""
    group = Adw.PreferencesGroup(title=tr("upd.title"), description=tr("upd.desc"))

    row = Adw.ActionRow(title=tr("upd.check.title"), subtitle=_when(updater.last_check()))
    spinner = Gtk.Spinner(visible=False, valign=Gtk.Align.CENTER)
    btn = Gtk.Button(label=tr("upd.check.btn"), valign=Gtk.Align.CENTER)
    row.add_suffix(spinner)
    row.add_suffix(btn)
    group.add(row)

    def set_running(on: bool) -> None:
        win.busy = on
        btn.set_sensitive(not on)
        spinner.set_visible(on)
        spinner.set_spinning(on)

    def finished(res: updater.UpdateResult) -> None:
        set_running(False)
        row.set_subtitle(_when(updater.last_check()))
        win.toast(summary_toast(res))

    def click(*_a: object) -> None:
        if win.busy or getattr(win, "wiz_running", False):
            return
        set_running(True)
        win.toast(tr("toast.upd_checking"))

        def run() -> None:
            res = updater.check_now(progress=lambda m: GLib.idle_add(row.set_subtitle, str(m)))
            if not res.failed:
                updater.record_manual_check()
            GLib.idle_add(finished, res)
        threading.Thread(target=run, daemon=True).start()

    btn.connect("clicked", click)

    auto = Adw.SwitchRow(title=tr("upd.auto.title"), subtitle=tr("upd.auto.subtitle"))
    auto.set_active(updater.auto_update_enabled())

    def toggled(r: Adw.SwitchRow, _p: object) -> None:
        if not updater.set_auto_update(r.get_active()):
            win.toast(tr("toast.upd_auto_failed"))
    auto.connect("notify::active", toggled)
    group.add(auto)

    group.add(Adw.ActionRow(title=tr("upd.system.title"), subtitle=tr("upd.system.subtitle")))
    return group


def start_background_check(win: Any) -> None:
    """Weekly check in a daemon thread a few seconds after the window is shown (once per window)."""
    if getattr(win, "_auto_update_started", False):
        return
    win._auto_update_started = True

    def run() -> None:
        if getattr(win, "wiz_running", False) or getattr(win, "busy", False):
            return
        res = updater.maybe_auto_update()
        if res is not None and res.updated:
            GLib.idle_add(win.toast, tr("toast.upd_done", names=names(res.updated)))

    def kick() -> bool:
        threading.Thread(target=run, daemon=True).start()
        return False
    GLib.timeout_add_seconds(AUTO_CHECK_DELAY_SECONDS, kick)
