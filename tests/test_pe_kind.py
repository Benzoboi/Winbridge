import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from winbridge import pe_kind, runtime

SEC_ALIGN = 0x1000
FILE_ALIGN = 0x200


def _pad4(b: bytes) -> bytes:
    return b + b"\0" * (-len(b) % 4)


def vs_node(key: str, value: bytes = b"", vtype: int = 1, vlen: int = 0, children: bytes = b"") -> bytes:
    body = _pad4(b"\0" * 6 + (key + "\0").encode("utf-16-le"))
    body += _pad4(value) + children
    return struct.pack("<HHH", len(body), vlen, vtype) + body[6:]


def version_blob(strings: dict[str, str]) -> bytes:
    kids = b"".join(
        _pad4(vs_node(k, (v + "\0").encode("utf-16-le"), 1, len(v) + 1)) for k, v in strings.items())
    table = vs_node("040904b0", children=kids)
    sfi = vs_node("StringFileInfo", children=_pad4(table))
    fixed = struct.pack("<I", 0xFEEF04BD) + b"\0" * 48
    return vs_node("VS_VERSION_INFO", fixed, 0, len(fixed), _pad4(sfi))


def rsrc_section(tree: dict[int, dict[int, bytes]], rva: int) -> bytes:
    """Three-level resource directory (type -> id -> lang 0x409) with data after it."""
    types = sorted(tree)
    layout = 16 + 8 * len(types)
    name_off = {}
    for t in types:
        name_off[t] = layout
        layout += 16 + 8 * len(tree[t])
    lang_off, entry_off = {}, {}
    for t in types:
        for n in sorted(tree[t]):
            lang_off[(t, n)] = layout
            layout += 24
    for t in types:
        for n in sorted(tree[t]):
            entry_off[(t, n)] = layout
            layout += 16
    buf = bytearray(layout)
    blobs = bytearray()
    struct.pack_into("<IIHHHH", buf, 0, 0, 0, 0, 0, 0, len(types))
    for i, t in enumerate(types):
        struct.pack_into("<II", buf, 16 + 8 * i, t, 0x80000000 | name_off[t])
        names = sorted(tree[t])
        struct.pack_into("<IIHHHH", buf, name_off[t], 0, 0, 0, 0, 0, len(names))
        for j, n in enumerate(names):
            struct.pack_into("<II", buf, name_off[t] + 16 + 8 * j, n, 0x80000000 | lang_off[(t, n)])
            struct.pack_into("<IIHHHH", buf, lang_off[(t, n)], 0, 0, 0, 0, 0, 1)
            struct.pack_into("<II", buf, lang_off[(t, n)] + 16, 0x409, entry_off[(t, n)])
            data = tree[t][n]
            struct.pack_into("<IIII", buf, entry_off[(t, n)], rva + layout + len(blobs), len(data), 0, 0)
            blobs += _pad4(data)
    return bytes(buf) + bytes(blobs)


def make_pe(sections=(), resources=None, overlay=b"", inno_magic=False, pe64=False) -> bytes:
    secs = [(name, data) for name, data in sections]
    rsrc_index = None
    if resources:
        rsrc_index = len(secs)
        secs.append((".rsrc", None))
    n = len(secs)
    opt_size = 240 if pe64 else 224
    header_size = (0x40 + 24 + opt_size + 40 * n + FILE_ALIGN - 1) & ~(FILE_ALIGN - 1)
    raw = bytearray()
    table = bytearray()
    rsrc_rva = 0
    rva = SEC_ALIGN
    for i, (name, data) in enumerate(secs):
        if i == rsrc_index:
            rsrc_rva = rva
            data = rsrc_section(resources, rva)
        data = data or b"\0"
        size = (len(data) + FILE_ALIGN - 1) & ~(FILE_ALIGN - 1)
        table += struct.pack("<8sIIIIIIHHI", name.encode(), len(data), rva, size, header_size + len(raw),
                             0, 0, 0, 0, 0x40000040)
        raw += data.ljust(size, b"\0")
        rva += (len(data) + SEC_ALIGN - 1) & ~(SEC_ALIGN - 1)
    dos = bytearray(0x40)
    dos[:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x40)
    if inno_magic:
        dos[0x30:0x34] = b"Inno"
    coff = struct.pack("<HHIIIHH", 0x8664 if pe64 else 0x14C, n, 0, 0, 0, opt_size, 0x102)
    opt = bytearray(opt_size)
    struct.pack_into("<H", opt, 0, 0x20B if pe64 else 0x10B)
    dd = 112 if pe64 else 96
    struct.pack_into("<I", opt, dd - 4, 16)
    if rsrc_rva:
        struct.pack_into("<II", opt, dd + 16, rsrc_rva, 0x1000)
    headers = (bytes(dos) + b"PE\0\0" + coff + bytes(opt) + bytes(table)).ljust(header_size, b"\0")
    return headers + bytes(raw) + overlay


class PEKindTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)

    def write(self, data: bytes, name: str = "program.exe") -> Path:
        p = self.dir / name
        p.write_bytes(data)
        return p

    def kind(self, data: bytes, name: str = "program.exe"):
        return pe_kind.installer_kind(self.write(data, name))

    def test_plain_program(self):
        exe = make_pe([(".text", b"\x90" * 64)], {16: {1: version_blob({"FileDescription": "Super Game",
                                                                       "ProductName": "Super Game"})}})
        self.assertIsNone(self.kind(exe))

    def test_nsis_overlay_signature(self):
        first_header = struct.pack("<II", 0, 0xDEADBEEF) + b"NullsoftInst" + b"\0" * 16
        self.assertEqual(self.kind(make_pe([(".text", b"x")], overlay=first_header)), "nsis")

    def test_nsis_ndata_section(self):
        self.assertEqual(self.kind(make_pe([(".text", b"x"), (".ndata", b"")])), "nsis")

    def test_inno_rcdata(self):
        rc = b"rDlPtS02\x87eVx" + b"\0" * 32
        self.assertEqual(self.kind(make_pe([(".text", b"x")], {10: {11111: rc}})), "inno")

    def test_inno_legacy_magic_and_overlay(self):
        self.assertEqual(self.kind(make_pe([(".text", b"x")], inno_magic=True)), "inno")
        self.assertEqual(self.kind(make_pe([(".text", b"x")], overlay=b"Inno Setup Setup Data (6.2.0)")), "inno")

    def test_installshield(self):
        self.assertEqual(self.kind(make_pe([(".text", b"x")], overlay=b"InstallShield\0" + b"\0" * 64)),
                         "installshield")

    def test_wix_burn(self):
        self.assertEqual(self.kind(make_pe([(".text", b"x"), (".wixburn", b"\0" * 52)], pe64=True)), "wix-burn")

    def test_sfx_archives(self):
        self.assertEqual(self.kind(make_pe([(".text", b"x")], overlay=b"7z\xbc\xaf\x27\x1c\0\x04")), "7z-sfx")
        self.assertEqual(self.kind(make_pe([(".text", b"x")], overlay=b"Rar!\x1a\x07\x01\x00rest")), "rar-sfx")

    def test_embedded_msi(self):
        self.assertEqual(self.kind(make_pe([(".text", b"x")], overlay=b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")),
                         "msi-wrapper")

    def test_version_info_fallback(self):
        exe = make_pe([(".text", b"x")], {16: {1: version_blob({"FileDescription": "Acme Setup",
                                                               "ProductName": "Acme"})}})
        self.assertEqual(self.kind(exe), "versioninfo")
        exe = make_pe([(".text", b"x")], {16: {1: version_blob({"OriginalFilename": "AcmeInstaller.exe"})}})
        self.assertEqual(self.kind(exe), "versioninfo")

    def test_framework_named_in_version_info(self):
        exe = make_pe([(".text", b"x")], {16: {1: version_blob({"Comments": "This installation was built "
                                                                           "with Inno Setup.",
                                                               "ProductName": "Acme"})}})
        self.assertEqual(self.kind(exe), "inno")

    def test_uninstaller_by_version_info(self):
        exe = make_pe([(".text", b"x"), (".ndata", b"")],
                      {16: {1: version_blob({"FileDescription": "Acme Uninstaller"})}})
        self.assertIsNone(self.kind(exe))

    def test_version_strings(self):
        p = self.write(make_pe([(".text", b"x")], {16: {1: version_blob({"ProductName": "FL Studio",
                                                                        "FileDescription": "FL Studio 21"})}}))
        vs = pe_kind.version_strings(p)
        self.assertEqual(vs["ProductName"], "FL Studio")
        self.assertEqual(vs["FileDescription"], "FL Studio 21")

    def test_garbage_never_raises(self):
        good = make_pe([(".text", b"x")], {16: {1: version_blob({"FileDescription": "Setup"})}},
                       overlay=b"NullsoftInst")
        samples = [b"", b"MZ", b"MZ" + b"\xff" * 200, b"not a pe at all" * 50, good[:300], good[:0x250]]
        # Corrupt every 4-byte word in the headers in turn.
        for off in range(0, 0x300, 4):
            bad = bytearray(good)
            bad[off:off + 4] = b"\xff\xff\xff\x7f"
            samples.append(bytes(bad))
        for i, data in enumerate(samples):
            p = self.write(data, f"g{i}.exe")
            self.assertIn(pe_kind.installer_kind(p), (None, "nsis", "versioninfo", "inno", "installshield",
                                                      "wix-burn", "7z-sfx", "rar-sfx", "msi-wrapper"))
            self.assertIsInstance(pe_kind.version_strings(p), dict)
        self.assertIsNone(pe_kind.installer_kind(self.dir / "missing.exe"))
        self.assertIsNone(pe_kind.installer_kind(self.dir))  # a directory

    def test_bounded_reads(self):
        p = self.write(make_pe([(".text", b"x")]) + b"\0" * (3 << 20) + b"NullsoftInst")
        real_open = Path.open
        reads = []

        test = self

        class Tracking:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.f.close()

            def close(self):
                self.f.close()

            def seek(self, *a):
                return self.f.seek(*a)

            def read(self, n=-1):
                test.assertGreaterEqual(n, 0, "unbounded read")
                data = self.f.read(n)
                reads.append(len(data))
                return data

        def tracking_open(self_, *a, **kw):
            return Tracking(real_open(self_, *a, **kw))
        with mock.patch.object(Path, "open", tracking_open):
            self.assertIsNone(pe_kind.installer_kind(p))  # signature lies beyond the inspected window
        self.assertLessEqual(sum(reads), 2 << 20)


class LooksLikeInstallerTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)

    def test_content_detected_installer_without_setup_in_name(self):
        exe = self.dir / "flstudio_win64_21.1.1.3750.exe"
        exe.write_bytes(make_pe([(".text", b"x")], overlay=struct.pack("<II", 0, 0xDEADBEEF) + b"NullsoftInst"))
        self.assertTrue(runtime.looks_like_installer(exe))

    def test_plain_exe_is_not_installer(self):
        exe = self.dir / "game.exe"
        exe.write_bytes(make_pe([(".text", b"x")]))
        self.assertFalse(runtime.looks_like_installer(exe))

    def test_uninstaller_name_wins_over_content(self):
        exe = self.dir / "uninstall.exe"
        exe.write_bytes(make_pe([(".text", b"x"), (".ndata", b"")]))
        self.assertFalse(runtime.looks_like_installer(exe))

    def test_never_inside_a_prefix(self):
        prefix = self.dir / "pfx"
        (prefix / "drive_c" / "Game").mkdir(parents=True)
        (prefix / "system.reg").write_text("WINE REGISTRY Version 2\n")
        exe = prefix / "drive_c" / "Game" / "patcher.exe"
        exe.write_bytes(make_pe([(".text", b"x"), (".ndata", b"")]))
        self.assertFalse(runtime.looks_like_installer(exe))

    def test_only_exe_suffix_is_inspected(self):
        bat = self.dir / "run.bat"
        bat.write_bytes(make_pe([(".text", b"x"), (".ndata", b"")]))
        self.assertFalse(runtime.looks_like_installer(bat))


if __name__ == "__main__":
    unittest.main()
