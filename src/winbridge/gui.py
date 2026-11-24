"""GTK4 + libadwaita front-end. Blocking work runs in daemon threads; UI updates via GLib.idle_add.

Window layout: a root Gtk.Stack with three pages.
  checking -> spinner while firstrun.plan() runs (package queries are slow)
  wizard   -> first-run setup (welcome, progress, done, failed), only when something is missing
  main     -> app grid + setup/health page
Open/launch requests that arrive before "main" is usable are queued and run afterwards.
"""
from __future__ import annotations

import importlib
import sys
import threading
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import models  # noqa: E402
from .i18n import tr  # noqa: E402

APP_ID = "io.github.winbridge"
EXE_SUFFIXES = {".exe", ".msi", ".bat", ".reg"}


def _mod(name: str):
    """Lazy import so a missing sibling module only breaks its own feature."""
    return importlib.import_module(f"winbridge.{name}")


def looks_like_installer(path: str | Path) -> bool:
    # Same rule as `winbridge open`, so GUI and double-click behave alike.
    return _mod("runtime").looks_like_installer(path)


def is_windows_program(path: str | Path) -> bool:
    return Path(path).suffix.lower() in EXE_SUFFIXES


def can_show() -> bool:
    """True when GTK can open a display here (used by the CLI before handing over)."""
    try:
        return bool(Gtk.init_check())
    except Exception:
        return False


def _status_page(icon: str, title: str, desc: str = "") -> Adw.StatusPage:
    page = Adw.StatusPage(icon_name=icon, title=title)
    if desc:
        page.set_description(GLib.markup_escape_text(desc))
    return page


def _pill(label: str, suggested: bool = False) -> Gtk.Button:
    btn = Gtk.Button(label=label, halign=Gtk.Align.CENTER)
    btn.add_css_class("pill")
    if suggested:
        btn.add_css_class("suggested-action")
    return btn


