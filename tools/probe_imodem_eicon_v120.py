"""Offline incoming V.120 call from an Eicon profile 6 software peer."""
import argparse
from hashlib import shake_256
import json
from pathlib import Path
import sys
import struct

from courier_emu.bri import BriNetwork
from courier_emu.imodem_config import (
    CONFIGURATION_PAGES, CRC_OFFSET, DATA_BEARER, ISDN_BLOCK, ISDN_BLOCK_LENGTH,
    NUMBER_LENGTH, PAGE_SIZE, nvram_from_flash, page_crc, page_is_sealed, set_dte_framing,
)
from courier_emu.imodem_sync_dte import REVERSE_BITS
from courier_emu.isdn import IsdnMachine
from courier_emu.isdn_console import scripted_pump
from courier_emu.nac import NacImage
from courier_emu.sio import EVEN, NONE, FRAMING_NAMES, framed, received
from courier_emu.v120 import HdlcReceiver, V120Link
from tools.probe_imodem_eicon_clear import Peer, matches


class IncomingV120Switch(BriNetwork):
    def _place_call(self):
        # Offer the LLC recovered from the I-Modem's own SETUP. Use it for
        # the offer only; the Eicon backend handles the actual B channel.
        self.v120 = V120Link(llc=bytes.fromhex("48763bc0c2e2"))
        try:
            super()._place_call()
        finally:
            self.v120 = None


class EiconV120Peer(Peer):
    def __init__(self, backend, *, reverse):
        super().__init__(backend)
        self.reverse = reverse
        self.tx_frames = HdlcReceiver()
        self.rx_frames = HdlcReceiver()

    def exchange(self, data):
        data = data.translate(REVERSE_BITS) if self.reverse else data
        reply = super().exchange(data)
        self.rx_frames.feed(data)
        self.tx_frames.feed(reply)
        self.backend.tick(self.backend.rx_octets / 8_000)
        return reply.translate(REVERSE_BITS) if self.reverse else reply


def build_v120_8n1_profile(image):
    """Create a disposable profile through the guest's own AT&W writer."""
    machine = IsdnMachine(
        image, with_dsp=True, dte_framing="stored",
        serial_pump=scripted_pump(["AT*V2=1", "AT&W"],
                                  after=7_000_000, every=22_000_000),
    )
    try:
        result = machine.run(48_000_000).to_dict()
        if result["error"] or result["serial_a"].count("\r\nOK\r\n") < 2:
            raise RuntimeError("guest did not save a configuration profile")
        nvram = bytearray(set_dte_framing(nvram_from_flash(machine.flash.contents), NONE))
    finally:
        machine.mailbox.close()

    # The erased flash's dialing defaults are not a complete stored network
    # record. Populate this isolated switch's simulated NI-1 data line.
    def number(text):
        return text.encode("ascii").ljust(NUMBER_LENGTH, b"\0")

    block = (b"21" + number("017349195011") + number("017349196011")
             + number("7349195") + number("7349196") + b"00000")
    assert len(block) == ISDN_BLOCK_LENGTH
    written = 0
    for start in range(0, CONFIGURATION_PAGES * PAGE_SIZE, PAGE_SIZE):
        end = start + PAGE_SIZE
        if not page_is_sealed(nvram[start:end]):
            continue
        nvram[start + ISDN_BLOCK:start + ISDN_BLOCK + len(block)] = block
        nvram[start + DATA_BEARER] = 1
        struct.pack_into("<H", nvram, start + CRC_OFFSET, page_crc(nvram[start:end]))
        written += 1
    if not written:
        raise RuntimeError("guest produced no valid configuration pages")
    return bytes(nvram)


