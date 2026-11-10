"""Distro detection, dependency status, and one-shot system package install."""
from __future__ import annotations

import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

OS_RELEASE = Path("/etc/os-release")
BOTTLES_FLATPAK = "com.usebottles.bottles"
QUERY_TIMEOUT = 15

_DISTRO_IDS = {
    "arch": ("arch", "manjaro", "endeavouros", "cachyos", "garuda", "artix"),
    "debian": ("debian", "ubuntu", "linuxmint", "pop", "raspbian", "neon"),
    "fedora": ("fedora", "rhel", "centos", "rocky", "almalinux", "nobara"),
    "opensuse": ("opensuse", "opensuse-leap", "opensuse-tumbleweed", "suse", "sles"),
}

# Fixed tables: script text is generated only from these.
PACKAGES: dict[str, list[str]] = {
    "arch": [
        "wine", "wine-mono", "wine-gecko", "winetricks", "cabextract", "icoutils",
        "unzip", "tar", "vulkan-icd-loader", "lib32-vulkan-icd-loader", "lib32-mesa",
        "lib32-gnutls", "lib32-alsa-plugins", "lib32-libpulse", "giflib",
        "gst-plugins-good", "gst-plugins-base",
    ],
    "debian": [
        "wine", "wine64", "wine32:i386", "winetricks", "cabextract", "icoutils",
        "unzip", "tar", "libvulkan1", "libvulkan1:i386", "mesa-vulkan-drivers",
        "mesa-vulkan-drivers:i386", "libgnutls30:i386", "libasound2-plugins:i386",
        "libpulse0:i386", "libgif7:i386", "gstreamer1.0-plugins-good",
    ],
    "fedora": [
        "wine", "winetricks", "cabextract", "icoutils", "unzip", "tar",
        "vulkan-loader", "vulkan-loader.i686", "mesa-vulkan-drivers",
        "mesa-vulkan-drivers.i686", "gnutls.i686", "alsa-plugins-pulseaudio.i686",
        "pulseaudio-libs.i686", "giflib.i686", "gstreamer1-plugins-good",
    ],
    "opensuse": [
        "wine", "wine-32bit", "winetricks", "cabextract", "icoutils", "unzip", "tar",
        "libvulkan1", "libvulkan1-32bit", "libgnutls30-32bit",
        "alsa-plugins-pulse-32bit", "libpulse0-32bit", "giflib-devel-32bit",
        "gstreamer-plugins-good",
    ],
}

# Packages used to decide whether 32-bit graphics libs are present.
LIB32_CHECK: dict[str, list[str]] = {
    "arch": ["lib32-vulkan-icd-loader", "lib32-mesa"],
    "debian": ["libvulkan1:i386", "mesa-vulkan-drivers:i386"],
    "fedora": ["vulkan-loader.i686", "mesa-vulkan-drivers.i686"],
    "opensuse": ["libvulkan1-32bit"],
}
VULKAN_CHECK: dict[str, str] = {
    "arch": "vulkan-icd-loader",
    "debian": "libvulkan1",
    "fedora": "vulkan-loader",
    "opensuse": "libvulkan1",
}
EXTRA_PACKAGES: dict[str, list[str]] = {d: ["lutris", "flatpak"] for d in PACKAGES}
# Build deps for WineASIO (compiler, MinGW for the Wine 10.2+ PE half, winegcc/winebuild for
# older Wine, JACK headers) and the realtime group.
AUDIO_BUILD_PACKAGES: dict[str, list[str]] = {
    "arch": ["base-devel", "mingw-w64-gcc", "wine", "realtime-privileges"],
    "debian": ["build-essential", "gcc-mingw-w64-x86-64", "binutils-mingw-w64-x86-64",
               "libwine-dev", "wine64-tools", "libjack-jackd2-dev"],
    "fedora": ["gcc", "make", "mingw64-gcc", "wine-devel", "pipewire-jack-audio-connection-kit-devel"],
    "opensuse": ["gcc", "make", "mingw64-cross-gcc", "wine-devel", "libjack-devel"],
}


@dataclass
class Dep:
    name: str
    ok: bool
    detail: str = ""
    required: bool = True


def _parse_os_release(text: str) -> list[str]:
    tokens: list[str] = []
    for line in text.splitlines():
        key, sep, val = line.partition("=")
        if not sep or key not in ("ID", "ID_LIKE"):
            continue
        try:
            parts = shlex.split(val)
        except ValueError:
            parts = [val.strip("\"'")]
        for p in parts:
            tokens.extend(p.lower().split())
    return tokens


