import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from winbridge import cli, installer, integration, models, paths, runtime


class CliTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        p = mock.patch.multiple(paths, DATA_DIR=self.root / "data", APPS_FILE=self.root / "data" / "apps.json",
                                PREFIXES_DIR=self.root / "data" / "prefixes")
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(cli, "_notify")
        self.notify = p.start()
        self.addCleanup(p.stop)
        # Never let a test fall into real first-run setup (pkexec, downloads, GUI wizard).
        p = mock.patch.object(cli, "_needs_setup", return_value=False)
        self.needs_setup = p.start()
        self.addCleanup(p.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_gui_does_not_forward_subcommand_as_file(self):
        fake = mock.Mock()
        fake.run_gui.return_value = 0
        with mock.patch.dict("sys.modules", {"winbridge.gui": fake}), \
                mock.patch("winbridge.cli.sys.argv", ["winbridge", "gui"]):
            import winbridge
            with mock.patch.object(winbridge, "gui", fake, create=True):
                rc, _o, _e = self.run_cli("gui")
        self.assertEqual(rc, 0)
        (argv,), _ = fake.run_gui.call_args
        self.assertEqual(argv, ["winbridge"])

    def test_gui_missing_gi_is_reported(self):
        import builtins
        real_import = builtins.__import__

        def imp(name, globals=None, locals=None, fromlist=(), level=0):
            if level == 1 and "gui" in (fromlist or ()):
                raise ImportError("No module named 'gi'")
            return real_import(name, globals, locals, fromlist, level)

        with mock.patch("builtins.__import__", imp):
            rc, _o, err = self.run_cli("gui")
        self.assertEqual(rc, 1)
        self.assertIn("system-site-packages", err)

    def test_open_missing_runtime_notifies(self):
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ")
        with mock.patch.object(runtime, "run_exe", side_effect=RuntimeError("No Wine runtime found.")):
            rc, _o, err = self.run_cli("open", str(exe))
        self.assertEqual(rc, 1)
        self.assertIn("No Wine runtime", err)
        self.assertTrue(self.notify.called)

    def test_open_rejects_non_windows_files(self):
        desktop = self.root / "FL Studio 21.desktop"
        desktop.write_text("[Desktop Entry]\n")
        plain = self.root / "game"
        plain.write_bytes(b"MZ\x90\x00")
        with mock.patch.object(runtime, "run_exe") as run:
            rc, _o, err = self.run_cli("open", str(desktop))
            self.assertEqual(rc, 2)
            self.assertIn("not a Windows program", err)
            run.assert_not_called()
            rc, _o, _e = self.run_cli("open", str(plain))  # MZ header without .exe still runs
        self.assertEqual(rc, 0)
        run.assert_called_once()

    def test_config_shows_and_changes(self):
        models.add_app(models.App(id="g", name="G", exe="/g.exe", prefix=str(self.root / "p")))
        with mock.patch.dict("sys.modules", {"winbridge.integration": mock.Mock()}):
            rc, out, _e = self.run_cli("config", "g", "--runner", "wine", "--gamemode", "on",
                                       "--args", "-windowed '-x y'", "--env", "DXVK_HUD=fps")
        self.assertEqual(rc, 0)
        app = models.get_app("g")
        self.assertEqual((app.runner, app.gamemode, app.args, app.env),
                         ("wine", True, ["-windowed", "-x y"], {"DXVK_HUD": "fps"}))
        self.assertIn("gamemode: on", out)
        rc, _o, _e = self.run_cli("config", "g", "--unset-env", "DXVK_HUD", "--args", "")
        self.assertEqual((models.get_app("g").env, models.get_app("g").args), ({}, []))
        rc, _o, err = self.run_cli("config", "g", "--env", "bad")
        self.assertEqual(rc, 1)
        self.assertIn("NAME=VALUE", err)
        rc, _o, _e = self.run_cli("config", "missing")
        self.assertEqual(rc, 2)

    def test_prune(self):
        keep = runtime.UnusedPrefix(self.root / "keep-1", 2 << 20, Path("/games/x.exe"), True)
        drop = runtime.UnusedPrefix(self.root / "drop-1", 3 << 20, None, False)
        with mock.patch.object(runtime, "unused_prefixes", return_value=[keep, drop]), \
                mock.patch.object(runtime, "delete_prefix") as delete:
            rc, out, _e = self.run_cli("prune")
            delete.assert_not_called()
            self.assertIn("unused  drop-1  3.0 MB", out)
            self.assertIn("keep    keep-1", out)
            rc, out, _e = self.run_cli("prune", "--yes")
        delete.assert_called_once_with(drop.path)
        self.assertIn("Freed 3.0 MB", out)

    def test_open_uninstaller_runs_not_installs(self):
        exe = self.root / "uninstall.exe"
        exe.write_bytes(b"MZ")
        with mock.patch.object(runtime, "run_exe") as run, mock.patch.object(runtime, "install_exe") as inst:
            rc, _o, _e = self.run_cli("open", str(exe))
        self.assertEqual(rc, 0)
        run.assert_called_once()
        inst.assert_not_called()

    def test_open_installer(self):
        exe = self.root / "MySetup.exe"
        exe.write_bytes(b"MZ")
        app = models.App(id="x", name="X", exe="/x.exe", prefix="/p")
        with mock.patch.object(runtime, "install_exe", return_value=[app]) as inst:
            rc, out, _e = self.run_cli("open", str(exe))
        self.assertEqual(rc, 0)
        inst.assert_called_once_with(exe.resolve(), cli._progress)
        self.assertIn("installed: X", out)

    def test_setup_continues_when_package_install_fails(self):
        with mock.patch.object(installer, "is_ready", return_value=False), \
                mock.patch.object(installer, "install_system_deps", return_value=False), \
                mock.patch.object(runtime, "ensure_umu", return_value=None), \
                mock.patch.object(runtime, "ensure_proton", return_value=None), \
                mock.patch.object(cli.shutil, "which", lambda n: "/usr/bin/wine" if n == "wine" else None), \
                mock.patch.object(paths, "ensure_dirs"), \
                mock.patch.object(integration, "install_mime_handler") as mime:
            rc, _o, _e = self.run_cli("setup")
        self.assertEqual(rc, 0)
        mime.assert_called_once()

    def test_setup_fails_without_any_runtime(self):
        with mock.patch.object(installer, "is_ready", return_value=False), \
                mock.patch.object(installer, "install_system_deps", return_value=False), \
                mock.patch.object(runtime, "ensure_umu", return_value=None), \
                mock.patch.object(runtime, "ensure_proton", return_value=None), \
                mock.patch.object(cli.shutil, "which", lambda n: None), \
                mock.patch.object(paths, "ensure_dirs"), \
                mock.patch.object(integration, "install_mime_handler") as mime:
            rc, _o, _e = self.run_cli("setup")
        self.assertEqual(rc, 1)
        mime.assert_not_called()

    # ---- first-run hand-off to the GUI wizard ----
    def fake_gui(self, can_show=True, rc=0):
        fake = mock.Mock()
        fake.can_show.return_value = can_show
        fake.run_gui.return_value = rc
        p = mock.patch.dict("sys.modules", {"winbridge.gui": fake})
        p.start()
        self.addCleanup(p.stop)
        import winbridge
        p = mock.patch.object(winbridge, "gui", fake, create=True)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def desktop(self, interactive=False, display=True):
        env = {"WAYLAND_DISPLAY": "wayland-0" if display else "", "DISPLAY": "", "WINBRIDGE_LANG": "en"}
        for p in (mock.patch.object(cli, "_interactive", return_value=interactive),
                  mock.patch.dict("os.environ", env)):
            p.start()
            self.addCleanup(p.stop)

    def test_open_needing_setup_hands_over_to_wizard(self):
        self.needs_setup.return_value = True
        self.desktop()
        gui = self.fake_gui(rc=0)
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ")
        with mock.patch.object(cli, "_do_setup") as setup, mock.patch.object(runtime, "run_exe") as run:
            rc, _o, _e = self.run_cli("open", str(exe))
        self.assertEqual(rc, 0)
        setup.assert_not_called()
        run.assert_not_called()  # the wizard runs it once setup is done
        _args, kw = gui.run_gui.call_args
        self.assertEqual(kw["open_path"], str(exe.resolve()))
        self.assertIsNone(kw["launch_id"])

    def test_launch_needing_setup_passes_app_id(self):
        self.needs_setup.return_value = True
        self.desktop()
        gui = self.fake_gui()
        models.add_app(models.App(id="tool", name="Tool", exe=str(self.root / "t.exe"), prefix="/p"))
        with mock.patch.object(runtime, "launch_app") as launch:
            rc, _o, _e = self.run_cli("launch", "tool")
        self.assertEqual(rc, 0)
        launch.assert_not_called()
        self.assertEqual(gui.run_gui.call_args.kwargs["launch_id"], "tool")

    def test_no_display_falls_back_to_background_setup(self):
        self.needs_setup.return_value = True
        self.desktop(display=False)
        gui = self.fake_gui()
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ")
        with mock.patch.object(cli, "_do_setup", return_value=0) as setup, \
                mock.patch.object(runtime, "run_exe") as run:
            self.run_cli("open", str(exe))
        gui.run_gui.assert_not_called()
        setup.assert_called_once()
        run.assert_called_once()

    def test_terminal_or_unusable_gui_falls_back(self):
        self.needs_setup.return_value = True
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ")
        for interactive, can_show in ((True, True), (False, False)):
            self.desktop(interactive=interactive)
            gui = self.fake_gui(can_show=can_show)
            with mock.patch.object(cli, "_do_setup", return_value=1) as setup, \
                    mock.patch.object(runtime, "run_exe") as run:
                self.run_cli("open", str(exe))
            gui.run_gui.assert_not_called()
            setup.assert_called_once()
            run.assert_called_once()
            (paths.DATA_DIR / ".setup-failed").unlink()

    def test_recent_failure_skips_wizard_and_setup(self):
        self.needs_setup.return_value = True
        self.desktop()
        gui = self.fake_gui()
        paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
        (paths.DATA_DIR / ".setup-failed").touch()
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ")
        with mock.patch.object(cli, "_do_setup") as setup, mock.patch.object(runtime, "run_exe") as run:
            self.run_cli("open", str(exe))
        gui.run_gui.assert_not_called()
        setup.assert_not_called()
        run.assert_called_once()

    # ---- quick-failure notifications ----
    def test_quick_failure_is_explained(self):
        self.desktop()
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ")
        log = self.root / "game.log"
        log.write_text("$ wine game.exe\nDXVK: No adapters found\n")
        proc = mock.Mock(log_path=log)
        proc.wait.return_value = 1
        with mock.patch.object(runtime, "run_exe", return_value=proc):
            rc, _o, _e = self.run_cli("open", str(exe))
        self.assertEqual(rc, 0)
        (summary, body), kw = self.notify.call_args
        self.assertTrue(kw.get("error"))
        self.assertIn("Graphics", summary)
        self.assertIn(str(log), body)

    def test_running_program_is_not_reported(self):
        import subprocess
        self.desktop()
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ")
        proc = mock.Mock()
        proc.wait.side_effect = subprocess.TimeoutExpired("wine", 1)
        with mock.patch.object(runtime, "run_exe", return_value=proc):
            self.run_cli("open", str(exe))
        self.notify.assert_not_called()

    def test_terminal_launch_does_not_wait(self):
        self.desktop(interactive=True)
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ")
        proc = mock.Mock()
        with mock.patch.object(runtime, "run_exe", return_value=proc):
            self.run_cli("open", str(exe))
        proc.wait.assert_not_called()

    def test_empty_install_is_explained(self):
        self.desktop()
        exe = self.root / "DriverSetup.exe"
        exe.write_bytes(b"MZ")
        from winbridge import diagnose
        diag = diagnose.Diagnosis("kernel_driver", "T", "E", "S")
        with mock.patch.object(runtime, "install_exe", return_value=[]), \
                mock.patch.object(diagnose, "explain_install", return_value=diag):
            self.run_cli("open", str(exe))
        self.assertEqual(self.notify.call_args.args, ("T", "E\nS"))


class RegistryLockTests(unittest.TestCase):
    def test_reentrant_and_persists(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.multiple(paths, DATA_DIR=Path(d), APPS_FILE=Path(d) / "apps.json",
                                    PREFIXES_DIR=Path(d) / "p", RUNTIMES_DIR=Path(d) / "r",
                                    LOG_DIR=Path(d) / "l", DOWNLOAD_DIR=Path(d) / "dl",
                                    APPLICATIONS_DIR=Path(d) / "a", ICONS_DIR=Path(d) / "i"):
            with models.registry_lock():
                with models.registry_lock():
                    models.add_app(models.App(id="a", name="A", exe="/a.exe", prefix="/p"))
            self.assertIn("a", models.load_apps())
            self.assertEqual(models.remove_app("a").id, "a")


if __name__ == "__main__":
    unittest.main()
