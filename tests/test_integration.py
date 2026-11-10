import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from winbridge import integration, paths
from winbridge.models import App


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        root = Path(self.td.name)
        self.data = root / "share"
        self.config = root / "config"
        self.apps_dir = self.data / "applications"
        self.icons_dir = self.data / "icons" / "hicolor" / "256x256" / "apps"
        for name, val in {
            "DATA_HOME": self.data, "CONFIG_HOME": self.config, "APPLICATIONS_DIR": self.apps_dir,
            "ICONS_DIR": self.icons_dir, "DATA_DIR": self.data / "winbridge",
            "PREFIXES_DIR": self.data / "winbridge" / "prefixes", "RUNTIMES_DIR": self.data / "winbridge" / "rt",
            "LOG_DIR": root / "log", "DOWNLOAD_DIR": root / "dl", "HOME": root / "home",
        }.items():
            p = mock.patch.object(paths, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(integration.shutil, "which", lambda n: None)
        p.start()
        self.addCleanup(p.stop)
        self.root = root


class QuoteTests(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(integration.quote_exec_arg("abc-1_2"), "abc-1_2")

    def test_special(self):
        q = integration.quote_exec_arg
        self.assertEqual(q("a b"), '"a b"')
        self.assertEqual(q('a"b'), '"a\\"b"')
        self.assertEqual(q("a`b$c"), '"a\\`b\\$c"')
        self.assertEqual(q("a\\b"), '"a\\\\b"')
        self.assertEqual(q("100%"), "100%%")
        self.assertEqual(q(""), '""')

    def test_exec_line_double_escapes_backslash(self):
        self.assertEqual(integration._exec_line(["x", "a\\b"]), 'x "a\\\\\\\\b"')


class MimeTests(Base):
    def test_install_and_remove(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            return mock.Mock(returncode=0)

        with mock.patch.object(integration.shutil, "which", lambda n: f"/usr/bin/{n}"), \
                mock.patch.object(integration.subprocess, "run", side_effect=fake_run):
            self.assertFalse(integration.mime_handler_installed())
            integration.install_mime_handler()
            self.assertTrue(integration.mime_handler_installed())
            desk = self.apps_dir / paths.MIME_DESKTOP_ID
            text = desk.read_text()
            self.assertIn("Exec=/usr/bin/winbridge open %f", text)
            for m in integration.WINBRIDGE_MIMES:
                self.assertIn(m, text)
            self.assertTrue(desk.stat().st_mode & stat.S_IXUSR)
            xml = (self.data / "mime" / "packages" / "winbridge.xml").read_text()
            for g in ("*.exe", "*.msi", "*.bat"):
                self.assertIn(g, xml)
            defaults = [c for c in calls if c[:2] == ["xdg-mime", "default"]]
            self.assertEqual([c[3] for c in defaults], integration.WINBRIDGE_MIMES)
            self.assertTrue(all(isinstance(c, list) for c in calls))
            self.assertTrue(any(c[0] == "update-mime-database" for c in calls))
            self.assertTrue(any(c[0] == "update-desktop-database" for c in calls))
            # xdg-mime needs the config dir to exist to write mimeapps.list
            self.assertTrue(self.config.is_dir())

            self.config.mkdir(exist_ok=True)
            (self.config / "mimeapps.list").write_text(
                "[Default Applications]\n"
                f"application/x-msi={paths.MIME_DESKTOP_ID}\n"
                f"application/x-bat={paths.MIME_DESKTOP_ID};other.desktop;\n"
                "text/plain=gedit.desktop;\n")
            integration.remove_mime_handler()
            self.assertFalse(integration.mime_handler_installed())
            ma = (self.config / "mimeapps.list").read_text()
            self.assertNotIn(paths.MIME_DESKTOP_ID, ma)
            self.assertIn("application/x-bat=other.desktop;", ma)
            self.assertIn("text/plain=gedit.desktop;", ma)

    def test_missing_tools_and_failures_are_silent(self):
        integration.install_mime_handler()
        self.assertTrue(integration.mime_handler_installed())
        with mock.patch.object(integration.shutil, "which", lambda n: "/x"), \
                mock.patch.object(integration.subprocess, "run", side_effect=OSError("nope")):
            integration.install_mime_handler()
            integration.remove_mime_handler()
        import subprocess
        with mock.patch.object(integration.shutil, "which", lambda n: "/x"), \
                mock.patch.object(integration.subprocess, "run",
                                  side_effect=subprocess.TimeoutExpired("x", 1)):
            integration.install_mime_handler()

    def test_remove_when_absent(self):
        integration.remove_mime_handler()
        self.assertFalse(integration.mime_handler_installed())


class ExecCommandTests(Base):
    def test_absolute_path_when_on_path(self):
        with mock.patch.object(integration.shutil, "which", lambda n: "/opt/bin/winbridge"):
            self.assertEqual(integration._winbridge_argv(), ["/opt/bin/winbridge"])

    def test_not_on_path_never_bare_name(self):
        with mock.patch.object(integration.sysconfig, "get_path", lambda *a: str(self.root / "nobin")):
            argv = integration._winbridge_argv()
        self.assertNotEqual(argv[0], "winbridge")
        self.assertEqual(argv[-2:], ["-m", "winbridge.cli"])
        self.assertTrue(os.path.isabs(argv[-3]))

    def test_scripts_dir_fallback(self):
        bindir = self.root / "bin"
        bindir.mkdir()
        script = bindir / "winbridge"
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        with mock.patch.object(integration.sysconfig, "get_path", lambda *a: str(bindir)):
            self.assertEqual(integration._winbridge_argv(), [str(script)])

    def test_fallback_exec_is_valid_and_runnable(self):
        import shlex
        import subprocess
        import sys
        with mock.patch.object(integration.sysconfig, "get_path", lambda *a: str(self.root / "nobin")):
            line = integration._exec_line([*integration._winbridge_argv(), "--version"])
        out = subprocess.run(shlex.split(line), capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("winbridge", out.stdout)


class AppEntryTests(Base):
    def make_app(self, **kw):
        base = dict(id="my-app", name="My App", exe="/p/drive_c/Program Files/App/MyApp.exe", prefix="/p")
        base.update(kw)
        return App(**base)

    def test_write_with_icon(self):
        icon = self.root / "i.png"
        icon.write_bytes(b"png")
        with mock.patch.object(integration, "_winbridge_argv", lambda: ["winbridge"]):
            path = integration.write_app_entry(self.make_app(icon=str(icon)))
        self.assertEqual(path, self.apps_dir / "winbridge-my-app.desktop")
        text = path.read_text()
        self.assertTrue(text.startswith("[Desktop Entry]\n"))
        for line in ("Type=Application", "Name=My App", "Exec=winbridge launch my-app",
                     f"Icon={icon}", "StartupWMClass=myapp.exe", "Categories=Utility;X-Wine;"):
            self.assertIn(line + "\n", text)
        self.assertEqual(path.stat().st_mode & 0o777, 0o755)

    def test_icon_extracted_when_missing(self):
        def fake_extract(exe, out):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"png")
            return True

        with mock.patch.object(integration, "extract_icon", side_effect=fake_extract):
            path = integration.write_app_entry(self.make_app())
        icon = self.icons_dir / "winbridge-my-app.png"
        self.assertIn(f"Icon={icon}\n", path.read_text())
        integration.remove_app_entry("my-app")
        self.assertFalse(path.exists())
        self.assertFalse(icon.exists())

    def test_icon_fallback(self):
        with mock.patch.object(integration, "extract_icon", return_value=False):
            path = integration.write_app_entry(self.make_app())
        self.assertIn("Icon=wine\n", path.read_text())

    def test_name_cannot_inject_lines(self):
        with mock.patch.object(integration, "extract_icon", return_value=False):
            path = integration.write_app_entry(self.make_app(name="Evil\nExec=rm -rf ~\\x"))
        text = path.read_text()
        self.assertEqual(text.count("\nExec="), 1)
        self.assertIn("Name=Evil\\nExec=rm -rf ~\\\\x\n", text)

    def test_bad_id_rejected(self):
        with self.assertRaises(ValueError):
            integration.write_app_entry(self.make_app(id="../x"))
        integration.remove_app_entry("../x")  # no raise

    def test_wm_class_windows_style_path(self):
        with mock.patch.object(integration, "extract_icon", return_value=False):
            path = integration.write_app_entry(self.make_app(exe="C:\\Apps\\Tool.EXE"))
        self.assertIn("StartupWMClass=tool.exe\n", path.read_text())

    def test_remove_missing_ok(self):
        integration.remove_app_entry("nothing")


class DesktopShortcutTests(Base):
    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.desk = self.home / "Asztal"
        self.desk.mkdir(parents=True)
        self.config.mkdir(parents=True)
        (self.config / "user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/Asztal"\n')
        p = mock.patch.object(integration, "extract_icon", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def app(self, **kw):
        base = dict(id="fl-studio-21", name="FL Studio 21", exe="/p/FL64.exe", prefix="/p")
        base.update(kw)
        return App(**base)

    def test_shortcut_mirrors_menu_entry_and_is_removed(self):
        menu = integration.write_app_entry(self.app())
        shortcut = self.desk / "FL Studio 21.desktop"
        self.assertEqual(shortcut.read_text(), menu.read_text())
        self.assertEqual(shortcut.stat().st_mode & 0o777, 0o755)
        integration.write_app_entry(self.app())  # rewrite in place, no duplicate
        self.assertEqual(sorted(p.name for p in self.desk.iterdir()), ["FL Studio 21.desktop"])
        integration.remove_app_entry("fl-studio-21")
        self.assertEqual(list(self.desk.iterdir()), [])

    def test_never_overwrites_foreign_file(self):
        mine = self.desk / "FL Studio 21.desktop"
        mine.write_text("[Desktop Entry]\nName=user's own\n")
        integration.write_app_entry(self.app())
        self.assertEqual(mine.read_text(), "[Desktop Entry]\nName=user's own\n")
        self.assertTrue((self.desk / "FL Studio 21 (2).desktop").is_file())
        integration.remove_app_entry("fl-studio-21")
        self.assertTrue(mine.exists())
        self.assertFalse((self.desk / "FL Studio 21 (2).desktop").exists())

    def test_unsafe_name_stays_in_desktop_dir(self):
        integration.write_app_entry(self.app(name="../../etc/x:y"))
        self.assertEqual([p.name for p in self.desk.iterdir()], ["etc x y.desktop"])

    def test_desktop_dir_variants(self):
        self.assertEqual(integration.desktop_dir(), self.desk)
        (self.config / "user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/"\n')
        self.assertIsNone(integration.desktop_dir())  # desktop disabled -> never litter $HOME
        (self.config / "user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/Nope"\n')
        self.assertIsNone(integration.desktop_dir())
        (self.config / "user-dirs.dirs").unlink()
        (self.home / "Desktop").mkdir()
        self.assertEqual(integration.desktop_dir(), self.home / "Desktop")

    def test_no_desktop_dir_still_writes_menu_entry(self):
        (self.config / "user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/Nope"\n')
        self.assertTrue(integration.write_app_entry(self.app()).is_file())


if __name__ == "__main__":
    unittest.main()
