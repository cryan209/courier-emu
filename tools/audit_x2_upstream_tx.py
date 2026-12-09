#!/usr/bin/env python3
"""Compare the analog TX formatter or bit ring with the I-modem pre-gate ACK trace."""
import argparse
from bisect import bisect_right
from collections import defaultdict
import json
from pathlib import Path

from tools.analyze_rate_trace import analyze as decode_analog
from tools.analyze_upstream_gate import analyze as decode_native
from tools.audit_x2_promotion_bearer import _upstream_ack, audit_transport
from tools.compare_lapm_promotion import compare_window


def raw_continuation(tx, rx, tx_start, rx_start, tx_stop):
    """Compare scrambled bits from an exact preceding frame, without re-aligning."""
    width = min(tx_stop - tx_start, len(tx) - tx_start, len(rx) - rx_start)
    changes = [i for i, (a, b) in enumerate(zip(tx[tx_start:tx_start + width],
                                               rx[rx_start:rx_start + width])) if a != b]
    return dict(compared_bits=width, first_mismatch_from_anchor=changes[0] if changes else None,
                mismatches=len(changes))


def raw_mismatch_location(comparison, upstream_capture, anchor, request_frame):
    first = comparison['first_mismatch_from_anchor']
    if first is None or 'raw_group_ranges' not in upstream_capture:
        return {}
    groups = upstream_capture['raw_group_ranges'][anchor['run']]
    index = bisect_right(groups, anchor['start_bit'] + first, key=lambda entry: entry[0]) - 1
    _, frame, gate, instruction, width = groups[index]
    previous_width = groups[index - 1][4] if index else None
    return dict(first_mismatch_imodem_observed_relative_frame=frame - request_frame,
                first_mismatch_imodem_gate_open=gate, first_mismatch_imodem_instruction=instruction,
                first_mismatch_imodem_group_width=width, previous_imodem_group_width=previous_width)


