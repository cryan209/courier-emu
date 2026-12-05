#!/usr/bin/env python3
"""Connect I-Modem firmware to the Eicon project's profile 8 host peer.

Virtual BRI and byte-for-byte DS0 only: no SIP, physical card, or NVRAM writes.
Run from the CourierEmu root with python -m tools.probe_imodem_eicon_clear.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256, shake_256
import json
from pathlib import Path
import re
import sys

from courier_emu.bri import BriNetwork
from courier_emu.isdn import IsdnMachine
from courier_emu.isdn_console import scripted_pump
from courier_emu.imodem_sync_dte import BYTE_PERIOD, SUPPORTED_IMAGE_SHA256, SyncDteMachine
from courier_emu.nac import NacImage
from courier_emu.pit import INSTRUCTIONS_PER_SECOND
from courier_emu.sio import framed, received
from courier_emu.x86_interpreter import UC_X86_REG_CS, UC_X86_REG_IP

CONNECT = re.compile(rb"(?:^|\r\n)(CONNECT 64000[^\r\n]*)\r\n")


# Ie030002's resident C5x ISR reads DRR at 836d and stores ACC at 836e.
DSP_RX_STORE_PC = 0x836E
DSP_RX_REGISTER = 0x20
DSP_TRACE_DRAIN_INSTRUCTIONS = 20_000
DSP_TRACE_WINDOW_INSTRUCTIONS = 1_000_000

DTE_CONTROL_PORTS = frozenset((0x02, 0x04, 0x06, 0x08, 0x0A, 0x0C))


class DteTraceMachine(IsdnMachine):
    """Record guest board I/O without providing a synchronous data path."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.dte_control_io = []
        self.dte_control_omitted = 0

    def _record_dte_control(self, operation, port, value):
        if len(self.dte_control_io) >= 256:
            self.dte_control_omitted += 1
            return
        cs = self.uc.reg_read(UC_X86_REG_CS)
        ip = self.uc.reg_read(UC_X86_REG_IP)
        self.dte_control_io.append({
            "instruction": self.instructions,
            "resume_pc": f"{cs * 16 + ip:05x}",
            "operation": operation,
            "port": f"{port:02x}",
            "value": f"{value:02x}",
            "call_state": self.bri.call_state,
        })

    def read_port(self, port):
        value = super().read_port(port)
        if port in DTE_CONTROL_PORTS:
            self._record_dte_control("in", port, value)
        return value

    def write_port(self, port, value):
        if port in DTE_CONTROL_PORTS:
            self._record_dte_control("out", port, value)
        super().write_port(port, value)


class DspRxTrace:
    """Capture downstream data at the guest ISR, not the host's RX queue.

    The core holds 64 captures. Drain about every 32 nominal 8 kHz frames
    and mark gaps conservatively if the ring ever comes back full.
    """

    def __init__(self):
        self.due = None
        self.until = None
        self.high = bytearray()
        self.low = bytearray()
        self.full_drains = 0
        self.irq_targets = set()

    def arm(self, core, instruction):
        if core is not None:
            core.set_pc_capture(DSP_RX_STORE_PC, [DSP_RX_REGISTER, 0x61, 0x65, 0x68])
            self.due = instruction + DSP_TRACE_DRAIN_INSTRUCTIONS
            self.until = instruction + DSP_TRACE_WINDOW_INSTRUCTIONS

    def drain_if_due(self, core, instruction):
        if self.due is None or instruction < self.due or core is None:
            return
        rows = core.pc_captures()
        core.clear_pc_captures()
        if len(rows) >= 64:
            self.full_drains += 1
        for _, _, acc, _, _, drr, *targets in rows:
            if acc & 0xffff != drr:
                raise RuntimeError("DSP receive probe no longer matches the DRR load")
            self.high.append(drr >> 8)
            self.low.append(drr & 0xff)
            self.irq_targets.add(tuple(targets))
        if instruction >= self.until:
            core.set_pc_capture(DSP_RX_STORE_PC, [])
            self.due = None
        else:
            self.due = instruction + DSP_TRACE_DRAIN_INSTRUCTIONS

    def summary(self, witness):
        return {
            "read_pc": "836d",
            "word_store_pc": f"{DSP_RX_STORE_PC:04x}",
            "captured_words": len(self.high),
            "full_capture_ring_drains": self.full_drains,
            "high_octet": matches(self.high, witness),
            "low_octet": matches(self.low, witness),
            "dsp_vector_targets_61_65_68": [
                [f"{target:04x}" for target in row] for row in sorted(self.irq_targets)
            ],
        }


