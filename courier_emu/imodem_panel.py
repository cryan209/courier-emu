"""Observed external I-Modem indicators; see docs/imodem-front-panel.md."""

from __future__ import annotations

from hashlib import sha256
import json
import os

TESTED_IMAGE = "3f9a7aa8033323c28eebfee950b53267a67b7ad9141ebf30271918d0babbe358"
PANEL_PORT = 0x100
MODE_ADDRESS = 0x26000 + 0xE3AD
REVISION_ADDRESS = 0x26000 + 0xC8F1
LAMP_MASKS = {"NS": 0x01, "AA": 0x04, "B1": 0x10, "B2": 0x40}
PANEL_NAMES = ("B1", "B2", "AA", "CD", "NS", "RD", "SD", "DTR", "MR",
               "RTS", "CTS", "SYNC", "ARQ/FAX")


class PanelDecoder:
    """Return edge levels plus persistent blink modes, not aliased CSS states."""

    def __init__(self):
        self.last_ns = None
        self.last_ns_edge = None
        self.last_line = None
        self.ns_blink = False

    def sample(self, value, b2_mode, b1_mode, instruction, line_active):
        lamps = {name: bool(value & mask) for name, mask in LAMP_MASKS.items()}
        ns = lamps["NS"]
        if self.last_line != line_active:
            self.last_ns_edge = None
            self.ns_blink = False
        elif self.last_ns is not None and ns != self.last_ns:
            # Verified disconnected trace: consecutive NS edges are about
            # five million retired instructions apart. Do not infer a blink
            # from a single startup edge or a line-state change.
            gap = None if self.last_ns_edge is None else instruction - self.last_ns_edge
            self.ns_blink = gap is not None and 4_000_000 <= gap <= 6_000_000
            self.last_ns_edge = instruction
        elif self.last_ns_edge is not None and instruction - self.last_ns_edge > 7_500_000:
            self.ns_blink = False
        self.last_ns, self.last_line = ns, line_active
        blink = {"NS": "slow"} if self.ns_blink else {}
        for name, mode in (("B1", b1_mode), ("B2", b2_mode)):
            if mode not in (0, 7):
                blink[name] = "slow" if mode == 8 else "fast"
        return lamps, blink


class PanelWriter:
    """Write bounded, nonblocking snapshots on the GUI's separate lamp pipe."""

    def __init__(self, fd: int, image: bytes):
        self.fd: int | None = fd
        self.supported = sha256(image).hexdigest() == TESTED_IMAGE
        self.decoder = PanelDecoder()
        self.sent = None
        os.set_blocking(fd, False)

    def announce(self):
        self._send({}, {}, "waiting" if self.supported else "unmapped")

    def __call__(self, value, machine):
        if self.fd is None or not self.supported:
            return
        if machine.uc.mem_read(REVISION_ADDRESS, 1)[0] & 4:
            self._send({}, {}, "unmapped")
            return
        b2_mode, b1_mode = machine.uc.mem_read(MODE_ADDRESS, 2)
        lamps, blink = self.decoder.sample(
            value, b2_mode, b1_mode, machine.instructions, machine.dsc.activated,
        )
        self._send(lamps, blink, "mapped")

    def _send(self, lamps, blink, status):
        if self.fd is None:
            return
        line = json.dumps({"panel": "imodem", "status": status, "lamps": lamps,
                           "blink": blink}, separators=(",", ":")).encode("ascii") + b"\n"
        if line == self.sent:
            return
        try:
            os.write(self.fd, line)
        except BlockingIOError:
            return
        except BrokenPipeError:
            self.fd = None
            return
        self.sent = line


def parse_snapshot(line):
    """Validate an I-Modem lamp pipe message without changing the analogue format."""
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict) or record.get("panel") != "imodem":
        return None
    status = record.get("status")
    lamps, blink = record.get("lamps"), record.get("blink")
    if (status not in ("waiting", "unmapped", "mapped")
            or not isinstance(lamps, dict) or not isinstance(blink, dict)
            or any(name not in LAMP_MASKS or type(value) is not bool
                   for name, value in lamps.items())
            or any(name not in lamps or mode not in ("slow", "fast")
                   for name, mode in blink.items())):
        return None
    if status != "mapped" and (lamps or blink):
        return None
    return ({name: lamps.get(name) for name in PANEL_NAMES}, blink, status)
