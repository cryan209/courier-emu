#!/usr/bin/env python3
"""Trace I-Modem panel I/O with local NAC firmware and a simulated BRI peer.

Run from the repo root with: python -m tools.trace_imodem_panel --help
No physical lines, network connections, firmware modifications or NVRAM writes.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from courier_emu.bri import (
    BEARER_UNRESTRICTED_64K, CAPABILITY_SPEECH, CAUSE_NORMAL_CLEARING,
    CONNECT, CONNECT_ACKNOWLEDGE, DISCONNECT, IE_BEARER_CAPABILITY,
    IE_CHANNEL_IDENTIFICATION, RELEASE, RELEASE_COMPLETE, SETUP, BriNetwork,
    audio_bearer, called_party_number, calling_party_number, cause,
    channel_identification, element, q931_message,
)
from courier_emu.isdn import IsdnMachine
from courier_emu.isdn_console import scripted_pump
from courier_emu.nac import NacImage

TESTED_IMAGE = "3f9a7aa8033323c28eebfee950b53267a67b7ad9141ebf30271918d0babbe358"
PANEL_PORT = 0x100
MODE_ADDRESS = 0x26000 + 0xE3AD
MODE_PULSE_START = 51_000_000
MODE_PULSE_END = 55_000_000
RELEASE_AT = 56_000_000
BUDGET = 85_000_000


class PanelPeer(BriNetwork):
    """Observe the guest's selected channel separately from the SETUP offer."""

    offered_channel = 1
    release_at = RELEASE_AT
    connected_reference: int | None = None
    connected_channel: int | None = None
    cleared_at: int | None = None
    transitions: list[dict]

    def _send_setup(self) -> None:
        if self.offered_channel == 2:
            self._setup = self._setup.replace(
                channel_identification(1), channel_identification(2), 1)
            self.media_channel = 2
        super()._send_setup()

    def service(self, dsc, instructions: int) -> None:
        previous = self.call_state
        super().service(dsc, instructions)
        if self.call_state != previous:
            self.transitions.append({
                "instruction": instructions, "state": self.call_state,
                "channel": self.media_channel,
            })
            if self.call_state == "active":
                self.connected_channel = self.media_channel
        if (instructions >= self.release_at and self.call_state == "active"
                and self.cleared_at is None and self.connected_reference is not None):
            self._send_layer3(self._call_link_tei(), q931_message(
                DISCONNECT, self.connected_reference, True, cause(CAUSE_NORMAL_CLEARING),
            ))
            self.call_state = "release-request"
            self.cleared_at = instructions

    def _send_layer3(self, tei: int, info: bytes) -> None:
        # Our CONNECT ACK refers to the guest's actual CONNECT, even when
        # an unrelated global RELEASE COMPLETE cleared the peer's stored ref.
        if len(info) >= 4 and info[1] == 1 and info[3] == CONNECT_ACKNOWLEDGE:
            self.connected_reference = info[2] & 0x7F
        super()._send_layer3(tei, info)


class OverlapPeer(PanelPeer):
    """Minimal test switch: one ordinary bearer plus a second Q.931 leg.

    The second call has its own reference and never changes the primary
    call's media accounting. It does not provide a second media endpoint.
    """
    second_ref = 2
    release_at = 95_000_000

    def __init__(self, *args, handset: bool, **kwargs):
        super().__init__(*args, **kwargs)
        self.handset = handset
        self.second_tei = None
        self.first_active_at = None
        self.second_connected_at = None
        self.second_clearing = False
        self.second_events = []
        self.mux_changes = []

    def service(self, dsc, instructions: int) -> None:
        super().service(dsc, instructions)
        routes = dsc.bearer_routes()
        if not self.mux_changes or self.mux_changes[-1][1] != routes:
            self.mux_changes.append((instructions, routes))
        if self.call_state == "active" and self.media_channel == 1:
            if self.first_active_at is None:
                self.first_active_at = instructions
            if self.second_tei is None and instructions >= self.first_active_at + 750_000:
                tei = self._call_link_tei()
                if self._link(tei).established:
                    self.second_tei = tei
                    bearer = (audio_bearer(CAPABILITY_SPEECH) if self.handset
                              else BEARER_UNRESTRICTED_64K)
                    number = "7349196" if self.handset else "7349195"
                    ies = (element(IE_BEARER_CAPABILITY, bearer) + channel_identification(2)
                           + calling_party_number("5551001") + called_party_number(number))
                    self._send_layer3(tei, q931_message(SETUP, self.second_ref, True, ies))
                    self.second_events.append({
                        "instruction": instructions, "message": "sent SETUP",
                        "channel": 2, "b1_active": True,
                    })
        if (self.second_connected_at is not None and not self.second_clearing
                and instructions >= self.second_connected_at + 10_000_000):
            self._send_layer3(self.second_tei, q931_message(
                DISCONNECT, self.second_ref, True, cause(CAUSE_NORMAL_CLEARING)))
            self.second_clearing = True
            self.second_events.append({
                "instruction": instructions, "message": "sent DISCONNECT",
                "channel": 2,
                "b1_active": self.call_state == "active" and self.media_channel == 1,
            })

    def _call_control(self, message, tei: int) -> None:
        if (tei != self.second_tei or message.call_reference != self.second_ref
                or message.from_originator):
            return super()._call_control(message, tei)
        channel = message.elements.get(IE_CHANNEL_IDENTIFICATION)
        self.second_events.append({
            "instruction": self.instructions,
            "message": message.name,
            "channel": (channel[0] & 3) if channel else None,
            "cause": message.cause_value,
            "b1_active": self.call_state == "active" and self.media_channel == 1,
        })
        if message.message_type == CONNECT:
            self.second_connected_at = self.instructions
            self._send_layer3(tei, q931_message(CONNECT_ACKNOWLEDGE, self.second_ref, True))
        elif message.message_type == DISCONNECT:
            self._send_layer3(tei, q931_message(RELEASE, self.second_ref, True))
        elif message.message_type == RELEASE:
            self._send_layer3(tei, q931_message(RELEASE_COMPLETE, self.second_ref, True))


