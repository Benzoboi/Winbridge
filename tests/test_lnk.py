import struct
import tempfile
import unittest
from pathlib import Path

from winbridge import lnk


def make_lnk(local_base=None, suffix="", rel=None, workdir=None, unicode_=True,
             link_info_unicode=False, idlist=b"", args=None):
    flags = 0
    if idlist:
        flags |= 0x01
    if local_base is not None:
        flags |= 0x02
    if rel is not None:
        flags |= 0x08
    if workdir is not None:
        flags |= 0x10
    if args is not None:
        flags |= 0x20
    if unicode_:
        flags |= 0x80
    out = bytearray(struct.pack("<I16sI", 0x4C, b"\x01\x14\x02" + b"\0" * 13, flags))
    out += b"\0" * (0x4C - len(out))
    if idlist:
        out += struct.pack("<H", len(idlist)) + idlist
    if local_base is not None:
        base = local_base.encode("cp1252") + b"\0"
        suf = suffix.encode("cp1252") + b"\0"
        vol = struct.pack("<IIIII", 17, 3, 0x1234, 16, 0) + b"\0"
        hdr_len = 0x24 if link_info_unicode else 0x1C
        vol_off = hdr_len
        base_off = vol_off + len(vol)
        net_off = 0
        suffix_off = base_off + len(base)
        tail = vol + base + suf
        extra = b""
        if link_info_unicode:
            ub = local_base.encode("utf-16-le") + b"\0\0"
            us = suffix.encode("utf-16-le") + b"\0\0"
            ub_off = suffix_off + len(suf)
            us_off = ub_off + len(ub)
            extra = ub + us
            hdr = struct.pack("<9I", 0, hdr_len, 1, vol_off, base_off, net_off, suffix_off, ub_off, us_off)
        else:
            hdr = struct.pack("<7I", 0, hdr_len, 1, vol_off, base_off, net_off, suffix_off)
        body = hdr + tail + extra
        body = struct.pack("<I", len(body)) + body[4:]
        out += body

    def sd(s):
        return struct.pack("<H", len(s)) + (s.encode("utf-16-le") if unicode_ else s.encode("cp1252"))

    if rel is not None:
        out += sd(rel)
    if workdir is not None:
        out += sd(workdir)
    if args is not None:
        out += sd(args)
    return bytes(out)


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        self.addCleanup(self.td.cleanup)

    def write(self, data, name="a.lnk"):
        p = self.dir / name
        p.write_bytes(data)
        return p

    def test_local_base_path(self):
        p = self.write(make_lnk("C:\\Program Files\\App", "app.exe", rel=".\\app.exe"))
        self.assertEqual(lnk.parse_lnk(p), "C:\\Program Files\\App\\app.exe")

    def test_local_base_path_no_suffix(self):
        p = self.write(make_lnk("C:\\Windows\\notepad.exe"))
        self.assertEqual(lnk.parse_lnk(p), "C:\\Windows\\notepad.exe")

    def test_unicode_link_info(self):
        p = self.write(make_lnk("C:\\Program Files\\Ünï\\", "tëst.exe", link_info_unicode=True))
        self.assertEqual(lnk.parse_lnk(p), "C:\\Program Files\\Ünï\\tëst.exe")

    def test_idlist_is_skipped(self):
        p = self.write(make_lnk("D:\\Games\\g.exe", idlist=b"\x14\x00junkjunkjunkjunk\x00\x00"))
        self.assertEqual(lnk.parse_lnk(p), "D:\\Games\\g.exe")

    def test_fallback_relative_with_workdir_unicode(self):
        p = self.write(make_lnk(rel=".\\Prøgram.exe", workdir="C:\\Apps\\X"))
        self.assertEqual(lnk.parse_lnk(p), "C:\\Apps\\X\\Prøgram.exe")

    def test_fallback_ansi_strings(self):
        p = self.write(make_lnk(rel="x.exe", workdir="C:\\Apps\\Y", unicode_=False))
        self.assertEqual(lnk.parse_lnk(p), "C:\\Apps\\Y\\x.exe")

    def test_fallback_absolute_relative(self):
        p = self.write(make_lnk(rel="C:\\Z\\z.exe"))
        self.assertEqual(lnk.parse_lnk(p), "C:\\Z\\z.exe")

    def test_unresolvable_relative(self):
        p = self.write(make_lnk(rel="..\\..\\x.exe", workdir="C:\\Apps\\Y"))
        self.assertIsNone(lnk.parse_lnk(p))
        p = self.write(make_lnk(rel="x.exe"))
        self.assertIsNone(lnk.parse_lnk(p))

    def test_garbage(self):
        self.assertIsNone(lnk.parse_lnk(self.write(b"")))
        self.assertIsNone(lnk.parse_lnk(self.write(b"\x4c\x00\x00\x00" + b"\xff" * 20)))
        self.assertIsNone(lnk.parse_lnk(self.write(make_lnk("C:\\a.exe")[:90])))
        self.assertIsNone(lnk.parse_lnk(self.dir / "missing.lnk"))


class WinToHostTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.prefix = Path(self.td.name) / "pfx"
        self.exe = self.prefix / "drive_c" / "Program Files" / "My App" / "App.EXE"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_text("x")

    def test_case_insensitive(self):
        r = lnk.win_to_host(self.prefix, "c:\\PROGRAM FILES\\my app\\app.exe")
        self.assertEqual(r, self.exe)

    def test_forward_slashes_and_dots(self):
        r = lnk.win_to_host(self.prefix, "C:/Program Files/./My App/../My App/App.EXE")
        self.assertEqual(r, self.exe)

    def test_missing(self):
        self.assertIsNone(lnk.win_to_host(self.prefix, "C:\\Nope\\x.exe"))
        self.assertIsNone(lnk.win_to_host(self.prefix, "C:\\Program Files\\My App\\App.EXE\\x"))

    def test_not_drive_path(self):
        self.assertIsNone(lnk.win_to_host(self.prefix, "\\\\server\\share\\x.exe"))
        self.assertIsNone(lnk.win_to_host(self.prefix, "relative\\x.exe"))
        self.assertIsNone(lnk.win_to_host(self.prefix, ""))

    def test_drive_root(self):
        self.assertEqual(lnk.win_to_host(self.prefix, "C:\\"), self.prefix / "drive_c")

    def test_dosdevices_and_z(self):
        dev = self.prefix / "dosdevices"
        dev.mkdir()
        (dev / "d:").symlink_to(self.prefix / "drive_c" / "Program Files")
        (dev / "z:").symlink_to("/")
        r = lnk.win_to_host(self.prefix, "D:\\my app\\app.exe")
        self.assertEqual(r.resolve(), self.exe.resolve())
        self.assertEqual(lnk.win_to_host(self.prefix, "Z:\\etc"), Path("/etc"))
        self.assertIsNone(lnk.win_to_host(self.prefix, "E:\\x"))

    def test_z_without_symlink(self):
        self.assertEqual(lnk.win_to_host(self.prefix, "Z:\\etc"), Path("/etc"))

    def test_dotdot_cannot_escape(self):
        r = lnk.win_to_host(self.prefix, "C:\\..\\..\\..\\Program Files")
        self.assertEqual(r, self.prefix / "drive_c" / "Program Files")


if __name__ == "__main__":
    unittest.main()