def audit(result, upstream_capture):
    comparison = compare_window(result)
    frame = comparison['rate_request_line_frame']
    gap = comparison['endpoints']['analog']['longest_completed_i_gaps_at_least_half_second']['rx']
    nr = gap['after'].get('ns') if gap else None
    if nr is None:
        raise ValueError('no completed analog I-frame gap with a resumption sequence')
    receive = _upstream_ack(result, upstream_capture, frame, nr)
    expected = receive['expected_rr_p0_with_fcs_hex']
    rate = result['analog']['rom_link_errors']['rate_trace']
    source_kind = rate.get('bit_source')
    source_key = {'tx': 'analog_tx_formatter', 'tx_queue': 'analog_tx_queue',
                  'tx_dequeue': 'analog_tx_dequeue'}.get(source_kind)
    if source_key is None:
        raise ValueError('expected a 403 TX formatter or modulator ring rate capture')
    request, = rate['events']
    if not request.get('capture_complete'):
        raise ValueError('incomplete analog TX rate capture')
    origin = request['snapshots'][0]['dsp']['instructions']
    raw = upstream_capture.get('raw_runs') if source_kind != 'tx' else None
    report, = decode_analog(rate, include_raw_runs=True) if raw else decode_analog(rate)
    native_hashes = defaultdict(list)
    native_frames = defaultdict(list)
    malformed = []
    for e in upstream_capture.get('events', []):
        low = e['first_observed_line_frame'] - frame
        high = e['last_observed_line_frame'] - frame
        if e['crc_valid'] and low < 25 and high >= -25:
            native_hashes[e['frame_sha256']].append([low, high])
            native_frames[e['frame_sha256']].append(e)
        elif not e['crc_valid'] and 0 <= low < 25:
            malformed.append({'relative_frame_range': [low, high], 'kind': e['kind'],
                              'header_hex': e['header_hex'], 'closed_gate_groups': e['closed_gate_groups']})
    receive['malformed_near_request'] = malformed
    receive['observed_gate_transitions_near_request'] = [
        {'relative_frame': entry['frame'] - frame, 'open': entry['open']}
        for entry in upstream_capture.get('capture', {}).get('transitions', [])
        if -25 <= entry['frame'] - frame < 25]
    source, passing, continuations, alternate = [], [], [], []
    frames = 0
    last_raw_anchor = None
    for run in report['decoded_runs']:
        anchor = None
        for e in run['events']:
            frames += bool(e['crc_valid'])
            row = {'crc_valid': e['crc_valid'], 'kind': e['kind'],
                   'header_hex': e['complete_hex'][:16], 'frame_sha256': e['frame_sha256'],
                   'first_relative_instruction': e['first_group_instruction'] - origin,
                   'last_relative_instruction': e['last_group_instruction'] - origin}
            complete = e['complete_hex']
            same_rr = e['crc_valid'] and complete == expected
            if same_rr or (not e['crc_valid'] and complete.startswith(expected[:6])):
                source.append(row)
            alternate_witness = None
            if (e['crc_valid'] and not same_rr and len(complete) == 10 and complete.startswith('0101')
                    and not (int(complete[4:6], 16) & 1) and not native_hashes[e['frame_sha256']]
                    and any(p['header_hex'].startswith(complete[:6]) for p in malformed)):
                witness = _upstream_ack(result, upstream_capture, frame, int(complete[4:6], 16) >> 1)
                if witness['analog_staged_relative_frames'] and witness['malformed_prefix_observations']:
                    alternate_witness = dict(source=row, **witness)
                    alternate.append(alternate_witness)
            if same_rr or alternate_witness:
                if raw and anchor:
                    matches = native_frames[anchor['frame_sha256']]
                    if len(matches) == 1:
                        p = matches[0]
                        # Ring decoding discarded 23 bits of initial scrambler history.
                        comparison_bits = dict(
                            anchor_header_hex=anchor['complete_hex'][:16],
                            anchor_relative_frame=p['first_observed_line_frame'] - frame,
                            expected_rr_start_from_anchor=e['start_bit'] - anchor['start_bit'],
                            **raw_continuation(run['raw_bits'], raw[p['run']],
                                               anchor['start_bit'] + 23, p['start_bit'], e['end_bit'] + 23))
                        comparison_bits.update(raw_mismatch_location(comparison_bits, upstream_capture, p, frame))
                        if alternate_witness:
                            alternate_witness['raw_continuation'] = comparison_bits
                        else:
                            continuations.append(comparison_bits)
            if e['crc_valid'] and native_hashes[e['frame_sha256']]:
                anchor = e
                passing.append(dict(row, imodem_pre_gate_ranges=native_hashes[e['frame_sha256']]))
                matches = native_frames[e['frame_sha256']]
                if raw and len(matches) == 1:
                    last_raw_anchor = run, e, matches[0]
    tail = None
    if last_raw_anchor:
        run, tx, rx = last_raw_anchor
        start = tx['start_bit'] + 23
        tail = dict(anchor_header_hex=tx['complete_hex'][:16],
                    anchor_relative_frame=rx['first_observed_line_frame'] - frame,
                    anchor_frame_bits=tx['end_bit'] - tx['start_bit'],
                    **raw_continuation(run['raw_bits'], raw[rx['run']], start, rx['start_bit'], start + 512))
        tail.update(raw_mismatch_location(tail, upstream_capture, rx, frame))
        groups = upstream_capture.get('raw_group_ranges', [])[rx['run']] if 'raw_group_ranges' in upstream_capture else []
        for previous, group in zip(groups, groups[1:]):
            bit, observed_frame, gate, instruction, width = group
            offset = bit - rx['start_bit']
            if previous[4] != 8 or width != 2 or not (0 < offset < tail['compared_bits']):
                continue
            if not -2 <= observed_frame - frame < 10:
                continue
            tail['first_two_bit_group'] = dict(
                imodem_instruction=instruction, imodem_gate_open=gate,
                relative_line_frame=observed_frame - frame, previous_imodem_instruction=previous[3],
                offset_from_anchor=offset, regular_prefix_matches=(
                    tail['first_mismatch_from_anchor'] is None or tail['first_mismatch_from_anchor'] >= offset),
                analog_continuation=''.join(map(str, run['raw_bits'][start+offset:start+offset+16])))
            break
    return {'rate_request_line_frame': frame, 'traffic_verified': comparison['traffic_verified'],
            'diagnostics_verified': comparison['diagnostics_verified'], 'analog_rx_gap': gap,
            source_key: {'crc_valid_frames_all_types': frames,
                         'descrambler_tap': report.get('descrambler_tap'),
                         'capture_runs': report['capture_runs'],
                         'unverified_snapshots': report['unverified_snapshots'],
                         'unsupported_rows': report['unsupported_rows'],
                         'cursor_breaks': report.get('cursor_breaks', 0),
                         'pre_request_snapshots': len(request.get('pre_request_bit_snapshots', [])),
                         'expected_rr_observations': source,
                         'exact_neighbor_hash_matches': passing,
                         'raw_continuation_to_expected_rr': continuations,
                         'other_staged_rr_with_malformed_rx_prefix': alternate,
                         'raw_tail_from_last_exact_neighbor': tail,
                         'decoded_group_instruction_spans': [
                             [r['first_instruction'] - origin, r['last_instruction'] - origin]
                             for r in report['decoded_runs']]},
            'imodem_pre_gate': receive,
            'interpretation': 'The analog observation precedes modulation, and the I-modem '
                              'pre-gate input follows demapping. A CRC-valid TX frame does not '
                              'prove emitted PCM. Matching prefixes on malformed frames do not '
                              'count as successful delivery. Absence is bounded to these captures.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--descrambler', action='store_true', help='use paired pre/post-descrambler capture')
    parser.add_argument('--transport', action='store_true', help='also compare fixed-offset PCM in both directions')
    args = parser.parse_args()
    try:
        result = json.loads((args.folder / 'result.json').read_text())
        name = 'imodem-upstream-descrambler.jsonl' if args.descrambler else 'imodem-upstream-gate.jsonl'
        with (args.folder / name).open() as stream:
            report = audit(result, decode_native((json.loads(line) for line in stream),
                                                include_raw_runs=args.descrambler))
        if args.transport:
            report['recorded_transport'] = audit_transport(args.folder, result['bridge'],
                                                           report['rate_request_line_frame'])
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
