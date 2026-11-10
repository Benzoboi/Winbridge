"""Extract the main icon of a Windows executable as PNG. Never raises."""
from __future__ import annotations

import mmap
import os
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_RT_ICON = 3
_RT_GROUP_ICON = 14
_TOOL_TIMEOUT = 30


def extract_icon(exe: Path, out_png: Path) -> bool:
    try:
        exe, out_png = Path(exe), Path(out_png)
        png = _icon_via_icoutils(exe) or _icon_via_pe(exe)
        if not png:
            return False
        _atomic_write(out_png, png)
        return True
    except Exception:
        return False


def _atomic_write(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".icon-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --- icoutils path -----------------------------------------------------------

def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[:8] != _PNG_SIG or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def _run(argv: list[str]) -> bool:
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=_TOOL_TIMEOUT, check=False)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _icon_via_icoutils(exe: Path) -> bytes | None:
    wrestool, icotool = shutil.which("wrestool"), shutil.which("icotool")
    if not wrestool or not icotool:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="winbridge-ico-") as td:
            ico_dir, png_dir = Path(td, "ico"), Path(td, "png")
            ico_dir.mkdir()
            png_dir.mkdir()
            if not _run([wrestool, "-x", "-t14", "-o", str(ico_dir), str(exe)]):
                return None
            for ico in sorted(ico_dir.glob("*.ico")):
                _run([icotool, "-x", "-o", str(png_dir), str(ico)])
            best: tuple[int, int, bytes] | None = None
            for png in sorted(png_dir.glob("*.png")):
                data = png.read_bytes()
                size = _png_size(data)
                if size is None:
                    continue
                key = (size[0] * size[1], len(data))
                if best is None or key > best[:2]:
                    best = (key[0], key[1], data)
            return best[2] if best else None
    except OSError:
        return None


# --- pure python PE path -----------------------------------------------------

class _PE:
    def __init__(self, buf):
        self.buf = buf
        if buf[:2] != b"MZ":
            raise ValueError("not MZ")
        (pe_off,) = struct.unpack_from("<I", buf, 0x3C)
        if buf[pe_off:pe_off + 4] != b"PE\0\0":
            raise ValueError("not PE")
        _machine, nsec, _t, _p, _n, opt_size, _chars = struct.unpack_from("<HHIIIHH", buf, pe_off + 4)
        opt = pe_off + 24
        (magic,) = struct.unpack_from("<H", buf, opt)
        dd = opt + (96 if magic == 0x10B else 112)
        self.rsrc_rva, self.rsrc_size = struct.unpack_from("<II", buf, dd + 2 * 8)
        sec = opt + opt_size
        self.sections = []
        for i in range(min(nsec, 96)):
            vsize, va, rawsize, rawptr = struct.unpack_from("<IIII", buf, sec + i * 40 + 8)
            self.sections.append((va, max(vsize, rawsize), rawptr))

    def off(self, rva: int) -> int:
        for va, size, raw in self.sections:
            if va <= rva < va + size:
                return rva - va + raw
        raise ValueError("rva outside sections")

    def entries(self, rsrc_base: int, rel: int) -> list[tuple[int, bool, int]]:
        pos = rsrc_base + rel
        named, ids = struct.unpack_from("<HH", self.buf, pos + 12)
        out = []
        for i in range(min(named + ids, 4096)):
            name, target = struct.unpack_from("<II", self.buf, pos + 16 + i * 8)
            out.append((name, bool(target & 0x80000000), target & 0x7FFFFFFF))
        return out

    def first_leaf(self, rsrc_base: int, rel: int, is_dir: bool) -> bytes | None:
        depth = 0
        while is_dir and depth < 4:
            ents = self.entries(rsrc_base, rel)
            if not ents:
                return None
            _n, is_dir, rel = ents[0]
            depth += 1
        if is_dir:
            return None
        rva, size = struct.unpack_from("<II", self.buf, rsrc_base + rel)
        start = self.off(rva)
        data = bytes(self.buf[start:start + size])
        return data if len(data) == size else None

    def resources(self, type_id: int) -> list[tuple[int, bytes]]:
        """(name id, data) for each resource of the type, in directory order."""
        if not self.rsrc_rva:
            return []
        base = self.off(self.rsrc_rva)
        out = []
        for tid, is_dir, rel in self.entries(base, 0):
            if tid & 0x80000000 or tid != type_id or not is_dir:
                continue
            for nid, nd, nrel in self.entries(base, rel):
                data = self.first_leaf(base, nrel, nd)
                if data is not None:
                    out.append((nid if not nid & 0x80000000 else -1, data))
        return out


