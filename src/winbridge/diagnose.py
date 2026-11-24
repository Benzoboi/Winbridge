"""Explain in plain language why a Windows program failed to start.

Input is what we have after a launch: the exe, its exit code and the tail of its run log.
Output is a Diagnosis (title, explanation, suggestion) or None when there is nothing useful
to say. Stdlib only; never raises for unreadable files.

Note: runtime sets WINEDEBUG=-all, which hides Wine's `err:` lines (e.g. missing DLL names).
So besides log text we also use the exit code (Wine exits with the low byte of the NTSTATUS,
0xc0000135 STATUS_DLL_NOT_FOUND -> 53) and the exe's own PE import table.
"""
from __future__ import annotations

import mmap
import os
import re
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import models, paths
from .i18n import tr

# A program that exits non-zero within this many seconds "failed to start".
QUICK_EXIT_SECONDS = 20.0
LOG_TAIL_BYTES = 64 << 10
EXE_SCAN_BYTES = 32 << 20
DLL_NOT_FOUND_EXIT = 0x35  # STATUS_DLL_NOT_FOUND (0xc0000135) & 0xff
_MAX_IMPORTS = 1024
_MAX_DIR_ENTRIES = 4096


@dataclass(frozen=True)
class Diagnosis:
    kind: str
    title: str
    explanation: str
    suggestion: str

    def as_tuple(self) -> tuple[str, str, str]:
        return self.title, self.explanation, self.suggestion

    def body(self) -> str:
        return f"{self.explanation}\n{self.suggestion}"


def _make(kind: str, **fmt: Any) -> Diagnosis:
    return Diagnosis(kind, tr(f"diag.{kind}.title", **fmt), tr(f"diag.{kind}.explain", **fmt),
                     tr(f"diag.{kind}.suggest", **fmt))


# --------------------------------------------------------------------------- PE inspection

@dataclass
class PEInfo:
    kind: str                       # "pe32" | "pe64" | "dos16" (MZ without PE: DOS/Win16)
    machine: int = 0
    imports: list[str] = field(default_factory=list)   # lowercase DLL names
    dotnet: bool = False


def _cstr(buf: Any, off: int, limit: int = 256) -> str:
    end = buf.find(b"\0", off, off + limit)
    raw = bytes(buf[off:end if end != -1 else off + limit])
    return raw.decode("ascii", "replace")


def _parse_pe(buf: Any) -> PEInfo | None:
    if len(buf) < 64 or bytes(buf[:2]) != b"MZ":
        return None
    (pe_off,) = struct.unpack_from("<I", buf, 0x3C)
    if pe_off + 24 > len(buf) or bytes(buf[pe_off:pe_off + 4]) != b"PE\0\0":
        return PEInfo("dos16")
    machine, nsec, _t, _p, _n, opt_size, _c = struct.unpack_from("<HHIIIHH", buf, pe_off + 4)
    opt = pe_off + 24
    (magic,) = struct.unpack_from("<H", buf, opt)
    if magic == 0x10B:
        kind, nrva_off, dd = "pe32", opt + 92, opt + 96
    elif magic == 0x20B:
        kind, nrva_off, dd = "pe64", opt + 108, opt + 112
    else:
        return PEInfo("pe32" if machine == 0x14C else "pe64", machine)
    (nrva,) = struct.unpack_from("<I", buf, nrva_off)
    info = PEInfo(kind, machine)

    def ddir(i: int) -> tuple[int, int]:
        return struct.unpack_from("<II", buf, dd + 8 * i) if i < min(nrva, 16) else (0, 0)

    info.dotnet = ddir(14)[0] != 0  # CLR runtime header
    sections = []
    sec = opt + opt_size
    for i in range(min(nsec, 96)):
        vsize, va, rawsize, rawptr = struct.unpack_from("<IIII", buf, sec + i * 40 + 8)
        sections.append((va, max(vsize, rawsize), rawptr))

    def off(rva: int) -> int:
        for va, size, raw in sections:
            if va <= rva < va + size:
                return rva - va + raw
        raise ValueError("rva outside sections")

    imp_rva, _size = ddir(1)
    if imp_rva:
        pos = off(imp_rva)
        for i in range(_MAX_IMPORTS):
            desc = struct.unpack_from("<IIIII", buf, pos + 20 * i)
            if not any(desc):
                break
            try:
                name = _cstr(buf, off(desc[3])).strip().lower()
            except ValueError:
                continue
            if name:
                info.imports.append(name)
    return info


def pe_info(exe: str | Path | None) -> PEInfo | None:
    if not exe:
        return None
    try:
        with open(exe, "rb") as f:
            if os.fstat(f.fileno()).st_size < 64:
                return None
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                return _parse_pe(m)
    except (OSError, ValueError, struct.error):
        return None


# --------------------------------------------------------------------------- anti-cheat