def choose_app(parent: Gtk.Widget, apps: list[models.App], heading: str, body: str,
               on_chosen: Callable[[models.App], None], accept_label: str | None = None) -> Adw.AlertDialog:
    """Ask which registered app to use; the accept button doubles as confirmation.
    on_chosen runs only when the user accepts (never on cancel/close)."""
    dlg = Adw.AlertDialog(heading=heading, body=body)
    box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    box.add_css_class("boxed-list")
    group: Gtk.CheckButton | None = None
    checks: list[tuple[Gtk.CheckButton, models.App]] = []
    for app in apps:
        check = Gtk.CheckButton(group=group, valign=Gtk.Align.CENTER)
        group = group or check
        row = Adw.ActionRow(title=GLib.markup_escape_text(app.name), activatable_widget=check)
        row.add_prefix(check)
        box.append(row)
        checks.append((check, app))
    if checks:
        checks[0][0].set_active(True)
    dlg.set_extra_child(Gtk.ScrolledWindow(child=box, propagate_natural_height=True, max_content_height=320))
    dlg.add_response("cancel", tr("btn.cancel"))
    dlg.add_response("accept", accept_label or tr("btn.import"))
    dlg.set_response_appearance("accept", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("cancel")
    dlg.set_close_response("cancel")

    def resp(_d, r):
        if r != "accept":
            return
        chosen = next((a for c, a in checks if c.get_active()), None)
        if chosen is not None:
            on_chosen(chosen)
    dlg.connect("response", resp)
    dlg.present(parent)
    return dlg


def _with_header(content: Gtk.Widget, title_widget: Gtk.Widget | None = None) -> Adw.ToolbarView:
    header = Adw.HeaderBar()
    header.set_title_widget(title_widget or Adw.WindowTitle(title=tr("app.title")))
    view = Adw.ToolbarView(content=content)
    view.add_top_bar(header)
    view.header = header  # type: ignore[attr-defined]
    return view


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title=tr("app.title"), default_width=860, default_height=640)
        self.busy = False
        self.ready = False
        self.pending: list[tuple[str, str]] = []
        self.toasts = Adw.ToastOverlay()
        self.root = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.root.add_named(self._build_checking(), "checking")
        self.root.add_named(self._build_wizard(), "wizard")
        self.root.add_named(self._build_main(), "main")
        self.toasts.set_child(self.root)
        self.set_content(self.toasts)
        self._install_actions()
        self._install_drop_target()
        self.refresh_apps()
        self.check_first_run()
        self.adopt_in_background()

    # ---- helpers ----
    def toast(self, msg: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(msg), timeout=5))

    def work(self, fn: Callable[[], object], done: Callable[[object], None] | None = None,
             err_prefix: str = "Error", on_error: Callable[[], None] | None = None) -> None:
        def run():
            try:
                res = fn()
            except Exception as e:  # surface everything as a toast
                GLib.idle_add(self.toast, f"{err_prefix}: {e}")
                if on_error:
                    GLib.idle_add(on_error)
                return
            if done:
                GLib.idle_add(done, res)
        threading.Thread(target=run, daemon=True).start()

    def _open_location(self, path: Path) -> None:
        gfile = Gio.File.new_for_path(str(path))

        def finished(launcher, res):
            try:
                launcher.launch_finish(res)
            except GLib.Error:
                self.toast(tr("toast.open_failed"))
        if hasattr(Gtk, "FileLauncher"):
            Gtk.FileLauncher.new(gfile).launch(self, None, finished)
            return
        try:
            Gio.AppInfo.launch_default_for_uri(gfile.get_uri(), None)
        except GLib.Error:
            self.toast(tr("toast.open_failed"))

    # ---- first-run wizard ----
    def _build_checking(self) -> Gtk.Widget:
        page = _status_page("system-search-symbolic", tr("wiz.checking"))
        page.set_child(Gtk.Spinner(spinning=True, width_request=32, height_request=32,
                                   halign=Gtk.Align.CENTER))
        return _with_header(page)

    def _build_wizard(self) -> Gtk.Widget:
        self.wiz = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.wiz_log = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                    wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=6, bottom_margin=6,
                                    left_margin=6, right_margin=6)

        def details() -> Gtk.Expander:
            view = Gtk.TextView(buffer=self.wiz_log.get_buffer(), editable=False, monospace=True,
                                cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
            sw = Gtk.ScrolledWindow(child=view, min_content_height=160)
            sw.add_css_class("card")
            return Gtk.Expander(label=tr("wiz.details"), child=sw)

        # welcome
        self.wiz_welcome = _status_page("system-software-install-symbolic", tr("wiz.welcome.title"))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        setup_btn = _pill(tr("wiz.btn.setup"), suggested=True)
        setup_btn.connect("clicked", lambda *_: self.start_setup(self.wiz_steps))
        later_btn = _pill(tr("wiz.btn.later"))
        later_btn.add_css_class("flat")
        later_btn.connect("clicked", lambda *_: self.skip_wizard())
        box.append(setup_btn)
        box.append(later_btn)
        self.wiz_welcome.set_child(box)
        self.wiz.add_named(self.wiz_welcome, "welcome")

        # progress
        prog = _status_page("folder-download-symbolic", tr("wiz.progress.title"), tr("wiz.progress.desc"))
        pbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, width_request=420,
                       halign=Gtk.Align.CENTER)
        self.wiz_step_label = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.wiz_step_label.add_css_class("title-4")
        self.wiz_bar = Gtk.ProgressBar()
        self.wiz_detail = Gtk.Label(ellipsize=3, max_width_chars=60)
        self.wiz_detail.add_css_class("dim-label")
        self.wiz_detail.add_css_class("caption")
        sw = Gtk.ScrolledWindow(child=self.wiz_log, min_content_height=160)
        sw.add_css_class("card")
        for w in (self.wiz_step_label, self.wiz_bar, self.wiz_detail,
                  Gtk.Expander(label=tr("wiz.details"), child=sw)):
            pbox.append(w)
        prog.set_child(pbox)
        self.wiz.add_named(prog, "progress")

        # done
        self.wiz_done = _status_page("object-select-symbolic", tr("wiz.done.title"), tr("wiz.done.desc"))
        dbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        open_btn = _pill(tr("wiz.btn.open_exe"), suggested=True)
        open_btn.connect("clicked", lambda *_: (self.show_main(), self.choose_file()))
        apps_btn = _pill(tr("wiz.btn.apps"))
        apps_btn.add_css_class("flat")
        apps_btn.connect("clicked", lambda *_: self.show_main())
        dbox.append(open_btn)
        dbox.append(apps_btn)
        self.wiz_done.set_child(dbox)
        self.wiz.add_named(self.wiz_done, "done")

        # failed
        self.wiz_failed = _status_page("dialog-warning-symbolic", tr("wiz.failed.title"))
        fbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, width_request=420,
                       halign=Gtk.Align.CENTER)
        retry = _pill(tr("wiz.btn.retry"), suggested=True)
        retry.connect("clicked", lambda *_: self.retry_setup())
        cont = _pill(tr("wiz.btn.continue"))
        cont.add_css_class("flat")
        cont.connect("clicked", lambda *_: self.skip_wizard())
        for w in (retry, cont, details()):
            fbox.append(w)
        self.wiz_failed.set_child(fbox)
        self.wiz.add_named(self.wiz_failed, "failed")

        self.wiz_steps: list[str] = []
        self.wiz_index = 0
        self.wiz_pulsing = False
        self.wiz_running = False
        return _with_header(self.wiz)

    def check_first_run(self) -> None:
        self.root.set_visible_child_name("checking")

        def probe():
            fr = _mod("firstrun")
            # The file association is only offered once: a user may switch it off on purpose.
            return fr.plan(include_mime=not fr.wizard_done())

        def done(steps):
            if steps:
                self.show_wizard(steps)
            else:
                self.show_main()
        self.work(probe, done, tr("toast.status_failed"), on_error=self.show_main)

    def show_wizard(self, steps: list[str]) -> None:
        self.ready = False
        self.wiz_steps = list(steps)
        lines = [tr("wiz.welcome.intro"), ""] + [f"•  {tr('wiz.plan.' + s)}" for s in steps]
        self.wiz_welcome.set_description(GLib.markup_escape_text("\n".join(lines)))
        self.wiz.set_visible_child_name("welcome")
        self.root.set_visible_child_name("wizard")

    def skip_wizard(self) -> None:
        fr = _mod("firstrun")
        fr.mark_wizard_done()
        if self.wiz_steps:
            fr.mark_failed()  # double-clicks run without asking again for a day
        self.show_main()

    def retry_setup(self) -> None:
        self.wiz_step_label.set_label(tr("wiz.checking"))
        self.wiz.set_visible_child_name("progress")

        def done(steps):
            if steps:
                self.start_setup(steps)
            else:
                self._wizard_finished(_mod("firstrun").SetupResult())
        self.work(lambda: _mod("firstrun").plan(), done, tr("toast.status_failed"),
                  on_error=lambda: self.wiz.set_visible_child_name("failed"))

    def _wiz_log_line(self, line: str) -> None:
        buf = self.wiz_log.get_buffer()
        buf.insert(buf.get_end_iter(), line.rstrip("\n") + "\n")
        mark = buf.create_mark(None, buf.get_end_iter(), False)
        self.wiz_log.scroll_to_mark(mark, 0, False, 0, 0)
        buf.delete_mark(mark)

    def _wiz_on_step(self, index: int, key: str) -> None:
        total = max(len(self.wiz_steps), 1)
        self.wiz_index = index
        self.wiz_step_label.set_label(tr("wiz.step_count", n=index + 1, total=total,
                                         label=tr(f"wiz.step.{key}")))
        self.wiz_bar.set_fraction(index / total)
        self.wiz_detail.set_label("")
        self.wiz_pulsing = True

    def _wiz_on_line(self, line: str) -> None:
        line = str(line)
        self._wiz_log_line(line)
        if line.strip():
            self.wiz_detail.set_label(line.strip())
        pct = _mod("firstrun").percent(line)
        if pct is not None:
            total = max(len(self.wiz_steps), 1)
            self.wiz_pulsing = False
            self.wiz_bar.set_fraction(min((self.wiz_index + pct) / total, 1.0))

    def _wiz_tick(self) -> bool:
        if not self.wiz_running:
            return False
        if self.wiz_pulsing:
            self.wiz_bar.pulse()
        return True

    def start_setup(self, steps: list[str]) -> None:
        if self.wiz_running or self.busy:
            return
        self.wiz_steps = list(steps)
        self.wiz_running = True
        self.wiz_pulsing = True
        self.wiz_bar.set_fraction(0)
        self.wiz.set_visible_child_name("progress")
        GLib.timeout_add(150, self._wiz_tick)

        def run():
            fr = _mod("firstrun")
            try:
                res = fr.run_steps(self.wiz_steps,
                                   on_step=lambda i, k: GLib.idle_add(self._wiz_on_step, i, k),
                                   on_line=lambda m: GLib.idle_add(self._wiz_on_line, str(m)))
            except Exception as e:
                GLib.idle_add(self._wiz_on_line, f"error: {e}")
                res = fr.SetupResult(failed=list(self.wiz_steps))
            GLib.idle_add(self._wizard_finished, res)
        threading.Thread(target=run, daemon=True).start()

    def _wizard_finished(self, res: Any) -> None:
        self.wiz_running = False
        self.wiz_bar.set_fraction(1.0)
        if res.ok:
            names = [Path(v).name for kind, v in self.pending if kind == "open"]
            names += [getattr(models.get_app(v), "name", v) for kind, v in self.pending if kind == "launch"]
            desc = tr("wiz.done.desc_pending", name=", ".join(names)) if names else tr("wiz.done.desc")
            self.wiz_done.set_description(GLib.markup_escape_text(desc))
            self.wiz.set_visible_child_name("done")
            self._set_ready()
        else:
            steps = ", ".join(tr(f"wiz.step.{s}") for s in res.failed)
            self.wiz_failed.set_description(GLib.markup_escape_text(tr("wiz.failed.desc", steps=steps)))
            self.wiz.set_visible_child_name("failed")
        self.refresh_status()

    def _set_ready(self) -> None:
        self.ready = True
        pending, self.pending = self.pending, []
        for kind, value in pending:
            if kind == "open":
                self.open_path(value)
            else:
                self.launch(value)

    def show_main(self) -> None:
        self.root.set_visible_child_name("main")
        self.refresh_status()
        self._set_ready()

    # ---- requests (may arrive before setup is done) ----
    def request_open(self, path: str) -> None:
        if self.ready:
            self.open_path(path)
            return
        self.pending.append(("open", path))
        if self.root.get_visible_child_name() == "wizard":
            self.toast(tr("toast.queued", name=Path(path).name))

    def request_launch(self, app_id: str) -> None:
        if self.ready:
            self.launch(app_id)
        else:
            self.pending.append(("launch", app_id))

    # ---- main page ----
    def _build_main(self) -> Gtk.Widget:
        self.stack = Adw.ViewStack()
        self.stack.add_titled_with_icon(self._build_apps(), "apps", tr("tab.apps"), "view-grid-symbolic")
        self.stack.add_titled_with_icon(self._build_setup(), "setup", tr("tab.setup"),
                                        "preferences-system-symbolic")
        view = _with_header(self.stack, Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        open_btn = Gtk.Button(label=tr("btn.open_exe"), icon_name="document-open-symbolic")
        open_btn.set_tooltip_text(tr("tip.open_exe"))
        open_btn.connect("clicked", lambda *_: self.choose_file())
        view.header.pack_start(open_btn)
        return view

    def _install_actions(self) -> None:
        for name, cb in (("open-prefix", self.open_prefix), ("kill-app", self.kill_app),
                         ("remove-app", self.remove_app), ("launch-app", self.launch),
                         ("app-settings", lambda app_id: _mod("gui_app").present_settings(self, app_id))):
            act = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            act.connect("activate", lambda _a, v, cb=cb: cb(v.get_string()))
            self.add_action(act)

    def _install_drop_target(self) -> None:
        target = Gtk.DropTarget.new(Gdk.FileList.__gtype__, Gdk.DragAction.COPY)
        target.connect("drop", self._on_drop)
        self.add_controller(target)

    def _on_drop(self, _target, value, _x, _y) -> bool:
        files = value.get_files() if hasattr(value, "get_files") else [value]
        accepted = False
        for f in files:
            path = f.get_path() if f else None
            if not path:
                continue
            if is_windows_program(path) and Path(path).is_file():
                self.request_open(path)
                accepted = True
            else:
                self.toast(tr("toast.not_windows", name=Path(path).name))
        return accepted

    # ---- apps page ----
    def _build_apps(self) -> Gtk.Widget:
        self.apps_stack = Gtk.Stack()
        empty = _status_page("application-x-executable-symbolic", tr("apps.empty.title"), tr("apps.empty.desc"))
        btn = _pill(tr("apps.empty.button"), suggested=True)
        btn.connect("clicked", lambda *_: self.choose_file())
        empty.set_child(btn)
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                max_children_per_line=8, min_children_per_line=2,
                                row_spacing=12, column_spacing=12, margin_top=18,
                                margin_bottom=18, margin_start=18, margin_end=18,
                                valign=Gtk.Align.START)
        self.flow.connect("child-activated", lambda _f, ch: self.launch(ch.app_id))
        self.apps_stack.add_named(empty, "empty")
        self.apps_stack.add_named(Gtk.ScrolledWindow(child=self.flow), "grid")
        return self.apps_stack

    def refresh_apps(self) -> None:
        while (c := self.flow.get_first_child()):
            self.flow.remove(c)
        apps = models.load_apps()
        for app in sorted(apps.values(), key=lambda a: a.name.lower()):
            self.flow.append(self._app_tile(app))
        self.apps_stack.set_visible_child_name("grid" if apps else "empty")

    @staticmethod
    def _app_menu(app_id: str) -> Gio.Menu:
        menu = Gio.Menu()
        target = GLib.Variant.new_string(app_id)
        for label, action in (("menu.settings", "win.app-settings"), ("menu.open_prefix", "win.open-prefix"),
                              ("menu.kill", "win.kill-app"), ("menu.remove", "win.remove-app")):
            item = Gio.MenuItem.new(tr(label), None)
            item.set_action_and_target_value(action, target)
            menu.append_item(item)
        return menu

    def _app_tile(self, app: models.App) -> Gtk.FlowBoxChild:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, width_request=120)
        if app.icon and Path(app.icon).is_file():
            img = Gtk.Image.new_from_file(app.icon)
        else:
            img = Gtk.Image.new_from_icon_name("application-x-executable")
        img.set_pixel_size(64)
        label = Gtk.Label(label=app.name, wrap=True, max_width_chars=14,
                          ellipsize=3, lines=2, justify=Gtk.Justification.CENTER)
        # A MenuButton owns its popover, so tiles can be destroyed on refresh without leaks.
        menu_btn = Gtk.MenuButton(icon_name="view-more-symbolic", halign=Gtk.Align.CENTER,
                                  tooltip_text=tr("tip.app_menu"), menu_model=self._app_menu(app.id))
        menu_btn.add_css_class("flat")
        for w in (img, label, menu_btn):
            box.append(w)
        child = Gtk.FlowBoxChild(child=box)
        child.app_id = app.id
        right = Gtk.GestureClick(button=3)
        right.connect("pressed", lambda *_: menu_btn.popup())
        child.add_controller(right)
        return child

    def _app(self, app_id: str) -> models.App | None:
        app = models.get_app(app_id)
        if app is None:
            self.refresh_apps()
        return app

    def launch(self, app_id: str) -> None:
        app = self._app(app_id)
        if app is None:
            return

        def started(proc):
            self.toast(tr("toast.starting", name=app.name))
            self.watch(proc, Path(app.exe))
        self.work(lambda: _mod("runtime").launch_app(app_id), started, tr("toast.launch_failed"))

    def open_prefix(self, app_id: str) -> None:
        app = self._app(app_id)
        if app is None:
            return
        prefix = Path(app.prefix)
        if not prefix.is_dir():
            self.toast(tr("toast.no_prefix", name=app.name))
            return
        self._open_location(prefix)

    def kill_app(self, app_id: str) -> None:
        app = self._app(app_id)
        if app is None:
            return
        self.work(lambda: _mod("runtime").kill_prefix(app),
                  lambda _r: self.toast(tr("toast.killed", name=app.name)), tr("toast.kill_failed"))

    def remove_app(self, app_id: str) -> None:
        app = self._app(app_id)
        if app is not None:
            self.confirm_remove(app)

    def confirm_remove(self, app: models.App) -> None:
        dlg = Adw.AlertDialog(heading=tr("remove.heading", name=app.name), body=tr("remove.body"))
        dlg.add_response("cancel", tr("btn.cancel"))
        dlg.add_response("remove", tr("btn.remove"))
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def resp(_d, r):
            if r != "remove":
                return

            def done(_r):
                self.toast(tr("toast.removed", name=app.name))
                self.refresh_apps()
            self.work(lambda: _mod("runtime").delete_app(app.id), done, tr("toast.remove_failed"))
        dlg.connect("response", resp)
        dlg.present(self)

    # ---- failure explanations ----
    def watch(self, proc: Any, exe: Path) -> None:
        """Explain a quick crash. The GUI process outlives the wait anyway, so a daemon thread is fine."""
        def run():
            try:
                diag = _mod("diagnose").explain_exit(proc, exe)
            except Exception:
                return
            if diag is not None:
                GLib.idle_add(self.show_diagnosis, diag, getattr(proc, "log_path", None))
        threading.Thread(target=run, daemon=True).start()

    def show_diagnosis(self, diag: Any, log_path: Path | None = None) -> None:
        dlg = Adw.AlertDialog(heading=diag.title, body=f"{diag.explanation}\n\n{diag.suggestion}")
        dlg.add_response("close", tr("btn.close"))
        if log_path and Path(log_path).is_file():
            dlg.add_response("log", tr("btn.open_log"))
        dlg.set_default_response("close")
        dlg.set_close_response("close")
        dlg.connect("response", lambda _d, r: self._open_location(Path(log_path)) if r == "log" else None)
        dlg.present(self)

    # ---- open/install ----
    def choose_file(self) -> None:
        flt = Gtk.FileFilter(name=tr("filechooser.filter"))
        for s in ("exe", "msi", "bat"):
            flt.add_suffix(s)
            flt.add_suffix(s.upper())
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dlg = Gtk.FileDialog(title=tr("filechooser.title"), filters=filters, default_filter=flt)

        def done(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return  # dismissed
            if f and f.get_path():
                self.request_open(f.get_path())
        dlg.open(self, None, done)

    def open_path(self, path: str) -> None:
        name = Path(path).name
        if Path(path).suffix.lower() == ".reg":
            self.import_reg(path)
        elif looks_like_installer(path):
            self.toast(tr("toast.installing", name=name))

            def done(apps):
                self.refresh_apps()
                if apps:
                    self.toast(tr("toast.installed", names=", ".join(a.name for a in apps)))
                    return
                diag = _mod("diagnose").explain_install(path)
                if diag is not None:
                    self.show_diagnosis(diag, _mod("diagnose").latest_log(f"install-{Path(path).stem}"))
                else:
                    self.toast(tr("toast.install_nothing"))
            self.work(lambda: _mod("adopt").install_or_adopt(path), done, tr("toast.install_failed"))
        else:
            def started(proc):
                self.toast(tr("toast.starting", name=name))
                self.watch(proc, Path(path))
                self.offer_add(path)
            self.work(lambda: _mod("runtime").run_exe(path), started, tr("toast.run_failed"))

    def offer_add(self, path: str) -> None:
        """A program run without installing (game folder, portable tool): offer a menu entry."""
        rt = _mod("runtime")
        exe = Path(path)
        if rt._find_registered(exe) is not None or rt.containing_prefix(exe) is not None:
            return
        toast = Adw.Toast(title=GLib.markup_escape_text(tr("toast.offer_add", name=exe.stem)),
                          button_label=tr("btn.add_to_menu"), timeout=10)

        def add(*_a):
            def done(app):
                self.refresh_apps()
                self.toast(tr("toast.added", name=app.name))
            self.work(lambda: rt.add_portable(exe), done, tr("toast.add_failed"))
        toast.connect("button-clicked", add)
        self.toasts.add_toast(toast)

    # ---- .reg import / adopting installed programs ----
    def import_reg(self, path: str) -> None:
        """Ask which app's prefix gets the .reg (and confirm); never creates a prefix."""
        reg = _mod("regfile")
        name = Path(path).name
        if not reg.is_reg_file(path):
            self.toast(tr("reg.invalid", file=name))
            return
        apps = reg.registered_apps()
        if not apps:
            self.toast(tr("reg.no_apps", file=name))
            return

        def chosen(app: models.App) -> None:
            def done(rc):
                self.toast(tr("reg.done", file=name, name=app.name) if rc == 0 else tr("reg.failed", file=name))
            self.work(lambda: reg.import_reg(path, app=app), done, tr("reg.failed", file=name))
        choose_app(self, apps, tr("reg.choose.heading", file=name), tr("reg.choose.body"), chosen)

    def adopt_in_background(self) -> None:
        def done(apps):
            if apps:
                self.refresh_apps()
                self.toast(tr("toast.adopted", names=", ".join(a.name for a in apps)))
        self.work(lambda: _mod("adopt").adopt_all(), done, tr("toast.status_failed"))

    # ---- setup page ----
    def _build_setup(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        self.dep_group = Adw.PreferencesGroup(title=tr("status.title"), description=tr("status.desc"))
        self.dep_rows: list[Gtk.Widget] = []
        page.add(self.dep_group)

        fix = Adw.PreferencesGroup(title=tr("install.title"))
        self.fix_btn = Gtk.Button(label=tr("fix.title"), valign=Gtk.Align.CENTER)
        self.fix_btn.add_css_class("suggested-action")
        self.fix_btn.connect("clicked", lambda *_: self.fix_everything())
        row = Adw.ActionRow(title=tr("fix.title"), subtitle=tr("fix.subtitle"))
        row.add_suffix(self.fix_btn)
        fix.add(row)
        self.progress = Gtk.ProgressBar(visible=False, margin_top=6)
        fix.add(self.progress)
        self.log = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=6, bottom_margin=6,
                                left_margin=6, right_margin=6)
        sw = Gtk.ScrolledWindow(child=self.log, min_content_height=160, margin_top=6)
        sw.add_css_class("card")
        fix.add(sw)
        page.add(fix)

        assoc = Adw.PreferencesGroup(title=tr("integration.title"))
        self.assoc_row = Adw.SwitchRow(title=tr("assoc.title"), subtitle=tr("assoc.subtitle"))
        self._assoc_guard = False
        self.assoc_row.connect("notify::active", self._on_assoc)
        assoc.add(self.assoc_row)
        page.add(assoc)
        page.add(_mod("gui_updates").build_group(self))
        self.storage = _mod("gui_app").StorageGroup(self)
        page.add(self.storage.group)
        self._sync_assoc()
        return page

    def _sync_assoc(self) -> None:
        try:
            self._assoc_guard = True
            self.assoc_row.set_active(_mod("integration").mime_handler_installed())
        except Exception:
            self.assoc_row.set_sensitive(False)
        finally:
            self._assoc_guard = False

    def refresh_status(self) -> None:
        self._sync_assoc()
        self.storage.refresh()

        def done(deps):
            for r in self.dep_rows:
                self.dep_group.remove(r)
            self.dep_rows = []
            for d in deps:
                row = Adw.ActionRow(title=d.name,
                                    subtitle=d.detail or (tr("dep.ok") if d.ok else tr("dep.missing")))
                optional = not getattr(d, "required", True)
                icon = "object-select-symbolic" if d.ok else (
                    "dialog-information-symbolic" if optional else "dialog-warning-symbolic")
                row.add_prefix(Gtk.Image.new_from_icon_name(icon))
                self.dep_group.add(row)
                self.dep_rows.append(row)
        self.work(lambda: _mod("installer").check_status(), done, tr("toast.status_failed"))

    def _log(self, line: str) -> None:
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), line.rstrip("\n") + "\n")
        mark = buf.create_mark(None, buf.get_end_iter(), False)
        self.log.scroll_to_mark(mark, 0, False, 0, 0)
        buf.delete_mark(mark)

    def fix_everything(self) -> None:
        if self.busy or self.wiz_running:
            return
        self.busy = True
        self.fix_btn.set_sensitive(False)
        self.progress.set_visible(True)
        GLib.timeout_add(120, lambda: (self.progress.pulse(), self.busy)[1])
        say = lambda m: GLib.idle_add(self._log, str(m))  # noqa: E731

        def finish(msg):
            self.busy = False
            self.fix_btn.set_sensitive(True)
            self.progress.set_visible(False)
            self.toast(msg)
            self.refresh_status()

        def run():
            fr = _mod("firstrun")
            try:
                # Each step installs only what is missing, so the password is asked only if needed.
                res = fr.run_steps(list(fr.ALL_STEPS), on_line=say)
                # umu-run is only fetched when missing above; here a newer release replaces it.
                _mod("updater").check_now(progress=say, components=("umu",))
            except Exception as e:
                GLib.idle_add(self._log, f"error: {e}")
                GLib.idle_add(finish, tr("toast.setup_failed", error=e))
                return
            GLib.idle_add(finish, tr("toast.all_set") if res.ok else tr("toast.some_failed"))
        threading.Thread(target=run, daemon=True).start()

    def _on_assoc(self, row, _p) -> None:
        if self._assoc_guard:
            return
        on = row.get_active()

        def go():
            integ = _mod("integration")
            (integ.install_mime_handler if on else integ.remove_mime_handler)()
        self.work(go, lambda _r: self.toast(tr("toast.assoc_on") if on else tr("toast.assoc_off")),
                  tr("toast.assoc_failed"))


