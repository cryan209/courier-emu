from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import signal
import sys

from .codec import DAA_REVISION, CodecBringUp, SiliconDaa, nearest_sample_rate
from .console import SerialConsole, SignalConsole
from .daa import CourierDaa, DAA_LINE_STATES, RingSource
from .flash import ParameterFlash
from .images import load_image
from .dte_framing import DTE_FRAMINGS
from .exchange import DIAL_TONES, EXCHANGE_OUTCOMES, LineExchange
from .line import LineLink
from .machine import CourierMachine
from .nvram import CourierNvram
from .parameters import load_sector
from .sip import SipConfig, SipSession
from .xmf import XmfImage


class SerialFrameProgress:
    """Count bytes at the receiving terminal, coalescing writes in each media frame."""

    def __init__(self, line, output):
        self.line = line
        self.output = output
        self.total = 0
        self.samples = []

    def write(self, data):
        if self.output is not None:
            self.output.write(data)
        self.total += len(data)
        frame = self.line.frames
        if self.samples and self.samples[-1][0] == frame:
            self.samples[-1][1] = self.total
        else:
            self.samples.append([frame, self.total])


def _after_connect_chunks(args):
    source = args.serial_after_connect_file
    size = args.serial_after_connect_chunk_size
    if source is None:
        if size is not None:
            raise ValueError('post-CONNECT chunk size requires a file')
        return [bytes.fromhex(chunk) for chunk in args.serial_after_connect_hex]
    if args.serial_after_connect_hex or (size is not None and size <= 0):
        raise ValueError('post-CONNECT file requires positive chunk size and no hex chunks')
    with source.open('rb') as stream:
        return list(iter(lambda: stream.read(size), b''))


def _number(value: str) -> int:
    return int(value, 0)


def _pc_watch(entries: list[str]) -> dict[int, str]:
    """Parse --trace-pc ADDRESS[=NAME] into the machine's watch map."""
    watch: dict[int, str] = {}
    for entry in entries:
        address, separator, name = entry.partition("=")
        try:
            value = int(address, 16 if not address.lower().startswith("0x") else 0)
        except ValueError:
            raise SystemExit(f"invalid --trace-pc address: {address!r}")
        watch[value] = name.strip() if separator and name.strip() else f"{value:05x}"
    return watch


def _trace_range(value: str) -> tuple[int, int] | None:
    """Parse --dsp-trace-range FIRST:LAST, hex C52 program addresses."""
    if not value:
        return None
    first, separator, last = value.partition(":")
    if not separator:
        raise SystemExit("--dsp-trace-range wants FIRST:LAST")
    try:
        return int(first, 16), int(last, 16)
    except ValueError:
        raise SystemExit(f"invalid --dsp-trace-range: {value!r}")


