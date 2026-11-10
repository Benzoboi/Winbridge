import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from winbridge import icons

from pe_builder import make_pe, png_bytes, solid_dib


def png_info(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", data[16:24])
    return w, h


class IconTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        self.addCleanup(self.td.cleanup)

    def test_pure_python_png_entry_preferred_largest(self):
        small = solid_dib(16, 16, (255, 0, 0, 255))
        big = png_bytes(256, 256, (0, 0, 255, 255))
        exe = self.dir / "a.exe"
        exe.write_bytes(make_pe([(1, 16, 16, 32, small), (2, 256, 256, 32, big)]))
        out = self.dir / "o" / "a.png"
        with mock.patch.object(icons.shutil, "which", return_value=None):
            self.assertTrue(icons.extract_icon(exe, out))
        self.assertEqual(out.read_bytes(), big)

    def test_dib_conversion(self):
        exe = self.dir / "b.exe"
        exe.write_bytes(make_pe([(1, 8, 8, 32, solid_dib(8, 8, (10, 20, 30, 200)))]))
        out = self.dir / "b.png"
        with mock.patch.object(icons.shutil, "which", return_value=None):
            self.assertTrue(icons.extract_icon(exe, out))
        data = out.read_bytes()
        self.assertEqual(png_info(data), (8, 8))
        import zlib
        idat_len = struct.unpack(">I", data[33:37])[0]
        raw = zlib.decompress(data[41:41 + idat_len])
        self.assertEqual(raw[1:5], bytes((10, 20, 30, 200)))

    def test_24bit_dib(self):
        png = icons.dib_to_png(solid_dib(4, 4, (1, 2, 3, 255), bpp=24))
        self.assertIsNotNone(png)
        self.assertEqual(png_info(png), (4, 4))

    def test_failure_returns_false(self):
        bad = self.dir / "bad.exe"
        bad.write_bytes(b"not a pe")
        self.assertFalse(icons.extract_icon(bad, self.dir / "x.png"))
        self.assertFalse(icons.extract_icon(self.dir / "missing.exe", self.dir / "y.png"))
        empty = self.dir / "empty.exe"
        empty.write_bytes(b"")
        self.assertFalse(icons.extract_icon(empty, self.dir / "z.png"))
        self.assertFalse((self.dir / "x.png").exists())

    def test_pe_without_icons(self):
        exe = self.dir / "n.exe"
        exe.write_bytes(make_pe([]))
        with mock.patch.object(icons.shutil, "which", return_value=None):
            self.assertFalse(icons.extract_icon(exe, self.dir / "n.png"))

    def test_icoutils_path_picks_largest(self):
        exe = self.dir / "c.exe"
        exe.write_bytes(b"MZ")

        def fake_run(argv, **kw):
            if argv[0].endswith("wrestool"):
                out = Path(argv[argv.index("-o") + 1])
                (out / "c_14_1.ico").write_bytes(b"ico")
            else:
                out = Path(argv[argv.index("-o") + 1])
                (out / "c_1_16x16x32.png").write_bytes(png_bytes(16, 16, (1, 1, 1, 255)))
                (out / "c_2_48x48x32.png").write_bytes(png_bytes(48, 48, (2, 2, 2, 255)))
            return mock.Mock(returncode=0)

        with mock.patch.object(icons.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"), \
                mock.patch.object(icons.subprocess, "run", side_effect=fake_run) as run:
            out = self.dir / "c.png"
            self.assertTrue(icons.extract_icon(exe, out))
        self.assertEqual(png_info(out.read_bytes()), (48, 48))
        self.assertEqual(run.call_args_list[0].args[0][:3], ["/usr/bin/wrestool", "-x", "-t14"])

    def test_icoutils_failure_falls_back_to_pe(self):
        exe = self.dir / "d.exe"
        big = png_bytes(32, 32, (9, 9, 9, 255))
        exe.write_bytes(make_pe([(1, 32, 32, 32, big)]))
        with mock.patch.object(icons.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"), \
                mock.patch.object(icons.subprocess, "run", return_value=mock.Mock(returncode=1)):
            out = self.dir / "d.png"
            self.assertTrue(icons.extract_icon(exe, out))
        self.assertEqual(out.read_bytes(), big)


if __name__ == "__main__":
    unittest.main()
