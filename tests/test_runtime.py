"""Tests for winbridge.runtime. No network, no real wine/umu: everything external is mocked."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from winbridge import models, paths, runtime
from winbridge.models import App


# --------------------------------------------------------------------------- helpers

class FakeResp(io.BytesIO):
    def __init__(self, data: bytes, url: str):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}
        self._url = url

    def geturl(self) -> str:
        return self._url


def fake_urlopen(table: dict[str, bytes], calls: list[str] | None = None):
    def opener(req, timeout=None):
        assert timeout == runtime.NET_TIMEOUT
        url = req.full_url
        if calls is not None:
            calls.append(url)
        if url not in table:
            raise OSError(f"unexpected URL {url}")
        return FakeResp(table[url], url)
    return opener


def make_tar(entries: list[tuple], gz: bool = True) -> bytes:
    """entries: (name, kind, payload) with kind in file|dir|sym|hard|chr."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz" if gz else "w") as tf:
        for name, kind, payload in entries:
            ti = tarfile.TarInfo(name)
            if kind == "file":
                data = payload if isinstance(payload, bytes) else payload.encode()
                ti.size = len(data)
                ti.mode = 0o755
                tf.addfile(ti, io.BytesIO(data))
                continue
            if kind == "dir":
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
            elif kind == "sym":
                ti.type, ti.linkname = tarfile.SYMTYPE, payload
            elif kind == "hard":
                ti.type, ti.linkname = tarfile.LNKTYPE, payload
            elif kind == "chr":
                ti.type = tarfile.CHRTYPE
            tf.addfile(ti)
    return buf.getvalue()


