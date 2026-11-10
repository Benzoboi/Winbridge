import fcntl
import io
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from winbridge import adopt, cli, icons, integration, models, paths, runtime
from winbridge.models import App

from test_lnk import make_lnk
from test_pe_kind import make_pe, version_blob

OLD = time.time() - 3600


def pe(product: str | None = None) -> bytes:
    res = {16: {1: version_blob({"ProductName": product})}} if product else None
    return make_pe([(".text", b"\x90" * 32)], res)


class AdoptTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        data = self.root / "share" / "winbridge"
        p = mock.patch.multiple(
            paths, HOME=self.root / "home", DATA_HOME=self.root / "share", DATA_DIR=data,
            PREFIXES_DIR=data / "prefixes", RUNTIMES_DIR=data / "runtimes", APPS_FILE=data / "apps.json",
            LOG_DIR=self.root / "logs", DOWNLOAD_DIR=self.root / "dl",
            APPLICATIONS_DIR=self.root / "share" / "applications",
            ICONS_DIR=self.root / "share" / "icons")
        p.start()
        self.addCleanup(p.stop)
        self.entries: list[App] = []
        for target, attr, fn in (
            (integration, "write_app_entry", lambda app: self.entries.append(app)),
            (icons, "extract_icon", self.fake_icon),
        ):
            p = mock.patch.object(target, attr, fn)
            p.start()
            self.addCleanup(p.stop)
        self.prefixes = paths.PREFIXES_DIR

    @staticmethod
    def fake_icon(exe, out):
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"\x89PNG")
        return True

    # ---- tree builders ----
    def prefix(self, name: str, compat: bool = False) -> tuple[Path, Path]:
        top = self.prefixes / name
        root = top / "pfx" if compat else top
        (root / "drive_c" / "windows" / "system32").mkdir(parents=True)
        for reg in ("system.reg", "user.reg"):
            (root / reg).write_text("WINE REGISTRY Version 2\n")
            os.utime(root / reg, (OLD, OLD))
        if not compat:
            os.symlink(".", top / "pfx")  # umu layout
        self.put(root, "windows/system32/notepad.exe", pe())
        self.put(root, "Program Files/Internet Explorer/iexplore.exe", pe())
        self.put(root, "Program Files (x86)/Microsoft/EdgeUpdate/MicrosoftEdgeUpdate.exe", pe())
        self.put(root, "Program Files/Windows NT/Accessories/wordpad.exe", pe())
        return top, root

    @staticmethod
    def put(root: Path, rel: str, data: bytes) -> Path:
        p = root / "drive_c" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def acme(self) -> tuple[Path, Path]:
        top, root = self.prefix("acme-studio-1234")
        self.put(root, "Program Files/Acme/acme.exe", pe("Acme"))
        self.put(root, "Program Files/Acme/uninstall.exe", pe())
        sm = "ProgramData/Microsoft/Windows/Start Menu/Programs/Acme"
        self.put(root, f"{sm}/Acme Studio.lnk", make_lnk("C:\\Program Files\\Acme\\acme.exe"))
        self.put(root, f"{sm}/Uninstall Acme.lnk", make_lnk("C:\\Program Files\\Acme\\uninstall.exe"))
        self.put(root, f"{sm}/Acme website.lnk", make_lnk("C:\\Program Files\\Acme\\site.url"))
        self.put(root, "users/steamuser/Desktop/Acme Studio.lnk", make_lnk("C:\\Program Files\\Acme\\acme.exe"))
        return top, root

    def tool(self) -> tuple[Path, Path]:
        top, root = self.prefix("tool-5678", compat=True)
        self.put(root, "Program Files/Tool/tool.exe", pe("Tool Pro"))
        self.put(root, "Program Files/Tool/sub/updater.exe", pe())
        return top, root

    # ---- tests ----
    def test_wine_root_layouts(self):
        top, root = self.acme()
        self.assertEqual(adopt.wine_root(top), top)
        top2, root2 = self.tool()
        self.assertEqual(adopt.wine_root(top2), top2 / "pfx")
        self.assertIsNone(adopt.wine_root(self.root))

    def test_find_programs_skips_stock_and_uninstallers(self):
        top, root = self.acme()
        found = adopt.find_programs(top)
        self.assertEqual([(n, e.name) for n, e in found], [("Acme Studio", "acme.exe")])
        top2, _ = self.tool()
        self.assertEqual([(n, e.name) for n, e in adopt.find_programs(top2)], [("Tool Pro", "tool.exe")])
        stock, _ = self.prefix("stock-only")
        self.assertEqual(adopt.find_programs(stock), [])

    def test_adopt_all_registers_and_is_idempotent(self):
        acme_top, _ = self.acme()
        tool_top, _ = self.tool()
        self.prefix("stock-only")
        apps = adopt.adopt_all()
        self.assertEqual(sorted(a.name for a in apps), ["Acme Studio", "Tool Pro"])
        by_name = {a.name: a for a in apps}
        self.assertEqual(by_name["Acme Studio"].prefix, str(acme_top))
        self.assertEqual(by_name["Tool Pro"].prefix, str(tool_top))  # the prefix, not its pfx dir
        self.assertTrue(Path(by_name["Acme Studio"].icon).is_file())
        self.assertEqual(sorted(a.name for a in self.entries), ["Acme Studio", "Tool Pro"])
        self.assertEqual(set(models.load_apps()), {a.id for a in apps})
        self.assertEqual(adopt.adopt_all(), [])

    def test_removed_app_is_not_adopted_again_unless_rescan(self):
        self.acme()
        (app,) = adopt.adopt_all()
        models.remove_app(app.id)
        self.assertEqual(adopt.adopt_all(), [])
        again = adopt.adopt_all(rescan=True)
        self.assertEqual([a.name for a in again], ["Acme Studio"])

    def test_prefix_with_registered_app_is_skipped_and_remembered(self):
        top, root = self.acme()
        models.add_app(App(id="acme", name="Acme", exe=str(root / "drive_c/Program Files/Acme/acme.exe"),
                           prefix=str(top)))
        self.assertEqual(adopt.adopt_all(), [])
        models.remove_app("acme")  # e.g. `remove --keep-prefix` from an older version
        self.assertEqual(adopt.adopt_all(), [])

    def test_new_program_in_known_prefix_is_adopted(self):
        top, root = self.acme()
        adopt.adopt_all()
        for a in list(models.load_apps()):
            models.remove_app(a)
        sm = "ProgramData/Microsoft/Windows/Start Menu/Programs"
        self.put(root, "Program Files/Other/other.exe", pe())
        self.put(root, f"{sm}/Other.lnk", make_lnk("C:\\Program Files\\Other\\other.exe"))
        self.assertEqual([a.name for a in adopt.adopt_all()], ["Other"])

    def test_busy_prefix_is_skipped(self):
        top, root = self.acme()
        os.utime(root / "user.reg", None)  # registry written just now: maybe mid-install
        self.assertEqual(adopt.adopt_all(), [])
        os.utime(root / "user.reg", (OLD, OLD))
        with mock.patch.object(adopt, "_wineserver_running", return_value=True):
            self.assertEqual(adopt.adopt_all(), [])
        self.assertEqual(len(adopt.adopt_all()), 1)

    def test_concurrent_call_returns_nothing(self):
        self.acme()
        paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(paths.DATA_DIR / ".adopt.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual(adopt.adopt_all(), [])
        finally:
            os.close(fd)
        self.assertEqual(len(adopt.adopt_all()), 1)

    def test_lnk_outside_prefix_is_ignored(self):
        top, root = self.prefix("outside")
        host = self.root / "games" / "game.exe"
        host.parent.mkdir(parents=True)
        host.write_bytes(pe())
        self.put(root, "users/steamuser/Desktop/Game.lnk", make_lnk("Z:" + str(host).replace("/", "\\")))
        self.assertEqual(adopt.find_programs(top), [])

    def test_no_prefixes_dir(self):
        self.assertEqual(adopt.adopt_all(), [])

    def test_install_or_adopt(self):
        self.acme()
        app = App(id="x", name="X", exe="/x.exe", prefix="/p")
        with mock.patch.object(runtime, "install_exe", return_value=[app]) as inst:
            self.assertEqual(adopt.install_or_adopt("/d/setup.exe"), [app])
        inst.assert_called_once_with("/d/setup.exe")
        with mock.patch.object(runtime, "install_exe", return_value=[]):
            self.assertEqual([a.name for a in adopt.install_or_adopt("/d/setup.exe")], ["Acme Studio"])

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(cli, "_notify"):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_cli_adopt_and_remove_keep_prefix(self):
        self.acme()
        rc, out, _e = self.run_cli("adopt")
        self.assertEqual(rc, 0)
        self.assertIn("adopted: Acme Studio", out)
        rc, out, _e = self.run_cli("adopt")
        self.assertIn("No new programs found", out)
        (app_id,) = models.load_apps()
        with mock.patch.object(runtime, "kill_prefix"):
            rc, _o, _e = self.run_cli("remove", app_id, "--keep-prefix")
        self.assertEqual(rc, 0)
        self.assertEqual(models.load_apps(), {})
        self.assertEqual(self.run_cli("adopt")[1].strip(), "No new programs found.")
        rc, out, _e = self.run_cli("adopt", "--rescan")
        self.assertIn("adopted: Acme Studio", out)


if __name__ == "__main__":
    unittest.main()
