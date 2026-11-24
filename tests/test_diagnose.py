"""Tests for winbridge.diagnose, winbridge.i18n and winbridge.firstrun. No GUI, no network, no pkexec."""
from __future__ import annotations

import os
import string
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from winbridge import diagnose, firstrun, i18n, installer, integration, paths, runtime


def make_pe(dlls: list[str] = (), dotnet: bool = False, pe64: bool = False) -> bytes:
    """Minimal PE with one section holding an import directory."""
    sec_rva, sec_raw = 0x1000, 0x200
    descs = b""
    names = b""
    names_off = 20 * (len(dlls) + 1)
    for dll in dlls:
        descs += struct.pack("<IIIII", 0, 0, 0, sec_rva + names_off + len(names), 0)
        names += dll.encode() + b"\0"
    section = descs + b"\0" * 20 + names
    section += b"\0" * (-len(section) % 0x200)
    magic, opt_size = (0x20B, 240) if pe64 else (0x10B, 224)
    nrva_off, dd_off = (108, 112) if pe64 else (92, 96)
    opt = bytearray(opt_size)
    struct.pack_into("<H", opt, 0, magic)
    struct.pack_into("<I", opt, nrva_off, 16)
    struct.pack_into("<II", opt, dd_off + 8, sec_rva if dlls else 0, len(descs))
    if dotnet:
        struct.pack_into("<II", opt, dd_off + 14 * 8, sec_rva, 72)
    coff = struct.pack("<HHIIIHH", 0x8664 if pe64 else 0x14C, 1, 0, 0, 0, opt_size, 0x102)
    sect_hdr = struct.pack("<8sIIIIIIHHI", b".idata", len(section), sec_rva, len(section), sec_raw,
                           0, 0, 0, 0, 0)
    head = bytearray(b"MZ" + b"\0" * 62)
    struct.pack_into("<I", head, 0x3C, 0x40)
    head += b"PE\0\0" + coff + opt + sect_hdr
    head += b"\0" * (sec_raw - len(head))
    return bytes(head) + section


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        p = mock.patch.multiple(paths, DATA_DIR=self.root / "data", LOG_DIR=self.root / "logs",
                                PREFIXES_DIR=self.root / "data" / "p", RUNTIMES_DIR=self.root / "data" / "r",
                                DOWNLOAD_DIR=self.root / "dl", APPLICATIONS_DIR=self.root / "apps",
                                ICONS_DIR=self.root / "icons", APPS_FILE=self.root / "data" / "apps.json")
        p.start()
        self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"WINBRIDGE_LANG": "en"})
        env.start()
        self.addCleanup(env.stop)
        self.game = self.root / "games" / "Game"
        self.game.mkdir(parents=True)

    def exe(self, name: str = "game.exe", data: bytes | None = None) -> Path:
        p = self.game / name
        p.write_bytes(make_pe() if data is None else data)
        return p


class PeInfoTests(Base):
    def test_imports_and_kind(self):
        info = diagnose.pe_info(self.exe(data=make_pe(["KERNEL32.dll", "VCRUNTIME140.dll"])))
        self.assertEqual(info.kind, "pe32")
        self.assertEqual(info.imports, ["kernel32.dll", "vcruntime140.dll"])
        self.assertFalse(info.dotnet)
        info = diagnose.pe_info(self.exe(data=make_pe(["mscoree.dll"], dotnet=True, pe64=True)))
        self.assertEqual(info.kind, "pe64")
        self.assertTrue(info.dotnet)

    def test_dos_and_garbage(self):
        self.assertEqual(diagnose.pe_info(self.exe(data=b"MZ" + b"\0" * 200)).kind, "dos16")
        self.assertIsNone(diagnose.pe_info(self.exe(data=b"not an exe at all" * 10)))
        self.assertIsNone(diagnose.pe_info(self.exe(data=b"")))
        self.assertIsNone(diagnose.pe_info(self.root / "missing.exe"))
        truncated = make_pe(["a.dll"])[:0x150]
        diagnose.pe_info(self.exe(data=truncated))  # must not raise


