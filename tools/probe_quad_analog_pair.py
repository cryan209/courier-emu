#!/usr/bin/env python3
"""Exercise asymmetric x2 with a digital Quad server and an analog Courier client."""
import argparse
from contextlib import ExitStack
import hashlib
from itertools import pairwise
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from courier_emu.quad_terminal import QF_DTE_RATES
from tools.probe_imodem_pair import connect_result, stop_worker
from tools.quad_directional_link import inspect_directional_link

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ANALOG = ROOT / 'dumps/courier-board-21210-capture-403/courier-board.rom'
BLOCK_SIZE = 512


def binary_blocks(role, count):
    # Position-specific blocks expose whole-block drops, replays and swaps.
    return [hashlib.shake_256(f"quad/{role}/{i}".encode()).digest(BLOCK_SIZE)
            for i in range(count)]


def online_bytes(raw):
    # Result codes can carry parity; only normalize the header, never the data.
    match = re.search(rb"(?:^|[\r\n])CONNECT[^\r\n]*\r\n", bytes(b & 127 for b in raw))
    return raw[match.end():] if match else b""


def first_difference(expected, received):
    if expected == received:
        return None
    return next((i for i, (a, b) in enumerate(zip(expected, received)) if a != b),
                min(len(expected), len(received)))


def dte_activity(quad, frame_ms):
    """Time bytes entering and leaving the Quad UART, not media startup or idle drain."""
    raw = bytes.fromhex(quad['terminal_hex'])
    header = len(raw) - len(online_bytes(raw))
    samples = quad['payload_progress']
    activity = {}
    for direction, field, offset in (('to_quad', 'sent', 0), ('from_quad', 'terminal_bytes', header)):
        first = last = None
        previous = max_gap = 0
        for sample in samples:
            count = sample[field] - offset
            if count <= previous:
                continue
            frame = sample['frame']
            if first is None:
                first = frame
            else:
                max_gap = max(max_gap, frame - last)
            previous, last = count, frame
        activity[direction] = {'bytes': previous, 'first_frame': first, 'last_frame': last,
                               'span_ms': (last - first) * frame_ms if first is not None else 0,
                               'max_gap_ms': max_gap * frame_ms}
    overlap = 0
    if all(side['bytes'] for side in activity.values()):
        overlap = (min(side['last_frame'] for side in activity.values())
                   - max(side['first_frame'] for side in activity.values()))
    activity['overlap_ms'] = max(0, overlap) * frame_ms
    return activity


def receiver_window(analog, quad, frame_ms, *, prefix_lengths=None):
    """Measure common delivery buckets, optionally limited to the first mismatch per stream."""
    streams = {
        'downstream': (analog['serial_hex'], analog.get('serial_frame_progress', [])),
        'upstream': (quad['terminal_hex'], ((s['frame'], s['terminal_bytes'])
                                          for s in quad['payload_progress'])),
    }
    deliveries = {}
    for direction, (capture, samples) in streams.items():
        raw = bytes.fromhex(capture)
        # A result and the first data bytes can arrive in the same frame.
        header = len(raw) - len(online_bytes(raw))
        limit = len(raw) if prefix_lengths is None else header + prefix_lengths[direction]
        previous = last_frame = 0
        frames = {}
        for frame, total in samples:
            if frame < last_frame or total < previous or total > len(raw):
                return None
            count = min(total, limit) - max(header, previous)
            if count > 0:
                frames[frame] = frames.get(frame, 0) + count
            previous, last_frame = total, frame
        if not frames or previous != len(raw):
            return None
        deliveries[direction] = frames
    start = max(min(frames) for frames in deliveries.values())
    end = min(max(frames) for frames in deliveries.values())
    if end < start:
        return None
    # Include both edge buckets in the denominator as well as the byte counts.
    duration = (end - start + 1) * frame_ms
    window = {'first_frame': start, 'last_frame': end, 'duration_ms': duration}
    for direction, frames in deliveries.items():
        count = sum(n for frame, n in frames.items() if start <= frame <= end)
        gap = max((b - a for a, b in pairwise(frames)), default=0)
        window[direction] = {'bytes': count, 'payload_bps': round(count * 8000 / duration),
                             'max_gap_ms': gap * frame_ms}
    # Split the shared interval into complete ten-second periods. Do not
    # compare a short drain fragment with full periods, or skip idle frames.
    period = 10_000 // frame_ms
    if end - start + 1 >= period:
        bins = [{'first_frame': f} for f in range(start, end - period + 2, period)]
        for direction, frames in deliveries.items():
            for row in bins:
                first = row['first_frame']
                count = sum(frames.get(f, 0) for f in range(first, first + period))
                row[direction + '_bps'] = round(count * 8 / 10)
        window['ten_second_rates'] = bins
    return window