class PanelTrace(IsdnMachine):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.panel_edges: list[dict] = []
        self._previous_panel: int | None = None

    def write_port(self, port: int, value: int) -> None:
        if port == PANEL_PORT and value != self._previous_panel:
            self._previous_panel = value
            self.panel_edges.append({
                "instruction": self.instructions,
                "value": f"0x{value:02x}",
                "b2_b1_mode": list(self.uc.mem_read(MODE_ADDRESS, 2)),
            })
        super().write_port(port, value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="local Ie030002.nac firmware")
    parser.add_argument("scenario", choices=("off", "idle", "at", "audio", "data", "b2-synthetic", "b2-overlap", "b2-busy-control"))
    parser.add_argument("--offer-channel", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    scenario = args.scenario
    peer = None
    overlap = scenario in ("b2-overlap", "b2-busy-control")
    handset = scenario == "b2-overlap"
    call = scenario in ("audio", "data") or overlap
    if scenario not in ("off", "at"):
        peer_class = OverlapPeer if overlap else PanelPeer
        peer_options = {"handset": handset} if overlap else {}
        peer = peer_class(
            establish="terminal", activate_at=3_000_000,
            call_at=20_000_000 if call else None,
            call_to="7349195",
            bearer=audio_bearer() if scenario == "audio" else BEARER_UNRESTRICTED_64K,
            **peer_options,
        )
        peer.offered_channel = 1 if overlap else args.offer_channel
        peer.transitions = []
    pump = None
    if scenario == "at":
        pump = scripted_pump(["ATS0=1", "ATS0=0", "AT&C0", "AT&C1"],
                             after=7_000_000, every=10_000_000)
    elif overlap:
        pump = scripted_pump(["ATS0=1", "ATA"], after=7_000_000, every=23_000_000)
    elif call:
        pump = scripted_pump(["ATA"], after=30_000_000)
    elif scenario == "b2-synthetic":
        # Deliberate RAM-only stimulus of this exact firmware's first mode
        # byte. This confirms the output mask, not B2 call negotiation.
        def pump(machine):
            if MODE_PULSE_START <= machine.instructions < MODE_PULSE_END:
                machine.uc.mem_write(MODE_ADDRESS, b"\x07")
            elif MODE_PULSE_END <= machine.instructions < MODE_PULSE_END + 1_000_000:
                machine.uc.mem_write(MODE_ADDRESS, b"\x00")

    image = NacImage.load(args.image)
    fingerprint = sha256(image.data).hexdigest()
    if scenario == "b2-synthetic" and fingerprint != TESTED_IMAGE:
        parser.error("B2 RAM stimulus is only defined for the verified Ie030002.nac build")
    # Keep the erased-flash conditions used for the lamp captures.
    machine = PanelTrace(image, with_dsp=True, bri=peer, serial_pump=pump,
                         dte_framing="stored",
                         offhook_at=55_000_000 if handset else None)
    try:
        result = machine.run(105_000_000 if overlap else BUDGET).to_dict()
    finally:
        machine.mailbox.close()
    print(json.dumps({
        "image_sha256": fingerprint,
        "scenario": scenario,
        "status": result["status"],
        "error": result["error"],
        "serial_a": result["serial_a"],
        "port_0x100_reads": machine.io_counts[("in", PANEL_PORT)],
        "port_0x100_edges": machine.panel_edges,
        "bri": None if peer is None else {
            "offer_channel": peer.offered_channel if call else None,
            "connected_channel": peer.connected_channel,
            "peer_clear_instruction": peer.cleared_at,
            "final_call_state": peer.call_state,
            "call_transitions": peer.transitions,
            "events": peer.events,
        },
        "overlap": None if not isinstance(peer, OverlapPeer) else {
            "second_call_events": peer.second_events,
            "mux_route_changes": peer.mux_changes,
        },
    }, indent=2))
    return int(bool(result["error"]))


if __name__ == "__main__":
    raise SystemExit(main())