_AC_LOG_RE = [
    ("EasyAntiCheat", re.compile(r"easy\s*anti\s*-?\s*cheat|\beac(_eos)?\.(sys|dll|exe)\b|start_protected_game",
                                 re.I)),
    ("BattlEye", re.compile(r"battl\s*eye|\bbe(client|service|daemon)\w*\.(dll|exe|sys)\b", re.I)),
    ("Riot Vanguard", re.compile(r"\bvgk(\.sys)?\b|\bvgc\.exe\b|riot\s*vanguard", re.I)),
]
_AC_NEEDLES = [
    ("EasyAntiCheat", b"EasyAntiCheat"),
    ("BattlEye", b"BEClient"),
    ("BattlEye", b"BattlEye"),
    ("Riot Vanguard", b"vgk.sys"),
]


def _anticheat_in_text(text: str) -> str | None:
    for engine, rx in _AC_LOG_RE:
        if rx.search(text):
            return engine
    return None


def _anticheat_file(name: str) -> str | None:
    n = name.lower()
    if "easyanticheat" in n or n.startswith("start_protected_game"):
        return "EasyAntiCheat"
    if "battleye" in n or n.startswith("beservice") or n.endswith("_be.exe"):
        return "BattlEye"
    if n in ("vgc.exe", "vgk.sys") or "riot vanguard" in n:
        return "Riot Vanguard"
    return None


def _anticheat_in_dirs(exe: Path) -> str | None:
    """Anti-cheat runtimes ship next to the game exe (EasyAntiCheat/, BattlEye/, *_BE.exe)."""
    seen: set[str] = set()
    for d in (exe.parent, exe.parent.parent):
        key = os.path.abspath(d)
        if key in seen:
            continue
        seen.add(key)
        try:
            with os.scandir(d) as it:
                for i, entry in enumerate(it):
                    if i >= _MAX_DIR_ENTRIES:
                        break
                    found = _anticheat_file(entry.name)
                    if found:
                        return found
        except OSError:
            continue
    return None


def _anticheat_in_exe(exe: Path) -> str | None:
    """Look for anti-cheat module names inside the exe (import names, embedded strings)."""
    try:
        with open(exe, "rb") as f:
            if os.fstat(f.fileno()).st_size == 0:
                return None
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                end = min(len(m), EXE_SCAN_BYTES)
                for engine, needle in _AC_NEEDLES:
                    if m.find(needle, 0, end) != -1 or m.find(needle.decode().encode("utf-16-le"), 0, end) != -1:
                        return engine
    except (OSError, ValueError):
        return None
    return None


# --------------------------------------------------------------------------- log patterns

_KERNEL_RE = re.compile(
    r"ZwLoadDriver|NtLoadDriver|IoCreateDriver|winedevice|err:ntoskrnl|"
    r"\b\w+\.sys\b.{0,80}\b(fail|error|not (found|supported))", re.I)
_WINE_START_RE = re.compile(
    r"wine: could not (load|exec|find)|wine: failed to (initialize|start|open)|wine client error|"
    r"wineserver: .*(error|failed)|could not load ntdll|cannot find wineserver|"
    r"pressure-vessel.*(error|failed)|bwrap: |steam-runtime.*error|umu.*(Traceback|ERROR)|"
    r"^Traceback \(most recent call last\)", re.I | re.M)
_ARCH32_RE = re.compile(
    r"wine32 is missing|multiarch needs to be enabled|is a 32-bit installation, it cannot support 64-bit|"
    r"wow64.*not (supported|available)|Bad EXE format|16-bit (application|program)s? (is|are) not supported",
    re.I)
_DOTNET_RE = re.compile(
    r"Wine Mono is not installed|err:mscoree|mscoree\.dll.{0,40}not found|\.NET Framework|"
    r"Unhandled Exception:\s*System\.|System\.(IO\.FileNotFound|TypeLoad|MissingMethod)Exception", re.I)
_DLL_RE = re.compile(r"Library\s+(\S+?\.dll)\b.{0,120}?not found", re.I)
_VULKAN_RE = re.compile(
    r"VK_ERROR_\w+|vkCreateInstance failed|vkEnumeratePhysicalDevices|DXVK: No adapters found|"
    r"Failed to (load|create) vulkan|vulkan.{0,40}(not found|not supported|unavailable|no suitable)|"
    r"err:vulkan|No Vulkan (devices|driver)|D3D11CreateDevice.{0,40}fail|vkd3d.{0,60}fail", re.I)
_CRASH_RE = re.compile(r"Unhandled (page fault|exception)|unhandled exception|wine: Assertion", re.I)

_VCRT_RE = re.compile(r"^(vcruntime\d+(_\d+)?|msvcp\d+(_\w+)?|msvcr\d+|api-ms-win-crt-[\w-]+|ucrtbase|"
                      r"vcomp\d+|concrt\d+|mfc\d+u?)\.dll$")