class DiagnoseTests(Base):
    def kind(self, exe, rc, log=""):
        d = diagnose.diagnose(exe, rc, log)
        return d.kind if d else None

    def test_success_and_unknown_exit_without_evidence(self):
        exe = self.exe()
        self.assertIsNone(diagnose.diagnose(exe, 0, "wine: Unhandled page fault"))
        self.assertIsNone(diagnose.diagnose(exe, None, "some harmless output"))

    def test_roblox_points_to_sober(self):
        self.assertEqual(self.kind(Path("/d/RobloxPlayerInstaller.exe"), None), "roblox")
        self.assertEqual(self.kind(Path("/d/RobloxPlayerBeta.exe"), 1), "roblox")
        self.assertIsNone(self.kind(Path("/d/RobloxPlayerBeta.exe"), 0))

    def test_anticheat_from_log(self):
        exe = self.exe()
        self.assertEqual(self.kind(exe, 1, "Loading EasyAntiCheat_EOS.sys"), "anticheat")
        d = diagnose.diagnose(exe, 1, "BEClient_x64.dll failed")
        self.assertIn("BattlEye", d.explanation)
        self.assertEqual(self.kind(exe, 1, "vgk.sys could not be started"), "anticheat")

    def test_anticheat_from_files_and_exe_bytes(self):
        (self.game / "EasyAntiCheat").mkdir()
        self.assertEqual(self.kind(self.exe(), 1), "anticheat")
        (self.game / "EasyAntiCheat").rmdir()
        exe = self.exe(data=make_pe() + "BattlEye".encode("utf-16-le"))
        d = diagnose.diagnose(exe, 3, "")
        self.assertEqual((d.kind, "BattlEye" in d.explanation), ("anticheat", True))

    def test_command_line_is_not_evidence(self):
        exe = self.exe()
        log = f"$ /usr/bin/wine /home/u/riot vanguard/BattlEye/{exe.name}\n"
        self.assertIsNone(diagnose.diagnose(exe, None, log))

    def test_kernel_driver(self):
        self.assertEqual(self.kind(self.exe(), 1, "err:ntoskrnl:ZwLoadDriver failed to create driver"),
                         "kernel_driver")
        self.assertEqual(self.kind(self.exe("setup.exe"), None, "winedevice.exe: driver mydrv.sys failed"),
                         "kernel_driver")

    def test_wine_could_not_start(self):
        exe = self.exe()
        self.assertEqual(self.kind(exe, 1, "wine: could not load kernel32.dll, status c0000135"), "wine_start")
        self.assertEqual(self.kind(exe, 127, ""), "wine_start")
        self.assertEqual(self.kind(exe, 1, "Traceback (most recent call last):\n  File umu_run.py"),
                         "wine_start")

    def test_32bit_and_16bit(self):
        exe = self.exe()
        self.assertEqual(self.kind(exe, 1, "it looks like wine32 is missing, you should install it."), "arch32")
        self.assertEqual(self.kind(exe, 1, "wine: Bad EXE format for Z:\\x.exe."), "arch32")
        self.assertEqual(self.kind(self.exe("old.exe", b"MZ" + b"\0" * 300), 1), "dos16")

    def test_missing_dlls_from_log(self):
        exe = self.exe()
        line = 'err:module:import_dll Library {} (which is needed by L"Z:\\\\game.exe") not found'
        d = diagnose.diagnose(exe, 53, line.format("MSVCP140.dll"))
        self.assertEqual(d.kind, "vcruntime")
        self.assertIn("MSVCP140.dll", d.explanation)
        self.assertEqual(self.kind(exe, 53, line.format("d3dx9_43.dll")), "directx")
        self.assertEqual(self.kind(exe, 53, line.format("steam_api64.dll")), "missing_dll")
        self.assertEqual(self.kind(exe, 53, line.format("mscoree.dll")), "dotnet")

    def test_exit_53_uses_pe_imports(self):
        exe = self.exe(data=make_pe(["KERNEL32.dll", "VCRUNTIME140_1.dll"]))
        d = diagnose.diagnose(exe, diagnose.DLL_NOT_FOUND_EXIT, "")
        self.assertEqual(d.kind, "vcruntime")
        self.assertIn("vcruntime140_1.dll", d.explanation)
        exe = self.exe(data=make_pe(["KERNEL32.dll", "XINPUT1_3.dll"]))
        self.assertEqual(self.kind(exe, 53), "directx")
        exe = self.exe(data=make_pe(["KERNEL32.dll"]))
        self.assertEqual(self.kind(exe, 53), "missing_dll")

    def test_dotnet(self):
        self.assertEqual(self.kind(self.exe(), 1, "Unhandled Exception: System.TypeLoadException"), "dotnet")
        exe = self.exe(data=make_pe(["mscoree.dll"], dotnet=True))
        self.assertEqual(self.kind(exe, 255), "dotnet")

    def test_vulkan(self):
        self.assertEqual(self.kind(self.exe(), 1, "err:   DXVK: No adapters found"), "vulkan")
        self.assertEqual(self.kind(self.exe(), 1, "vkCreateInstance failed: VK_ERROR_INCOMPATIBLE_DRIVER"),
                         "vulkan")

    def test_generic_crash(self):
        d = diagnose.diagnose(self.exe(), 5, "wine: Unhandled page fault on read access")
        self.assertEqual(d.kind, "crash")
        self.assertIn("5", d.explanation)
        self.assertIn("game.exe", d.title)
        self.assertEqual(len(d.as_tuple()), 3)
        self.assertIn(d.suggestion, d.body())

    def test_hungarian(self):
        with mock.patch.dict(os.environ, {"WINBRIDGE_LANG": "", "LC_ALL": "", "LC_MESSAGES": "",
                                          "LANG": "hu_HU.UTF-8"}):
            d = diagnose.diagnose(self.exe(), 5, "")
        self.assertIn("bezárult", d.title)


