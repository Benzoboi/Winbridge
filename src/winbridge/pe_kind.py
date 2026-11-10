"""Classify a Windows PE file by content: which installer framework built it, if any.

File names lie (`flstudio_win64_21.1.1.3750.exe` is an NSIS installer), so `open` asks this
module before treating an exe as a plain program. Everything here is read-only, every read is
bounded, and no public function raises: a damaged or hostile file is simply "not an installer".
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

_RT_RCDATA = 10
_RT_VERSION = 16
_INNO_RCDATA_ID = 11111            # SetupLdr offset table of Inno Setup >= 5.1.5
_MAX_SECTIONS = 96
_MAX_DIR_ENTRIES = 512
_MAX_LEAF = 256 << 10              # version / rcdata resources are tiny
_OVERLAY_WINDOW = 1 << 20          # bytes of appended data inspected
_HEAD = 4096

_OLE_SIG = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"   # compound file: an embedded .msi
_SEVENZIP_SIG = b"7z\xbc\xaf\x27\x1c"
_RAR_SIGS = (b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00")

# Version-info values that mark a setup program, and those that mark the opposite.
_SETUP_WORDS = re.compile(r"(setup|install)", re.IGNORECASE)
_UNINSTALL_WORDS = re.compile(r"(unins|uninst|deinst|remove)", re.IGNORECASE)
_VERSION_KEYS = ("FileDescription", "ProductName", "OriginalFilename", "InternalName")
_FRAMEWORK_WORDS = (
    ("inno", re.compile(r"inno setup", re.IGNORECASE)),
    ("nsis", re.compile(r"nullsoft", re.IGNORECASE)),
    ("installshield", re.compile(r"installshield", re.IGNORECASE)),
    ("wix-burn", re.compile(r"\bwix\b|windows installer xml", re.IGNORECASE)),
)


@dataclass
class _Section:
    name: str
    va: int
    vsize: int
    raw_ptr: int
    raw_size: int


@dataclass
class _PE:
    f: BinaryIO
    size: int
    head: bytes
    sections: list[_Section] = field(default_factory=list)
    rsrc_rva: int = 0
    cert_off: int = 0

    def read_at(self, off: int, n: int) -> bytes:
        if off < 0 or n <= 0 or off >= self.size:
            return b""
        self.f.seek(off)
        return self.f.read(min(n, self.size - off))

    def rva_to_off(self, rva: int) -> int | None:
        for s in self.sections:
            if s.va <= rva < s.va + max(s.vsize, s.raw_size):
                off = rva - s.va
                return s.raw_ptr + off if off < s.raw_size else None
        return None

    @property
    def overlay_off(self) -> int:
        ends = [s.raw_ptr + s.raw_size for s in self.sections if s.raw_size]
        return max(ends) if ends else self.size


def _parse(f: BinaryIO, size: int) -> _PE | None:
    head = f.read(_HEAD)
    if len(head) < 0x40 or head[:2] != b"MZ":
        return None
    (pe_off,) = struct.unpack_from("<I", head, 0x3C)
    if pe_off > 1 << 16 or pe_off + 24 > size:
        return None
    pe = _PE(f, size, head)
    hdr = pe.read_at(pe_off, 24)
    if len(hdr) < 24 or hdr[:4] != b"PE\0\0":
        return None
    nsec, opt_size = struct.unpack_from("<H", hdr, 6)[0], struct.unpack_from("<H", hdr, 20)[0]
    opt = pe.read_at(pe_off + 24, opt_size)
    if len(opt) >= 2:
        (magic,) = struct.unpack_from("<H", opt, 0)
        dd = 96 if magic == 0x10B else 112 if magic == 0x20B else None
        if dd is not None and len(opt) >= dd:
            (count,) = struct.unpack_from("<I", opt, dd - 4)
            if count > 2 and len(opt) >= dd + 3 * 8:
                pe.rsrc_rva = struct.unpack_from("<I", opt, dd + 2 * 8)[0]
            if count > 4 and len(opt) >= dd + 5 * 8:
                pe.cert_off = struct.unpack_from("<I", opt, dd + 4 * 8)[0]  # a file offset, not an RVA
    table = pe.read_at(pe_off + 24 + opt_size, 40 * min(nsec, _MAX_SECTIONS))
    for i in range(len(table) // 40):
        raw_name, vsize, va, raw_size, raw_ptr = struct.unpack_from("<8sIIII", table, i * 40)
        name = raw_name.rstrip(b"\0").decode("latin-1")
        pe.sections.append(_Section(name, va, vsize, raw_ptr, min(raw_size, max(size - raw_ptr, 0))))
    return pe


# --------------------------------------------------------------------------- resources

def _dir_entries(pe: _PE, base: int, rel: int) -> list[tuple[int, bool, int]]:
    """(id or name offset, is_dir, child offset) for one resource directory."""
    hdr = pe.read_at(base + rel, 16)
    if len(hdr) < 16:
        return []
    named, ids = struct.unpack_from("<HH", hdr, 12)
    n = min(named + ids, _MAX_DIR_ENTRIES)
    raw = pe.read_at(base + rel + 16, 8 * n)
    out = []
    for i in range(len(raw) // 8):
        name, target = struct.unpack_from("<II", raw, i * 8)
        out.append((name, bool(target & 0x80000000), target & 0x7FFFFFFF))
    return out


def _leaf(pe: _PE, base: int, rel: int, is_dir: bool, depth: int = 0) -> bytes | None:
    """Data of the first leaf below a resource node (first language)."""
    while is_dir:
        if depth > 3:
            return None
        ents = _dir_entries(pe, base, rel)
        if not ents:
            return None
        _n, is_dir, rel = ents[0]
        depth += 1
    entry = pe.read_at(base + rel, 8)
    if len(entry) < 8:
        return None
    rva, size = struct.unpack_from("<II", entry)
    off = pe.rva_to_off(rva)
    if off is None:
        return None
    return pe.read_at(off, min(size, _MAX_LEAF))


def _resource(pe: _PE, rtype: int, rid: int | None = None) -> bytes | None:
    """First resource of a type (or the one with integer id `rid`)."""
    if not pe.rsrc_rva:
        return None
    base = pe.rva_to_off(pe.rsrc_rva)
    if base is None:
        return None
    for tid, tdir, trel in _dir_entries(pe, base, 0):
        if tid != rtype or not tdir:
            continue
        for nid, ndir, nrel in _dir_entries(pe, base, trel):
            if rid is None or (not nid & 0x80000000 and nid == rid):
                return _leaf(pe, base, nrel, ndir, 1)
    return None


def _align4(n: int) -> int:
    return (n + 3) & ~3


def _version_strings(blob: bytes) -> dict[str, str]:
    """StringFileInfo key/values of a VS_VERSIONINFO resource."""
    out: dict[str, str] = {}

    def node(off: int, end: int) -> tuple[str, int, int, int, int] | None:
        if off + 6 > end:
            return None
        length, vlen, vtype = struct.unpack_from("<HHH", blob, off)
        if length < 6:
            return None
        nend = min(off + length, end)
        k = off + 6
        kend = k
        while kend + 1 < nend and blob[kend:kend + 2] != b"\0\0":
            kend += 2
        key = blob[k:kend].decode("utf-16-le", "replace")
        vstart = _align4(kend + 2)
        return key, vtype, vlen, vstart, nend

    def walk(off: int, end: int, depth: int, budget: list[int]) -> None:
        while off < end and budget[0] > 0:
            budget[0] -= 1
            n = node(off, end)
            if n is None:
                return
            key, vtype, vlen, vstart, nend = n
            if depth == 3:
                text = blob[vstart:nend].decode("utf-16-le", "replace").split("\0", 1)[0].strip()
                if key and text:
                    out.setdefault(key, text)
            elif depth == 0 or (depth == 1 and key == "StringFileInfo") or depth == 2:
                child = _align4(vstart + (vlen * 2 if vtype == 1 else vlen))
                walk(child, nend, depth + 1, budget)
            off = _align4(nend)
            if depth == 0:
                return

    try:
        walk(0, len(blob), 0, [512])
    except (struct.error, ValueError):
        pass
    return out


# --------------------------------------------------------------------------- public API

def _open(path: str | Path):
    p = Path(path)
    f = p.open("rb")
    try:
        size = p.stat().st_size
        pe = _parse(f, size)
    except BaseException:
        f.close()
        raise
    return f, pe


def version_strings(path: str | Path) -> dict[str, str]:
    """ProductName, FileDescription, ... from the version resource; {} when absent or unreadable."""
    try:
        f, pe = _open(path)
        with f:
            if pe is None:
                return {}
            blob = _resource(pe, _RT_VERSION)
            return _version_strings(blob) if blob else {}
    except (OSError, ValueError, struct.error, OverflowError):
        return {}


def _overlay_kind(pe: _PE) -> str | None:
    start = pe.overlay_off
    end = pe.size
    if pe.cert_off and pe.cert_off >= start:
        end = min(end, pe.cert_off)  # an Authenticode signature is not installer payload
    data = pe.read_at(start, min(_OVERLAY_WINDOW, end - start))
    if not data:
        return None
    if b"NullsoftInst" in data:
        return "nsis"
    if b"Inno Setup Setup Data" in data or b"rDlPtS" in data or data.startswith(b"zlb\x1a"):
        return "inno"
    if b"InstallShield" in data or b"ISSetupStream" in data:
        return "installshield"
    if data.startswith(_SEVENZIP_SIG) or b";!@Install@!UTF-8!" in data[:4096]:
        return "7z-sfx"
    if any(data.startswith(s) for s in _RAR_SIGS) or any(s in data[:65536] for s in _RAR_SIGS):
        return "rar-sfx"
    if data.startswith(_OLE_SIG):
        return "msi-wrapper"
    return None


def installer_kind(path: str | Path) -> str | None:
    """'inno' | 'nsis' | 'installshield' | 'wix-burn' | '7z-sfx' | 'rar-sfx' | 'msi-wrapper' |
    'versioninfo' (setup/install in the version resource) | None (not an installer / unreadable).

    Files whose version info calls them an uninstaller are never installers.
    """
    try:
        f, pe = _open(path)
        with f:
            if pe is None:
                return None
            blob = _resource(pe, _RT_VERSION)
            strings = _version_strings(blob) if blob else {}
            named = [strings.get(k, "") for k in _VERSION_KEYS]
            if any(_UNINSTALL_WORDS.search(v) for v in named[:1] + named[2:]):
                return None
            names = {s.name.lower() for s in pe.sections}
            if ".wixburn" in names:
                return "wix-burn"
            if pe.head[0x30:0x34] == b"Inno":
                return "inno"
            rc = _resource(pe, _RT_RCDATA, _INNO_RCDATA_ID)
            if rc and rc.startswith(b"rDlPtS"):
                return "inno"
            kind = _overlay_kind(pe)
            if kind:
                return kind
            if ".ndata" in names:
                return "nsis"
            every = " ".join(strings.values())
            for name, rx in _FRAMEWORK_WORDS:
                if rx.search(every):
                    return name
            if any(_SETUP_WORDS.search(v) for v in named):
                return "versioninfo"
            return None
    except (OSError, ValueError, struct.error, OverflowError, MemoryError):
        return None


def is_installer(path: str | Path) -> bool:
    return installer_kind(path) is not None
