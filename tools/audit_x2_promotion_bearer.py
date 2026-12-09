#!/usr/bin/env python3
"""Audit fixed-offset virtual-pair PCM and decode the x2 startup tail."""
from array import array
from collections import Counter, defaultdict
import argparse
import json
from pathlib import Path
import sys
import wave

from courier_emu.rom import CourierRom
from courier_emu.sip import linear_to_ulaw, ulaw_to_linear
from courier_emu.v120 import crc16
from tools.analyze_upstream_gate import analyze as decode_native
from tools.audit_x2_receive_order import audit as audit_receive_order
from tools.compare_lapm_promotion import promotion_window
from tools.correlate_lapm_downstream import correlate
from tools.decode_imodem_startup import inspect


def _clip(value):
    return max(-32768, min(32767, int(value)))


def _linear_wave(path):
    with wave.open(str(path), 'rb') as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, 8000):
            raise ValueError(f'{path}: expected PCM16 mono at 8 kHz')
        raw = stream.readframes(stream.getnframes())
    samples = array('h', raw)
    if sys.byteorder != 'little':
        samples.byteswap()
    return samples


def _anchor_offset(source, destination, stride, *, anchor_size=2048):
    """Find one unique, nonconstant sample-aligned anchor; no re-aligning later."""
    source_count = len(source) // stride
    anchor = source_count // 2
    if anchor + anchor_size > source_count:
        raise ValueError('recording too short to contain the alignment anchor')
    needle = source[anchor * stride:(anchor + anchor_size) * stride]
    if all(needle[i:i + stride] == needle[:stride] for i in range(0, len(needle), stride)):
        raise ValueError('constant alignment anchor')
    start = 0
    found = None
    while (candidate := destination.find(needle, start)) != -1:
        start = candidate + 1
        if candidate % stride:
            continue
        if found is not None:
            raise ValueError('ambiguous sample-aligned anchor')
        found = candidate // stride
    if found is None:
        raise ValueError('no exact sample-aligned anchor')
    return found - anchor, anchor