def test_payload(label: bytes) -> bytes:
    # Distinct printable witnesses so a stored 7-bit DTE format cannot
    # explain a mismatch. A pass here would not qualify all 256 values.
    return bytes(33 + value % 94 for value in shake_256(label).digest(64))


class Peer:
    def __init__(self, backend):
        self.backend = backend
        self.inbound = bytearray()
        self.started = False
        self.hangup_requested = False
        self.exchange_count = 0

    def start(self):
        self.started = True

    def exchange(self, fresh):
        self.exchange_count += 1
        self.backend.feed_wire(fresh)
        self.inbound.extend(self.backend.take_data())
        return self.backend.take_wire(len(fresh))

    def stop(self):
        pass

    def remote_ended(self):
        return self.hangup_requested

    def status(self):
        return {"started": self.started, "exchanges": self.exchange_count,
                "read_octets": self.backend.rx_octets, "sent_octets": self.backend.tx_octets}


def matches(data, witness):
    offset = data.find(witness)
    if offset >= 0:
        return {"exact": True, "offset": offset, "matching_prefix_octets": len(witness)}
    # If a prefix occurs, so does every shorter prefix. Avoid rescanning the
    # line for each of 65,536 candidate lengths in a failed stress test.
    low, high = 0, min(len(witness) - 1, len(data))
    while low < high:
        middle = (low + high + 1) // 2
        if witness[:middle] in data:
            low = middle
        else:
            high = middle - 1
    return {"exact": False, "offset": -1, "matching_prefix_octets": low}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path)
    parser.add_argument("--eicon", type=Path, required=True,
                        help="path to the modem-dsp-emu checkout")
    parser.add_argument("--direction", choices=("both", "up", "down"), default="both")
    parser.add_argument("--dte-mode", choices=("async", "sync"), default="async",
                        help="sync selects &M1 dialing; add --clocked-dte to use synchronous octets")
    parser.add_argument("--trace-dte-control", action="store_true",
                        help="record reads and writes to the external DTE control ports")
    parser.add_argument("--post-connect-instructions", type=int, default=1_000_000,
                        help="guest instruction delay after the CONNECT result before injecting")
    parser.add_argument("--trace-dsp-rx", action="store_true",
                        help="trace DSC bytes read at Ie030002's synchronous DSP ISR")
    parser.add_argument("--clocked-dte", action="store_true",
                        help="use the Ie030002 model of the external synchronous byte registers")
    parser.add_argument("--payload-seed", default="",
                        help="use a distinct deterministic payload on a fresh run")
    parser.add_argument("--all-octets", action="store_true",
                        help="test a deterministic permutation of every byte value")
    parser.add_argument("--payload-blocks", type=int, default=1,
                        help="number of distinct 256-byte blocks with --all-octets (1–256)")
    parser.add_argument("--check-hangup", action="store_true",
                        help="after a verified transfer, clear the call and verify UART AT/OK")
    parser.add_argument("--check-redial", action="store_true",
                        help="after hangup recovery, verify a fresh call on the same boot")
    args = parser.parse_args()
    if args.check_redial:
        args.check_hangup = True
    if args.check_hangup and not args.clocked_dte:
        parser.error("--check-hangup requires --clocked-dte")
    if not 1 <= args.payload_blocks <= 256 or (args.payload_blocks > 1 and not args.all_octets):
        parser.error("--payload-blocks must be 1–256 and requires --all-octets for multiple blocks")
    if args.post_connect_instructions < 0:
        parser.error("--post-connect-instructions must be nonnegative")
    image = NacImage.load(args.firmware)
    image_hash = image.digest
    if args.trace_dsp_rx and (args.dte_mode != "sync" or args.direction == "up"
                              or image_hash != SUPPORTED_IMAGE_SHA256):
        parser.error("--trace-dsp-rx requires Ie030002.nac, --dte-mode sync, and downstream payload")
    if args.clocked_dte and (args.dte_mode != "sync" or image_hash != SUPPORTED_IMAGE_SHA256):
        parser.error("--clocked-dte requires Ie030002.nac and --dte-mode sync")
    dsp_rx = DspRxTrace() if args.trace_dsp_rx else None
    tools = args.eicon.resolve() / "tools"
    if not (tools / "isdn_bchannel.py").is_file():
        parser.error("--eicon must point to a modem-dsp-emu checkout")
    sys.path.insert(0, str(tools))
    from eicon_idi import IsdnOptions
    from isdn_bchannel import NativeBChannel

    seed = args.payload_seed.encode()
    up = test_payload(b"courier terminal to eicon terminal" + seed)
    down = test_payload(b"eicon terminal to courier terminal" + seed)
    if args.all_octets:
        def witness(label):
            return b"".join(
                bytes(sorted(range(256), key=lambda x: sha256(label + seed + bytes([i, x])).digest()))
                for i in range(args.payload_blocks)
            )
        up, down = witness(b"up"), witness(b"down")
    redial_up = shake_256(b"same-boot-redial-up" + seed).digest(1024)
    redial_down = shake_256(b"same-boot-redial-down" + seed).digest(1024)
    options = IsdnOptions(profile=8)
    # Independent adapter-to-adapter control through the same byte exchange.
    for witness in (up, down):
        local = NativeBChannel(options, calling=True)
        control = Peer(NativeBChannel(options, calling=False))
        local.queue_data(witness)
        control.backend.queue_data(witness[::-1])
        local.feed_wire(control.exchange(local.take_wire(len(witness))))
        if control.inbound != witness or local.take_data() != witness[::-1]:
            raise RuntimeError("Eicon profile 8 byte-transport control failed")

    peer = Peer(NativeBChannel(options, calling=False))
    bri = BriNetwork(establish="terminal", media_peer=peer)
    transcript = []
    commands = (["AT&F0B0&X0&N0S0=1&M1*V2=4DT5550142"] if args.dte_mode == "sync"
                else ["AT*V2=4", "AT&W", "ATD5550142"])
    setup = scripted_pump(commands, after=7_000_000, transcript=transcript)
    transcript_index = 0
    tail = bytearray()
    dte_rx = bytearray()
    serial_after_connect = bytearray()
    start = None
    injected = None
    connect_banner = None
    active_at_injection = None
    delivered_before = None
    uart_received_before = None
    route_at_injection = None
    hangup_at = None
    attention_at = None
    attention_offset = None
    redial_at = None
    redial_connect_at = None
    redial_injected_at = None
    redial_serial_offset = None
    redial_up_offset = None
    redial_down_offset = None

    def service(machine):
        nonlocal transcript_index, start, injected, connect_banner
        nonlocal hangup_at, attention_at, attention_offset
        nonlocal redial_at, redial_connect_at, redial_injected_at
        nonlocal redial_serial_offset, redial_up_offset, redial_down_offset
        nonlocal active_at_injection, delivered_before, uart_received_before, route_at_injection
        if start is None:
            setup(machine)
            for _, direction, text in transcript[transcript_index:]:
                if direction == "received":
                    tail.extend(text.encode("ascii", "replace"))
                match = CONNECT.search(tail)
                if match is not None:
                    connect_banner = match[1].decode("ascii")
                    start = machine.instructions + args.post_connect_instructions
                    break
                if len(tail) > 512:
                    del tail[:-512]
            transcript_index = len(transcript)
            return
        if dsp_rx is not None:
            dsp_rx.drain_if_due(machine.mailbox.core, machine.instructions)
        if args.clocked_dte:
            dte_rx.extend(machine.clocked_dte.take_output())
            serial_after_connect.extend(received(machine.take_serial(), machine.dte_framing()))
        else:
            dte_rx.extend(received(machine.take_serial(), machine.dte_framing()))
        if injected is None and machine.instructions >= start and bri.call_state == "active":
            if args.clocked_dte and not machine.synchronous_dte_ready:
                return
            injected = machine.instructions
            active_at_injection = bri.media_channel
            delivered_before = bri.media_rx_delivered
            uart_received_before = machine.channels[machine.command_base].status()["received"]
            route_at_injection = machine.dsc.bearer_routes()
            if args.direction != "down":
                if args.clocked_dte:
                    machine.clocked_dte.queue_data(up)
                else:
                    machine.send_serial(bytes(framed(x, machine.dte_framing()) for x in up))
            if args.direction != "up":
                if dsp_rx is not None:
                    dsp_rx.arm(machine.mailbox.core, machine.instructions)
                peer.backend.queue_data(down)

        if not args.check_hangup or injected is None:
            return
        release_due = injected + len(up) * BYTE_PERIOD + INSTRUCTIONS_PER_SECOND
        if (hangup_at is None and machine.instructions >= release_due
                and bri.call_state == "active" and machine.clocked_dte.enabled
                and (args.direction == "down" or up in peer.inbound)
                and (args.direction == "up" or down in dte_rx)):
            hangup_at = machine.instructions
            peer.hangup_requested = True
        if (hangup_at is not None and attention_at is None and bri.call_state == "null"
                and not machine.clocked_dte.enabled and b"\r\nNO CARRIER\r\n" in serial_after_connect):
            attention_at = machine.instructions
            attention_offset = len(serial_after_connect)
            machine.send_serial(bytes(framed(x, machine.dte_framing()) for x in b"AT\r"))

        if not args.check_redial or attention_offset is None:
            return
        if redial_at is None and b"\r\nOK\r\n" in serial_after_connect[attention_offset:]:
            redial_at = machine.instructions
            redial_serial_offset = len(serial_after_connect)
            redial_up_offset = len(peer.inbound)
            redial_down_offset = len(dte_rx)
            peer.hangup_requested = False
            machine.send_serial(bytes(framed(x, machine.dte_framing())
                                      for x in b"AT&M1*V2=4DT5550142\r"))
        if (redial_at is not None and redial_connect_at is None
                and b"\r\nCONNECT 64000\r\n" in serial_after_connect[redial_serial_offset:]
                and bri.call_state == "active" and machine.clocked_dte.enabled):
            redial_connect_at = machine.instructions
        if (redial_connect_at is not None and redial_injected_at is None
                and machine.instructions >= redial_connect_at + args.post_connect_instructions
                and bri.call_state == "active" and machine.synchronous_dte_ready):
            redial_injected_at = machine.instructions
            machine.clocked_dte.queue_data(redial_up)
            peer.backend.queue_data(redial_down)

    class TracedSyncDteMachine(DteTraceMachine, SyncDteMachine):
        pass

    if args.clocked_dte:
        machine_type = TracedSyncDteMachine if args.trace_dte_control else SyncDteMachine
    else:
        machine_type = DteTraceMachine if args.trace_dte_control else IsdnMachine
    # Reproduce the original erased-flash BRI fixture. Its command UART
    # framing is unrelated to the synchronous ASIC bytes being qualified.
    machine = machine_type(image, with_dsp=True, bri=bri, serial_pump=service,
                           dte_framing="stored")
    try:
        result = machine.run(190_000_000 if args.check_redial else 135_000_000).to_dict()
    finally:
        machine.mailbox.close()
    up_result = matches(peer.inbound, up) if args.direction != "down" else None
    down_result = matches(dte_rx, down) if args.direction != "up" else None
    stats = bri.status()
    attention_ok = (attention_offset is not None
                    and b"\r\nOK\r\n" in serial_after_connect[attention_offset:])
    if args.check_redial:
        redial_up_result = matches(peer.inbound[redial_up_offset:], redial_up)
        redial_down_result = matches(dte_rx[redial_down_offset:], redial_down)
        lifecycle_ok = (attention_ok and redial_injected_at is not None
                        and redial_up_result["exact"] and redial_down_result["exact"]
                        and bri.call_state == "active" and machine.clocked_dte.enabled)
    elif args.check_hangup:
        lifecycle_ok = (attention_ok and bri.call_state == "null" and not machine.clocked_dte.enabled)
    elif args.dte_mode == "sync":
        lifecycle_ok = args.clocked_dte and machine.clocked_dte.enabled and bri.call_state == "active"
    else:
        lifecycle_ok = True
    verdict = (injected is not None and not result["error"] and lifecycle_ok
               and all(r["exact"] for r in (up_result, down_result) if r is not None))
    # The downstream witness is measured at three independent boundaries.
    # The hardware-backed DSC records what it actually clocked into B1/B2,
    # not just what the software peer took out of its transmit queue.
    heard = bytes(machine.dsc.bearer_rx_heard[active_at_injection]) if active_at_injection else b""
    uart_received_after = machine.channels[machine.command_base].status()["received"]
    print(json.dumps({
        "pass": verdict,
        "eicon_profile8_self_control": "pass",
        "firmware_sha256": image_hash,
        "direction": args.direction,
        "dte_mode_command": args.dte_mode,
        "host_dte_transport": ("clocked ASIC byte registers and IRQ6" if args.clocked_dte
                               else "asynchronous UART (no synchronous clock or data pins)"),
        **({
            "clocked_dte_active_at_end": machine.clocked_dte.enabled,
            "clocked_dte_payload_octets_in": machine.clocked_dte.bytes_in,
            "clocked_dte_octets_out": machine.clocked_dte.bytes_out,
            "clocked_dte_busy_polls": machine.clocked_dte.busy_polls,
        } if args.clocked_dte else {}),
        "firmware_result": connect_banner,
        "q931_outbound_setup": stats["outbound_setup"],
        "channel_at_injection": active_at_injection,
        "injection_instruction": injected,
        "guest_mux_at_injection": route_at_injection,
        "eicon_to_imodem_b_channel": (
            matches(heard, down) if args.direction != "up" else None),
        **({"dsp_rx_at_guest_isr": dsp_rx.summary(down)} if dsp_rx is not None else {}),
        "guest_uart_received_octets_after_injection": (
            uart_received_after - uart_received_before if uart_received_before is not None else None),
        "guest_mailbox_frames_committed": result["mailbox"].get("committed"),
        "guest_mailbox_frames_consumed": result["mailbox"].get("consumed"),
        "dte_to_eicon": up_result,
        "eicon_to_dte": down_result,
        "payload_octets_per_direction": len(up),
        "peer": peer.status(),
        "peer_payload_octets_sent": peer.backend.tx_payload,
        "peer_payload_octets_still_queued": len(peer.backend.raw),
        "ds0_rx_octets_after_injection": (
            None if delivered_before is None else bri.media_rx_delivered - delivered_before),
        "eicon_rx_most_common_octets": [[f"{b:02x}", n]
                                        for b, n in Counter(peer.inbound).most_common(5)],
        "i_modem_reported_no_carrier": b"NO CARRIER" in (serial_after_connect if args.clocked_dte else dte_rx),
        "final_bri_state": bri.call_state,
        **({
            "remote_hangup_instruction": hangup_at,
            "post_hangup_at_instruction": attention_at,
            "post_hangup_at_ok": attention_ok,
            "post_hangup_command_mode_guest_seconds": (
                (attention_at - hangup_at) / INSTRUCTIONS_PER_SECOND
                if attention_at is not None else None),
        } if args.check_hangup else {}),
        **({
            "redial_instruction": redial_at,
            "redial_connect_instruction": redial_connect_at,
            "redial_payload_instruction": redial_injected_at,
            "redial_dte_to_eicon": redial_up_result,
            "redial_eicon_to_dte": redial_down_result,
        } if args.check_redial else {}),
        "run_status": result["status"],
        **({
            "dte_control_io": machine.dte_control_io,
            "dte_control_io_omitted": machine.dte_control_omitted,
        } if args.trace_dte_control else {}),
        "run_error": result["error"],
    }, indent=2))
    return 0 if verdict else 1


if __name__ == "__main__":
    raise SystemExit(main())