def _dial_tone_for(args) -> str:
    """Which dial tone the loop carries, defaulting to the image's own tuning.

    The detector lives in the DSP, and the ID_SDL builds shipped a retuned one:
    stock 7.3.14 / DSP 3.0.13 answers North American 350+440 and never answers
    425, while ID_SDL 4.03d / DSP 3.1.2 does the opposite, three reports for the
    matching tone and none for the mismatch either way round
    (docs/board-verified-403.md). So `auto` presents each image the tone its own
    detector was tuned for, and an explicit choice still overrides.

    The marker is the `ID_SDL` string, which both ID_SDL images carry and the
    stock capture does not.
    """
    if args.exchange_dial_tone != "auto":
        return args.exchange_dial_tone
    try:
        image = Path(args.image).read_bytes()
    except OSError:
        return "us"
    return "eu" if b"ID_SDL" in image else "us"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument('--power-on', action='store_true')
    parser.add_argument('--firmware-mode', choices=('normal', 'bootmodem'))
    parser.add_argument("--instructions", type=_number, required=True)
    parser.add_argument("--cpu-engine", choices=("interpreter", "unicorn"), default="interpreter")
    parser.add_argument("--port", action="append", default=[])
    parser.add_argument("--runtime-port", action="append", default=[])
    parser.add_argument("--uart-port", action="append", type=_number, default=[])
    parser.add_argument("--trace-pc", action="append", default=[])
    parser.add_argument("--peek", action="append", default=[])
    parser.add_argument("--trace-rom-link-errors", action="store_true")
    parser.add_argument('--trace-rom-lapm', action='store_true')
    parser.add_argument("--dsp-trace-range", default="")
    parser.add_argument("--io-watch", default="")
    parser.add_argument("--dsp-peek", action="append", default=[])
    parser.add_argument("--dsp-write-watch", default="")
    parser.add_argument("--mem-watch", default="")
    parser.add_argument("--real-delays", action="store_true")
    parser.add_argument("--track-executed", action="store_true")
    parser.add_argument("--with-dsp", action="store_true")
    parser.add_argument("--force-online", action="store_true")
    parser.add_argument("--dsp-acquisition-assist", action="store_true")
    parser.add_argument("--dsp-batch", type=_number, default=256)
    parser.add_argument("--daa-line", choices=DAA_LINE_STATES)
    parser.add_argument("--sip-server")
    parser.add_argument("--sip-target", default="")
    parser.add_argument("--sip-username", default="courier")
    parser.add_argument("--sip-password", default="")
    parser.add_argument("--sip-password-env", default="COURIER_SIP_PASSWORD")
    parser.add_argument("--sip-local-port", type=_number, default=0)
    parser.add_argument("--rtp-local-port", type=_number, default=0)
    parser.add_argument("--sip-codec", choices=("pcmu", "pcma"), default="pcmu")
    parser.add_argument("--sip-low-latency", action="store_true")
    parser.add_argument("--sip-line-attenuation-db", type=float, nargs=2)
    parser.add_argument("--exchange-line-peer")
    parser.add_argument("--dsp-rx-pcm")
    parser.add_argument("--dsp-tx-pcm")
    parser.add_argument('--serial-output', type=Path)
    parser.add_argument('--serial-frame-progress', action='store_true')
    parser.add_argument('--online-dte-baud', type=int)
    parser.add_argument("--serial-input-hex", default="")
    parser.add_argument("--dte-framing", choices=DTE_FRAMINGS,
                        help="terminal format (default: 8N1 on recognized firmware, otherwise stored)")
    parser.add_argument("--serial-after-connect-hex", action="append", default=[])
    parser.add_argument('--serial-after-connect-file', type=Path)
    parser.add_argument('--serial-after-connect-chunk-size', type=int)
    parser.add_argument("--serial-after-connect-delay-ms", type=int, default=0)
    parser.add_argument("--serial-schedule", action="append", default=[],
                        metavar="INSTRUCTIONS:HEX")
    parser.add_argument(
        "--serial-input-on-ring", action="store_true",
        help="hold the AT input until the line rings, as a host answering a call does")
    parser.add_argument("--nvram")
    parser.add_argument("--nvram-fixture", choices=("idsdl302", "idsdl403"))
    parser.add_argument("--board-id", default="auto")
    parser.add_argument("--dip", action="append", default=[])
    parser.add_argument("--parameter-sector")
    parser.add_argument("--parameter-flash")
    parser.add_argument("--tick-ms", type=_number, default=None)
    parser.add_argument("--frame-hz", type=_number, default=None)
    parser.add_argument('--frame-codec-samples', type=_number, default=0)
    parser.add_argument('--frame-source', choices=('periodic', 'dsp-xf'), default=None)
    parser.add_argument('--interrupt-poll-instructions', type=_number, default=None)
    parser.add_argument('--frame-irq-poll-instructions', type=_number, default=64)
    parser.add_argument("--exchange-dial-tone", default="us")
    parser.add_argument("--tick-source", default=None)
    parser.add_argument("--int1-after", type=_number)
    parser.add_argument("--exchange", action="store_true")
    parser.add_argument("--exchange-number", action="append", default=[])
    parser.add_argument("--exchange-outcome", choices=EXCHANGE_OUTCOMES, default="answer")
    parser.add_argument("--exchange-answer-after", type=_number, default=2)
    parser.add_argument("--exchange-answer-tone", type=_number, default=3_000)
    parser.add_argument("--exchange-hotline", action="store_true")
    parser.add_argument("--apple-modem")
    parser.add_argument("--apple-rate", type=int, default=10286)
    parser.add_argument("--apple-tx-gain", type=float, default=1.0)
    parser.add_argument("--line-link")
    parser.add_argument("--line-listen", action="store_true")
    parser.add_argument(
        "--line-frames", type=int, default=None,
        help="stop once this many line frames have been exchanged; the pair's "
             "real budget, where --instructions is only a ceiling")
    parser.add_argument("--line-audio-only", action="store_true")
    parser.add_argument("--line-record")
    parser.add_argument("--daa-codec", action="store_true")
    parser.add_argument("--daa-codec-line", type=int, choices=(1, 2), default=1)
    parser.add_argument("--daa-codec-rate", type=_number, default=9_600)
    parser.add_argument("--daa-codec-revision", type=_number, default=DAA_REVISION)
    parser.add_argument("--ring-cadence")
    parser.add_argument("--ring-start", type=_number, default=0)
    parser.add_argument("--ring-count", type=_number, default=0)
    parser.add_argument(
        "--serial-fd",
        type=int,
        help="inherited descriptor carrying live terminal bytes both ways",
    )
    parser.add_argument("--serial-signals", action="store_true",
                        help="--serial-fd is a listening socket speaking the signal-cable format")
    parser.add_argument(
        "--lamps-fd",
        type=int,
        help="inherited descriptor the front-panel lamp line is written to",
    )
    args = parser.parse_args()
    if args.serial_frame_progress and not (args.line_link and args.line_frames and args.line_frames > 0):
        parser.error('--serial-frame-progress requires --line-link and positive --line-frames')
    if (args.sip_low_latency or args.sip_line_attenuation_db is not None) and (
            not args.sip_server or not args.exchange or args.exchange_line_peer):
        parser.error("SIP line tuning requires --exchange and --sip-server for a SIP call")

    console = None
    if args.serial_fd is not None:
        console = (SignalConsole(listener_fd=args.serial_fd) if args.serial_signals
                   else SerialConsole(args.serial_fd, lamps_fd=args.lamps_fd))

    ports: dict[int, int] = {}
    for assignment in args.port:
        key, separator, value = assignment.partition("=")
        if not separator:
            raise SystemExit(f"invalid port assignment: {assignment!r}")
        ports[_number(key)] = _number(value)

    runtime_ports: dict[int, int] = {}
    for assignment in args.runtime_port:
        key, separator, value = assignment.partition("=")
        if not separator:
            raise SystemExit(f"invalid runtime port assignment: {assignment!r}")
        runtime_ports[_number(key)] = _number(value)

    dsp_rx_samples: list[int] = []
    if args.dsp_rx_pcm:
        pcm = Path(args.dsp_rx_pcm).read_bytes()
        if len(pcm) & 1:
            raise SystemExit("DSP RX PCM must contain complete 16-bit samples")
        dsp_rx_samples = [
            int.from_bytes(pcm[index : index + 2], "little", signed=True)
            for index in range(0, len(pcm), 2)
        ]

    sip = None
    if args.exchange_line_peer:
        from .ata import LinePeerSession
        sip = LinePeerSession(args.exchange_line_peer)
    elif args.sip_server:
        sip = SipSession(
            SipConfig(
                server=args.sip_server,
                username=args.sip_username,
                password=args.sip_password or os.environ.get(args.sip_password_env, ""),
                target=args.sip_target,
                local_port=args.sip_local_port,
                rtp_port=args.rtp_local_port,
                codec=args.sip_codec,
                receive_delay_samples=160 if args.sip_low_latency else 480,
                analog_low_latency=args.sip_low_latency,
                analog_attenuation_db=tuple(args.sip_line_attenuation_db or (0.0, 0.0)),
            )
        )

    line = None
    if args.apple_modem:
        if (args.line_link or args.exchange or args.sip_server or args.exchange_line_peer
                or args.force_online or args.line_audio_only or args.ring_cadence
                or args.dsp_rx_pcm or args.dsp_acquisition_assist):
            parser.error("--apple-modem cannot mix with another line, synthetic ring/audio, or acquisition assistance")
        from .apple_line import AppleLine
        line = AppleLine(args.apple_modem, args.apple_rate, tx_gain=args.apple_tx_gain)
        line.open()
        args.daa_line = "quiet"
        args.with_dsp = True
    elif args.line_link:
        line = LineLink(path=args.line_link, listen=args.line_listen,
                        audio_only=args.line_audio_only, record_prefix=args.line_record,
                        digital=os.environ.get("COURIER_LINE_DIGITAL") == "1")
        line.open()

    exchange = None
    if args.exchange:
        directory: dict[str, str] = {}
        for entry in args.exchange_number:
            number, separator, outcome = entry.partition("=")
            if not separator:
                raise SystemExit(f"invalid exchange route: {entry!r}")
            directory[number.strip()] = outcome.strip()
        exchange = LineExchange(
            directory=directory,
            default_outcome=args.exchange_outcome,
            answer_after_rings=args.exchange_answer_after,
            answer_tone_ms=args.exchange_answer_tone,
            hotline=args.exchange_hotline,
            dial_tone=DIAL_TONES[_dial_tone_for(args)],
        )

    ring = None
    if args.ring_cadence:
        on_text, _, off_text = args.ring_cadence.partition(":")
        ring = RingSource(
            on_ms=_number(on_text),
            off_ms=_number(off_text),
            start_ms=args.ring_start,
            count=args.ring_count,
        )

    codec = None
    if args.daa_codec:
        codec = CodecBringUp(
            SiliconDaa(args.daa_codec_line, revision=args.daa_codec_revision),
            rate=nearest_sample_rate(args.daa_codec_rate),
        )

    if args.nvram and args.nvram_fixture:
        raise SystemExit("--nvram and --nvram-fixture are mutually exclusive")
    nvram = (
        CourierNvram.load(args.nvram)
        if args.nvram
        else CourierNvram.idsl302_fixture()
        if args.nvram_fixture == "idsdl302"
        else CourierNvram.idsl403_fixture()
        if args.nvram_fixture == "idsdl403"
        else None
    )

    machine = CourierMachine(
        load_image(args.image, firmware_mode=args.firmware_mode, power_on=args.power_on),
        port_values=ports,
        runtime_port_values=runtime_ports,
        uart_ports=set(args.uart_port),
        pc_watch=_pc_watch(args.trace_pc),
        peek=_pc_watch(args.peek),
        dsp_trace_range=_trace_range(args.dsp_trace_range),
        dsp_peek=_pc_watch(args.dsp_peek),
        dsp_write_watch=(int(args.dsp_write_watch, 16) if args.dsp_write_watch else None),
        mem_watch=_trace_range(args.mem_watch),
        trace_rom_link_errors=args.trace_rom_link_errors,
        trace_rom_lapm=args.trace_rom_lapm,
        io_watch=tuple(
            int(entry, 16) for entry in args.io_watch.split(',') if entry
        ),
        fast_delays=not args.real_delays,
        track_executed=args.track_executed,
        with_dsp=args.with_dsp,
        dsp_rx_samples=dsp_rx_samples,
        dsp_tx_pcm=args.dsp_tx_pcm,
        serial_input=bytes.fromhex(args.serial_input_hex),
        serial_input_on_ring=args.serial_input_on_ring,
        serial_input_after_connect=_after_connect_chunks(args),
        serial_input_after_connect_delay_ms=args.serial_after_connect_delay_ms,
        serial_input_schedule=[
            (_number(when), bytes.fromhex(data))
            for when, _, data in (entry.partition(":") for entry in args.serial_schedule)],
        daa=CourierDaa(args.daa_line) if args.daa_line else None,
        ring=ring,
        codec=codec,
        int1_after_ms=args.int1_after,
        nvram=nvram,
        board_id=(None if args.board_id == "none" else
                  "auto" if args.board_id == "auto" else int(args.board_id, 0)),
        dip_closed=frozenset(args.dip),
        parameter_sector=load_sector(args.parameter_sector) if args.parameter_sector else None,
        parameter_flash=ParameterFlash.load(args.parameter_flash)
        if args.parameter_flash
        else None,
        tick_ms=args.tick_ms,
        frame_hz=args.frame_hz,
        frame_codec_samples=args.frame_codec_samples,
        frame_source=args.frame_source,
        interrupt_poll_instructions=args.interrupt_poll_instructions,
        frame_irq_poll_instructions=args.frame_irq_poll_instructions,
        tick_source=args.tick_source,
        sip=sip,
        line=line,
        exchange=exchange,
        force_online=args.force_online,
        dsp_acquisition_assist=args.dsp_acquisition_assist,
        dsp_batch=args.dsp_batch,
        console=console,
        dte_framing=args.dte_framing,
        online_dte_baud=args.online_dte_baud,
        cpu_engine=args.cpu_engine,
    )
    if args.apple_modem:
        line.on_error = machine.request_stop
    if args.line_frames is not None and machine.dsp_bridge is not None:
        # Both ends stop at the same point in call time rather than at the
        # same instruction count, which they reach at different moments.
        machine.dsp_bridge.line_frame_budget = args.line_frames
        machine.dsp_bridge.on_line_frame_budget = machine.request_stop
    # Detaching the terminal closes its end of the console's channel, which the
    # console notices; a signal covers the case where the parent goes away
    # without that, and a batch run whose driver is done with it early (a line
    # peer at the end of its call), so either way the run still reports itself.
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: machine.request_stop())
    try:
        with (args.serial_output.open('wb') if args.serial_output else nullcontext()) as serial_output:
            progress = SerialFrameProgress(line, serial_output) if args.serial_frame_progress else None
            machine.serial_output = progress or serial_output
            result = machine.run(args.instructions).to_dict()
            if progress is not None:
                result['serial_frame_progress'] = progress.samples
        if args.apple_modem and line.error:
            result["error"] = line.error
        print(json.dumps(result, sort_keys=True))
    finally:
        if line is not None:
            line.close()
    if args.apple_modem and line.error:
        print(f"Apple line failed: {line.error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