def make_witness(label, seed, length, binary):
    if not binary:
        return bytes(33 + value % 94 for value in shake_256(label + seed).digest(length))
    return b"".join(
        bytes(sorted(range(256), key=lambda value: shake_256(
            label + seed + index.to_bytes(2, "little") + bytes([value])).digest(12)))
        for index in range((length + 255) // 256)
    )[:length]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("firmware", type=Path)
    ap.add_argument("--eicon", type=Path, required=True)
    ap.add_argument("--no-bit-reversal", action="store_true",
                    help="negative control: use the Eicon backend's native octet order")
    ap.add_argument("--seed", default="first")
    ap.add_argument("--dte-framing", choices=("8n1", "7e1"), default="8n1",
                    help="8n1 (default) uses an in-memory NI-1 profile and binary octets; "
                         "7e1 uses the erased-profile printable control")
    ap.add_argument("--payload-bytes", type=int, default=None)
    args = ap.parse_args()
    binary = args.dte_framing == "8n1"
    if args.payload_bytes is None:
        args.payload_bytes = 256 if binary else 64
    if not 1 <= args.payload_bytes <= 4096:
        ap.error("--payload-bytes must be 1–4096")
    tools = args.eicon.resolve() / "tools"
    if not (tools / "isdn_bchannel.py").is_file():
        ap.error("--eicon must point to a modem-dsp-emu checkout")
    sys.path.insert(0, str(tools))
    from eicon_idi import IsdnOptions
    from isdn_bchannel import NativeBChannel

    eicon = EiconV120Peer(NativeBChannel(IsdnOptions(profile=6), calling=True),
                         reverse=not args.no_bit_reversal)
    image = NacImage.load(args.firmware)
    nvram = build_v120_8n1_profile(image) if binary else None
    switch = IncomingV120Switch(establish="terminal", call_at=49_000_000,
                                call_to="7349196" if binary else "7349195", media_peer=eicon)
    transcript = []
    commands, after = (["ATI4", "ATA"], 28_000_000) if binary else (
        ["AT*V2=1", "AT&W", "ATA"], 7_000_000)
    setup = scripted_pump(commands, after=after, every=22_000_000, transcript=transcript)
    up, down = (make_witness(label, args.seed.encode(), args.payload_bytes, binary)
                for label in (b"courier v120", b"eicon v120"))
    start = sent = None
    expected_wire_up = b""
    framing_at_injection = None
    terminal = bytearray()

    def service(machine):
        nonlocal start, sent, expected_wire_up, framing_at_injection
        if start is None:
            setup(machine)
            output = "".join(text for _, direction, text in transcript if direction == "received")
            if "CONNECT 64000/ARQ" in output:
                start = machine.instructions + 2_000_000
            return
        terminal.extend(received(machine.take_serial(), machine.dte_framing()))
        if (sent is None and machine.instructions >= start and eicon.backend.connected
                and switch.call_state == "active"):
            sent = machine.instructions
            framing_at_injection = machine.dte_framing()
            # This firmware uses 7E1 with the erased fixture and passes its
            # parity bit through the V.120 octets. Check every bit against
            # the actual UART input, rather than ignoring the eighth bit.
            expected_wire_up = bytes(framed(x, framing_at_injection) for x in up)
            eicon.backend.queue_data(down)
            machine.send_serial(expected_wire_up)

    machine = IsdnMachine(image, with_dsp=True, bri=switch, serial_pump=service,
                          flash_nvram=nvram,
                          dte_framing="8N1" if binary else "stored")
    try:
        result = machine.run(115_000_000).to_dict()
        framing = machine.dte_framing()
    finally:
        machine.mailbox.close()
    up_match = matches(eicon.inbound, expected_wire_up or up)
    down_match = matches(terminal, down)
    incoming_frames = list(eicon.rx_frames.frames)
    ua = any(len(frame) == 3 and frame[2] & 0xef == 0x63 for frame in incoming_frames)
    expected_framing = NONE if binary else EVEN
    passed = bool(sent is not None and ua and up_match["exact"] and down_match["exact"]
                  and framing_at_injection == framing == expected_framing
                  and eicon.backend.connected and switch.call_state == "active"
                  and not result["error"])
    print(json.dumps({
        "pass": passed,
        "bit_reversal": eicon.reverse,
        "payload_bytes_per_direction": args.payload_bytes,
        "firmware_serial": result["serial_a"],
        "bri_final": switch.call_state,
        "v120_state": eicon.backend.link.state,
        "guest_ua": ua,
        "dte_framing": FRAMING_NAMES[framing],
        "dte_framing_at_injection": FRAMING_NAMES.get(framing_at_injection),
        "binary_payload": binary,
        "injection_instruction": sent,
        "dte_to_eicon_exact_uart_octets": up_match,
        "eicon_to_dte": down_match,
        "frames_from_guest": [frame.hex() for frame in incoming_frames[:96]],
        "frames_to_guest": [frame.hex() for frame in list(eicon.tx_frames.frames)[:96]],
        "error": result["error"],
    }, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
