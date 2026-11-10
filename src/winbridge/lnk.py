"""Minimal pure-python MS-SHLLINK (.lnk) reader and Windows->host path mapper."""
from __future__ import annotations

import ntpath
import os
import re
import struct
from pathlib import Path

_HEADER_SIZE = 0x4C
_HAS_ID_LIST = 0x01
_HAS_LINK_INFO = 0x02
_HAS_NAME = 0x04
_HAS_REL_PATH = 0x08
_HAS_WORKING_DIR = 0x10
_HAS_ARGUMENTS = 0x20
_HAS_ICON = 0x40
_IS_UNICODE = 0x80

_MAX_LNK_SIZE = 4 * 1024 * 1024
_ABS_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


def _cstr(buf: bytes, off: int, unicode_: bool) -> str:
    if off <= 0 or off >= len(buf):
        return ""
    if unicode_:
        end = off
        while end + 1 < len(buf) and buf[end:end + 2] != b"\0\0":
            end += 2
        return buf[off:end].decode("utf-16-le", "replace")
    end = buf.find(b"\0", off)
    if end < 0:
        end = len(buf)
    return buf[off:end].decode("cp1252", "replace")


def _parse_link_info(data: bytes, pos: int) -> tuple[str, int]:
    """Return (target path or "", offset after LinkInfo)."""
    size, hdr_size, flags, _vol, base_off, net_off, suffix_off = struct.unpack_from("<7I", data, pos)
    if size < 0x1C or pos + size > len(data):
        raise ValueError("bad LinkInfo size")
    info = data[pos:pos + size]
    base_u = suffix_u = 0
    if hdr_size >= 0x24:
        base_u, suffix_u = struct.unpack_from("<2I", info, 0x1C)
    target = ""
    if flags & 0x1 and base_off:
        if base_u:
            base = _cstr(info, base_u, True)
            suffix = _cstr(info, suffix_u, True) if suffix_u else ""
        else:
            base = _cstr(info, base_off, False)
            suffix = _cstr(info, suffix_off, False) if suffix_off else ""
        target = base
        if suffix:
            target = ntpath.join(base, suffix) if base else suffix
    elif flags & 0x2 and net_off and net_off + 20 <= len(info):
        # CommonNetworkRelativeLink: NetNameOffset at +8, NetNameOffsetUnicode at +20 when NetNameOffset > 0x14
        name_off = struct.unpack_from("<I", info, net_off + 8)[0]
        name_off_u = 0
        if name_off > 0x14 and net_off + 24 <= len(info):
            name_off_u = struct.unpack_from("<I", info, net_off + 20)[0]
        name = _cstr(info, net_off + name_off_u, True) if name_off_u else _cstr(info, net_off + name_off, False)
        suffix = _cstr(info, suffix_off, False) if suffix_off else ""
        target = ntpath.join(name, suffix) if name and suffix else (name or suffix)
    return target, pos + size


def _read_strings(data: bytes, pos: int, flags: int) -> dict[str, str]:
    uni = bool(flags & _IS_UNICODE)
    out: dict[str, str] = {}
    for bit, key in ((_HAS_NAME, "name"), (_HAS_REL_PATH, "rel"), (_HAS_WORKING_DIR, "workdir"),
                     (_HAS_ARGUMENTS, "args"), (_HAS_ICON, "icon")):
        if not flags & bit:
            continue
        (count,) = struct.unpack_from("<H", data, pos)
        pos += 2
        nbytes = count * 2 if uni else count
        raw = data[pos:pos + nbytes]
        if len(raw) < nbytes:
            raise ValueError("truncated string data")
        out[key] = raw.decode("utf-16-le", "replace") if uni else raw.decode("cp1252", "replace")
        pos += nbytes
    return out


def parse_lnk_bytes(data: bytes) -> str | None:
    """Return the absolute Windows target path stored in a .lnk blob, or None."""
    try:
        if len(data) < _HEADER_SIZE or struct.unpack_from("<I", data, 0)[0] != _HEADER_SIZE:
            return None
        (flags,) = struct.unpack_from("<I", data, 0x14)
        pos = _HEADER_SIZE
        if flags & _HAS_ID_LIST:
            (idlen,) = struct.unpack_from("<H", data, pos)
            pos += 2 + idlen
        target = ""
        if flags & _HAS_LINK_INFO:
            try:
                target, pos = _parse_link_info(data, pos)
            except (ValueError, struct.error):
                # skip the block if its declared size is sane, else give up on string data
                (size,) = struct.unpack_from("<I", data, pos)
                pos += size
        if target and _ABS_RE.match(target):
            return target
        strings = _read_strings(data, pos, flags)
    except (struct.error, ValueError):
        return None
    rel = strings.get("rel", "").strip()
    workdir = strings.get("workdir", "").strip()
    if rel and _ABS_RE.match(rel):
        return ntpath.normpath(rel)
    if rel and workdir and _ABS_RE.match(workdir):
        # Relative to the .lnk location in theory; workdir join is only sound for ".\x" or bare names.
        if not re.match(r"^\.\.[\\/]", rel):
            return ntpath.normpath(ntpath.join(workdir, rel))
    return None


def parse_lnk(path) -> str | None:
    try:
        p = Path(path)
        if p.stat().st_size > _MAX_LNK_SIZE:
            return None
        return parse_lnk_bytes(p.read_bytes())
    except (OSError, ValueError):
        return None


def _drive_root(prefix: Path, letter: str) -> Path | None:
    if letter == "c":
        c = prefix / "drive_c"
        if c.is_dir():
            return c
    dev = prefix / "dosdevices" / f"{letter}:"
    if dev.is_dir():
        return Path(os.path.realpath(dev))
    if letter == "z":
        return Path("/")
    return None


def _child_ci(parent: Path, name: str) -> Path | None:
    cand = parent / name
    if os.path.lexists(cand):
        return cand
    folded = name.casefold()
    try:
        with os.scandir(parent) as it:
            matches = sorted(e.name for e in it if e.name.casefold() == folded)
    except OSError:
        return None
    return parent / matches[0] if matches else None


def win_to_host(prefix: Path, winpath: str) -> Path | None:
    """Map `C:\\dir\\file` to a host path inside the prefix, matching names case-insensitively."""
    if not winpath:
        return None
    p = str(winpath)
    if p.startswith("\\\\?\\"):
        p = p[4:]
    m = re.match(r"^([A-Za-z]):(?:[\\/]|$)", p)
    if not m:
        return None
    root = _drive_root(Path(prefix), m.group(1).lower())
    if root is None:
        return None
    parts: list[str] = []
    for comp in re.split(r"[\\/]+", p[2:]):
        if comp in ("", "."):
            continue
        if comp == "..":
            if parts:
                parts.pop()
            continue
        parts.append(comp)
    cur = root
    for comp in parts:
        nxt = _child_ci(cur, comp)
        if nxt is None:
            return None
        cur = nxt
    return cur