def _icon_via_pe(exe: Path) -> bytes | None:
    try:
        with open(exe, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            pe = _PE(mm)
            groups = pe.resources(_RT_GROUP_ICON)
            icons = {i: d for i, d in pe.resources(_RT_ICON)}
    except (OSError, ValueError, struct.error):
        return None
    for _gid, grp in groups:
        png = _best_from_group(grp, icons)
        if png:
            return png
    return None


def _best_from_group(grp: bytes, icons: dict[int, bytes]) -> bytes | None:
    try:
        _res, _typ, count = struct.unpack_from("<HHH", grp, 0)
        ents = []
        for i in range(min(count, 64)):
            w, h, _cc, _r, _pl, bpp, _size, iid = struct.unpack_from("<BBBBHHIH", grp, 6 + i * 14)
            ents.append(((w or 256) * (h or 256), bpp, iid))
    except struct.error:
        return None
    for _area, _bpp, iid in sorted(ents, reverse=True):
        data = icons.get(iid)
        if not data:
            continue
        if data[:8] == _PNG_SIG:
            return data
        png = dib_to_png(data)
        if png:
            return png
    return None


# --- DIB -> PNG --------------------------------------------------------------

def make_png(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    stride = width * 4
    raw = b"".join(b"\0" + rgba[y * stride:(y + 1) * stride] for y in range(height))
    return (_PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def dib_to_png(data: bytes) -> bytes | None:
    """Convert an ICO-style DIB (XOR bitmap + AND mask, BI_RGB) to PNG. None if unsupported."""
    try:
        hdr, w, h2, _planes, bpp, comp = struct.unpack_from("<IiiHHI", data, 0)
        (clr_used,) = struct.unpack_from("<I", data, 32)
        if hdr < 40 or comp not in (0, 3) or w <= 0 or w > 1024 or bpp not in (1, 4, 8, 24, 32):
            return None
        h = abs(h2) // 2
        if h <= 0 or h > 1024:
            return None
        pos = hdr
        palette: list[tuple[int, int, int]] = []
        if bpp <= 8:
            n = clr_used or (1 << bpp)
            for i in range(min(n, 1 << bpp)):
                b, g, r, _x = struct.unpack_from("<BBBB", data, pos + i * 4)
                palette.append((r, g, b))
            palette += [(0, 0, 0)] * ((1 << bpp) - len(palette))
            pos += n * 4
        stride = ((w * bpp + 31) // 32) * 4
        mask_stride = ((w + 31) // 32) * 4
        xor_end = pos + stride * h
        if len(data) < xor_end:
            return None
        mask_ok = len(data) >= xor_end + mask_stride * h

        def mask_bit(x: int, row: int) -> int:
            return (data[xor_end + row * mask_stride + (x >> 3)] >> (7 - (x & 7))) & 1

        px = bytearray(w * h * 4)
        any_alpha = False
        for y in range(h):
            row = h - 1 - y
            base = pos + row * stride
            o = y * w * 4
            for x in range(w):
                if bpp == 32:
                    b, g, r, a = data[base + x * 4:base + x * 4 + 4]
                    any_alpha = any_alpha or a != 0
                elif bpp == 24:
                    b, g, r = data[base + x * 3:base + x * 3 + 3]
                    a = 255
                else:
                    per = 8 // bpp
                    byte = data[base + x // per]
                    shift = 8 - bpp * (x % per + 1)
                    r, g, b = palette[(byte >> shift) & ((1 << bpp) - 1)]
                    a = 255
                px[o + x * 4:o + x * 4 + 4] = bytes((r, g, b, a))
        if bpp != 32 or not any_alpha:
            for y in range(h):
                row = h - 1 - y
                for x in range(w):
                    i = (y * w + x) * 4 + 3
                    if bpp == 32:
                        px[i] = 255
                    if mask_ok and mask_bit(x, row):
                        px[i] = 0
        return make_png(w, h, bytes(px))
    except (struct.error, IndexError, ValueError):
        return None
