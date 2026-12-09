#!/usr/bin/env python3
"""Put an emulated I-modem B channel directly on an analog Courier's line."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

# A 100 ms exchange plus a full receive reserve delays the analog caller's
# training response past the first x2 transition. Keep the general line
# default unchanged; select a lower transit delay for this paired CLI.
if __name__ == "__main__":
    os.environ.setdefault("COURIER_LINE_FRAME_MS", "20")

from courier_emu.bearer_line import BearerLineLink
from courier_emu.bri import BriNetwork
from courier_emu.isdn import IsdnMachine
from courier_emu.isdn_console import _on_the_wire, scripted_pump
from courier_emu.line import LineLink, LINE_FRAME_SAMPLES
from courier_emu.nac import NacImage
from courier_emu.timebase import ASIC_DSP_CLOCK_HZ


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IMODEM = ROOT / "Ie030002.nac"
DEFAULT_ANALOG = (
    ROOT / "dumps/courier-board-21210-capture-403/courier-board.rom"
)
PROTOCOL_S58 = {"default": None, "x2": 32, "v90": 1, "v34": 33, "bell103": None}


class OverlayAudit:
    """Observe the CPU transport and read back before its completion strobe.

    The supervisor polls both half-block acknowledgements before completion,
    so the native BLDP writes must already be visible at this boundary.
    This observer never publishes program words or changes handshake state.
    """

    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.original_write = endpoint.write
        self.payload = bytearray()
        self.origin = None
        self.records = []

    def write(self, port, value):
        endpoint = self.endpoint
        if port == 0x1e and endpoint.core and not endpoint.reset_status:
            strobe = value & 7
            if strobe in (1, 2):
                if not self.payload:
                    self.origin = endpoint.core.data(0x0bff)
                base = 0x40 if strobe == 1 else 0x48
                for offset in (0, 4):
                    self.payload.extend(endpoint._word(base + offset).to_bytes(2, "little"))
            elif strobe == 4 and self.payload:
                words = len(self.payload) // 2
                actual = b"".join(endpoint.core.program((self.origin + i) & 0xffff)
                                  .to_bytes(2, "little") for i in range(words))
                mismatches = [i for i in range(words)
                              if actual[2*i:2*i+2] != self.payload[2*i:2*i+2]]
                self.records.append({
                    "origin": self.origin, "words": words,
                    "destination_after": endpoint.core.data(0x0bff),
                    "expected_destination_after": (self.origin + words) & 0xffff,
                    "dsp_status": endpoint.core.io(0x57),
                    "dsp_pc": endpoint.core.state()["pc"],
                    "mismatched_words": len(mismatches),
                    "first_mismatch_addresses": [self.origin + i for i in mismatches[:16]],
                    "transport_sha256": sha256(self.payload).hexdigest(),
                    "program_sha256": sha256(actual).hexdigest(),
                })
                self.payload.clear()
                self.origin = None
        return self.original_write(port, value)


def stop_child(process: subprocess.Popen) -> None:
    """Retire our Courier worker if the I-modem or socket failed first."""
    if process.poll() is None:
        process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()


def carrier_connected(serial: str, *, complete: bool = False) -> bool:
    ending = r"\r\n" if complete else r"(?:[\r\n]|$)"
    return re.search(
        r"(?:^|[\r\n])CONNECT(?: +[0-9]+)?(?:/[A-Z0-9./ -]+)?" + ending,
        serial,
        re.IGNORECASE,
    ) is not None


def analog_terminal_text(result: dict) -> str:
    # This ROM's DTE uses 7E1. In normal mode it preserves the remote
    # terminal's parity bit in received payload, unlike its Hayes formatter.
    # Keep the original wire bytes in result.serial_hex for inspection.
    return bytes(value & 0x7f for value in
                 bytes.fromhex(result["serial_hex"])).decode("ascii")


def imodem_payload_ready(current, serial: str) -> bool:
    """A CONNECT banner can precede Ie030002's abort-to-data handoff."""
    if not carrier_connected(serial, complete=True):
        return False
    from tools.probe_imodem_pair import dte_data_ready, dte_receive_state
    return dte_data_ready(dte_receive_state(current))


def connection_rate_bps(serial: str) -> int | None:
    """Read this terminal's native rate; bare CONNECT supplies no rate."""
    match = re.search(r"(?:^|[\r\n])CONNECT +([0-9]+)(?:/[^\r\n]*)?\r\n",
                      serial, re.IGNORECASE)
    return int(match.group(1)) if match else None