def detect_distro() -> str:
    try:
        tokens = _parse_os_release(OS_RELEASE.read_text(encoding="utf-8"))
    except OSError:
        return "unknown"
    for tok in tokens:  # ID first, then ID_LIKE in order
        for distro, ids in _DISTRO_IDS.items():
            if tok in ids or (distro == "opensuse" and tok.startswith("opensuse")):
                return distro
    return "unknown"


def _pkg_query_argv(distro: str, pkg: str) -> list[str] | None:
    if distro == "arch":
        return ["pacman", "-Q", pkg]
    if distro == "debian":
        return ["dpkg", "-s", pkg]
    if distro in ("fedora", "opensuse"):
        return ["rpm", "-q", pkg]
    return None


def pkg_installed(distro: str, pkg: str) -> bool:
    argv = _pkg_query_argv(distro, pkg)
    if argv is None or shutil.which(argv[0]) is None:
        return False
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=QUERY_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return False
    if r.returncode != 0:
        return False
    if distro == "debian":
        return "install ok installed" in (r.stdout or "")
    return True


def _which_dep(name: str, binaries: tuple[str, ...], required: bool = True) -> Dep:
    for b in binaries:
        found = shutil.which(b)
        if found:
            return Dep(name, True, found, required)
    return Dep(name, False, "not found: " + "/".join(binaries), required)


def _pkgs_dep(name: str, distro: str, pkgs: list[str], required: bool = True) -> Dep:
    if distro == "unknown" or not pkgs:
        # Unverifiable is not missing: otherwise setup could never succeed on e.g. NixOS/Gentoo.
        return Dep(name, False, "cannot check on unknown distro", required=False)
    missing = [p for p in pkgs if not pkg_installed(distro, p)]
    if missing:
        return Dep(name, False, "missing: " + ", ".join(missing), required)
    return Dep(name, True, ", ".join(pkgs), required)