class WinbridgeApp(Adw.Application):
    def __init__(self, launch_id: str | None = None):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.win: MainWindow | None = None
        self._launch_id = launch_id

    def _window(self) -> MainWindow:
        if self.win is None:
            self.win = MainWindow(self)
            # The weekly update check starts a few seconds later, in a daemon thread.
            _mod("gui_updates").start_background_check(self.win)
        return self.win

    def do_startup(self):
        Adw.Application.do_startup(self)
        # Lets a second `winbridge launch <id>` hand its request to an already open window.
        act = Gio.SimpleAction.new("launch", GLib.VariantType.new("s"))
        act.connect("activate", lambda _a, v: self._launch(v.get_string()))
        self.add_action(act)

    def _launch(self, app_id: str) -> None:
        win = self._window()
        win.present()
        win.request_launch(app_id)

    def do_activate(self):
        win = self._window()
        win.present()
        if self._launch_id:
            app_id, self._launch_id = self._launch_id, None
            win.request_launch(app_id)

    def do_open(self, files, _n, _hint):
        win = self._window()
        win.present()
        for f in files:
            if f.get_path():
                win.request_open(f.get_path())


def run_gui(argv: list[str] | None = None, open_path: str | None = None,
            launch_id: str | None = None) -> int:
    """Run the app. open_path/launch_id are done after first-run setup (if any) finishes."""
    argv = list(sys.argv if argv is None else argv)
    if not argv:
        argv = ["winbridge"]
    if open_path:
        argv.append(open_path)
    app = WinbridgeApp(launch_id=launch_id)
    if launch_id:
        try:
            app.register(None)
            if app.get_is_remote():
                # Forward to the open window; run() below then just activates it and exits cleanly.
                app.activate_action("launch", GLib.Variant.new_string(launch_id))
                app._launch_id = None
        except GLib.Error:
            pass
    return app.run(argv)
