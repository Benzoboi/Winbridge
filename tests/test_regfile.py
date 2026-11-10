import codecs
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from winbridge import cli, integration, models, paths, regfile, runtime
from winbridge.models import App

V5 = "Windows Registry Editor Version 5.00\r\n\r\n[HKEY_CURRENT_USER\\Software\\Acme]\r\n\"Theme\"=\"dark\"\r\n"


class RegBase(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        data = self.root / "data"
        p = mock.patch.multiple(paths, DATA_DIR=data, APPS_FILE=data / "apps.json",
                                PREFIXES_DIR=data / "prefixes", LOG_DIR=self.root / "logs")
        p.start()
        self.addCleanup(p.stop)
        # No umu/Proton: plain wine, so argv is predictable.
        for target, attr, val in ((runtime, "find_umu", lambda: None), (runtime, "latest_proton", lambda: None)):
            p = mock.patch.object(target, attr, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(runtime.shutil, "which", lambda n: "/usr/bin/wine" if n == "wine" else None)
        p.start()
        self.addCleanup(p.stop)
        self.runs: list[tuple[list[str], dict, Path]] = []
        self.rc = 0

        def fake_run(argv, env, cwd, key, timeout):
            self.runs.append((argv, env, cwd))
            return self.rc
        p = mock.patch.object(runtime, "_run_logged", fake_run)
        p.start()
        self.addCleanup(p.stop)

    def make_prefix(self, name: str) -> Path:
        prefix = paths.PREFIXES_DIR / name
        (prefix / "drive_c").mkdir(parents=True)
        (prefix / "system.reg").write_text("WINE REGISTRY Version 2\n")
        return prefix

    def make_app(self, app_id: str, name: str) -> App:
        prefix = self.make_prefix(app_id)
        app = App(id=app_id, name=name, exe=str(prefix / "drive_c" / f"{app_id}.exe"), prefix=str(prefix))
        models.add_app(app)
        return app

    def reg(self, text: str = V5, name: str = "settings.reg", encoding: str = "utf-8", bom: bytes = b"") -> Path:
        p = self.root / name
        p.write_bytes(bom + text.encode(encoding))
        return p


class ValidationTests(RegBase):
    def test_headers_and_encodings(self):
        self.assertTrue(regfile.is_reg_file(self.reg()))
        self.assertTrue(regfile.is_reg_file(self.reg("REGEDIT4\n\n[HKEY_CURRENT_USER\\X]\n", "a.reg")))
        self.assertTrue(regfile.is_reg_file(self.reg(V5, "u16.reg", "utf-16-le", codecs.BOM_UTF16_LE)))
        self.assertTrue(regfile.is_reg_file(self.reg(V5, "u8.reg", "utf-8", codecs.BOM_UTF8)))
        self.assertTrue(regfile.is_reg_file(self.reg("\n\n  REGEDIT4  \n", "lead.reg")))

    def test_rejects_other_content(self):
        self.assertFalse(regfile.is_reg_file(self.reg("#!/bin/sh\nrm -rf ~\n", "evil.reg")))
        self.assertFalse(regfile.is_reg_file(self.reg("", "empty.reg")))
        self.assertFalse(regfile.is_reg_file(self.reg("Windows Registry Editor Version 4.00\n", "v4.reg")))
        self.assertFalse(regfile.is_reg_file(self.root / "missing.reg"))
        self.assertFalse(regfile.is_reg_file(self.root))

    def test_import_into_app_prefix(self):
        app = self.make_app("acme", "Acme")
        reg = self.reg()
        self.assertEqual(regfile.import_reg(reg, app=app), 0)
        (argv, env, cwd), = self.runs
        self.assertEqual(argv[:3], ["/usr/bin/wine", "regedit", "/S"])
        self.assertEqual(argv[3], "Z:" + str(reg.resolve()).replace("/", "\\"))
        self.assertEqual(env["WINEPREFIX"], app.prefix)
        self.assertEqual(cwd, Path(app.prefix))

    def test_never_creates_a_prefix(self):
        reg = self.reg()
        ghost = App(id="ghost", name="Ghost", exe="/x.exe", prefix=str(paths.PREFIXES_DIR / "ghost"))
        with self.assertRaises(ValueError):
            regfile.import_reg(reg, app=ghost)
        with self.assertRaises(ValueError):
            regfile.import_reg(reg, prefix=self.root / "nope")
        with self.assertRaises(ValueError):
            regfile.import_reg(reg)
        self.assertFalse((paths.PREFIXES_DIR / "ghost").exists())
        self.assertEqual(self.runs, [])

    def test_invalid_file_is_not_imported(self):
        app = self.make_app("acme", "Acme")
        with self.assertRaises(ValueError):
            regfile.import_reg(self.reg("hello", "bad.reg"), app=app)
        self.assertEqual(self.runs, [])

    def test_explicit_prefix(self):
        prefix = self.make_prefix("manual")
        self.assertEqual(regfile.import_reg(self.reg(), prefix=prefix), 0)
        self.assertEqual(self.runs[0][1]["WINEPREFIX"], str(prefix))


class CliRegTests(RegBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(cli, "_notify")
        self.notify = p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(cli, "_open_wizard", return_value=None)  # no GUI by default
        self.gui = p.start()
        self.addCleanup(p.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_reg_with_app(self):
        app = self.make_app("acme", "Acme")
        self.make_app("other", "Other")
        rc, out, _e = self.run_cli("reg", str(self.reg()), "--app", "acme")
        self.assertEqual(rc, 0)
        self.assertIn("into Acme", out)
        self.assertEqual(self.runs[0][1]["WINEPREFIX"], app.prefix)

    def test_reg_with_prefix(self):
        prefix = self.make_prefix("manual")
        rc, _o, _e = self.run_cli("reg", str(self.reg()), "--prefix", str(prefix))
        self.assertEqual(rc, 0)
        self.assertEqual(self.runs[0][1]["WINEPREFIX"], str(prefix))

    def test_reg_app_and_prefix_are_exclusive(self):
        with self.assertRaises(SystemExit):
            self.run_cli("reg", str(self.reg()), "--app", "a", "--prefix", "/p")

    def test_reg_needs_choice_when_several_apps(self):
        self.make_app("acme", "Acme")
        self.make_app("other", "Other")
        rc, _o, err = self.run_cli("reg", str(self.reg()))
        self.assertEqual(rc, 2)
        self.assertIn("--app", err)
        self.assertIn("acme", err)
        self.assertEqual(self.runs, [])

    def test_reg_single_app_default_and_failure_code(self):
        self.make_app("acme", "Acme")
        self.rc = 3
        rc, _o, err = self.run_cli("reg", str(self.reg()))
        self.assertEqual(rc, 1)
        self.assertIn("code 3", err)

    def test_reg_rejects_invalid_and_unknown(self):
        self.make_app("acme", "Acme")
        rc, _o, err = self.run_cli("reg", str(self.reg("nope", "bad.reg")), "--app", "acme")
        self.assertEqual(rc, 2)
        self.assertIn("not a Windows registry file", err)
        rc, _o, _e = self.run_cli("reg", str(self.reg()), "--app", "missing")
        self.assertEqual(rc, 2)
        self.assertEqual(self.runs, [])

    def test_open_reg_single_app_imports(self):
        app = self.make_app("acme", "Acme")
        with mock.patch.object(runtime, "run_exe") as run, mock.patch.object(cli, "_ensure_ready") as ready:
            rc, _o, _e = self.run_cli("open", str(self.reg()))
        self.assertEqual(rc, 0)
        run.assert_not_called()  # never the generic per-directory prefix
        ready.assert_not_called()
        self.assertEqual(self.runs[0][1]["WINEPREFIX"], app.prefix)

    def test_open_reg_several_apps_without_gui_errors(self):
        self.make_app("acme", "Acme")
        self.make_app("other", "Other")
        rc, _o, err = self.run_cli("open", str(self.reg()))
        self.assertEqual(rc, 2)
        self.assertIn("winbridge reg", err)
        self.assertEqual(self.runs, [])
        self.assertTrue(self.notify.called)

    def test_open_reg_hands_to_gui(self):
        self.make_app("acme", "Acme")
        reg = self.reg()
        self.gui.return_value = 0
        rc, _o, _e = self.run_cli("open", str(reg))
        self.assertEqual(rc, 0)
        self.gui.assert_called_once_with(open_path=reg.resolve())
        self.assertEqual(self.runs, [])  # the GUI asks and imports, not the CLI

    def test_open_reg_without_apps(self):
        rc, _o, err = self.run_cli("open", str(self.reg()))
        self.assertEqual(rc, 2)
        self.assertIn("--prefix", err)
        self.gui.assert_not_called()


class GuiRegTests(RegBase):
    def setUp(self):
        super().setUp()
        try:
            from winbridge import gui
        except (ImportError, ValueError) as e:
            raise unittest.SkipTest(f"GTK unavailable: {e}")
        self.gui = gui

    def test_open_path_routes_reg_to_import(self):
        win = mock.Mock()
        self.gui.MainWindow.open_path(win, str(self.reg()))
        win.import_reg.assert_called_once()
        win.work.assert_not_called()

    def test_import_reg_asks_with_chooser_then_imports(self):
        app = self.make_app("acme", "Acme")
        win = mock.Mock()
        win.work.side_effect = lambda fn, done, *_a, **_k: done(fn())
        with mock.patch.object(self.gui, "choose_app") as choose:
            self.gui.MainWindow.import_reg(win, str(self.reg()))
            (parent, apps, heading, body, on_chosen), _ = choose.call_args
            self.assertEqual([a.id for a in apps], ["acme"])
            self.assertEqual(self.runs, [])  # nothing happens before the user accepts
            on_chosen(app)
        self.assertEqual(self.runs[0][1]["WINEPREFIX"], app.prefix)
        win.toast.assert_called_once()

    def test_import_reg_rejects_invalid_without_dialog(self):
        self.make_app("acme", "Acme")
        win = mock.Mock()
        with mock.patch.object(self.gui, "choose_app") as choose:
            self.gui.MainWindow.import_reg(win, str(self.reg("nope", "bad.reg")))
        choose.assert_not_called()
        win.toast.assert_called_once()
        self.assertTrue(self.gui.is_windows_program("x.REG"))


class MimeTests(unittest.TestCase):
    def test_reg_mime_registered(self):
        self.assertIn("application/x-ms-regedit", integration.WINBRIDGE_MIMES)
        self.assertIn('<glob pattern="*.reg"/>', integration._MIME_XML)
        self.assertIn('type="application/x-ms-regedit"', integration._MIME_XML)


if __name__ == "__main__":
    unittest.main()