class WatchTests(Base):
    def test_explain_exit_quick_failure_reads_log(self):
        log = self.root / "run.log"
        log.write_text("$ wine game.exe\nDXVK: No adapters found\n")
        proc = mock.Mock(log_path=log)
        proc.wait.return_value = 1
        d = diagnose.explain_exit(proc, self.exe(), timeout=0.01)
        self.assertEqual(d.kind, "vulkan")
        proc.wait.assert_called_once_with(timeout=0.01)

    def test_still_running_or_clean_exit(self):
        proc = mock.Mock()
        proc.wait.side_effect = subprocess.TimeoutExpired("wine", 1)
        self.assertIsNone(diagnose.explain_exit(proc, self.exe(), timeout=0.01))
        proc = mock.Mock()
        proc.wait.return_value = 0
        self.assertIsNone(diagnose.explain_exit(proc, self.exe(), timeout=0.01))
        proc = mock.Mock()  # wait() returning a non-int (mocked runtime) is ignored
        self.assertIsNone(diagnose.explain_exit(proc, self.exe(), timeout=0.01))

    def test_real_process(self):
        proc = subprocess.Popen(["sh", "-c", "exit 7"])
        d = diagnose.explain_exit(proc, self.exe(), timeout=5)
        self.assertEqual(d.kind, "crash")

    def test_latest_log_and_install(self):
        paths.LOG_DIR.mkdir(parents=True)
        old = paths.LOG_DIR / "install-mysetup-20240101-000000-aaaaaa.log"
        new = paths.LOG_DIR / "install-mysetup-20250101-000000-bbbbbb.log"
        old.write_text("nothing")
        new.write_text("err:ntoskrnl:ZwLoadDriver failed")
        os.utime(old, (time.time() - 100, time.time() - 100))
        self.assertEqual(diagnose.latest_log("install-MySetup"), new)
        self.assertEqual(diagnose.explain_install(self.root / "MySetup.exe").kind, "kernel_driver")
        self.assertIsNone(diagnose.latest_log("other"))

    def test_read_tail_is_bounded(self):
        p = self.root / "big.log"
        p.write_bytes(b"x" * 1000 + b"END")
        self.assertEqual(diagnose.read_tail(p, 3), "END")
        self.assertEqual(diagnose.read_tail(None), "")
        self.assertEqual(diagnose.read_tail(self.root / "none.log"), "")

    def test_runtime_exposes_log_path(self):
        exe = self.exe("tool.exe")
        proc = mock.Mock()
        with mock.patch.object(runtime, "_find_recipe", return_value=None), \
                mock.patch.object(runtime, "find_umu", return_value=None), \
                mock.patch.object(runtime.shutil, "which", lambda n: "/usr/bin/wine" if n == "wine" else None), \
                mock.patch.object(runtime.subprocess, "Popen", return_value=proc):
            self.assertIs(runtime.run_exe(exe), proc)
        self.assertTrue(Path(proc.log_path).is_file())
        self.assertEqual(Path(proc.log_path).parent, paths.LOG_DIR)