_DX_RE = re.compile(r"^(d3dx\d+(_\d+)?|d3dx1\d_\d+|d3dcompiler_\d+|xinput1_\d|xaudio2_\d|x3daudio1_\d|"
                    r"xapofx1_\d|xactengine\d_\d)\.dll$")


_ROBLOX_RE = re.compile(r"^roblox(player|studio)", re.I)


def _strip_command_lines(text: str) -> str:
    """runtime writes '$ argv' first; paths in it must not count as evidence."""
    return "\n".join(line for line in text.splitlines() if not line.startswith("$ "))


def _dll_diagnosis(dll: str, program: str) -> Diagnosis:
    low = dll.lower()
    if low == "mscoree.dll":
        return _make("dotnet", program=program)
    if _VCRT_RE.match(low):
        return _make("vcruntime", program=program, dll=dll)
    if _DX_RE.match(low):
        return _make("directx", program=program, dll=dll)
    return _make("missing_dll", program=program, dll=dll)


def _guess_missing_from_imports(info: PEInfo | None, program: str) -> Diagnosis:
    """Exit 53 without a named DLL: pick the likeliest culprit from the exe's imports."""
    imports = info.imports if info else []
    for pick in (_VCRT_RE, _DX_RE):
        for dll in imports:
            if pick.match(dll):
                return _dll_diagnosis(dll, program)
    if info and info.dotnet:
        return _make("dotnet", program=program)
    return _make("missing_dll", program=program, dll=tr("diag.unknown_dll"))


def diagnose(exe: str | Path | None, exit_code: int | None, log_tail: str = "") -> Diagnosis | None:
    """Best explanation for a failed run, most specific cause first.

    exit_code None means "unknown" (e.g. an installer): then only concrete log evidence counts.
    exit_code 0 never yields a diagnosis.
    """
    if exit_code == 0:
        return None
    exe_path = Path(exe) if exe else None
    program = exe_path.name if exe_path else "?"
    text = _strip_command_lines(log_tail or "")
    failed = exit_code is not None

    if exe_path is not None and _ROBLOX_RE.search(exe_path.name):
        return _make("roblox", program=program)
    engine = _anticheat_in_text(text)
    if engine is None and failed and exe_path is not None:
        engine = _anticheat_in_dirs(exe_path) or _anticheat_in_exe(exe_path)
    if engine:
        return _make("anticheat", program=program, engine=engine)
    if _KERNEL_RE.search(text):
        return _make("kernel_driver", program=program)
    if _WINE_START_RE.search(text) or exit_code in (126, 127):
        return _make("wine_start", program=program)
    info = pe_info(exe_path) if failed else None
    if _ARCH32_RE.search(text):
        return _make("arch32", program=program)
    if info is not None and info.kind == "dos16":
        return _make("dos16", program=program)
    m = _DLL_RE.search(text)
    if m:
        return _dll_diagnosis(m.group(1), program)
    if _DOTNET_RE.search(text):
        return _make("dotnet", program=program)
    if exit_code == DLL_NOT_FOUND_EXIT:
        return _guess_missing_from_imports(info, program)
    if _VULKAN_RE.search(text):
        return _make("vulkan", program=program)
    if not failed:
        return None
    if info is not None and info.dotnet:
        return _make("dotnet", program=program)
    return _make("crash", program=program, code=exit_code)


# --------------------------------------------------------------------------- logs + watching

def read_tail(path: str | Path | None, max_bytes: int = LOG_TAIL_BYTES) -> str:
    if not path:
        return ""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return f.read(max_bytes).decode("utf-8", "replace")
    except OSError:
        return ""


def latest_log(key: str) -> Path | None:
    """Newest log runtime wrote for key (same naming as runtime._open_log)."""
    safe = models.slugify(key)[:60] or "run"
    try:
        logs = [p for p in paths.LOG_DIR.glob(f"{safe}-2*.log") if p.is_file()]
        return max(logs, key=lambda p: p.stat().st_mtime) if logs else None
    except OSError:
        return None


def wait_quick_exit(proc: Any, timeout: float = QUICK_EXIT_SECONDS) -> int | None:
    """Exit code if proc ends within timeout, else None (still running: assume it started fine)."""
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    except (OSError, ValueError, AttributeError):
        return None
    return rc if isinstance(rc, int) else None


def explain_exit(proc: Any, exe: str | Path, timeout: float = QUICK_EXIT_SECONDS) -> Diagnosis | None:
    """Block up to timeout on a launched program; diagnose it if it failed quickly."""
    rc = wait_quick_exit(proc, timeout)
    if rc is None or rc == 0:
        return None
    return diagnose(exe, rc, read_tail(getattr(proc, "log_path", None)))


def explain_install(installer: str | Path) -> Diagnosis | None:
    """Explain an installer that produced no apps, from its log (exit code is unknown)."""
    stem = Path(installer).stem
    return diagnose(installer, None, read_tail(latest_log(f"install-{stem}")))
