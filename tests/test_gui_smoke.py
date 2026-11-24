import inspect
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def _gui():
    try:
        from winbridge import gui
    except (ImportError, ValueError) as e:
        raise unittest.SkipTest(f"GTK unavailable: {e}")
    return gui


class GuiSmoke(unittest.TestCase):
    def test_import_and_api(self):
        gui = _gui()
        self.assertTrue(callable(gui.run_gui))
        self.assertTrue(hasattr(gui, "MainWindow"))
        self.assertEqual(gui.APP_ID, "io.github.winbridge")
        self.assertTrue(gui.looks_like_installer("Setup.exe"))
        self.assertTrue(gui.looks_like_installer("x.MSI"))
        self.assertFalse(gui.looks_like_installer("game.exe"))
        params = inspect.signature(gui.run_gui).parameters
        self.assertIn("open_path", params)
        self.assertIn("launch_id", params)
        self.assertTrue(callable(gui.can_show))

    def test_is_windows_program(self):
        gui = _gui()
        self.assertTrue(gui.is_windows_program("/x/Game.EXE"))
        self.assertTrue(gui.is_windows_program("a.msi"))
        self.assertFalse(gui.is_windows_program("notes.txt"))

    def test_app_menu_targets_app(self):
        gui = _gui()
        menu = gui.MainWindow._app_menu("my-app")
        self.assertEqual(menu.get_n_items(), 4)
        actions = [menu.get_item_attribute_value(i, "action", None).get_string() for i in range(4)]
        self.assertEqual(actions, ["win.app-settings", "win.open-prefix", "win.kill-app", "win.remove-app"])
        self.assertEqual(menu.get_item_attribute_value(0, "target", None).get_string(), "my-app")

    def test_drop_filters_windows_programs(self):
        gui = _gui()
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "Game.exe"
            exe.write_bytes(b"MZ")
            txt = Path(d) / "readme.txt"
            txt.write_text("x")
            files = [mock.Mock(get_path=lambda p=str(p): p) for p in (exe, txt)]
            value = mock.Mock(get_files=lambda: files)
            win = mock.Mock()
            self.assertTrue(gui.MainWindow._on_drop(win, None, value, 0, 0))
        win.request_open.assert_called_once_with(str(exe))
        win.toast.assert_called_once()

    def test_requests_queue_until_ready(self):
        gui = _gui()
        win = mock.Mock(ready=False, pending=[])
        win.root.get_visible_child_name.return_value = "checking"
        gui.MainWindow.request_open(win, "/x/a.exe")
        gui.MainWindow.request_launch(win, "app")
        self.assertEqual(win.pending, [("open", "/x/a.exe"), ("launch", "app")])
        win.open_path.assert_not_called()
        gui.MainWindow._set_ready(win)
        win.open_path.assert_called_once_with("/x/a.exe")
        win.launch.assert_called_once_with("app")
        self.assertTrue(win.ready)


if __name__ == "__main__":
    unittest.main()