def _compare(source, destination, stride, offset, source_start, source_end):
    dest_start, dest_end = source_start + offset, source_end + offset
    if not (0 <= source_start < source_end <= len(source) // stride
            and 0 <= dest_start < dest_end <= len(destination) // stride):
        raise ValueError('fixed comparison interval falls outside a recording')
    expected = source[source_start * stride:source_end * stride]
    observed = destination[dest_start * stride:dest_end * stride]
    mismatch_count, first = 0, None
    if expected != observed:
        if stride == 2:
            expected, observed = memoryview(expected).cast('H'), memoryview(observed).cast('H')
        for i, (a, b) in enumerate(zip(expected, observed)):
            if a != b:
                mismatch_count += 1
                if first is None:
                    first = source_start + i
    return {'source_sample_window': [source_start, source_end],
            'destination_sample_window': [dest_start, dest_end],
            'compared_samples': source_end - source_start, 'mismatches': mismatch_count,
            'first_mismatch_source_sample': first}


def _upstream_ack(result, capture, frame, nr, *, frame_samples=160):
    end = capture['capture']
    key = ('upstream_descrambler_trace' if capture.get('capture', {}).get('pc') == '9096'
           else 'upstream_gate_trace')
    recorded = result['imodem'].get(key)
    fields = ('pc', 'armed', 'done', 'rows', 'gaps', 'origin_frame', 'transitions')
    if (capture['direction'] != 'upstream' or not recorded
            or any(recorded[key] != end[key] for key in fields)):
        raise ValueError('upstream capture summary does not match the pair result')
    if nr is None:
        return None
    header = bytes((1, 1, nr << 1))  # Analog originated RR command with P=0.
    expected = header + (crc16(header) ^ 0xffff).to_bytes(2, 'little')
    staged = result['analog']['rom_link_errors']['lapm_trace']['packets']
    before, after = promotion_window(frame_samples)
    tx = [p['line_frame'] - frame for p in staged if p['kind'] == 'tx_staged'
          and frame - before <= p['line_frame'] < frame + before and p['header_hex'] == header.hex()]
    exact, malformed, later_poll = [], [], []
    for e in capture['events']:
        low, high = e['first_observed_line_frame'] - frame, e['last_observed_line_frame'] - frame
        if not (-before <= low < after):
            continue
        prefix = bytes.fromhex(e['header_hex'])
        if e['crc_valid'] and e['octets'] == len(expected) and prefix == expected:
            exact.append([low, high])
        elif not e['crc_valid'] and low < before and prefix.startswith(header):
            # Decoded prefix only: do not label an abort as reception of the ACK.
            matching = next((i for i, (a, b) in enumerate(zip(prefix, expected)) if a != b),
                            min(len(prefix), len(expected)))
            malformed.append({'relative_frame_range': [low, high], 'kind': e['kind'],
                              'observed_prefix_hex': prefix.hex(), 'matching_prefix_octets': matching,
                              'closed_gate_groups': e['closed_gate_groups']})
        elif e['crc_valid']:
            d = e['decoded']
            if e['octets'] == 5 and d['type'] == 'RR' and d['address'] == 3 and d.get('nr') == nr and d.get('pf') == 1:
                later_poll.append([low, high])
    return {'nr': nr, 'expected_rr_p0_with_fcs_hex': expected.hex(),
            'analog_staged_relative_frames': tx, 'valid_exact_native_rr_p0_ranges': exact,
            'malformed_prefix_observations': malformed, 'valid_peer_rr_p1_same_nr_ranges': later_poll,
            'capture_gaps': end['gaps']}


def audit_transport(folder, bridge, frame, *, frame_samples=160):
    if (not bridge['line']['digital'] or bridge['line']['frame_samples'] != frame_samples
            or bridge['line']['sample_rate'] != 8000):
        raise ValueError('expected a virtual 8 kHz digital pair on the trace line grid')
    start, end = frame * frame_samples - 4000, frame * frame_samples + 52000
    down_gain = 10 ** (bridge['ulaw_to_analog_db'] / 20)
    up_gain = 10 ** (bridge['analog_to_ulaw_db'] / 20)
    imodem_tx = (folder / 'imodem-tx.g711').read_bytes()
    imodem_rx = (folder / 'imodem-rx.g711').read_bytes()
    down_lut = [_clip(ulaw_to_linear(code) * down_gain) for code in range(256)]
    down_source = array('h', (down_lut[code] for code in imodem_tx)).tobytes()
    down_dest = _linear_wave(folder / 'analog-rx.wav').tobytes()
    up_source = bytes(linear_to_ulaw(_clip(sample * up_gain))
                      for sample in _linear_wave(folder / 'analog-tx.wav'))
    down_offset, down_anchor = _anchor_offset(down_source, down_dest, 2)
    up_offset, up_anchor = _anchor_offset(up_source, imodem_rx, 1)
    down = _compare(down_source, down_dest, 2, down_offset, start - down_offset, end - down_offset)
    up = _compare(up_source, imodem_rx, 1, up_offset, start, end)
    down.update(anchor_source_sample=down_anchor, fixed_destination_offset_samples=down_offset)
    up.update(anchor_source_sample=up_anchor, fixed_destination_offset_samples=up_offset)
    return {'line_sample_window': [start, end], 'downstream': down, 'upstream': up}


def resume_sequence(gap, receive_order=None):
    if receive_order is None:
        return (gap['after'].get('ns') if gap else None), 'crc_arrival_gap_end_unverified'
    advance = receive_order['longest_receive_advance_gap']
    if (not advance or advance['seconds_between_confirmed_advances'] < .5 or advance['uncertain_in_gap']
            or advance['after']['ns'] != ((advance['before']['ns'] + 1) & 127)):
        return None, 'no_qualified_receive_advance_gap'
    return advance['after']['ns'], 'verified_vr_advance'


def audit(folder, *, startup_after=1280, native_source=None, upstream_capture=None, order_rom=None):
    result = json.loads((folder / 'result.json').read_text())
    trace = correlate(result, native_source=native_source)
    frame = trace['rate_request_line_frame']
    samples = trace['line_frame_samples']
    before, after = promotion_window(samples)
    transport = audit_transport(folder, result['bridge'], frame, frame_samples=samples)
    imodem_tx = (folder / 'imodem-tx.g711').read_bytes()
    # This explicit bounded interval must still use the startup constellation;
    # inspect() rejects unsupported groups instead of skipping them.
    near = frame * samples - transport['downstream']['fixed_destination_offset_samples']
    decoded = inspect(imodem_tx, start_sample=near - 12000, end_sample=near + startup_after)
    by_hash = defaultdict(list)
    for row in trace['analog_pre_gate_i_frames']:
        by_hash[row['frame_sha256']].append(row)
    gap = trace['analog_rx_gap']
    receive_order = audit_receive_order(result, order_rom) if order_rom is not None else None
    resumed, sequence_basis = resume_sequence(gap, receive_order)
    cpu_exact = defaultdict(list)
    cpu = result['analog']['rom_link_errors']['lapm_trace']['packets']
    for p in cpu:
        if (p['kind'] == 'rx_crc_gate' and p.get('firmware_crc_valid')
                and p.get('ring_crc_matches_firmware') and p.get('frame_sha256')
                and frame - before <= p['line_frame'] < frame + after):
            cpu_exact[p['frame_sha256']].append(p['line_frame'] - frame)
    native_by_hash = defaultdict(list)
    if native_source is not None:
        for e in native_source['events']:
            if (e['crc_valid'] and e['decoded']['type'] == 'I'
                    and e['first_observed_line_frame'] < frame + before
                    and e['last_observed_line_frame'] >= frame - before):
                native_by_hash[e['frame_sha256']].append([
                    e['first_observed_line_frame'] - frame, e['last_observed_line_frame'] - frame])
    selected = []
    for event in decoded['events']:
        if not event['crc_valid'] or event['decoded']['type'] != 'I':
            continue
        digest = event['frame_sha256']
        # Include native-source/PCM witnesses by hash even when the analog
        # pre-gate observation is missing and this is not the resumed N(S).
        in_source_window = event['end_group_sample'] >= near - 4000
        matches_resume = resumed == event['decoded']['ns'] and in_source_window
        native_near_request = digest in native_by_hash and in_source_window
        if digest not in by_hash and not (matches_resume or native_near_request):
            continue
        selected.append({k: event[k] for k in ('decoded', 'frame_sha256', 'first_group_sample', 'end_group_sample')}
                        | {'native_source_exact_relative_frame_ranges': (
                               native_by_hash[digest] if native_source is not None else None),
                           'analog_pre_gate_hash_observed': digest in by_hash,
                           'analog_pre_gate_exact_matches': by_hash.get(digest, []),
                           'analog_cpu_exact_relative_frames': cpu_exact[digest],
                           'matches_resuming_ns': matches_resume})
    occurrences = Counter(item['frame_sha256'] for item in selected)
    for item in selected:
        item['identical_hash_selected_wire_observations'] = occurrences[item['frame_sha256']]
    return {'rate_request_line_frame': frame, 'line_frame_samples': samples, **transport,
            'traffic_verified': trace['traffic_verified'], 'diagnostics_verified': trace['diagnostics_verified'],
            'analog_rx_gap': gap,
            'analog_receive_order': receive_order,
            'resuming_sequence_basis': sequence_basis,
            'startup_decode_source_window': [decoded['first_sample'], decoded['end_sample']],
            'analog_pre_request_snapshots': trace['analog_pre_request_snapshots'],
            'analog_pre_gate_capture_runs': trace['analog_pre_gate_capture_runs'],
            'analog_pre_gate_unverified_snapshots': trace['analog_pre_gate_unverified_snapshots'],
            'analog_pre_gate_unsupported_rows': trace['analog_pre_gate_unsupported_rows'],
            'startup_wire_i_frames': selected,
            'upstream_ack_evidence': (_upstream_ack(result, upstream_capture, frame, resumed, frame_samples=samples)
                                      if upstream_capture is not None else None),
            'interpretation': 'Exact fixed-offset comparisons between archived line recordings only; '
                              'not verification of later delivery inside either DSP. Frame hashes '
                              'include FCS; matching the resumption sequence alone does not match payload.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path, help='pair output directory containing result and PCM')
    parser.add_argument('--startup-after', type=int, default=1280,
                        help='startup decode stop, samples relative to the request frame in source audio')
    parser.add_argument('--order-rom', type=Path,
                        help='verify the original 403 LAPM V(R) writer and distinguish arrival from receive progress')
    capture = parser.add_mutually_exclusive_group()
    capture.add_argument('--native-source', action='store_true',
                         help='match imodem-downstream-source.jsonl by full hash')
    capture.add_argument('--upstream-gate', action='store_true',
                         help='check imodem-upstream-gate.jsonl for the staged RR acknowledging the restart sequence')
    args = parser.parse_args()
    try:
        source = None
        if args.native_source or args.upstream_gate:
            name = 'imodem-downstream-source.jsonl' if args.native_source else 'imodem-upstream-gate.jsonl'
            with (args.folder / name).open() as stream:
                source = decode_native(json.loads(line) for line in stream)
        report = audit(args.folder, startup_after=args.startup_after,
                       native_source=source if args.native_source else None,
                       upstream_capture=source if args.upstream_gate else None,
                       order_rom=CourierRom.load(args.order_rom) if args.order_rom else None)
    except (OSError, KeyError, ValueError, wave.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