def negotiation_failure(summary, quad):
    for role in ("analog", "quad"):
        if not re.search(r"\bx2(?:client|server)?\b", summary[f"{role}_connect"] or "", re.I):
            return f"{role} did not negotiate asymmetric x2"
    if quad["x2_status_inputs"]["8954"] & 4:
        return "symmetric x2 is not an asymmetric control"
    return None


def check_asymmetric(summary, analog, quad):
    failure = negotiation_failure(summary, quad)
    if failure:
        raise AssertionError(failure)
    if analog["error"] or analog["dsp_bridge"]["error"] or quad["error"]:
        raise AssertionError("CPU/DSP execution failed")
    if quad.get('terminal_ring_drops'):
        raise AssertionError(f"Quad firmware dropped {quad['terminal_ring_drops']} DTE bytes at the receive ring")
    if not all(summary["payload_checks"].values()):
        raise AssertionError("bidirectional payloads were not delivered")
    if not int(quad["peek"]["8311"], 16) & 4 or not analog["online_mode"]:
        raise AssertionError("carrier cleared")
    uart = analog.get('serial_uart') or {}
    if (uart.get('overruns') or uart.get('transmit_overruns') or quad['host_serial'].get('transmit_overruns')
            or quad["endpoint"]["pcm_rx_underruns"] or quad["host_serial"]["overruns"]
            or analog["dsp_bridge"].get("line_service", {}).get("rx_empty_connected", 0)):
        raise AssertionError("connected PCM underrun or UART overrun")
    if analog.get('serial_truncated') or quad.get('serial_truncated'):
        raise AssertionError('truncated terminal capture')
    if summary.get('binary_blocks'):
        if quad['active_framing'] != 0 or quad['input_remaining'] or analog['serial_input_remaining']:
            raise AssertionError('Quad not in 8N1 or undrained terminal input')
        for direction in ('to_quad', 'from_quad'):
            activity = summary['quad_dte'][direction]
            if activity['bytes'] != summary['binary_blocks'] * BLOCK_SIZE:
                raise AssertionError(f'{direction}: incomplete Quad DTE progress')
            if activity['max_gap_ms'] > 5000:
                raise AssertionError(f'{direction}: Quad DTE stalled for over five seconds')
        if summary['binary_blocks'] > 1 and not summary['quad_dte']['overlap_ms']:
            raise AssertionError('no overlap between Quad transmit and receive activity')
        window = summary['receiver_window']
        if not window or not all(window[side]['bytes'] for side in ('downstream', 'upstream')):
            raise AssertionError('missing or non-overlapping receiver progress')
        if window['duration_ms'] < summary.get('min_receiver_seconds', 0) * 1000:
            raise AssertionError('shared receiver activity shorter than requested')
        if window['downstream']['max_gap_ms'] > 5000:
            raise AssertionError('analog receiver stalled for over five seconds')
    requested = summary.get("line_frames_requested", 0)
    if requested and (quad["endpoint"]["media_peer"]["frames"] < requested
                      or analog["dsp_bridge"]["line"]["frames"] < requested):
        raise AssertionError("shared media duration was not completed")
    if "NO CARRIER" in summary["analog_terminal"] or "NO CARRIER" in quad["terminal"]:
        raise AssertionError("guest lost carrier")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--analog", type=Path, default=DEFAULT_ANALOG)
    parser.add_argument("--analog-instructions", type=int)
    parser.add_argument("--quad-instructions", type=int)
    parser.add_argument("--line-frames", type=int,
                        help="shared stop frame (default 3000, extended for paced transfers)")
    parser.add_argument("--frame-ms", type=int, choices=(20, 100), default=20)
    parser.add_argument('--analog-tx-level', choices=['stored', *map(str, range(1, 30))],
                        help='set S39 via AT (default 8 for paced blocks on the supplied 403, stored otherwise)')
    parser.add_argument('--trace-data-lanes', action='store_true')
    parser.add_argument('--quad-attention-baud', type=int, choices=QF_DTE_RATES,
                        help='supply the QF autobaud result at attention only')
    parser.add_argument('--quad-hardware-flow', action='store_true',
                        help='enable the Quad firmware CTS output with &H1')
    parser.add_argument('--quad-fixed-dte', action='store_true',
                        help='ask QF to retain the command DTE rate (&B1 instead of &B0)')
    parser.add_argument('--min-receiver-seconds', type=int, default=0,
                        help='require this much shared receiver activity with --binary-blocks')
    parser.add_argument("--analog-send")
    parser.add_argument("--quad-send")
    parser.add_argument('--analog-online-baud', type=int, choices=(9600, 19200, 28800, 38400, 57600, 115200),
                        default=9600, help='analog terminal input pace after CONNECT (default 9600)')
    parser.add_argument('--load-factor', type=int, default=1, metavar='N',
                        help='send N analog blocks per burst and shorten Quad byte spacing by N (1..20)')
    binary = parser.add_mutually_exclusive_group()
    binary.add_argument("--binary-blocks", type=int, metavar="COUNT",
                        help="exchange COUNT distinct paced 512-byte blocks per direction")
    binary.add_argument("--binary", action="store_true",
                        help="exchange all 256 byte values in opposite orders instead of text markers")
    parser.add_argument("--check-x2", action="store_true")
    parser.add_argument("--check-x2-v34", action="store_true",
                        help="also require reciprocal DSP rates and the stock V.34 upstream receiver")
    args = parser.parse_args(argv)
    if args.binary_blocks is not None and not 1 <= args.binary_blocks <= 2048:
        parser.error('--binary-blocks must be 1..2048 (up to 1 MiB each way)')
    if not 1 <= args.load_factor <= 20 or (args.load_factor != 1 and not args.binary_blocks):
        parser.error('--load-factor requires --binary-blocks and a value in 1..20')
    if args.min_receiver_seconds < 0 or (args.min_receiver_seconds and not args.binary_blocks):
        parser.error('--min-receiver-seconds requires --binary-blocks and a nonnegative duration')
    if args.analog_tx_level is None:
        # The 403 fixture restores S39=0, outside the AT parser's 1..29 range.
        # Use its factory level for paced runs only; don't change other boards.
        supplied_403 = args.analog.resolve() == DEFAULT_ANALOG.resolve()
        args.analog_tx_level = '8' if args.binary_blocks and supplied_403 else 'stored'
    if args.line_frames is None:
        # Leave startup and drain time. Grouping blocks cannot speed up the
        # analog terminal wire: allow ten bits/byte plus polling headroom.
        blocks = args.binary_blocks or 0
        bursts = math.ceil(blocks / args.load_factor)
        host_baud = args.analog_online_baud
        if args.quad_fixed_dte:
            host_baud = min(host_baud, args.quad_attention_baud or 9600)
        wire_seconds = math.ceil(blocks * BLOCK_SIZE * 11 / host_baud)
        # A fast DTE can enqueue data faster than V.34 drains it. Budget
        # 20 kbps upstream (measured ~21.5 kbps), not just host wire time.
        upstream_seconds = math.ceil(blocks * BLOCK_SIZE * 8 / 20_000)
        seconds = max(60, 40 + 2 * bursts, 40 + wire_seconds, 40 + upstream_seconds)
        args.line_frames = seconds * 1000 // args.frame_ms if blocks else 3000
    if args.line_frames <= 0:
        parser.error("line frame limit must be positive")
    media_ms = args.line_frames * args.frame_ms
    if args.analog_instructions is None:
        args.analog_instructions = max(450_000_000, media_ms * 5000)
    if args.quad_instructions is None:
        args.quad_instructions = max(250_000_000, media_ms * 4000)
    if (args.binary or args.binary_blocks) and (args.analog_send is not None or args.quad_send is not None):
        parser.error("binary traffic cannot be combined with text markers")
    if args.analog_send is None:
        args.analog_send = 'ANALOG-TO-QUAD-482619'
    if args.quad_send is None:
        args.quad_send = 'QUAD-TO-ANALOG-731954'
    if not args.analog_send or not args.quad_send or args.analog_send == args.quad_send:
        parser.error("use distinct, nonempty payloads")
    return args


