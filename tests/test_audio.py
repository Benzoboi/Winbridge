import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from winbridge import audio, installer, recipes, runtime
from winbridge.recipes import Recipe


class AudioBase(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        own = self.root / "wineasio"
        for p in (mock.patch.object(audio, "OWN_DIR", own),
                  mock.patch.object(audio, "DLLPATH_DIR", own / "dllpath"),
                  mock.patch.object(audio, "SYSTEM_WINE_LIBS", ()),
                  mock.patch.object(audio, "wine_version", return_value=(11, 20))):
            p.start()
            self.addCleanup(p.stop)

    def fake_build(self):
        so = audio.OWN_DIR / "x86_64-unix" / audio._unix_name()
        dll = audio.OWN_DIR / "x86_64-windows" / audio.PE_NAME
        so.parent.mkdir(parents=True)
        dll.parent.mkdir(parents=True)
        so.write_bytes(b"\x7fELF")
        dll.write_bytes(b"MZ-wineasio")
        return so, dll


class Recipes(unittest.TestCase):
    def test_fl_studio_installer_and_app_want_asio(self):
        for name in ("/dl/flstudio_win64_21.1.1.3750.exe", "C:\\FL Studio 21\\FL64.exe"):
            r = recipes.find_recipe(name)
            self.assertTrue(audio.wants_asio(r), name)
            self.assertEqual(r.runner, "wine")
            self.assertIn("PIPEWIRE_QUANTUM", r.env)

    def test_unknown_audio_value_dropped(self):
        r = recipes._recipe_from_dict({"match": "x.exe", "audio": "dsound"})
        self.assertEqual(r.audio, "")
        self.assertFalse(audio.wants_asio(r))
        self.assertFalse(audio.wants_asio(None))


class Env(AudioBase):
    def test_missing_wineasio(self):
        env = {}
        self.assertIsNone(audio.find_wineasio())
        self.assertFalse(audio.apply_env(env))
        self.assertNotIn("WINEDLLPATH", env)

    def test_split_wine_uses_own_lib_dir(self):
        so, _dll = self.fake_build()
        self.assertEqual(so.name, "wineasio64.so")
        env = {"WINEDLLPATH": "/old"}
        self.assertTrue(audio.apply_env(env))
        self.assertEqual(env["WINEDLLPATH"], f"{audio.OWN_DIR}:/old")

    def test_legacy_build_ignored_on_split_wine(self):
        legacy = audio.OWN_DIR / "x86_64-unix" / audio.LEGACY_UNIX_NAME
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"\x7fELF")
        (audio.OWN_DIR / "x86_64-windows").mkdir()
        (audio.OWN_DIR / "x86_64-windows" / audio.PE_NAME).write_bytes(b"MZ")
        self.assertIsNone(audio.find_wineasio())

    def test_legacy_wine_dllpath_link_uses_builtin_name(self):
        with mock.patch.object(audio, "wine_version", return_value=(9, 0)):
            so, _dll = self.fake_build()
            self.assertEqual(so.name, audio.LEGACY_UNIX_NAME)
            env = {"WINEDLLPATH": "/old"}
            self.assertTrue(audio.apply_env(env))
            d = audio.DLLPATH_DIR
            self.assertEqual(env["WINEDLLPATH"], f"{d}:/old")
            self.assertEqual(os.readlink(d / "wineasio.dll.so"), str(so))
            self.assertTrue(audio.apply_env({}))  # idempotent
            self.assertEqual(audio.source(), audio.LEGACY_SOURCE)

    def test_system_legacy_package_shadows_and_blocks(self):
        sysdir = self.root / "usrlibwine"
        (sysdir / "x86_64-unix").mkdir(parents=True)
        (sysdir / "x86_64-unix" / audio.LEGACY_UNIX_NAME).write_bytes(b"\x7fELF")
        self.fake_build()
        msgs = []
        with mock.patch.object(audio, "SYSTEM_WINE_LIBS", (str(sysdir),)), \
                mock.patch.object(audio, "_build") as build:
            self.assertFalse(audio.apply_env({}))
            self.assertFalse(audio.ensure_wineasio(msgs.append))
        build.assert_not_called()
        self.assertIn("pacman -R wineasio", msgs[0])

    def test_split_source_selected(self):
        self.assertEqual(audio.source(), audio.SPLIT_SOURCE)
        self.assertIn("x86_64-w64-mingw32-gcc", audio.SPLIT_SOURCE.tools)


