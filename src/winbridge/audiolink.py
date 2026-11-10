"""Route WineASIO's first stereo pair to one audio device while an ASIO app runs.

WineASIO's own autoconnect wires in_N/out_N to the Nth physical port of every device, so a
laptop mic lands next to the interface's inputs (feedback) and output goes to every speaker.
audio.apply_env turns that off; this watcher links out_1/out_2 to the default sink and
in_1/in_2 to the capture node of the same device as that sink (an interface's own inputs),
falling back to the default source. It relinks when the app reopens the driver.

Run detached: `python -m winbridge.audiolink <pid>`; exits when the pid is gone.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time

POLL = 2.0
CMD_TIMEOUT = 10
SINK_ENV = "WINBRIDGE_ASIO_SINK"      # node.name overrides, e.g. per app env
SOURCE_ENV = "WINBRIDGE_ASIO_SOURCE"

_PORT_RE = re.compile(r"^\s*(\d+)\s+(\S.*)$")
_LINK_RE = re.compile(r"^\s*\d+\s+\|(->|<-)\s+(\d+)\s+")
_WINE_RE = re.compile(r"^WineASIO[^:]*:(out|in)_([12])$")


def _out(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=CMD_TIMEOUT,
                              check=False).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def parse_ports(text: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for line in text.splitlines():
        m = _PORT_RE.match(line)
        if m and "|" not in line:
            out[int(m.group(1))] = m.group(2).strip()
    return out


def parse_links(text: str) -> set[tuple[int, int]]:
    """`pw-link -lI` -> {(output port id, input port id)}."""
    links: set[tuple[int, int]] = set()
    current: int | None = None
    for line in text.splitlines():
        lm = _LINK_RE.match(line)
        if lm and current is not None:
            other = int(lm.group(2))
            links.add((current, other) if lm.group(1) == "->" else (other, current))
            continue
        pm = _PORT_RE.match(line)
        if pm:
            current = int(pm.group(1))
    return links


def default_node(which: str) -> str | None:
    m = re.search(r'node\.name = "([^"]+)"', _out(["wpctl", "inspect", f"@DEFAULT_AUDIO_{which}@"]))
    return m.group(1) if m else None


def device_of(node: str) -> str:
    """alsa_output.<device>.<profile> -> <device>; other node names map to themselves."""
    for prefix in ("alsa_output.", "alsa_input."):
        if node.startswith(prefix):
            return node[len(prefix):].rsplit(".", 1)[0]
    return node


def pick_source(sink: str | None, sources: list[str], default: str | None) -> str | None:
    if sink and sink.startswith("alsa_output."):
        same = [s for s in sources if s.startswith("alsa_input.") and device_of(s) == device_of(sink)]
        if same:
            return same[0]
    return default


def _aux_key(name: str) -> tuple[int, str]:
    m = re.search(r"(\d+)$", name)
    return (int(m.group(1)) if m else -1, name)


def _channel(ports: dict[str, int], node: str, ch: str) -> int | None:
    """Port id of node's FL/FR channel; mono nodes use MONO for both; Pro Audio
    profiles (AUX0, AUX1, ...) use their first two channels."""
    kind, side = ch.rsplit("_", 1)
    for name in (f"{node}:{ch}", f"{node}:{kind}_MONO"):
        if name in ports:
            return ports[name]
    aux = sorted((n for n in ports if n.startswith(f"{node}:{kind}_AUX")), key=_aux_key)
    if aux:
        return ports[aux[min(len(aux) - 1, 0 if side == "FL" else 1)]]
    return None


def plan(outs: dict[int, str], ins: dict[int, str], sink: str | None, source: str | None
         ) -> list[tuple[int, int]]:
    """(output id, input id) pairs that wire every WineASIO client's first stereo pair."""
    by_out = {name: pid for pid, name in outs.items()}
    by_in = {name: pid for pid, name in ins.items()}
    pairs: list[tuple[int, int]] = []
    for pid, name in outs.items():  # WineASIO:out_N are output ports
        m = _WINE_RE.match(name)
        if m and m.group(1) == "out" and sink:
            dst = _channel(by_in, sink, "playback_FL" if m.group(2) == "1" else "playback_FR")
            if dst is not None:
                pairs.append((pid, dst))
    for pid, name in ins.items():  # WineASIO:in_N are input ports
        m = _WINE_RE.match(name)
        if m and m.group(1) == "in" and source:
            src = _channel(by_out, source, "capture_FL" if m.group(2) == "1" else "capture_FR")
            if src is not None:
                pairs.append((src, pid))
    return pairs


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sync_once() -> int:
    outs, ins = parse_ports(_out(["pw-link", "-oI"])), parse_ports(_out(["pw-link", "-iI"]))
    if not any(_WINE_RE.match(n) for n in (*outs.values(), *ins.values())):
        return 0
    sink = os.environ.get(SINK_ENV) or default_node("SINK")
    sources = sorted({n.split(":", 1)[0] for n in outs.values() if ":capture_" in n})
    source = os.environ.get(SOURCE_ENV) or pick_source(sink, sources, default_node("SOURCE"))
    existing = parse_links(_out(["pw-link", "-lI"]))
    made = 0
    for src, dst in plan(outs, ins, sink, source):
        if (src, dst) not in existing:
            _out(["pw-link", str(src), str(dst)])
            made += 1
    return made


def watch(pid: int, poll: float = POLL) -> None:
    while _alive(pid):
        sync_once()
        time.sleep(poll)


def available() -> bool:
    return bool(shutil.which("pw-link") and shutil.which("wpctl"))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or not args[0].isdigit() or not available():
        return 2
    watch(int(args[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