def _bottles_installed() -> bool:
    if shutil.which("flatpak") is None:
        return False
    try:
        r = subprocess.run(["flatpak", "info", BOTTLES_FLATPAK],
                           capture_output=True, text=True, timeout=QUERY_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def check_status() -> list[Dep]:
    distro = detect_distro()
    deps = [
        _which_dep("wine", ("wine", "wine64")),
        _which_dep("winetricks", ("winetricks",)),
        _which_dep("cabextract", ("cabextract",)),
        _which_dep("icoutils (wrestool)", ("wrestool",)),
        _which_dep("unzip", ("unzip",)),
        _which_dep("tar", ("tar",)),
        _pkgs_dep("vulkan loader", distro,
                  [VULKAN_CHECK[distro]] if distro in VULKAN_CHECK else []),
        _pkgs_dep("32-bit vulkan/mesa libs", distro, LIB32_CHECK.get(distro, [])),
    ]
    lutris = _which_dep("lutris", ("lutris",), required=False)
    deps.append(lutris)
    ok = _bottles_installed()
    deps.append(Dep("bottles (flatpak)", ok, BOTTLES_FLATPAK if ok else "not installed",
                    required=False))
    return deps


def is_ready() -> bool:
    return all(d.ok for d in check_status() if d.required)


def _q(items: list[str]) -> str:
    return " ".join(shlex.quote(i) for i in items)


def build_script(distro: str, extras: bool = False) -> str | None:
    """Return the root shell script for distro, or None if unsupported."""
    if distro not in PACKAGES:
        return None
    pkgs = list(PACKAGES[distro])
    if extras:
        pkgs += EXTRA_PACKAGES[distro]
    p = _q(pkgs)
    lines = ["set -e"]
    if distro == "arch":
        lines += [
            "conf=/etc/pacman.conf",
            "if ! grep -q '^\\[multilib\\]' \"$conf\"; then",
            "  echo 'Enabling [multilib] in pacman.conf'",
            "  sed -i '/^#\\[multilib\\]/{s/^#//;n;s/^#Include/Include/}' \"$conf\"",
            "  if ! grep -q '^\\[multilib\\]' \"$conf\"; then",
            "    printf '\\n[multilib]\\nInclude = /etc/pacman.d/mirrorlist\\n' >> \"$conf\"",
            "  fi",
            # -Sy without -u followed by -S is an unsupported partial upgrade on Arch.
            "  pacman -Syu --noconfirm",
            "fi",
            # one renamed/removed package must not abort the whole install
            "avail=''",
            f"for pkg in {p}; do",
            "  if pacman -Si \"$pkg\" >/dev/null 2>&1; then avail=\"$avail $pkg\"; else echo \"Skipping unavailable package: $pkg\"; fi",
            "done",
            "pacman -S --needed --noconfirm $avail",
        ]
    elif distro == "debian":
        lines += [
            "export DEBIAN_FRONTEND=noninteractive",
            "dpkg --add-architecture i386",
            "apt-get update",
            f"apt-get install -y {p}",
        ]
    elif distro == "fedora":
        lines += [f"dnf install -y {p}"]
    else:
        lines += [f"zypper -n in {p}"]
    if extras:
        fp = shlex.quote(BOTTLES_FLATPAK)
        lines += [
            "flatpak remote-add --if-not-exists flathub "
            "https://flathub.org/repo/flathub.flatpakrepo "
            "|| echo 'warning: could not add flathub'",
            f"flatpak install -y --noninteractive flathub {fp} "
            "|| echo 'warning: bottles install failed'",
        ]
    return "\n".join(lines) + "\n"


def _emit(progress: Callable[[str], None], msg: str) -> None:
    try:
        progress(msg)
    except Exception:  # noqa: BLE001 - a broken UI callback must not abort root work
        pass


def install_system_deps(progress: Callable[[str], None] = print,
                        extras: bool = False) -> bool:
    distro = detect_distro()
    script = build_script(distro, extras)
    if script is None:
        _emit(progress, "Unsupported distro; install wine, winetricks and 32-bit vulkan libs manually.")
        return False
    _emit(progress, f"Installing packages for {distro} (authentication required)...")
    return _run_root_script(script, progress)


def build_audio_script(distro: str) -> str | None:
    """Root script: WineASIO build deps (best effort per package) + realtime/audio group for the user."""
    if distro not in AUDIO_BUILD_PACKAGES:
        return None
    p = _q(AUDIO_BUILD_PACKAGES[distro])
    avail_check = {
        "arch": "pacman -Si \"$pkg\" >/dev/null 2>&1",
        "debian": "apt-cache show \"$pkg\" >/dev/null 2>&1",
        "fedora": "dnf info \"$pkg\" >/dev/null 2>&1",
        "opensuse": "zypper -n info \"$pkg\" 2>/dev/null | grep -q '^Name'",
    }[distro]
    install = {
        "arch": "pacman -S --needed --noconfirm $avail",
        "debian": "apt-get install -y $avail",
        "fedora": "dnf install -y $avail",
        "opensuse": "zypper -n in $avail",
    }[distro]
    lines = ["set -e"]
    if distro == "debian":
        lines += ["export DEBIAN_FRONTEND=noninteractive", "apt-get update"]
    lines += [
        "avail=''",
        f"for pkg in {p}; do",
        f"  if {avail_check}; then avail=\"$avail $pkg\"; else echo \"Skipping unavailable package: $pkg\"; fi",
        "done",
        install,
    ]
    if distro == "arch":
        # pipewire-jack conflicts with jack2; only add it when nothing provides libjack yet.
        lines.append("pacman -T jack >/dev/null || pacman -S --needed --noconfirm pipewire-jack")
    lines += [
        'user=$(id -nu "${PKEXEC_UID:-0}" 2>/dev/null || true)',
        'if [ -n "$user" ] && [ "$user" != root ]; then',
        "  for g in realtime audio; do",
        '    if getent group "$g" >/dev/null; then usermod -aG "$g" "$user"; echo "Added $user to group $g (log out and in)"; break; fi',
        "  done",
        "fi",
    ]
    return "\n".join(lines) + "\n"


def install_audio_build_deps(progress: Callable[[str], None] = print) -> bool:
    distro = detect_distro()
    script = build_audio_script(distro)
    if script is None:
        _emit(progress, "Unsupported distro; install gcc, make, Wine development tools and JACK headers manually.")
        return False
    return _run_root_script(script, progress)


def _run_root_script(script: str, progress: Callable[[str], None]) -> bool:
    if shutil.which("pkexec") is None:
        _emit(progress, "pkexec not found; install polkit.")
        return False
    try:
        proc = subprocess.Popen(["pkexec", "sh", "-c", script],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace")
    except OSError as e:
        _emit(progress, f"Could not start pkexec: {e}")
        return False
    assert proc.stdout is not None
    for line in proc.stdout:
        _emit(progress, line.rstrip("\n"))
    rc = proc.wait()
    if rc == 0:
        _emit(progress, "Done.")
        return True
    why = {126: " (authentication dismissed or not authorized)",
           127: " (authentication failed)"}.get(rc, "")
    _emit(progress, f"Install failed with exit code {rc}{why}.")
    return False


def remove_system_deps() -> None:
    """Deliberately not implemented: system packages are never removed."""
    raise NotImplementedError("winbridge never removes system packages")