class Register(AudioBase):
    def make_prefix(self, reg_text=""):
        prefix = self.root / "pfx"
        (prefix / "drive_c" / "windows" / "system32").mkdir(parents=True)
        (prefix / "system.reg").write_text(reg_text)
        return prefix

    def test_copies_stub_and_imports_reg(self):
        _so, dll = self.fake_build()
        prefix = self.make_prefix()
        seen = {}

        def fake_run(argv, env, cwd, key, timeout):
            seen["argv"], seen["env"] = argv, env
            seen["reg"] = Path(prefix / ".winbridge-wineasio.reg").read_text()
            return 0

        with mock.patch.object(runtime, "_run_logged", side_effect=fake_run):
            self.assertTrue(audio.register(prefix, "/usr/bin/wine", {"X": "1"}))
        self.assertEqual((prefix / "drive_c/windows/system32" / audio.PE_NAME).read_bytes(), dll.read_bytes())
        self.assertEqual(seen["argv"][:3], ["/usr/bin/wine", "regedit", "/S"])
        self.assertEqual(seen["env"]["WINEPREFIX"], str(prefix))
        self.assertIn(audio.CLSID, seen["reg"])
        self.assertIn('@="wineasio64.dll"', seen["reg"])
        self.assertFalse((prefix / ".winbridge-wineasio.reg").exists())

    def test_already_registered_skips_regedit(self):
        self.fake_build()
        prefix = self.make_prefix(
            "[Software\\\\ASIO\\\\WineASIO] 1\n"
            f'"CLSID"="{audio.CLSID}"\n')
        with mock.patch.object(runtime, "_run_logged") as run:
            self.assertTrue(audio.register(prefix, "/usr/bin/wine", {}))
        run.assert_not_called()

    def test_uninitialized_prefix(self):
        self.fake_build()
        with mock.patch.object(runtime, "_run_logged") as run:
            self.assertFalse(audio.register(self.root / "none", "/usr/bin/wine", {}))
        run.assert_not_called()


class Ensure(AudioBase):
    def test_present_needs_nothing(self):
        self.fake_build()
        with mock.patch.object(installer, "install_audio_build_deps") as deps, \
                mock.patch.object(audio, "_build") as build:
            self.assertTrue(audio.ensure_wineasio(lambda _m: None))
        deps.assert_not_called()
        build.assert_not_called()

    def test_missing_tools_installs_deps_once_then_builds(self):
        with mock.patch.object(audio, "build_tools_missing", side_effect=[["gcc"], []]), \
                mock.patch.object(installer, "install_audio_build_deps") as deps, \
                mock.patch.object(audio, "_build", return_value=True) as build:
            self.assertTrue(audio.ensure_wineasio(lambda _m: None))
        deps.assert_called_once()
        build.assert_called_once()

    def test_tools_still_missing_gives_up(self):
        with mock.patch.object(audio, "build_tools_missing", return_value=["gcc"]), \
                mock.patch.object(installer, "install_audio_build_deps"), \
                mock.patch.object(audio, "_build") as build:
            self.assertFalse(audio.ensure_wineasio(lambda _m: None))
        build.assert_not_called()

    def test_bad_checksum_never_builds(self):
        dl = runtime._Downloaded(self.root / "x.tar.gz", "0" * 128, "0" * 64)
        dl.path.write_bytes(b"junk")
        with mock.patch.object(runtime, "_download", return_value=dl), \
                mock.patch.object(runtime, "_run_logged") as run:
            self.assertFalse(audio._build(lambda _m: None))
        run.assert_not_called()
        self.assertFalse(dl.path.exists())


class Script(unittest.TestCase):
    def test_arch_script(self):
        s = installer.build_audio_script("arch")
        self.assertIn("base-devel", s)
        self.assertIn("pacman -T jack", s)
        self.assertIn("PKEXEC_UID", s)
        self.assertIn("realtime audio", s)

    def test_all_known_distros_and_unknown(self):
        for d in ("debian", "fedora", "opensuse"):
            self.assertTrue(installer.build_audio_script(d).startswith("set -e"))
        self.assertIsNone(installer.build_audio_script("unknown"))


class Ctx(AudioBase):
    def setUp(self):
        super().setUp()
        self.fake_build()
        self.exe = self.root / "FL Studio 21" / "FL64.exe"
        self.exe.parent.mkdir()
        self.exe.write_bytes(b"MZ")
        self.recipe = Recipe("FL64.exe", runner="wine", audio="asio", env={"PIPEWIRE_QUANTUM": "256/48000"})
        p = mock.patch.object(runtime, "prefix_for_exe", return_value=self.root / "prefixes" / "fl")
        p.start()
        self.addCleanup(p.stop)

    def which(self, name):
        return {"wine": "/usr/bin/wine", "pw-jack": "/usr/bin/pw-jack"}.get(name)

    def test_asio_forces_wine_and_pw_jack(self):
        with mock.patch.object(runtime, "find_umu", return_value=Path("/u/umu-run")), \
                mock.patch.object(runtime, "latest_proton", return_value=Path("/p")), \
                mock.patch("shutil.which", side_effect=self.which):
            ctx = runtime._make_ctx(None, self.exe, self.recipe)
            argv = runtime._argv(ctx, self.exe, ())
        self.assertEqual(ctx.mode, "wine")
        self.assertTrue(ctx.asio)
        self.assertEqual(argv, ["/usr/bin/pw-jack", "/usr/bin/wine", str(self.exe)])
        self.assertTrue(ctx.env["WINEDLLPATH"].startswith(str(audio.OWN_DIR)))
        self.assertEqual(ctx.env["PIPEWIRE_QUANTUM"], "256/48000")

    def test_proton_layout_prefix_keeps_proton(self):
        (self.root / "prefixes" / "fl" / "pfx").mkdir(parents=True)
        with mock.patch.object(runtime, "find_umu", return_value=Path("/u/umu-run")), \
                mock.patch.object(runtime, "latest_proton", return_value=Path("/p")), \
                mock.patch("shutil.which", side_effect=self.which):
            ctx = runtime._make_ctx(None, self.exe, Recipe("FL64.exe", audio="asio"))
        self.assertEqual(ctx.mode, "proton")
        self.assertFalse(ctx.asio)


if __name__ == "__main__":
    unittest.main()
