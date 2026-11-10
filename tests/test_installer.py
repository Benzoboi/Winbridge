import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from winbridge import installer as inst


def cp(rc=0, out=""):
    return subprocess.CompletedProcess([], rc, out, "")


class DetectTest(unittest.TestCase):
    def detect(self, text):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "os-release"
            p.write_text(text)
            with mock.patch.object(inst, "OS_RELEASE", p):
                return inst.detect_distro()

    def test_ids(self):
        self.assertEqual(self.detect('ID=arch\n'), "arch")
        self.assertEqual(self.detect('ID=endeavouros\nID_LIKE=arch\n'), "arch")
        self.assertEqual(self.detect('ID=ubuntu\nID_LIKE="debian"\n'), "debian")
        self.assertEqual(self.detect('ID="fedora"\n'), "fedora")
        self.assertEqual(self.detect('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\n'), "opensuse")
        self.assertEqual(self.detect('ID=nixos\n'), "unknown")

    def test_missing_file(self):
        with mock.patch.object(inst, "OS_RELEASE", Path("/nonexistent/x")):
            self.assertEqual(inst.detect_distro(), "unknown")


class ScriptTest(unittest.TestCase):
    def test_arch(self):
        s = inst.build_script("arch")
        self.assertIn("grep -q '^\\[multilib\\]'", s)
        self.assertIn("pacman -Syu --noconfirm", s)
        self.assertNotIn("pacman -Sy --noconfirm", s)
        self.assertIn("pacman -S --needed --noconfirm", s)
        self.assertIn("lib32-mesa", s)
        self.assertNotIn("flatpak", s)

    def test_debian(self):
        s = inst.build_script("debian")
        self.assertIn("dpkg --add-architecture i386", s)
        self.assertIn("apt-get update", s)
        self.assertIn("wine32:i386", s)

    def test_fedora_suse(self):
        self.assertIn("dnf install -y", inst.build_script("fedora"))
        self.assertIn("vulkan-loader.i686", inst.build_script("fedora"))
        self.assertIn("zypper -n in", inst.build_script("opensuse"))

    def test_extras(self):
        s = inst.build_script("fedora", extras=True)
        self.assertIn("lutris", s)
        self.assertIn("com.usebottles.bottles", s)
        self.assertNotIn("lutris", inst.build_script("fedora"))

    def test_unknown(self):
        self.assertIsNone(inst.build_script("unknown"))


class StatusTest(unittest.TestCase):
    def test_all_ok(self):
        with mock.patch.object(inst, "detect_distro", return_value="arch"), \
             mock.patch.object(inst.shutil, "which", side_effect=lambda b: "/usr/bin/" + b), \
             mock.patch.object(inst.subprocess, "run", return_value=cp(0)) as run:
            deps = inst.check_status()
            self.assertTrue(inst.is_ready())
        self.assertTrue(all(d.ok for d in deps))
        for c in run.call_args_list:
            self.assertIsInstance(c.args[0], list)
            self.assertIn("timeout", c.kwargs)
            self.assertFalse(c.kwargs.get("shell"))

    def test_missing_required(self):
        def which(b):
            return None if b in ("wine", "wine64") else "/usr/bin/" + b
        with mock.patch.object(inst, "detect_distro", return_value="arch"), \
             mock.patch.object(inst.shutil, "which", side_effect=which), \
             mock.patch.object(inst.subprocess, "run", return_value=cp(0)):
            self.assertFalse(inst.is_ready())

    def test_optional_not_required(self):
        def which(b):
            return None if b in ("lutris", "flatpak") else "/usr/bin/" + b
        with mock.patch.object(inst, "detect_distro", return_value="arch"), \
             mock.patch.object(inst.shutil, "which", side_effect=which), \
             mock.patch.object(inst.subprocess, "run", return_value=cp(0)):
            deps = inst.check_status()
            self.assertTrue(inst.is_ready())
        opt = [d for d in deps if not d.required]
        self.assertEqual(len(opt), 2)
        self.assertFalse(any(d.ok for d in opt))

    def test_unknown_distro_can_be_ready(self):
        with mock.patch.object(inst, "detect_distro", return_value="unknown"), \
             mock.patch.object(inst.shutil, "which", side_effect=lambda b: "/usr/bin/" + b), \
             mock.patch.object(inst.subprocess, "run", return_value=cp(0)):
            self.assertTrue(inst.is_ready())

    def test_lib32_missing(self):
        with mock.patch.object(inst, "detect_distro", return_value="arch"), \
             mock.patch.object(inst.shutil, "which", side_effect=lambda b: "/usr/bin/" + b), \
             mock.patch.object(inst.subprocess, "run", return_value=cp(1)):
            self.assertFalse(inst.is_ready())

    def test_dpkg_requires_installed_status(self):
        with mock.patch.object(inst.shutil, "which", return_value="/x"), \
             mock.patch.object(inst.subprocess, "run", return_value=cp(0, "Status: deinstall ok config-files")):
            self.assertFalse(inst.pkg_installed("debian", "foo"))
        with mock.patch.object(inst.shutil, "which", return_value="/x"), \
             mock.patch.object(inst.subprocess, "run", return_value=cp(0, "Status: install ok installed")):
            self.assertTrue(inst.pkg_installed("debian", "foo"))

    def test_query_timeout(self):
        with mock.patch.object(inst.shutil, "which", return_value="/x"), \
             mock.patch.object(inst.subprocess, "run", side_effect=subprocess.TimeoutExpired("p", 1)):
            self.assertFalse(inst.pkg_installed("arch", "foo"))


class FakeProc:
    def __init__(self, lines, rc):
        self.stdout = iter(lines)
        self._rc = rc

    def wait(self):
        return self._rc


class InstallTest(unittest.TestCase):
    def run_install(self, distro, rc=0, which="/usr/bin/pkexec", extras=False):
        out = []
        with mock.patch.object(inst, "detect_distro", return_value=distro), \
             mock.patch.object(inst.shutil, "which", return_value=which), \
             mock.patch.object(inst.subprocess, "Popen",
                               return_value=FakeProc(["a\n", "b\n"], rc)) as popen:
            ok = inst.install_system_deps(out.append, extras=extras)
        return ok, out, popen

    def test_success_streams(self):
        ok, out, popen = self.run_install("debian")
        self.assertTrue(ok)
        self.assertIn("a", out)
        self.assertIn("b", out)
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:3], ["pkexec", "sh", "-c"])
        self.assertEqual(popen.call_count, 1)
        self.assertFalse(popen.call_args.kwargs.get("shell"))

    def test_failure(self):
        ok, out, _ = self.run_install("arch", rc=1)
        self.assertFalse(ok)

    def test_no_pkexec(self):
        ok, out, popen = self.run_install("arch", which=None)
        self.assertFalse(ok)
        popen.assert_not_called()

    def test_unknown_distro(self):
        ok, out, popen = self.run_install("unknown")
        self.assertFalse(ok)
        popen.assert_not_called()

    def test_callback_error_ignored(self):
        def bad(_):
            raise RuntimeError
        with mock.patch.object(inst, "detect_distro", return_value="fedora"), \
             mock.patch.object(inst.shutil, "which", return_value="/x"), \
             mock.patch.object(inst.subprocess, "Popen", return_value=FakeProc(["x\n"], 0)):
            self.assertTrue(inst.install_system_deps(bad))

    def test_remove_not_implemented(self):
        with self.assertRaises(NotImplementedError):
            inst.remove_system_deps()


if __name__ == "__main__":
    unittest.main()