def payloads(args):
    if args.binary_blocks:
        # Repeated analog chunks use the worker's post-CONNECT guard interval.
        # The Quad sends continuously through its backpressured byte adapter.
        blocks = binary_blocks('analog', args.binary_blocks)
        n = args.load_factor
        chunks = [b''.join(blocks[i:i+n]) for i in range(0, len(blocks), n)]
        return chunks, b''.join(binary_blocks('quad', args.binary_blocks)), 12_000 // n
    if args.binary:
        data = bytes(range(256))
        return [data], data[::-1], 10_000
    return [args.analog_send.encode('ascii')], args.quad_send.encode('ascii'), 100_000


def full_capture(report, path, key):
    """Check the uncapped stream against the UART counter and diagnostic prefix."""
    raw = path.read_bytes()
    if len(raw) != report['serial_bytes_total']:
        raise ValueError(f'{path}: length does not match UART count')
    offset = report.get('terminal_offset', 0)
    prefix = bytes.fromhex(report[key])
    if not 0 <= offset <= len(raw) or not raw.startswith(prefix, offset):
        raise ValueError(f'{path}: diagnostic prefix mismatch')
    if not report['serial_truncated'] and len(prefix) != len(raw) - offset:
        raise ValueError(f'{path}: incomplete diagnostic capture without truncation flag')
    return {**report, key: raw[offset:].hex(), 'serial_truncated': False}