class I18nTests(unittest.TestCase):
    def test_language_selection(self):
        clean = {"WINBRIDGE_LANG": "", "LC_ALL": "", "LC_MESSAGES": "", "LANG": ""}
        with mock.patch.dict(os.environ, {**clean, "LANG": "hu_HU.UTF-8"}):
            self.assertEqual(i18n.language(), "hu")
            self.assertEqual(i18n.tr("wiz.btn.setup"), "Beállítás")
        with mock.patch.dict(os.environ, {**clean, "LANG": "en_US.UTF-8"}):
            self.assertEqual(i18n.tr("wiz.btn.setup"), "Set up")
        with mock.patch.dict(os.environ, {**clean, "LANG": "hu_HU.UTF-8", "LC_ALL": "C"}):
            self.assertEqual(i18n.language(), "en")
        with mock.patch.dict(os.environ, {**clean, "LANG": "en_US", "WINBRIDGE_LANG": "hu"}):
            self.assertEqual(i18n.language(), "hu")

    def test_fallbacks(self):
        self.assertEqual(i18n.tr("no.such.key"), "no.such.key")
        self.assertEqual(i18n.tr("toast.starting", name="X", extra=1).count("X"), 1)

    def test_hungarian_complete_and_placeholders_match(self):
        en, hu = i18n.STRINGS["en"], i18n.STRINGS["hu"]
        self.assertEqual(set(en), set(hu))
        fields = lambda s: {f for _, f, _, _ in string.Formatter().parse(s) if f}  # noqa: E731
        for key in en:
            self.assertEqual(fields(en[key]), fields(hu[key]), key)


class FirstRunTests(Base):
    def patch(self, ready=True, umu=Path("/u"), proton=Path("/p"), mime=True):
        ps = [mock.patch.object(installer, "is_ready", return_value=ready),
              mock.patch.object(runtime, "find_umu", return_value=umu),
              mock.patch.object(runtime, "latest_proton", return_value=proton),
              mock.patch.object(integration, "mime_handler_installed", return_value=mime)]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def test_plan(self):
        self.patch()
        self.assertEqual(firstrun.plan(), [])
        self.patch(ready=False, proton=None, mime=False)
        self.assertEqual(firstrun.plan(), ["system", "runtime", "mime"])
        self.assertEqual(firstrun.plan(include_mime=False), ["system", "runtime"])

    def test_percent(self):
        self.assertEqual(firstrun.percent("Downloading GE-Proton10-4: 45%"), 0.45)
        self.assertEqual(firstrun.percent("Downloading x: 100%"), 1.0)
        self.assertIsNone(firstrun.percent("Extracting umu-launcher"))

    def test_run_steps_continues_and_marks_failure(self):
        self.patch(ready=False, umu=None, proton=None)
        seen: list = []
        with mock.patch.object(installer, "install_system_deps", return_value=False) as sysdeps, \
                mock.patch.object(runtime, "ensure_umu", return_value=Path("/u")) as eu, \
                mock.patch.object(runtime, "ensure_proton", return_value=Path("/p")) as ep, \
                mock.patch.object(integration, "install_mime_handler") as mime:
            res = firstrun.run_steps(["system", "runtime", "mime"], on_step=lambda i, k: seen.append((i, k)))
        self.assertEqual(seen, [(0, "system"), (1, "runtime"), (2, "mime")])
        self.assertEqual(res.failed, ["system"])
        self.assertFalse(res.ok)
        sysdeps.assert_called_once()
        eu.assert_called_once()
        ep.assert_called_once()
        mime.assert_called_once()
        self.assertTrue(firstrun.recently_failed())
        self.assertFalse(firstrun.wizard_done())

    def test_run_steps_success_clears_marker_and_skips_present_parts(self):
        self.patch(umu=Path("/u"), proton=None)
        firstrun.mark_failed()
        lines: list = []
        with mock.patch.object(runtime, "ensure_umu") as eu, \
                mock.patch.object(runtime, "ensure_proton", side_effect=lambda say: (say("x: 50%"), Path("/p"))[1]):
            res = firstrun.run_steps(["runtime"], on_line=lines.append)
        self.assertTrue(res.ok)
        eu.assert_not_called()  # already installed: no network
        self.assertEqual(lines, ["x: 50%"])
        self.assertFalse(firstrun.recently_failed())
        self.assertTrue(firstrun.wizard_done())

    def test_step_exception_is_reported_not_raised(self):
        self.patch(mime=False)
        lines: list = []
        with mock.patch.object(integration, "install_mime_handler", side_effect=OSError("disk full")), \
                self.assertLogs("winbridge.firstrun", "WARNING"):
            res = firstrun.run_steps(["mime"], on_line=lines.append)
        self.assertEqual(res.failed, ["mime"])
        self.assertIn("disk full", lines[-1])

    def test_recently_failed_expires(self):
        firstrun.mark_failed()
        self.assertTrue(firstrun.recently_failed())
        self.assertFalse(firstrun.recently_failed(now=time.time() + firstrun.FAILED_RETRY_SECONDS + 1))


if __name__ == "__main__":
    unittest.main()