def traffic_stall_snapshot(traffic, frame, current, clock, bridge):
    """Read-only evidence at the existing five-second record-gap boundary.

    A missing complete record is not proof of a firmware block error. Preserve
    partial bytes, both directions and preceding service counters so those
    hypotheses can be distinguished without escaping or changing the call.
    """
    if not traffic.stalls:
        return None
    core = current.mailbox.core
    return {
        "reason": "complete-record receive gap exceeded five seconds",
        "frame": frame, "instructions": current.instructions,
        "timer_ticks": current.timer_ticks,
        "traffic": traffic.status(frame), "clock": clock, "bridge": bridge,
        "serial": {name: channel.status() for name, channel in current.channels.items()},
        "dsp": core.state() if core else None,
        "dsp_stack": core.stack() if core else None,
        "dsp_lanes": core.io_port_stats(range(0x58, 0x5e)) if core else None,
        "dsp_host_io": {f"{port:02x}": core.io(port)
                        for port in range(0x50, 0x60)} if core else None,
        "preceding_progress": list(traffic.progress),
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--imodem", type=Path, default=DEFAULT_IMODEM)
    result.add_argument("--imodem-nvram", type=Path,
                        help="boot the I-modem from a saved flash configuration")
    result.add_argument("--analog", type=Path,
                        help="firmware image (defaults to the selected analogue board)")
    result.add_argument("--analog-board", choices=("403", "3453c"), default="403",
                        help="select the analogue board's boot and peripheral configuration")
    result.add_argument("--analog-parameter-flash", type=Path,
                        help="3453C parameter capture; copied privately for this run")
    result.add_argument("--instructions", type=int, default=300_000_000)
    result.add_argument("--analog-instructions", type=int,
                        help="separate analogue CPU limit for inspecting training before timeout")
    result.add_argument('--analog-dsp-batch', type=int, metavar='N',
                        help='override analog DSP service batch for timing controls (default: worker default)')
    result.add_argument("--analog-dsp-trace-range", metavar="FIRST:LAST",
                        help="trace an analogue C51 program range, hexadecimal")
    result.add_argument("--analog-trace-pc", action="append", default=[], metavar="ADDRESS",
                        help="observe an analogue supervisor instruction address, hexadecimal")
    result.add_argument("--analog-peek", action="append", default=[], metavar="ADDRESS",
                        help="report an analogue supervisor data word, hexadecimal")
    result.add_argument('--analog-frame-source', choices=('periodic', 'dsp-xf'), default=None,
                        help='analogue frame IRQ source; dsp-xf selects actual DSP edges '
                             'and cooperative IRQ service')
    result.add_argument('--analog-frame-irq-poll-instructions', type=int, metavar='N',
                        help='DSP XF recognition interval, independent of timer/UART polling')
    result.add_argument('--analog-interrupt-poll-instructions', type=int, metavar='N',
                        help='override analogue IRQ recognition interval for controlled comparisons')
    result.add_argument('--analog-frame-codec-samples', type=int, default=0, metavar='N',
                        help='derive analogue periodic INT0 from N live codec samples; '
                             '0 preserves legacy cadence (default)')
    result.add_argument('--analog-frame-hz', type=int, metavar='HZ',
                        help='fixed analogue INT0 rate, overriding codec-derived cadence')
    result.add_argument('--analog-trace-lapm', action='store_true',
                        help='passive bounded 403 LAPM packet/flow-control trace')
    result.add_argument('--analog-trace-link-errors', action='store_true',
                        help='passively observe the original analog 403 receive-error path')
    result.add_argument("--analog-mem-watch", metavar="FIRST:LAST",
                        help="record analogue supervisor memory writes in this hexadecimal range")
    result.add_argument("--analog-dsp-write-watch", metavar="ADDRESS",
                        help="record writes to one analogue C51 data cell, hexadecimal, "
                             "with the writing program counter (dsp_writes in the analogue result)")
    result.add_argument("--analog-dsp-peek", action="append", default=[], metavar="ADDRESS",
                        help="report an analogue C51 data cell, hexadecimal, repeatable")
    result.add_argument(
        "--speed-index", type=int, choices=range(17), default=0,
        help="Hayes &N fixed-speed index on both modems (0 auto, 1 300, 8 14400)",
    )
    result.add_argument(
        "--protocol", choices=tuple(PROTOCOL_S58), default="default",
        help="select PCM/V.34 protocols, or use the verified 300-bps Bell 103 settings",
    )
    result.add_argument(
        "--dsp-trace-range", metavar="FIRST:LAST",
        help="retain the C51's last instructions in this hexadecimal range",
    )
    result.add_argument(
        "--dsp-data-trace", metavar="ADDRESS",
        help="retain writes to one hexadecimal C51 data-memory address",
    )
    result.add_argument(
        "--analog-to-imodem-db", type=float, default=0.0,
        help="additional gain on analogue Courier audio entering the I-modem",
    )
    result.add_argument(
        "--imodem-to-analog-db", type=float, default=0.0,
        help="additional gain on I-modem audio entering the analogue Courier",
    )
    result.add_argument("--output", type=Path)
    result.add_argument('--clock-mode', choices=('coupled', 'independent'), default='independent',
                        help='virtual I-modem clock domains: coupled executes CPU/DSP/PIT '
                             'on one timebase and wall-paces the CPU; independent is the legacy mode')
    result.add_argument("--wallclock", action="store_true",
                        help="run the active I-modem call through the native live-call clock")
    result.add_argument("--traffic-seconds", type=float, default=0,
                        help="verify numbered bidirectional records for this many seconds after CONNECT")
    result.add_argument("--traffic-size", type=int, default=512)
    result.add_argument("--audit-overlays", action="store_true",
                        help="read back every I-modem overlay at its completion strobe")
    result.add_argument("--assist-overlay-command", action="store_true",
                        help="diagnostic: let the host acknowledge foreground overlay commands")
    result.add_argument(
        "--disable-v34", action="store_true",
        help="set S56=192 on both modems to disable V.34 and V.FC",
    )
    result.add_argument("--analog-tx-level", choices=['stored', *map(str, range(1, 30))],
                        default='stored', metavar='stored|1..29',
                        help="set analogue S39 through AT before dialling; 8 is the 403 factory "
                             "level (stored preserves the captured profile, including its invalid 0)")
    result.add_argument("--analog-settings", default="S27=1", help="extra Hayes settings before dialling")
    result.add_argument("--analog-result-mode", type=int, choices=range(5), default=1,
                        help="Hayes X result mode (1 reports speed without dial-tone detection; 0 bare CONNECT)")
    result.add_argument("--imodem-settings", default="", help="extra Hayes settings before answering")
    result.add_argument('--no-data-compression', action='store_true',
                        help='explicitly append &K0 to both endpoints after other settings; '
                             'retains LAPM, rates and traffic gates (default: leave settings unchanged)')
    result.add_argument("--analog-send", default="", help="text to send from the analogue DTE after CONNECT")
    result.add_argument("--imodem-send", default="", help="text to send from the I-modem DTE after CONNECT")
    result.add_argument("--trace-link-bits", action="store_true",
                        help="also retain coherent pre-HDLC DSP bits/counts at the first receive error")
    result.add_argument('--trace-upstream-gate', action='store_true',
                        help='passively drain I-modem pre-deframer bits/gate for the first '
                             '30 seconds after CONNECT; requires traffic/output and '
                             'cannot share the native capture slot with --trace-link-bits')
    result.add_argument('--trace-upstream-descrambler', action='store_true',
                        help='capture the I-modem descrambler input and result together; '
                             'exclusive with other native bit captures')
    result.add_argument('--trace-upstream-buffer', action='store_true',
                        help='capture the I-modem upstream bit ring and descrambler at 9096; '
                             'exclusive with other native captures')
    result.add_argument('--trace-upstream-slicer', action='store_true',
                        help='capture I-modem upstream demapper decision residuals; '
                             'exclusive with other native captures')
    result.add_argument('--trace-downstream-source', action='store_true',
                        help='passively drain native I-modem HDLC TX groups before mapping; '
                             'bounded to 30 seconds / 300,000 groups; '
                             'capture options are exclusive')
    result.add_argument('--trace-lapm', action='store_true',
                        help='passive bounded I-modem LAPM packet/flow-control trace')
    result.add_argument("--trace-link-errors", action="store_true",
                        help="observe Ie030002 pending receive errors and ATI6 BLER increments")
    result.add_argument("--analog-link-diagnostics", action="store_true",
                        help="also query the analog ATI6 after the traffic window (requires --link-diagnostics)")
    result.add_argument("--link-diagnostics", action="store_true",
                        help="query ATI6 after carrier (after the measured window with --traffic-seconds)")
    result.add_argument("--diagnostics-command", action="append", default=[], metavar="AT",
                        help="what --link-diagnostics asks, in order; repeatable (default ATI6)")
    result.add_argument(
        "--snapshot-every", type=int, default=25_000_000,
        help="write periodic DSP checkpoints when --output is set (0 disables)",
    )
    return result


def analog_tx_settings(settings: str, level: str) -> str:
    if level == 'stored':
        return settings
    if level not in set(map(str, range(1, 30))):
        raise ValueError('analogue transmit level must be stored or 1..29')
    return f'S39={level}' + settings


def probe_exit_status(traffic_verified: bool | None, diagnostics_verified: bool | None) -> int:
    return int(traffic_verified is False or diagnostics_verified is False)


def diagnostic_verification(requested: bool, imodem: dict | None,
                            analog_requested: bool, analog: dict | None) -> bool | None:
    if not requested:
        return None
    return bool(imodem and imodem['stage'] == 'done' and not imodem['error']
                and (not analog_requested or
                     (analog and analog['stage'] == 'done' and not analog['error'])))


def data_compression_settings(analog: str, imodem: str, *, disabled: bool) -> tuple[str, str]:
    """An explicit guest AT request; never changes clocks or traffic checks."""
    return (analog + '&K0', imodem + '&K0') if disabled else (analog, imodem)


def main() -> int:
    arg_parser = parser()
    args = arg_parser.parse_args()
    if args.analog_dsp_batch is not None and args.analog_dsp_batch < 1:
        arg_parser.error('--analog-dsp-batch must be positive')
    continuous = sum((args.trace_upstream_gate, args.trace_upstream_descrambler, args.trace_upstream_buffer,
                      args.trace_upstream_slicer, args.trace_downstream_source))
    if continuous and (not args.output or not args.traffic_seconds or args.trace_link_bits or continuous > 1):
        raise ValueError('continuous native bit capture requires --output and --traffic-seconds; '
                         'select only one of --trace-upstream-gate, --trace-upstream-descrambler, '
                         '--trace-upstream-buffer, --trace-upstream-slicer, --trace-downstream-source '
                         'and --trace-link-bits')
    # Do not rewrite a captured EEPROM or patch DSP power-control cells.
    # An explicit level is an ordinary AT setting; later user settings win.
    args.analog_settings = analog_tx_settings(args.analog_settings, args.analog_tx_level)
    args.trace_link_errors = args.trace_link_errors or args.trace_link_bits
    traffic = None
    if args.analog_link_diagnostics and not (args.traffic_seconds and args.link_diagnostics):
        raise ValueError('--analog-link-diagnostics requires --traffic-seconds and --link-diagnostics')
    if args.traffic_seconds:
        from tools.analog_traffic import AnalogTraffic
        if args.analog_send or args.imodem_send:
            raise ValueError("traffic cannot be combined with marker sends")
        traffic = AnalogTraffic(args.traffic_seconds, args.traffic_size)
    if args.analog is None:
        args.analog = ROOT / "2_3_33.XMF" if args.analog_board == "3453c" else DEFAULT_ANALOG
    if args.analog_parameter_flash and args.analog_board != "3453c":
        raise ValueError("--analog-parameter-flash requires --analog-board 3453c")
    if args.protocol == "bell103":
        args.speed_index = 1
        args.disable_v34 = True
        args.analog_settings += "S54=192B1&M0&B0"
        args.imodem_settings += "S54=192B1&M0&B0"
    args.analog_settings, args.imodem_settings = data_compression_settings(
        args.analog_settings, args.imodem_settings, disabled=args.no_data_compression)
    output = args.output.resolve() if args.output else None
    if output:
        output.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="courier-imodem-analog-") as temporary, ExitStack() as cleanup:
        socket_path = str(Path(temporary) / "line.sock")
        analog_s58 = PROTOCOL_S58[args.protocol]
        # The line observer sees the body after AT is stripped. Start with X0
        # so a fixed-speed &N prefix is not mistaken for a standalone extended
        # command when it records which subscriber is originating the call.
        analog_dial = f"ATX{args.analog_result_mode}" + args.analog_settings
        if args.speed_index:
            analog_dial += f"&N{args.speed_index}"
        if analog_s58 is not None:
            analog_dial += f"S58={analog_s58}"
        if args.disable_v34:
            analog_dial += "S56=192"
        analog_dial += "DT5551234"
        analog_command = [
            sys.executable, "-m", "courier_emu", "run",
            str(args.analog.resolve()), "--instructions", str(args.analog_instructions or args.instructions),
            "--line-link", socket_path, "--line-listen",
            "--with-dsp", "--nvram-fixture", "idsdl403", "--board-id", "7",
            "--dip-preset", "default", "--tick-ms", "5",
            # Keep the dial-mode change and dial in one Hayes command.  Two
            # back-to-back batch commands can put the second command on the
            # modelled DTE while this ROM is still returning OK to the first.
            "--at", analog_dial,
            "--serial-input-after", "5000000", "--summary",
        ]
        if args.analog_board == "3453c":
            # The terminal-interface strap must decode to capability 0x22.
            # Code 0 boots, but leaves A32 unset and the firmware rejects AT
            # command completion (and cannot establish the terminal link).
            analog_command = [
                sys.executable, "-m", "courier_emu.worker", str(args.analog.resolve()),
                "--instructions", str(args.analog_instructions or args.instructions),
                "--line-link", socket_path, "--line-listen", "--with-dsp",
                "--board-id", "7", "--tick-ms", "5", "--daa-codec",
                "--daa-codec-revision", "19", "--daa-line", "disconnected",
                "--serial-input-hex", (analog_dial + "\r").encode("ascii").hex(),
            ]
            if args.analog_parameter_flash:
                private_flash = Path(temporary) / "parameters.sav"
                shutil.copyfile(args.analog_parameter_flash, private_flash)
                analog_command.extend(("--parameter-flash", str(private_flash)))
        if output:
            analog_command.extend(("--line-record", str(output / "analog")))
        if args.analog_dsp_batch is not None:
            analog_command.extend(('--dsp-batch', str(args.analog_dsp_batch)))
        if args.analog_dsp_trace_range:
            analog_command.extend(("--dsp-trace-range", args.analog_dsp_trace_range))
        if args.analog_frame_source is not None:
            analog_command.extend(('--frame-source', args.analog_frame_source))
        if args.analog_frame_irq_poll_instructions is not None:
            analog_command.extend(('--frame-irq-poll-instructions',
                                   str(args.analog_frame_irq_poll_instructions)))
        if args.analog_interrupt_poll_instructions is not None:
            analog_command.extend(('--interrupt-poll-instructions',
                                   str(args.analog_interrupt_poll_instructions)))
        if args.analog_frame_codec_samples:
            analog_command.extend(('--frame-codec-samples', str(args.analog_frame_codec_samples)))
        if args.analog_frame_hz is not None:
            analog_command.extend(('--frame-hz', str(args.analog_frame_hz)))
        if args.analog_trace_link_errors:
            analog_command.append('--trace-rom-link-errors')
        if args.analog_trace_lapm:
            analog_command.append('--trace-rom-lapm')
        if args.analog_dsp_write_watch:
            analog_command.extend(("--dsp-write-watch", args.analog_dsp_write_watch))
        for address in args.analog_trace_pc:
            analog_command.extend(("--trace-pc", address))
        if args.analog_mem_watch:
            analog_command.extend(("--mem-watch", args.analog_mem_watch))
        for address in args.analog_peek:
            analog_command.extend(("--peek", address))
        for address in args.analog_dsp_peek:
            analog_command.extend(("--dsp-peek", address))
        if args.analog_send:
            if args.analog_board == "3453c":
                analog_command.extend(("--serial-after-connect-hex", args.analog_send.encode("ascii").hex()))
            else:
                analog_command.extend(("--send-after-connect", args.analog_send))
        analog_environment = os.environ.copy()
        analog_environment["COURIER_LINE_DIGITAL"] = "1"
        terminal = child_terminal = None
        if traffic:
            # Reuse the CLI's exact board configuration, but inherit a live
            # DTE descriptor directly into its worker rather than a CLI wrapper.
            if args.analog_board == "403":
                from courier_emu.cli import build_parser, _worker_command
                analog_command = _worker_command(build_parser().parse_args(analog_command[3:]))
            terminal, child_terminal = socket.socketpair()
            cleanup.callback(terminal.close)
            cleanup.callback(child_terminal.close)
            terminal.setblocking(False)
            analog_command.extend(("--serial-fd", str(child_terminal.fileno())))
        analog = subprocess.Popen(
            analog_command, cwd=ROOT, text=True, stdout=subprocess.PIPE,
            stderr=(cleanup.enter_context((output / "analog-stderr.log").open("w"))
                    if output else subprocess.PIPE), env=analog_environment,
            pass_fds=(child_terminal.fileno(),) if child_terminal else (),
        )
        if child_terminal:
            child_terminal.close()
        cleanup.callback(stop_child, analog)

        peer = BearerLineLink(LineLink(socket_path, digital=True),
                              codec="si3034" if args.analog_board == "3453c" else "ac01",
                              realtime_clock=args.wallclock,
                              instruction_clocked=args.clock_mode == 'coupled')
        peer.from_line *= 10 ** (args.analog_to_imodem_db / 20)
        peer.into_courier *= 10 ** (args.imodem_to_analog_db / 20)
        bri = BriNetwork(
            establish="terminal",
            call_to="7349195",
            media_peer=peer,
        )
        transcript: list[tuple[int, str, str]] = []
        if args.protocol != "default" or args.speed_index or args.disable_v34 or args.imodem_settings:
            # I-modem S58 uses disable polarity. Bit 0 disables x2; bit 5
            # disables V.90. Configure it before the ring, then answer at the
            # same point as the default run.
            config = "AT" + args.imodem_settings
            if args.speed_index:
                config += f"&N{args.speed_index}"
            if analog_s58 is not None:
                config += f"S58={analog_s58}"
            if args.disable_v34:
                config += "S56=192"
            commands = [config, "ATA"]
            first_command, spacing = 30_000_000, 75_000_000
        else:
            commands, first_command, spacing = ["ATA"], 105_000_000, 0
        command_pump = scripted_pump(
            commands, after=first_command, every=spacing, transcript=transcript
        )
        trace_range = None
        if args.dsp_trace_range:
            first, separator, last = args.dsp_trace_range.partition(":")
            if not separator:
                raise ValueError("--dsp-trace-range must be FIRST:LAST")
            trace_range = (int(first, 16), int(last, 16))
        traced_core = None
        snapshots = []
        next_snapshot = args.snapshot_every
        data_trace_address = (
            int(args.dsp_data_trace, 16) if args.dsp_data_trace else None
        )
        data_sent = False
        imodem_dte_handoff = {'connect': None, 'data_ready': None}
        received_text = ""
        transcript_cursor = 0
        imodem_diagnostics = None
        started = time.monotonic()
        analog_capture = (cleanup.enter_context((output / 'analog-dte.bin').open('wb'))
                          if traffic and output else None)
        imodem_capture = (cleanup.enter_context((output / 'imodem-terminal.txt').open('w'))
                          if traffic and output else None)
        analog_pending = bytearray()
        analog_diagnostics = None
        traffic_origin = None
        traffic_health = None
        first_stall = None
        link_errors = None
        lapm_trace = None
        upstream_trace = None
        next_upstream_sample = 0
        if continuous:
            from tools.imodem_upstream_gate import UpstreamGateTrace
            capture_name = ('imodem-downstream-source.jsonl' if args.trace_downstream_source else
                            'imodem-upstream-descrambler.jsonl' if args.trace_upstream_descrambler or args.trace_upstream_buffer else
                            'imodem-upstream-slicer.jsonl' if args.trace_upstream_slicer else
                            'imodem-upstream-gate.jsonl')
            upstream_trace = UpstreamGateTrace(cleanup.enter_context(
                (output / capture_name).open('x')), downstream=args.trace_downstream_source,
                descrambler=args.trace_upstream_descrambler, slicer=args.trace_upstream_slicer,
                buffer=args.trace_upstream_buffer,
                max_frames=(240_000 + LINE_FRAME_SAMPLES - 1) // LINE_FRAME_SAMPLES,
                max_rows=300_000 if args.trace_downstream_source else 150_000)

        def link_error_context():
            return {
                'phase': ('post-window' if traffic_health is not None else
                          'traffic' if traffic and all(s.start_frame is not None
                                                       for s in traffic.streams.values()) else
                          'pre-traffic'),
                'frame': peer.line.frames * LINE_FRAME_SAMPLES // 800,
                'call_state': bri.call_state,
                'recent_serial': received_text[-160:],
            }

        def clock_status(current):
            io = current._native_io
            return {
                "wall_seconds": time.monotonic() - started,
                "native_io_live": bool(io and io.live),
                "native_io_wallclock": bool(io and io.wallclock),
                "pcm_frame_service": current.mailbox.pcm_frame_service is not None,
                "realtime_cycles": current.mailbox.realtime_cycles,
                "active_idle_samples": peer.active_idle_samples,
                "native": io.clock_stats() if io else None,
            }

        def send(current: IsdnMachine, value: str, direction: str = "sent") -> None:
            current.send_serial(_on_the_wire(value, current.dte_framing()))
            transcript.append((current.instructions, direction, value))

        def pump(current: IsdnMachine) -> None:
            nonlocal traced_core, next_snapshot, data_sent, received_text, transcript_cursor
            nonlocal imodem_diagnostics, next_upstream_sample
            nonlocal traffic_origin, traffic_health, first_stall, link_errors, analog_diagnostics, lapm_trace
            if args.trace_lapm and lapm_trace is None:
                from courier_emu.rom_lapm_trace import RomLapmTrace
                lapm_trace = RomLapmTrace(current, profile='imodem',
                    line_getter=lambda: peer.line,
                    online_getter=lambda: 'CONNECT' in received_text and bri.call_state == 'active')
            if args.trace_link_errors and link_errors is None:
                from tools.imodem_link_errors import LinkErrorObserver
                link_errors = LinkErrorObserver(current, link_error_context)
            command_pump(current)
            incoming = ""
            if transcript_cursor != len(transcript):
                for _, direction, value in transcript[transcript_cursor:]:
                    if direction == "received":
                        received_text += value
                        incoming += value
                transcript_cursor = len(transcript)
            if incoming and imodem_capture:
                imodem_capture.write(incoming)
            if ((traffic or args.imodem_send) and imodem_dte_handoff['data_ready'] is None
                    and carrier_connected(received_text, complete=True)):
                from tools.probe_imodem_pair import dte_data_ready, dte_receive_state
                state = dict(instructions=current.instructions, **dte_receive_state(current))
                if imodem_dte_handoff['connect'] is None:
                    imodem_dte_handoff['connect'] = state
                if dte_data_ready(state):
                    # Like the analog terminal, the external I-modem DTE
                    # must stop starting characters when the modem drops CTS.
                    # This changes host-driver policy, not guest UART state
                    # or the existing CONNECT/data-ready traffic origin.
                    current.channels[current.command_base].host_flow_control = True
                    imodem_dte_handoff['data_ready'] = state
            if traffic and traffic_health is None:
                from tools.probe_imodem_pair import dte_data_ready, dte_receive_state
                # Traffic uses 100-ms ticks independently of socket frame size.
                frame = peer.line.frames * LINE_FRAME_SAMPLES // 800
                traffic.receive('imodem', incoming, frame)
                while True:
                    try:
                        data = terminal.recv(65536)
                    except BlockingIOError:
                        break
                    if not data:
                        traffic.failure = 'analog live terminal closed'
                        break
                    if analog_capture:
                        analog_capture.write(data)
                    traffic.receive('analog', bytes(b & 127 for b in data).decode('ascii'), frame)
                if peer.answered and traffic_origin is None:
                    traffic_origin = frame
                if (traffic_origin is not None and len(traffic.windows) != 2
                        and bri.call_state != 'active'):
                    traffic.failure = 'call cleared before the traffic window completed'
                if (traffic_origin is not None and frame - traffic_origin > 450
                        and not all(s.start_frame is not None for s in traffic.streams.values())):
                    traffic.failure = 'no CONNECT within 45 active bearer seconds'
                traffic.update(frame)
                if first_stall is None and traffic.stalls:
                    first_stall = traffic_stall_snapshot(
                        traffic, frame, current, clock_status(current), peer.status())
                    if output:
                        (output / 'first-stall.json').write_text(
                            json.dumps(first_stall, indent=2) + '\n')
                if dte_data_ready(dte_receive_state(current)):
                    value = traffic.next_record('imodem', frame)
                    if value:
                        send(current, value, 'sent_data')
                    value = traffic.next_record('analog', frame)
                    if value:
                        analog_pending.extend(value.encode('ascii'))
                if analog_pending:
                    try:
                        count = terminal.send(analog_pending)
                        del analog_pending[:count]
                    except BlockingIOError:
                        pass
                if frame >= traffic.next_progress or traffic.failure:
                    traffic.next_progress = frame + 10
                    core = current.mailbox.core
                    traffic.progress.append({
                        'frame': frame, 'instructions': current.instructions,
                        'timer_ticks': current.timer_ticks,
                        'traffic': traffic.status(frame), 'clock': clock_status(current),
                        'pa6': core.io(0x56) if core else None,
                        'dsp_lanes': core.io_port_stats(range(0x58, 0x5e)) if core else None,
                    })
                    if output:
                        (output / 'traffic-progress.json').write_text(json.dumps(list(traffic.progress), indent=2) + '\n')
                if traffic.done(frame):
                    traffic_health = {
                        'frame': frame, 'clock': clock_status(current),
                        'bridge': peer.status(), 'call_state': bri.call_state,
                        'pcm_underruns': (current.mailbox.core.g711_rx_underruns()
                                          if current.mailbox.core else None),
                        'serial': {name: channel.status() for name, channel in current.channels.items()},
                    }
                    if args.analog_link_diagnostics and bri.call_state == 'active':
                        from tools.analog_link_diagnostics import AnalogLinkDiagnostics
                        analog_diagnostics = AnalogLinkDiagnostics(frame)
                    if args.link_diagnostics and bri.call_state == 'active':
                        # Freeze the measured window before escaping. ATI6
                        # then observes the firmware's own link counters.
                        from tools.imodem_terminal_diagnostics import ImodemTerminalDiagnostics
                        imodem_diagnostics = ImodemTerminalDiagnostics(
                            current.instructions, frame, args.diagnostics_command or ['ATI6'])
                    else:
                        current.uc.emu_stop()
                # Keep the saved session bounded by coalescing streamed bytes.
                if len(transcript) >= 2 and transcript[-1][1] == transcript[-2][1] == 'received':
                    last = transcript.pop()
                    old = transcript.pop()
                    transcript.append((last[0], 'received', old[2] + last[2]))
                    transcript_cursor = len(transcript)
            if analog_diagnostics is not None and not analog_diagnostics.done:
                diagnostic_input = ''
                while True:
                    try:
                        data = terminal.recv(65536)
                    except BlockingIOError:
                        break
                    if not data:
                        break
                    if analog_capture:
                        analog_capture.write(data)
                    diagnostic_input += bytes(b & 127 for b in data).decode('ascii')
                frame = peer.line.frames * LINE_FRAME_SAMPLES // 800
                analog_pending.extend(analog_diagnostics.poll(frame, diagnostic_input))
                if analog_pending:
                    try:
                        count = terminal.send(analog_pending)
                        del analog_pending[:count]
                    except BlockingIOError:
                        pass
            if (args.imodem_send and not data_sent
                    and imodem_payload_ready(current, received_text)):
                current.send_serial(_on_the_wire(args.imodem_send, current.dte_framing()))
                transcript.append((current.instructions, "sent_data", args.imodem_send))
                data_sent = True
            if args.link_diagnostics and (not traffic or traffic_health is not None):
                frame = peer.line.frames * LINE_FRAME_SAMPLES // 800
                if imodem_diagnostics is None and carrier_connected(received_text, complete=True):
                    from tools.imodem_terminal_diagnostics import ImodemTerminalDiagnostics
                    imodem_diagnostics = ImodemTerminalDiagnostics(
                        current.instructions, frame, args.diagnostics_command or ['ATI6'])
                if imodem_diagnostics is not None:
                    command = imodem_diagnostics.poll(current.instructions, frame, incoming)
                    if command is not None:
                        send(current, command)
                    if (imodem_diagnostics.done and
                            ((traffic and (analog_diagnostics is None or analog_diagnostics.done))
                             or (not traffic and imodem_diagnostics.error))):
                        current.uc.emu_stop()
            core = getattr(current.mailbox, "core", None)
            # The mask-ROM bootstrap creates a fresh core, so object identity
            # rather than a one-shot flag decides whether tracing is armed.
            fresh_core = core is not None and core is not traced_core
            if (upstream_trace is not None and not upstream_trace.done and core is not None
                    and carrier_connected(received_text, complete=True)
                    and current.instructions >= next_upstream_sample):
                upstream_trace.sample(core, peer.line.frames)
                next_upstream_sample = current.instructions + 5000
            if args.trace_link_bits and core is not None and not getattr(core, '_link_bit_capture', False):
                # Native captures are coherent at instruction entry. ACC holds
                # the descrambled bits about to be stored; 0322 is their count.
                # Wait for the resident image rather than probing a blank core.
                if core.program(0x9096) == 0x9020 and core.program(0x9097) == 0x6a1e:
                    core.set_pc_capture(0x9096, [0x322])
                    core._link_bit_capture = True
            if trace_range is not None and fresh_core:
                core.set_pc_trace_range(*trace_range)
            if data_trace_address is not None and fresh_core:
                core.set_data_trace_filter(data_trace_address)
                core.trace_data_writes()
            if core is not None:
                traced_core = core
            if output and args.snapshot_every > 0 and current.instructions >= next_snapshot:
                snapshots.append({
                    "instructions": current.instructions,
                    "clock": clock_status(current),
                    "serial": received_text,
                    "call_state": bri.call_state,
                    "line_frames": peer.line.frames,
                    "dsp": core.state() if core else None,
                    "stack": core.stack() if core else None,
                    "dsp_status": core.io(0x57) if core else None,
                    "cells": {f"{a:04x}": core.data(a) for a in
                              (0x0bff, 0x0bf0, 0x0bf1, 0x0061, 0x006f,
                               0x031a, 0x0337, 0x035b, 0x039f,
                               0x03c8, 0x03c9, 0x03ca, 0x03cb, 0x03cc, 0x03cd,
                               0x006d, 0x032c, 0x032d, 0x03b4, 0x03d0, 0x03d2)} if core else {},
                    "recent_commands": list(current.mailbox.commands)[-8:],
                    "recent_replies": list(current.mailbox.replies)[-8:],
                })
                (output / "checkpoints.json").write_text(json.dumps(snapshots, indent=2) + "\n")
                next_snapshot = current.instructions + args.snapshot_every

        def next_due(current: IsdnMachine) -> int | None:
            """When `pump` next has something to do (see IsdnMachine._update_elision)."""
            if traffic:
                return 0
            if args.link_diagnostics and (imodem_diagnostics is None or not imodem_diagnostics.done):
                return 0
            if args.imodem_send and not data_sent and carrier_connected(
                    received_text, complete=True):
                return 0
            core = getattr(current.mailbox, "core", None)
            if args.trace_link_bits and core is not None and not getattr(core, '_link_bit_capture', False):
                return 0
            if ((trace_range is not None or data_trace_address is not None)
                    and core is not None and core is not traced_core):
                return 0
            due = [command_pump.next_due(current)]
            if output and args.snapshot_every > 0:
                due.append(next_snapshot)
            due = [value for value in due if value is not None]
            return min(due) if due else None

        pump.next_due = next_due  # type: ignore[attr-defined]
        machine = IsdnMachine(
            NacImage.load(args.imodem),
            with_dsp=True,
            profile=False,
            bri=bri,
            flash_nvram=args.imodem_nvram.read_bytes() if args.imodem_nvram else None,
            # The continuously clocked analogue side reaches RING after about
            # 95M 386 instructions. ATA sent earlier is correctly ignored.
            serial_pump=pump,
        )
        overlay_audit = OverlayAudit(machine.mailbox) if args.audit_overlays else None
        machine.mailbox.foreground_overlay_assist = args.assist_overlay_command
        if overlay_audit:
            machine.mailbox.write = overlay_audit.write
        try:
            imodem_result = machine.run(args.instructions).to_dict()
            imodem_result["clock"] = clock_status(machine)
            if upstream_trace is not None:
                upstream_trace.finish()
                key = ('downstream_source_trace' if args.trace_downstream_source else
                       'upstream_descrambler_trace' if args.trace_upstream_descrambler or args.trace_upstream_buffer else
                       'upstream_slicer_trace' if args.trace_upstream_slicer else 'upstream_gate_trace')
                imodem_result[key] = upstream_trace.status()
            if link_errors is not None:
                imodem_result['link_errors'] = link_errors.status()
            if lapm_trace is not None:
                imodem_result['lapm_trace'] = lapm_trace.status()
                if output:
                    (output / 'link-errors.json').write_text(
                        json.dumps(imodem_result['link_errors'], indent=2) + '\n')
            bridge_at_limit = peer.status()
            imodem_result["working_s_registers"] = {
                str(number): machine.uc.mem_read(0x26000 + 0xD17B + number, 1)[0]
                for number in (54, 56, 58)
            }
            if overlay_audit:
                imodem_result["overlay_audit"] = overlay_audit.records
            imodem_result["all_io_counts"] = {
                f"{direction} 0x{port:04x}": count
                for (direction, port), count in sorted(machine.io_counts.items())
            }
            if machine.mailbox.core is not None:
                imodem_result["dsp_host_io"] = {
                    f"{port:02x}": {
                        "input": machine.mailbox.core.io(port),
                        "output": machine.mailbox.core.io_output(port),
                    }
                    for port in range(0x50, 0x61)
                }
                imodem_result["dsp_host_io_stats"] = machine.mailbox.core.io_port_stats(
                    list(range(0x50, 0x80))
                )
            if trace_range is not None and machine.mailbox.core is not None:
                imodem_result["dsp_pc_trace"] = machine.mailbox.core.pc_trace()
            if (
                data_trace_address is not None
                and machine.mailbox.core is not None
            ):
                imodem_result["dsp_data_trace"] = machine.mailbox.core.data_events()
            if output:
                (output / "imodem-tx.g711").write_bytes(bytes(bri.media_tx))
                (output / "imodem-rx.g711").write_bytes(
                    bytes(machine.dsc.bearer_rx_heard[1])
                )
                if machine.mailbox.core is not None:
                    (output / "dsp-program.bin").write_bytes(b"".join(
                        machine.mailbox.core.program(address).to_bytes(2, "little")
                        for address in range(0x10000)
                    ))
                    (output / "dsp-data.bin").write_bytes(b"".join(
                        machine.mailbox.core.data(address).to_bytes(2, "little")
                        for address in range(0x10000)
                    ))
        finally:
            if terminal:
                terminal.close()
            peer.close()
            machine.mailbox.close()

        analog_stdout, analog_stderr = analog.communicate(timeout=60)
        if output:
            (output / "analog-result.json").write_text(analog_stdout)
        if analog.returncode:
            failure = (output / "analog-stderr.log").read_text() if output else (analog_stderr or "")
            raise RuntimeError(
                f"analog process exited {analog.returncode}: {failure.strip()}"
            )
        analog_result = json.loads(analog_stdout)

    result = {
        "analog_board": args.analog_board,
        "analog_image": str(args.analog.resolve()),
        "instruction_limits": {
            "imodem": args.instructions,
            "analog": args.analog_instructions or args.instructions,
        },
        "analog_dial_command": analog_dial,
        "protocol": args.protocol,
        "speed_index": args.speed_index,
        "disable_v34": args.disable_v34,
        "analog_settings": args.analog_settings,
        "wallclock": args.wallclock,
        "clock_mode": args.clock_mode,
        "analog_result_mode": args.analog_result_mode,
        "imodem_settings": args.imodem_settings,
        "no_data_compression_requested": args.no_data_compression,
        "imodem_dte_handoff": imodem_dte_handoff,
        "imodem_link_diagnostics": imodem_diagnostics.status() if imodem_diagnostics else None,
        "diagnostics_verified": diagnostic_verification(
            args.link_diagnostics, imodem_diagnostics.status() if imodem_diagnostics else None,
            args.analog_link_diagnostics, analog_diagnostics.status() if analog_diagnostics else None),
        "imodem_nvram": str(args.imodem_nvram.resolve()) if args.imodem_nvram else None,
        "foreground_overlay_assist": args.assist_overlay_command,
        "dsp_clock_hz": ASIC_DSP_CLOCK_HZ,
        "audio_gain_db": {
            "analog_to_imodem": args.analog_to_imodem_db,
            "imodem_to_analog": args.imodem_to_analog_db,
        },
        "imodem": imodem_result,
        "imodem_serial_session": [
            {"instructions": count, "direction": direction, "text": text}
            for count, direction, text in transcript
        ],
        "analog": analog_result,
        "bridge": peer.status(),
        "bridge_at_limit": bridge_at_limit,
    }
    if args.analog_link_diagnostics:
        result['analog_link_diagnostics'] = analog_diagnostics.status() if analog_diagnostics else None
        if output:
            (output / 'analog-link-diagnostics.json').write_text(
                json.dumps(result['analog_link_diagnostics'], indent=2) + '\n')
    if traffic:
        frame = traffic_health['frame'] if traffic_health else peer.line.frames * LINE_FRAME_SAMPLES // 800
        result['traffic'] = traffic.status(frame)
        result['traffic_seconds'] = args.traffic_seconds
        result['traffic_stream_start_frames'] = {side: stream.start_frame
            for side, stream in traffic.streams.items()}
        result['traffic_health'] = traffic_health
        result['first_stall'] = first_stall
        try:
            traffic.verify(frame)
            if not traffic_health or traffic_health['call_state'] != 'active':
                raise AssertionError('carrier not active at traffic completion')
            if imodem_result['error'] or imodem_result['mailbox']['error'] or analog_result['error'] or analog_result['dsp_bridge']['error']:
                raise AssertionError('CPU/DSP failure')
            if traffic_health['pcm_underruns'] or analog_result['dsp_bridge']['line_service']['rx_empty_connected']:
                raise AssertionError('receive underrun')
            if any(c['overruns'] or c['output_dropped'] for c in traffic_health['serial'].values()):
                raise AssertionError('I-modem UART overrun or output drop')
            if analog_result['console']['dropped']:
                raise AssertionError('analog live terminal output dropped')
            if (analog_result.get('serial_uart') or {}).get('overruns', 0):
                raise AssertionError('analog UART overrun')
            if (analog_result.get('serial_uart') or {}).get('transmit_overruns', 0):
                raise AssertionError('analog UART transmit overrun')
        except AssertionError as exc:
            result['traffic_verified'], result['traffic_failure'] = False, str(exc)
        else:
            result['traffic_verified'], result['traffic_failure'] = True, None
    if output:
        (output / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n"
        )
        imodem_serial = "".join(text for _, direction, text in transcript
                               if direction == "received")
        analog_serial = analog_terminal_text(analog_result)
        summary = {
            "analog_board": args.analog_board,
            "analog_image": str(args.analog.resolve()),
            "protocol": args.protocol,
            "speed_index": args.speed_index,
            "disable_v34": args.disable_v34,
            "analog_settings": args.analog_settings,
            "wallclock": args.wallclock,
            "clock_mode": args.clock_mode,
            "analog_result_mode": args.analog_result_mode,
            "imodem_settings": args.imodem_settings,
            "no_data_compression_requested": args.no_data_compression,
            "imodem_dte_handoff": imodem_dte_handoff,
            "imodem_link_diagnostics": result['imodem_link_diagnostics'],
            "diagnostics_verified": result['diagnostics_verified'],
            "foreground_overlay_assist": args.assist_overlay_command,
            "connected": carrier_connected(imodem_serial) and carrier_connected(analog_serial),
            "data_delivery": {
                "analog_to_imodem": args.analog_send in imodem_serial if args.analog_send else None,
                "imodem_to_analog": args.imodem_send in analog_serial if args.imodem_send else None,
            },
            "imodem": {
                "clock": imodem_result["clock"],
                "serial": imodem_serial,
                "connect_rate_bps": connection_rate_bps(imodem_serial),
                "carrier_connected": carrier_connected(imodem_serial),
                "isdn_call_state": imodem_result["bri"]["call_state"],
                "dsp": imodem_result["mailbox"]["core"],
                "recent_mailbox": imodem_result["mailbox"]["timeline"][-12:],
                "error": imodem_result["error"],
            },
            "analog": {
                "serial": analog_serial,
                "connect_rate_bps": connection_rate_bps(analog_serial),
                "carrier_connected": carrier_connected(analog_serial),
                "error": analog_result["error"],
            },
            "bridge": peer.status(),
            "bridge_at_limit": bridge_at_limit,
        }
        if traffic:
            summary.update({key: result[key] for key in (
                'traffic_verified', 'traffic_failure', 'traffic_seconds', 'traffic')})
            (output / 'traffic-verification.json').write_text(json.dumps({
                key: result[key] for key in ('traffic', 'traffic_health', 'traffic_verified', 'traffic_failure')
            }, indent=2) + '\n')
        (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(result, indent=2, sort_keys=True))
    return probe_exit_status(result.get('traffic_verified'), result.get('diagnostics_verified'))


if __name__ == "__main__":
    raise SystemExit(main())