def main():
    args = parse_args()
    analog_chunks, quad_data, interval = payloads(args)
    tx_level = '' if args.analog_tx_level == 'stored' else f'S39={args.analog_tx_level}'
    analog_data = b''.join(analog_chunks)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    # The Quad highway already reserves one frame. Extra socket lookahead changes training.
    env = {**os.environ, "COURIER_LINE_FRAME_MS": str(args.frame_ms),
           "COURIER_LINE_DIGITAL": "1", "COURIER_LINE_WINDOW": "1"}
    with tempfile.TemporaryDirectory(prefix="quad-analog-") as directory, ExitStack() as cleanup:
        socket = str(Path(directory) / "line.sock")
        commands = [
            [sys.executable, "-m", "courier_emu", "run", str(args.analog.resolve()),
             "--instructions", str(args.analog_instructions), "--line-link", socket,
             "--line-listen", "--line-frames", str(args.line_frames), "--with-dsp", "--nvram-fixture", "idsdl403",
             "--board-id", "7", "--dip-preset", "default", "--tick-ms", "5", "--dte-framing", "8N1",
             "--at", f"AT{tx_level}X1S27=1S58=48&M5&K0DT5551234", "--serial-input-after", "5000000",
             "--summary"],
            [sys.executable, str(ROOT / "tools/probe_quad_call.py"), "--answer", "--enable-v8",
             "--line-socket", socket, "--line-frames", str(args.line_frames), "--terminal-init",
             f"Q0V1&A3&B{int(args.quad_fixed_dte)}{'&H1' if args.quad_hardware_flow else ''}S76=133S81=32",
             "--feature-mask", "0x20", "--dte-framing", "8N1",
             "--online-byte-interval", str(interval), "--trace-negotiation",
             "--instructions", str(args.quad_instructions), "--output", str(output / "quad")],
        ]
        if args.analog_online_baud != 9600:
            # The 403 prints CONNECT before QF is ready to drain upstream traffic.
            commands[0].extend(['--online-dte-baud', str(args.analog_online_baud),
                                '--send-after-connect-delay-ms', '1000'])
        if args.binary_blocks:
            # Neither command lines nor the 64 KiB diagnostic prefixes carry the soak.
            analog_file = Path(directory) / 'analog.bin'
            quad_file = Path(directory) / 'quad.bin'
            analog_file.write_bytes(analog_data)
            quad_file.write_bytes(quad_data)
            commands[0].extend(['--serial-frame-progress', '--send-after-connect-file', str(analog_file),
                                '--send-after-connect-chunk-size', str(args.load_factor * BLOCK_SIZE),
                                '--serial-output', str(output / 'analog-received.bin')])
            commands[1].extend(['--send-file', str(quad_file),
                                '--serial-output', str(output / 'quad-received.bin')])
        else:
            commands[0].extend(['--send-after-connect-hex', analog_data.hex()])
            commands[1].extend(['--send-hex', quad_data.hex()])
        if args.quad_attention_baud:
            commands[1].extend(['--quad-attention-baud', str(args.quad_attention_baud)])
        if args.trace_data_lanes:
            commands[1].append('--trace-data-lanes')
        workers = []
        for role, command in zip(("analog", "quad"), commands):
            stdout = cleanup.enter_context((output / f"{role}.log").open("w"))
            stderr = cleanup.enter_context((output / f"{role}-stderr.log").open("w"))
            process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=stdout, stderr=stderr)
            cleanup.callback(stop_worker, process)
            workers.append((role, process))
        failures = [f"{role} exited {process.returncode}" for role, process in workers if process.wait()]
        if failures:
            raise RuntimeError(", ".join(failures))
    analog = json.loads((output / "analog.log").read_text())
    quad = json.loads((output / "quad/results.json").read_text())
    if args.binary_blocks:
        analog = full_capture(analog, output / 'analog-received.bin', 'serial_hex')
        quad = full_capture(quad, output / 'quad-received.bin', 'terminal_hex')
    summary = summarize(args, analog, quad, analog_data, quad_data)
    (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    if (args.check_x2 or args.check_x2_v34 or args.binary_blocks) and summary['verification_failure']:
        raise RuntimeError(summary['verification_failure'])


def summarize(args, analog, quad, analog_data, quad_data):
    raw_analog = bytes.fromhex(analog["serial_hex"])
    terminal = bytes(b & 127 for b in raw_analog).decode("ascii")
    received_quad = online_bytes(bytes.fromhex(quad["terminal_hex"]))
    received_analog = online_bytes(raw_analog)
    summary = {"topology": "digital Quad server / analog Courier client", "frame_ms": args.frame_ms,
               "line_frames_requested": args.line_frames,
               "line_frames": {"quad": quad["endpoint"]["media_peer"]["frames"],
                               "analog": analog["dsp_bridge"]["line"]["frames"]},
               "analog_connect": connect_result(terminal), "quad_connect": connect_result(quad["terminal"]),
               "analog_terminal": terminal, "quad_terminal": quad["terminal"],
               "quad_x2_status": quad["x2_status_inputs"],
               "negotiation_frames": [{"frame": e["frame"], "flags": e["flags"]}
                                      for e in quad.get("negotiation_trace", [])],
               "binary": bool(args.binary or args.binary_blocks),
               "binary_blocks": args.binary_blocks,
               "load_factor": args.load_factor,
               "min_receiver_seconds": args.min_receiver_seconds,
               "analog_online_baud": args.analog_online_baud,
               "quad_fixed_dte": args.quad_fixed_dte,
               "quad_hardware_flow": args.quad_hardware_flow,
               "quad_cts_pauses": quad.get('terminal_cts_pauses'),
               "quad_ring_drops": quad.get('terminal_ring_drops'),
               "quad_attention_baud": args.quad_attention_baud,
               "quad_baud_compare": quad['host_serial'].get('baud_compare'),
               "quad_rate_index": quad['x2_status_inputs'].get('a889'),
               "analog_tx_level": args.analog_tx_level,
               "expected_bytes": {"quad": len(analog_data), "analog": len(quad_data)},
               "received_bytes": {"quad": len(received_quad), "analog": len(received_analog)},
               "payload_checks": {"analog_to_quad": received_quad == analog_data,
                                  "quad_to_analog": received_analog == quad_data}}
    if args.binary_blocks:
        summary['first_difference'] = {'analog_to_quad': first_difference(analog_data, received_quad),
                                       'quad_to_analog': first_difference(quad_data, received_analog)}
        summary['quad_dte'] = dte_activity(quad, args.frame_ms)
        if all(summary['payload_checks'].values()):
            summary['receiver_window'] = receiver_window(analog, quad, args.frame_ms)
        else:
            summary['receiver_window'] = None
            # Preserve diagnostic rates up to (not through) a loss or timeout.
            # Never report this as the successful transfer's receiver_window.
            differences = summary['first_difference']
            down, up = differences['quad_to_analog'], differences['analog_to_quad']
            summary['matched_prefix_window'] = receiver_window(analog, quad, args.frame_ms,
                prefix_lengths={'downstream': len(quad_data) if down is None else down,
                                'upstream': len(analog_data) if up is None else up})
        # Large binary streams belong in the workers' raw captures, not the text summary.
        summary['analog_terminal'] = terminal[:len(terminal) - len(received_analog)]
        summary['quad_terminal'] = quad['terminal'][:len(quad['terminal_hex']) // 2 - len(received_quad)]
    summary['x2_negotiated'] = negotiation_failure(summary, quad) is None
    try:
        check_asymmetric(summary, analog, quad)
    except AssertionError as exc:
        summary.update(x2_data_verified=False, verification_failure=str(exc))
    else:
        summary.update(x2_data_verified=True, verification_failure=None)
    if args.check_x2_v34:
        summary['x2_v34_verified'] = False
        if summary['x2_negotiated']:
            # Keep rate evidence even when data stalls, but never count that as a pass.
            try:
                summary['directional_link'] = inspect_directional_link(analog, quad)
            except AssertionError as exc:
                summary['verification_failure'] = summary['verification_failure'] or str(exc)
            else:
                summary['x2_v34_verified'] = summary['x2_data_verified']
    return summary


if __name__ == "__main__":
    main()