class TmpPaths(unittest.TestCase):
    """Redirect every paths.* location into a temp dir and isolate the environment."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        data_home = self.root / "share"
        data = data_home / "winbridge"
        cache = self.root / "cache" / "winbridge"
        self.patches = [
            mock.patch.multiple(
                paths,
                HOME=self.root / "home",
                DATA_HOME=data_home,
                DATA_DIR=data,
                PREFIXES_DIR=data / "prefixes",
                RUNTIMES_DIR=data / "runtimes",
                APPS_FILE=data / "apps.json",
                LOG_DIR=cache / "logs",
                DOWNLOAD_DIR=cache / "downloads",
                APPLICATIONS_DIR=data_home / "applications",
                ICONS_DIR=data_home / "icons" / "hicolor" / "256x256" / "apps",
            ),
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(runtime, "BASE_VERBS", ()),  # TestBaseFonts turns it back on
        ]
        for p in self.patches:
            p.start()
        for k in ("WINEPREFIX", "WINEDLLOVERRIDES", "WINEDEBUG", "WINEARCH", "GAMEID", "PROTONPATH"):
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self._tmp.cleanup()

    def which(self, mapping: dict[str, str]):
        return mock.patch.object(runtime.shutil, "which", side_effect=lambda n: mapping.get(n))

    def fake_recipes(self, recipe=None, applied: list | None = None):
        mod = types.ModuleType("winbridge.recipes")
        mod.find_recipe = lambda exe: recipe

        def recipe_env(r):
            env = dict(r.env)
            if r.overrides:
                env["WINEDLLOVERRIDES"] = ";".join(f"{k}={v}" for k, v in sorted(r.overrides.items()))
            return env

        def apply_recipe(r, prefix, run_winetricks):
            for verb in r.winetricks:
                ok = run_winetricks(Path(prefix), [verb])
                if applied is not None:
                    applied.append((verb, ok))

        mod.recipe_env = recipe_env
        mod.apply_recipe = apply_recipe
        return mock.patch.dict(sys.modules, {"winbridge.recipes": mod})


def recipe(**kw):
    base = dict(match="x.exe", winetricks=[], env={}, overrides={}, runner="auto", notes="")
    base.update(kw)
    return types.SimpleNamespace(**base)


def no_runtime():
    return mock.patch.multiple(runtime, find_umu=mock.DEFAULT, latest_proton=mock.DEFAULT)


# --------------------------------------------------------------------------- prefixes

class TestPrefixes(TmpPaths):
    def test_new_prefix_deterministic_and_lazy(self):
        a = runtime.new_prefix("My Game!")
        self.assertEqual(a, runtime.new_prefix("My Game!"))
        self.assertEqual(a.parent, paths.PREFIXES_DIR)
        self.assertRegex(a.name, r"^my-game-[0-9a-f]{10}$")
        self.assertFalse(a.exists())
        self.assertNotEqual(runtime.new_prefix("x", key="1"), runtime.new_prefix("x", key="2"))

    def test_prefix_per_exe_directory(self):
        d1, d2 = self.root / "a" / "Game", self.root / "b" / "Game"
        p1 = runtime.prefix_for_exe(d1 / "x.exe")
        self.assertEqual(p1, runtime.prefix_for_exe(d1 / "y.exe"))
        self.assertNotEqual(p1, runtime.prefix_for_exe(d2 / "x.exe"))
        self.assertTrue(p1.name.startswith("game-"))

    def test_exe_inside_existing_prefix_reuses_it(self):
        prefix = paths.PREFIXES_DIR / "game-abc"
        exe = prefix / "drive_c" / "Program Files" / "Game" / "launcher.exe"
        exe.parent.mkdir(parents=True)
        (prefix / "system.reg").write_text("")
        self.assertEqual(runtime.prefix_for_exe(exe), prefix)
        self.assertEqual(runtime.containing_prefix(exe), prefix)
        self.assertIsNone(runtime.containing_prefix(self.root / "x" / "drive_c" / "a.exe"))

    def test_looks_like_installer(self):
        self.assertTrue(runtime.looks_like_installer("/d/Setup.exe"))
        self.assertTrue(runtime.looks_like_installer("/d/x.MSI"))
        self.assertTrue(runtime.looks_like_installer("/d/SteamInstaller.exe"))
        self.assertFalse(runtime.looks_like_installer("/d/game.exe"))
        self.assertFalse(runtime.looks_like_installer("/d/uninstall.exe"))
        self.assertFalse(runtime.looks_like_installer("/d/unins000.exe"))
        prefix = paths.PREFIXES_DIR / "g"
        (prefix / "drive_c").mkdir(parents=True)
        (prefix / "system.reg").write_text("")
        self.assertFalse(runtime.looks_like_installer(prefix / "drive_c" / "Game" / "setup.exe"))

    def test_slug_cannot_escape(self):
        p = runtime.new_prefix("../../etc")
        self.assertEqual(p.parent, paths.PREFIXES_DIR)


# --------------------------------------------------------------------------- runtimes discovery

class TestDiscovery(TmpPaths):
    def test_find_umu_prefers_path(self):
        with self.which({"umu-run": "/usr/bin/umu-run"}):
            self.assertEqual(runtime.find_umu(), Path("/usr/bin/umu-run"))

    def test_find_umu_local(self):
        local = paths.RUNTIMES_DIR / "umu" / "umu-run"
        with self.which({}):
            self.assertIsNone(runtime.find_umu())
            local.parent.mkdir(parents=True)
            local.write_text("#!/bin/sh\n")
            self.assertIsNone(runtime.find_umu())  # not executable
            local.chmod(0o755)
            self.assertEqual(runtime.find_umu(), local)

    def test_latest_proton_orders_by_version(self):
        base = paths.RUNTIMES_DIR / "proton-ge"
        for name in ("GE-Proton9-27", "GE-Proton10-3", "GE-Proton10-12", ".staging-x", "GE-Proton11-1"):
            (base / name).mkdir(parents=True)
            if name != "GE-Proton11-1":  # incomplete: no proton script
                (base / name / "proton").write_text("")
        self.assertEqual(runtime.latest_proton(), base / "GE-Proton10-12")

    def test_latest_proton_none(self):
        self.assertIsNone(runtime.latest_proton())


# --------------------------------------------------------------------------- build_command

class TestBuildCommand(TmpPaths):
    def setUp(self):
        super().setUp()
        self.exe = self.root / "games" / "Game" / "game.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"MZ")
        self.proton = paths.RUNTIMES_DIR / "proton-ge" / "GE-Proton10-12"

    def test_proton_mode(self):
        with self.fake_recipes(None), \
                mock.patch.object(runtime, "find_umu", return_value=Path("/u/umu-run")), \
                mock.patch.object(runtime, "latest_proton", return_value=self.proton):
            argv, env = runtime.build_command(self.exe, ["-x", "a b"])
        self.assertEqual(argv, ["/u/umu-run", str(self.exe), "-x", "a b"])
        self.assertEqual(env["GAMEID"], "umu-0")
        self.assertEqual(env["PROTONPATH"], str(self.proton))
        self.assertEqual(env["PROTON_VERB"], "waitforexitandrun")
        self.assertEqual(env["WINEPREFIX"], str(runtime.prefix_for_exe(self.exe)))
        self.assertEqual(env["WINEDLLOVERRIDES"], "winemenubuilder.exe=d")
        self.assertEqual(env["WINEDEBUG"], "-all")

    def test_wine_fallback(self):
        os.environ["WINEPREFIX"] = "/somewhere/else"
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = self.proton
            argv, env = runtime.build_command(str(self.exe))
        self.assertEqual(argv, ["/usr/bin/wine", str(self.exe)])
        self.assertEqual(env["WINEPREFIX"], str(runtime.prefix_for_exe(self.exe)))
        self.assertEqual(env["WINEARCH"], "win64")
        self.assertEqual(env["WINEDLLOVERRIDES"], "winemenubuilder.exe=d")
        self.assertNotIn("PROTONPATH", env)
        # wine only creates the last path component of WINEPREFIX itself
        self.assertTrue(Path(env["WINEPREFIX"]).parent.is_dir())

    def test_wine64_only(self):
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine64": "/usr/bin/wine64"}):
            m["find_umu"].return_value = None
            argv, _env = runtime.build_command(str(self.exe))
        self.assertEqual(argv[0], "/usr/bin/wine64")

    def test_winearch_not_forced_on_existing_prefix(self):
        prefix = runtime.prefix_for_exe(self.exe)
        prefix.mkdir(parents=True)
        (prefix / "system.reg").write_text("")
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            _argv, env = runtime.build_command(self.exe)
        self.assertNotIn("WINEARCH", env)

    def test_msi_and_bat_case_insensitive(self):
        msi = self.exe.with_name("Setup.MSI")
        bat = self.exe.with_name("run.Bat")
        win_msi = "Z:" + str(msi).replace("/", "\\")
        win_bat = "Z:" + str(bat).replace("/", "\\")
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            self.assertEqual(runtime.build_command(msi)[0], ["/usr/bin/wine", "msiexec", "/i", win_msi])
            self.assertEqual(runtime.build_command(bat)[0], ["/usr/bin/wine", "cmd", "/c", win_bat])
            m["find_umu"].return_value = Path("/u/umu-run")
            m["latest_proton"].return_value = self.proton
            self.assertEqual(runtime.build_command(msi)[0],
                             ["/u/umu-run", runtime.UMU_MSIEXEC, "/i", win_msi])
            self.assertEqual(runtime.build_command(bat)[0], ["/u/umu-run", runtime.UMU_CMD, "/c", win_bat])

    def test_recipe_and_app_env(self):
        r = recipe(env={"DXVK_ASYNC": "1", "FOO": "recipe"}, overrides={"d3d9": "n,b"})
        app = App(id="g", name="G", exe=str(self.exe), prefix=str(self.root / "pfx"),
                  env={"FOO": "app", "WINEDLLOVERRIDES": "d3d9=b"})
        with self.fake_recipes(r), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            _argv, env = runtime.build_command(app, [])
        self.assertEqual(env["DXVK_ASYNC"], "1")
        self.assertEqual(env["FOO"], "app")
        self.assertEqual(env["WINEPREFIX"], str(self.root / "pfx"))
        self.assertEqual(env["WINEDLLOVERRIDES"], "winemenubuilder.exe=d;d3d9=b")

    def test_runner_wine_forced(self):
        app = App(id="g", name="G", exe=str(self.exe), prefix=str(self.root / "pfx"), runner="wine")
        with self.fake_recipes(None), \
                mock.patch.object(runtime, "find_umu", return_value=Path("/u/umu-run")), \
                mock.patch.object(runtime, "latest_proton", return_value=self.proton), \
                self.which({"wine": "/usr/bin/wine"}):
            argv, _env = runtime.build_command(app)
        self.assertEqual(argv[0], "/usr/bin/wine")

    def test_recipe_runner_wine(self):
        with self.fake_recipes(recipe(runner="wine")), \
                mock.patch.object(runtime, "find_umu", return_value=Path("/u/umu-run")), \
                mock.patch.object(runtime, "latest_proton", return_value=self.proton), \
                self.which({"wine": "/usr/bin/wine"}):
            argv, _env = runtime.build_command(self.exe)
        self.assertEqual(argv[0], "/usr/bin/wine")

    def test_registered_exe_uses_app_prefix(self):
        models.add_app(App(id="g", name="G", exe=str(self.exe), prefix=str(self.root / "pfx")))
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            _argv, env = runtime.build_command(self.exe)
        self.assertEqual(env["WINEPREFIX"], str(self.root / "pfx"))

    def test_no_runtime_at_all(self):
        with self.fake_recipes(None), no_runtime() as m, self.which({}):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            with self.assertRaises(RuntimeError):
                runtime.build_command(self.exe)


# --------------------------------------------------------------------------- archives

class TestSafeExtract(TmpPaths):
    def extract(self, entries):
        arc = self.root / "a.tar.gz"
        arc.write_bytes(make_tar(entries))
        dest = self.root / "out"
        runtime._safe_extract(arc, dest)
        return dest

    def test_good_archive(self):
        dest = self.extract([("top", "dir", None), ("top/bin/x", "file", "hi"),
                             ("top/lib/y", "sym", "../bin/x")])
        self.assertEqual((dest / "top/lib/y").read_text(), "hi")
        self.assertTrue(os.access(dest / "top/bin/x", os.X_OK))

    def test_rejects_bad_members(self):
        bad = [
            [("../evil", "file", "x")],
            [("a/../../evil", "file", "x")],
            [("/abs", "file", "x")],
            [("a", "sym", "/etc/passwd")],
            [("a/b", "sym", "../../outside")],
            [("h", "hard", "../outside")],
            [("dev", "chr", None)],
        ]
        for entries in bad:
            with self.subTest(entries=entries):
                with self.assertRaises((runtime.UnsafeArchiveError, tarfile.TarError)):
                    self.extract(entries)
        self.assertFalse((self.root / "evil").exists())
        self.assertFalse((self.root / "outside").exists())

    def test_symlink_then_write_through_rejected(self):
        # A symlink pointing outside followed by a file written "through" it.
        with self.assertRaises((runtime.UnsafeArchiveError, tarfile.TarError)):
            self.extract([("link", "sym", ".."), ("link/escaped", "file", "x")])
        self.assertFalse((self.root / "escaped").exists())


# --------------------------------------------------------------------------- downloads

PROTON_TAG = "GE-Proton10-12"


class TestEnsureProton(TmpPaths):
    def release(self, tar: bytes, sha: str, arch_suffix: str = "-x86_64", with_digest: bool = False):
        name = f"{PROTON_TAG}{arch_suffix}.tar.gz"
        tar_url = f"https://example.invalid/{name}"
        sum_url = f"https://example.invalid/{PROTON_TAG}{arch_suffix}.sha512sum"
        asset = {"name": name, "browser_download_url": tar_url, "size": len(tar)}
        if with_digest:
            asset["digest"] = "sha256:" + hashlib.sha256(tar).hexdigest()
        rel = {"tag_name": PROTON_TAG, "assets": [
            asset,
            {"name": f"{PROTON_TAG}{arch_suffix}.sha512sum", "browser_download_url": sum_url, "size": 10},
            {"name": f"{PROTON_TAG}-aarch64.tar.gz", "browser_download_url": "https://example.invalid/arm",
             "size": 1},
        ]}
        return {
            runtime.PROTON_RELEASES_URL: json.dumps(rel).encode(),
            tar_url: tar,
            sum_url: f"{sha}  {name}\n".encode(),
        }

    def proton_tar(self):
        top = f"{PROTON_TAG}-x86_64"
        return make_tar([(top, "dir", None), (f"{top}/proton", "file", "#!/usr/bin/env python3\n"),
                         (f"{top}/files/bin/wineserver", "file", "x")])

    def run_ensure(self, table, calls=None):
        msgs: list[str] = []
        with mock.patch.object(runtime.urllib.request, "urlopen", side_effect=fake_urlopen(table, calls)), \
                mock.patch.object(runtime, "_machine", return_value="x86_64"):
            return runtime.ensure_proton(msgs.append), msgs

    def test_install_verified(self):
        tar = self.proton_tar()
        result, msgs = self.run_ensure(self.release(tar, hashlib.sha512(tar).hexdigest()))
        dest = paths.RUNTIMES_DIR / "proton-ge" / PROTON_TAG
        self.assertEqual(result, dest)
        self.assertTrue((dest / "proton").is_file())
        self.assertEqual([p.name for p in dest.parent.iterdir()], [PROTON_TAG])  # no staging left
        self.assertEqual(list(paths.DOWNLOAD_DIR.iterdir()), [])  # download cleaned
        self.assertTrue(any("%" in m for m in msgs))
        self.assertEqual(runtime.latest_proton(), dest)

    def test_checksum_mismatch(self):
        tar = self.proton_tar()
        result, _msgs = self.run_ensure(self.release(tar, "0" * 128))
        self.assertIsNone(result)
        self.assertFalse((paths.RUNTIMES_DIR / "proton-ge" / PROTON_TAG).exists())
        self.assertEqual(list(paths.DOWNLOAD_DIR.iterdir()), [])

    def test_digest_mismatch_even_if_sha512_ok(self):
        tar = self.proton_tar()
        table = self.release(tar, hashlib.sha512(tar).hexdigest(), with_digest=True)
        rel = json.loads(table[runtime.PROTON_RELEASES_URL])
        rel["assets"][0]["digest"] = "sha256:" + "0" * 64
        table[runtime.PROTON_RELEASES_URL] = json.dumps(rel).encode()
        result, _ = self.run_ensure(table)
        self.assertIsNone(result)

    def test_legacy_asset_name(self):
        tar = self.proton_tar()
        result, _ = self.run_ensure(self.release(tar, hashlib.sha512(tar).hexdigest(), arch_suffix=""))
        self.assertTrue((result / "proton").is_file())

    def test_already_installed_no_download(self):
        dest = paths.RUNTIMES_DIR / "proton-ge" / PROTON_TAG
        dest.mkdir(parents=True)
        (dest / "proton").write_text("")
        calls: list[str] = []
        table = {runtime.PROTON_RELEASES_URL: json.dumps({"tag_name": PROTON_TAG, "assets": []}).encode()}
        result, _ = self.run_ensure(table, calls)
        self.assertEqual(result, dest)
        self.assertEqual(calls, [runtime.PROTON_RELEASES_URL])

    def test_network_failure_falls_back_to_installed(self):
        old = paths.RUNTIMES_DIR / "proton-ge" / "GE-Proton9-1"
        old.mkdir(parents=True)
        (old / "proton").write_text("")
        result, msgs = self.run_ensure({})
        self.assertEqual(result, old)
        self.assertTrue(any("failed" in m for m in msgs))

    def test_bad_tag_rejected(self):
        table = {runtime.PROTON_RELEASES_URL: json.dumps({"tag_name": "../../x", "assets": []}).encode()}
        result, _ = self.run_ensure(table)
        self.assertIsNone(result)

    def test_non_https_rejected(self):
        with self.assertRaises(runtime.DownloadError):
            runtime._http_get("http://example.invalid/x")


class TestEnsureUmu(TmpPaths):
    def table(self, tar: bytes, digest: str | None):
        url = "https://example.invalid/umu-launcher-1.4.4-zipapp.tar"
        asset = {"name": "umu-launcher-1.4.4-zipapp.tar", "browser_download_url": url, "size": len(tar)}
        if digest:
            asset["digest"] = digest
        rel = {"tag_name": "1.4.4", "assets": [{"name": "umu-launcher_1.4.4.deb", "browser_download_url": "x"},
                                                 asset]}
        return {runtime.UMU_RELEASES_URL: json.dumps(rel).encode(), url: tar}

    def umu_tar(self):
        return make_tar([("umu", "dir", None), ("umu/umu-run", "file", "#!/usr/bin/env python3\n"),
                         ("umu/umu_run.py", "sym", "umu-run")], gz=False)

    def test_install(self):
        tar = self.umu_tar()
        table = self.table(tar, "sha256:" + hashlib.sha256(tar).hexdigest())
        with self.which({}), \
                mock.patch.object(runtime.urllib.request, "urlopen", side_effect=fake_urlopen(table)):
            result = runtime.ensure_umu(lambda m: None)
        self.assertEqual(result, paths.RUNTIMES_DIR / "umu" / "umu-run")
        self.assertTrue(os.access(result, os.X_OK))
        self.assertEqual([p.name for p in paths.RUNTIMES_DIR.iterdir()], ["umu"])

    def test_digest_mismatch(self):
        table = self.table(self.umu_tar(), "sha256:" + "1" * 64)
        with self.which({}), \
                mock.patch.object(runtime.urllib.request, "urlopen", side_effect=fake_urlopen(table)):
            self.assertIsNone(runtime.ensure_umu(lambda m: None))
        self.assertFalse((paths.RUNTIMES_DIR / "umu").exists())

    def test_present_on_path(self):
        with self.which({"umu-run": "/usr/bin/umu-run"}), \
                mock.patch.object(runtime.urllib.request, "urlopen") as uo:
            self.assertEqual(runtime.ensure_umu(lambda m: None), Path("/usr/bin/umu-run"))
        uo.assert_not_called()


# --------------------------------------------------------------------------- run_exe / launch

class TestRunExe(TmpPaths):
    def setUp(self):
        super().setUp()
        self.exe = self.root / "dl" / "tool.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"MZ")

    def test_detached(self):
        proc = mock.Mock(pid=42)
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=proc) as popen:
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            self.assertIs(runtime.run_exe(self.exe, ["--a"]), proc)
        argv = popen.call_args.args[0]
        kw = popen.call_args.kwargs
        self.assertEqual(argv, ["/usr/bin/wine", str(self.exe), "--a"])
        self.assertTrue(kw["start_new_session"])
        self.assertNotIn("shell", kw)
        self.assertEqual(kw["cwd"], str(self.exe.parent))
        self.assertEqual(kw["env"]["WINEPREFIX"], str(runtime.prefix_for_exe(self.exe)))
        logs = list(paths.LOG_DIR.glob("tool-*.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("tool.exe", logs[0].read_text())

    def test_wait_returns_code(self):
        proc = mock.Mock()
        proc.wait.return_value = 3
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=proc) as popen:
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            self.assertEqual(runtime.run_exe(self.exe, wait=True), 3)
        self.assertFalse(popen.call_args.kwargs["start_new_session"])

    def test_missing_exe(self):
        with self.assertRaises(FileNotFoundError):
            runtime.run_exe(self.root / "nope.exe")

    def test_recipe_winetricks_via_umu(self):
        applied: list = []
        proton = paths.RUNTIMES_DIR / "proton-ge" / "GE-Proton10-1"
        runs: list[list[str]] = []

        def fake_run(argv, **kw):
            runs.append(argv)
            self.assertEqual(kw["env"]["WINEPREFIX"], str(runtime.prefix_for_exe(self.exe)))
            return mock.Mock(returncode=0)

        with self.fake_recipes(recipe(winetricks=["vcrun2019", "--bad"]), applied), \
                mock.patch.object(runtime, "find_umu", return_value=Path("/u/umu-run")), \
                mock.patch.object(runtime, "latest_proton", return_value=proton), \
                mock.patch.object(runtime.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=mock.Mock()):
            runtime.run_exe(self.exe)
        self.assertEqual(runs, [["/u/umu-run", "winetricks", "-q", "vcrun2019"]])
        self.assertEqual(applied, [("vcrun2019", True), ("--bad", True)])  # invalid verb skipped, not run

    def test_launch_app(self):
        models.add_app(App(id="tool", name="Tool", exe=str(self.exe), prefix=str(self.root / "pfx"),
                           args=["-w"]))
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=mock.Mock()) as popen:
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            runtime.launch_app("tool")
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/wine", str(self.exe), "-w"])
        self.assertEqual(popen.call_args.kwargs["env"]["WINEPREFIX"], str(self.root / "pfx"))
        with self.assertRaises(KeyError):
            runtime.launch_app("missing")


# --------------------------------------------------------------------------- install / delete

class TestInstallExe(TmpPaths):
    def setUp(self):
        super().setUp()
        self.installer = self.root / "dl" / "SuperApp_Setup.exe"
        self.installer.parent.mkdir(parents=True)
        self.installer.write_bytes(b"MZ")
        self.entries: list[App] = []
        self.icons: list[Path] = []

        lnk = types.ModuleType("winbridge.lnk")
        lnk.parse_lnk = lambda p: Path(p).read_text() or None  # fake .lnk = target path text

        def win_to_host(prefix, win):
            rel = win[3:].replace("\\", "/")
            return Path(prefix) / "drive_c" / rel

        lnk.win_to_host = win_to_host
        icons = types.ModuleType("winbridge.icons")

        def extract_icon(exe, out):
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            Path(out).write_bytes(b"\x89PNG")
            self.icons.append(Path(exe))
            return True

        icons.extract_icon = extract_icon
        integ = types.ModuleType("winbridge.integration")
        integ.write_app_entry = lambda app: self.entries.append(app)
        integ.removed = []
        integ.remove_app_entry = lambda app_id: integ.removed.append(app_id)
        self.integ = integ
        self.mods = mock.patch.dict(sys.modules, {"winbridge.lnk": lnk, "winbridge.icons": icons,
                                                  "winbridge.integration": integ})
        self.mods.start()
        self.addCleanup(self.mods.stop)

    def run_install(self, installer_effect):
        calls: list[list[str]] = []

        def fake_run(argv, **kw):
            calls.append(argv)
            prefix = Path(kw["env"]["WINEPREFIX"])
            self.assertNotIn("shell", kw)
            if argv[1:3] == ["wineboot", "--init"]:
                # prefix init creates stock wine programs that must NOT become apps
                (prefix / "drive_c/Program Files/Internet Explorer").mkdir(parents=True)
                (prefix / "drive_c/Program Files/Internet Explorer/iexplore.exe").write_bytes(b"MZ")
                (prefix / "drive_c/Program Files/Windows NT").mkdir(parents=True)
                (prefix / "drive_c/Program Files/Windows NT/stock.exe").write_bytes(b"MZ")
                (prefix / "system.reg").write_text("")
            elif str(self.installer) in argv:
                installer_effect(prefix)
            return mock.Mock(returncode=0)

        with self.fake_recipes(None), no_runtime() as m, \
                self.which({"wine": "/usr/bin/wine", "wineserver": "/usr/bin/wineserver"}), \
                mock.patch.object(runtime.subprocess, "run", side_effect=fake_run):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            apps = runtime.install_exe(self.installer, progress=lambda _m: None)
        return apps, calls

    @staticmethod
    def put(prefix: Path, rel: str, content: bytes | str = b"MZ"):
        p = prefix / "drive_c" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            p.write_text(content)
        else:
            p.write_bytes(content)

    def test_shortcuts(self):
        def effect(prefix):
            self.put(prefix, "Program Files/Super App/super.exe", b"MZ" * 100)
            self.put(prefix, "Program Files/Super App/unins000.exe")
            self.put(prefix, "Program Files/Super App/tools/editor.exe")
            sm = "users/steamuser/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Super App"
            self.put(prefix, f"{sm}/Super App.lnk", "C:\\Program Files\\Super App\\super.exe")
            self.put(prefix, f"{sm}/Uninstall Super App.lnk", "C:\\Program Files\\Super App\\unins000.exe")
            self.put(prefix, f"{sm}/Super Editor.lnk", "C:\\Program Files\\Super App\\tools\\editor.exe")
            self.put(prefix, f"{sm}/Broken.lnk", "C:\\Program Files\\Missing\\gone.exe")
            self.put(prefix, "users/Public/Desktop/Super App.lnk", "C:\\Program Files\\Super App\\super.exe")

        apps, calls = self.run_install(effect)
        self.assertEqual(sorted(a.name for a in apps), ["Super App", "Super Editor"])
        prefix = Path(apps[0].prefix)
        self.assertEqual(prefix.parent, paths.PREFIXES_DIR)
        self.assertTrue(prefix.name.startswith("superapp-setup-"))
        reg = models.load_apps()
        self.assertEqual(set(reg), {"super-app", "super-editor"})
        app = reg["super-app"]
        self.assertEqual(Path(app.exe), prefix / "drive_c/Program Files/Super App/super.exe")
        self.assertEqual(app.icon, str(paths.ICONS_DIR / "winbridge-super-app.png"))
        self.assertTrue(Path(app.icon).is_file())
        self.assertEqual(sorted(a.id for a in self.entries), ["super-app", "super-editor"])
        self.assertTrue(all(a.icon for a in self.entries))
        self.assertEqual(calls[0][1:], ["wineboot", "--init"])
        self.assertIn(["/usr/bin/wine", str(self.installer)], calls)
        self.assertIn(["/usr/bin/wineserver", "-w"], calls)

    def test_exe_fallback_without_shortcuts(self):
        def effect(prefix):
            self.put(prefix, "Program Files (x86)/Tool/tool.exe", b"MZ" * 50)
            self.put(prefix, "Program Files (x86)/Tool/vc_redist.x64.exe")
            self.put(prefix, "Program Files (x86)/Tool/sub/helper2.exe")

        apps, _ = self.run_install(effect)
        self.assertEqual([a.name for a in apps], ["tool"])

    def test_nothing_installed_removes_prefix(self):
        apps, _ = self.run_install(lambda prefix: None)
        self.assertEqual(apps, [])
        self.assertEqual(list(paths.PREFIXES_DIR.iterdir()), [])
        self.assertEqual(models.load_apps(), {})

    def test_reinstall_gets_fresh_prefix(self):
        def effect(prefix):
            self.put(prefix, "Program Files/A/a.exe")
        a1, _ = self.run_install(effect)
        a2, _ = self.run_install(effect)
        self.assertNotEqual(a1[0].prefix, a2[0].prefix)
        self.assertEqual({a1[0].id, a2[0].id}, {"a", "a-2"})


class TestDeleteApp(TmpPaths):
    def setUp(self):
        super().setUp()
        self.removed: list[str] = []
        integ = types.ModuleType("winbridge.integration")
        integ.remove_app_entry = self.removed.append
        p = mock.patch.dict(sys.modules, {"winbridge.integration": integ})
        p.start()
        self.addCleanup(p.stop)
        self.kill = mock.patch.object(runtime, "kill_prefix").start()
        self.addCleanup(mock.patch.stopall)

    def mkapp(self, app_id: str, prefix: Path) -> App:
        prefix.mkdir(parents=True, exist_ok=True)
        (prefix / "drive_c").mkdir(exist_ok=True)
        app = App(id=app_id, name=app_id, exe=str(prefix / "x.exe"), prefix=str(prefix))
        models.add_app(app)
        return app

    def test_purges_unshared_prefix(self):
        pfx = paths.PREFIXES_DIR / "a-1"
        self.mkapp("a", pfx)
        # dosdevices-style symlink to host root must be unlinked, never followed
        os.symlink("/", pfx / "z:")
        runtime.delete_app("a")
        self.assertFalse(pfx.exists())
        self.assertEqual(models.load_apps(), {})
        self.assertEqual(self.removed, ["a"])
        self.kill.assert_called_once()

    def test_keeps_shared_prefix(self):
        pfx = paths.PREFIXES_DIR / "shared"
        self.mkapp("a", pfx)
        self.mkapp("b", pfx)
        runtime.delete_app("a")
        self.assertTrue(pfx.is_dir())
        self.assertEqual(set(models.load_apps()), {"b"})
        self.kill.assert_not_called()

    def test_keep_prefix_flag(self):
        pfx = paths.PREFIXES_DIR / "k"
        self.mkapp("k", pfx)
        runtime.delete_app("k", purge_prefix=False)
        self.assertTrue(pfx.is_dir())

    def test_refuses_prefix_outside_prefixes_dir(self):
        outside = self.root / "important"
        self.mkapp("o", outside)
        runtime.delete_app("o")
        self.assertTrue(outside.is_dir())
        self.assertEqual(models.load_apps(), {})

    def test_refuses_prefixes_dir_itself(self):
        self.mkapp("r", paths.PREFIXES_DIR)
        runtime.delete_app("r")
        self.assertTrue(paths.PREFIXES_DIR.is_dir())

    def test_unknown_app_is_noop(self):
        runtime.delete_app("ghost")
        self.assertEqual(self.removed, ["ghost"])


class TestKillPrefix(TmpPaths):
    def test_wineserver_k(self):
        pfx = self.root / "pfx"
        pfx.mkdir()
        app = App(id="a", name="a", exe="x", prefix=str(pfx), runner="wine")
        with self.which({"wineserver": "/usr/bin/wineserver"}), \
                mock.patch.object(runtime.subprocess, "run") as run:
            runtime.kill_prefix(app)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["/usr/bin/wineserver", "-k"])
        self.assertEqual(run.call_args.kwargs["env"]["WINEPREFIX"], str(pfx))


if __name__ == "__main__":
    unittest.main()


class TestImportRegedits(TmpPaths):
    def _ctx(self, prefix):
        return runtime._Ctx(mode="wine", prefix=prefix, env={}, wine="/usr/bin/wine")

    def test_import_runs_regedit_once(self):
        from winbridge import lutris
        prefix = self.root / "pfx"
        prefix.mkdir()
        edits = [lutris.RegEdit(path="HKEY_CURRENT_USER\\Software\\Wine", key="Version", value="win10", type="REG_SZ")]
        with mock.patch.object(runtime, "_run_logged", return_value=0) as run:
            runtime._import_regedits(edits, prefix, self._ctx(prefix))
            runtime._import_regedits(edits, prefix, self._ctx(prefix))
        self.assertEqual(run.call_count, 1)
        argv = run.call_args[0][0]
        self.assertEqual(argv[:3], ["/usr/bin/wine", "regedit", "/S"])
        self.assertTrue(argv[3].startswith("Z:\\"))

    def test_failed_import_is_retried(self):
        from winbridge import lutris
        prefix = self.root / "pfx"
        prefix.mkdir()
        edits = [lutris.RegEdit(path="HKEY_CURRENT_USER\\Software\\Wine", key="Version", value="win10", type="REG_SZ")]
        with mock.patch.object(runtime, "_run_logged", return_value=1) as run:
            runtime._import_regedits(edits, prefix, self._ctx(prefix))
            runtime._import_regedits(edits, prefix, self._ctx(prefix))
        self.assertEqual(run.call_count, 2)


# --------------------------------------------------------------------------- base fonts, per-app tools

class FakeIntegration(TmpPaths):
    """_register needs icons + integration; fake both."""

    def setUp(self):
        super().setUp()
        icons = types.ModuleType("winbridge.icons")
        icons.extract_icon = lambda exe, out: False
        integ = types.ModuleType("winbridge.integration")
        self.entries: list[App] = []
        integ.write_app_entry = lambda app: self.entries.append(app)
        integ.remove_app_entry = lambda app_id: None
        p = mock.patch.dict(sys.modules, {"winbridge.icons": icons, "winbridge.integration": integ})
        p.start()
        self.addCleanup(p.stop)
        self.exe = self.root / "games" / "Cool Game" / "Cool Game.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"MZ")


class TestBaseFonts(TmpPaths):
    def setUp(self):
        super().setUp()
        self.exe = self.root / "dl" / "tool.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"MZ")
        for p in (mock.patch.object(runtime, "BASE_VERBS", ("corefonts",)),
                  mock.patch.object(runtime, "_base_enabled", return_value=True)):
            p.start()
            self.addCleanup(p.stop)

    def run_once(self, rc: int = 0) -> list[list[str]]:
        runs: list[list[str]] = []

        def fake_run(argv, **kw):
            runs.append(argv)
            return mock.Mock(returncode=rc)

        with self.fake_recipes(None), no_runtime() as m, \
                self.which({"wine": "/usr/bin/wine", "winetricks": "/usr/bin/winetricks"}), \
                mock.patch.object(runtime.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=mock.Mock()):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            runtime.run_exe(self.exe)
        return runs

    def test_installed_once(self):
        self.assertEqual(self.run_once(), [["/usr/bin/winetricks", "-q", "corefonts"]])
        prefix = runtime.prefix_for_exe(self.exe)
        self.assertEqual((prefix / runtime.BASE_MARKER).read_text().split(), ["corefonts"])
        self.assertEqual(self.run_once(), [])

    def test_failure_waits_a_day(self):
        self.assertEqual(len(self.run_once(rc=1)), 1)
        self.assertEqual(self.run_once(rc=0), [])  # failed marker is fresh: no retry yet
        failed = runtime.prefix_for_exe(self.exe) / (runtime.BASE_MARKER + "-failed")
        old = failed.stat().st_mtime - runtime.BASE_RETRY_SECONDS - 1
        os.utime(failed, (old, old))
        self.assertEqual(len(self.run_once(rc=0)), 1)
        self.assertFalse(failed.exists())

    def test_switched_off(self):
        with mock.patch.object(runtime, "_base_enabled", return_value=False):
            self.assertEqual(self.run_once(), [])

    def test_records_source_of_plain_run(self):
        self.run_once()
        self.assertEqual(runtime.prefix_source(runtime.prefix_for_exe(self.exe)), self.exe)


class TestLaunchOptions(TmpPaths):
    def setUp(self):
        super().setUp()
        self.exe = self.root / "g" / "game.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"MZ")
        self.prefix = self.root / "pfx"
        self.proton = paths.RUNTIMES_DIR / "proton-ge" / "GE-Proton10-1"

    def build(self, app: App, which: dict[str, str]):
        with self.fake_recipes(None), \
                mock.patch.object(runtime, "find_umu", return_value=Path("/u/umu-run")), \
                mock.patch.object(runtime, "latest_proton", return_value=self.proton), \
                self.which(which):
            return runtime.build_command(app)

    def test_auto_keeps_wine_prefix_on_wine(self):
        self.prefix.mkdir()
        (self.prefix / "system.reg").write_text("")
        app = App(id="g", name="G", exe=str(self.exe), prefix=str(self.prefix))
        argv, _env = self.build(app, {"wine": "/usr/bin/wine"})
        self.assertEqual(argv[0], "/usr/bin/wine")
        (self.prefix / "config_info").write_text("")
        self.assertEqual(runtime.prefix_runner(self.prefix), "proton")
        argv, _env = self.build(app, {"wine": "/usr/bin/wine"})
        self.assertEqual(argv[0], "/u/umu-run")

    def test_gamemode_and_mangohud(self):
        app = App(id="g", name="G", exe=str(self.exe), prefix=str(self.prefix), gamemode=True, mangohud=True)
        argv, env = self.build(app, {"gamemoderun": "/usr/bin/gamemoderun"})
        self.assertEqual(argv[:2], ["/usr/bin/gamemoderun", "/u/umu-run"])
        self.assertEqual(env["MANGOHUD"], "1")
        argv, _env = self.build(app, {})  # gamemode not installed: just run
        self.assertEqual(argv[0], "/u/umu-run")

    def test_old_registry_entries_load(self):
        paths.DATA_DIR.mkdir(parents=True)
        paths.APPS_FILE.write_text(json.dumps({"apps": [
            {"id": "a", "name": "A", "exe": "/a.exe", "prefix": "/p", "runner": "auto", "args": [],
             "icon": "", "env": {}}]}))
        app = models.get_app("a")
        self.assertFalse(app.gamemode)
        self.assertFalse(app.mangohud)


class TestAppTools(FakeIntegration):
    def setUp(self):
        super().setUp()
        self.app = App(id="cool", name="Cool", exe=str(self.exe), prefix=str(self.root / "pfx"))
        models.add_app(self.app)

    def test_run_tool(self):
        proton = paths.RUNTIMES_DIR / "proton-ge" / "GE-Proton10-1"
        with self.fake_recipes(None), \
                mock.patch.object(runtime, "find_umu", return_value=Path("/u/umu-run")), \
                mock.patch.object(runtime, "latest_proton", return_value=proton), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=mock.Mock()) as popen:
            runtime.run_tool(self.app, "winecfg")
        self.assertEqual(popen.call_args.args[0], ["/u/umu-run", "c:\\windows\\system32\\winecfg.exe"])
        self.assertEqual(popen.call_args.kwargs["env"]["WINEPREFIX"], self.app.prefix)
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=mock.Mock()) as popen:
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            runtime.run_tool(self.app, "regedit")
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/wine", "regedit"])
        with self.assertRaises(ValueError):
            runtime.run_tool(self.app, "rm")

    def test_run_in_prefix_uses_app_prefix(self):
        other = self.exe.with_name("patch.exe")
        other.write_bytes(b"MZ")
        with self.fake_recipes(None), no_runtime() as m, self.which({"wine": "/usr/bin/wine"}), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=mock.Mock()) as popen:
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            runtime.run_in_prefix(self.app, other, ["-x"])
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/wine", str(other), "-x"])
        self.assertEqual(popen.call_args.kwargs["env"]["WINEPREFIX"], self.app.prefix)

    def test_install_verbs(self):
        rec = types.ModuleType("winbridge.recipes")
        rec.Recipe = lambda match, winetricks: types.SimpleNamespace(match=match, winetricks=winetricks)
        rec.find_recipe = lambda exe: None
        rec.recipe_env = lambda r: {}

        def apply_recipe(r, prefix, run):
            for v in r.winetricks:
                run(prefix, [v])
        rec.apply_recipe = apply_recipe
        runs: list[list[str]] = []

        def fake_run(argv, **kw):
            runs.append(argv)
            return mock.Mock(returncode=1 if "d3dx9" in argv else 0)

        with mock.patch.dict(sys.modules, {"winbridge.recipes": rec}), no_runtime() as m, \
                self.which({"wine": "/usr/bin/wine", "winetricks": "/usr/bin/winetricks"}), \
                mock.patch.object(runtime.subprocess, "run", side_effect=fake_run):
            m["find_umu"].return_value = None
            m["latest_proton"].return_value = None
            self.assertEqual(runtime.install_verbs(self.app, ["vcrun2022", "d3dx9"]), ["d3dx9"])
            with self.assertRaises(ValueError):
                runtime.install_verbs(self.app, ["--force"])
        self.assertEqual(runs, [["/usr/bin/winetricks", "-q", "vcrun2022"], ["/usr/bin/winetricks", "-q", "d3dx9"]])

    def test_update_app(self):
        app = runtime.update_app("cool", runner="wine", gamemode=True, args=["-a"], name="Cooler")
        self.assertEqual((app.runner, app.gamemode, app.args, app.name), ("wine", True, ["-a"], "Cooler"))
        self.assertEqual(models.get_app("cool").runner, "wine")
        self.assertEqual(self.entries[-1].name, "Cooler")
        with self.assertRaises(ValueError):
            runtime.update_app("cool", runner="dos")
        with self.assertRaises(ValueError):
            runtime.update_app("cool", prefix="/etc")
        with self.assertRaises(KeyError):
            runtime.update_app("nope", runner="wine")


class TestPortableAndUnused(FakeIntegration):
    def test_add_portable(self):
        with mock.patch.dict(sys.modules, {"winbridge.adopt": types.SimpleNamespace(_nice_name=lambda e: "Cool Game")}):
            app = runtime.add_portable(self.exe)
            self.assertEqual(runtime.add_portable(self.exe).id, app.id)  # second call: same app
        self.assertEqual(app.name, "Cool Game")
        self.assertEqual(Path(app.prefix), runtime.prefix_for_exe(self.exe))
        self.assertEqual(runtime.prefix_source(Path(app.prefix)), self.exe)
        self.assertEqual([a.id for a in self.entries], [app.id])

    def test_logged_exes(self):
        line = "$ /x/umu-run /home/u/Down loads/My Game/My Game.exe -w"
        self.assertEqual(list(runtime._logged_exes(line)),
                         [Path("/x/umu-run /home/u/Down loads/My Game/My Game.exe"),
                          Path("/home/u/Down loads/My Game/My Game.exe")])

    def test_unused_prefixes(self):
        used = paths.PREFIXES_DIR / "used-1"
        portable = runtime.prefix_for_exe(self.exe)
        gone_exe = self.root / "old" / "Gone.exe"
        gone = runtime.prefix_for_exe(gone_exe)
        logged = runtime.prefix_for_exe(self.root / "Some Dir" / "Run Me.exe")
        for p in (used, portable, gone, logged, paths.PREFIXES_DIR / "empty-2"):
            (p / "drive_c").mkdir(parents=True)
            (p / "drive_c" / "f").write_bytes(b"x" * 5000)
        models.add_app(App(id="u", name="U", exe="/u.exe", prefix=str(used)))
        runtime._record_source(portable, self.exe)
        runtime._record_source(gone, gone_exe)
        paths.LOG_DIR.mkdir(parents=True, exist_ok=True)
        (paths.LOG_DIR / "run-me-20260101-000000-abc.log").write_text(
            f"$ /usr/bin/wine {self.root}/Some Dir/Run Me.exe\nmore\n")
        found = {u.path.name: u for u in runtime.unused_prefixes()}
        self.assertEqual(set(found), {portable.name, gone.name, logged.name, "empty-2"})
        self.assertFalse(found[portable.name].removable)
        self.assertTrue(found[gone.name].removable)
        self.assertEqual(found[logged.name].source, self.root / "Some Dir" / "Run Me.exe")
        self.assertIsNone(found["empty-2"].source)
        self.assertGreater(found["empty-2"].size, 4000)

        with mock.patch.object(runtime, "kill_prefix"):
            runtime.delete_prefix(gone)
            with self.assertRaises(ValueError):
                runtime.delete_prefix(used)
            with self.assertRaises(ValueError):
                runtime.delete_prefix(self.root / "games")
        self.assertFalse(gone.exists())
        self.assertTrue(used.exists())
