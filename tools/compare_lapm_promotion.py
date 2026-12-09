#!/usr/bin/env python3
"""Compare saved two-sided LAPM traces around the analog x2 rate request."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

from tools.analyze_lapm_trace import analyze


def _check_window(trace, start, end):
    origin = trace['origin_line_frame']
    if not origin <= start < end <= origin + trace['window_line_frames']:
        raise ValueError('promotion window falls outside the configured LAPM trace')
    packets = trace['packets']
    counts = Counter(p['kind'] for p in packets)
    missing = [trace['counts'].get(kind, 0) - counts[kind] for kind in ('rx_crc_gate', 'tx_staged')]
    if any(missing):
        # The observer keeps an append-only prefix at its cap. Only accept
        # truncation when all omissions are accounted for by that cap and
        # the retained prefix is observed strictly past the analysis window.
        if (min(missing) < 0 or len(packets) != trace.get('packet_limit')
                or sum(missing) != trace['counts'].get('packets_dropped_at_limit')
                or not packets or packets[-1]['line_frame'] < end):
            raise ValueError('LAPM packet capture was truncated')
    # A configured capture horizon does not prove the run actually reached it.
    if not packets or packets[-1]['line_frame'] < end - 1:
        raise ValueError('promotion window extends past the last LAPM observation')


def _header(packet, anchor):
    return {'relative_line_frame': packet['line_frame'] - anchor,
            'header_hex': packet['header_hex'],
            **{k: packet[k] for k in ('type', 'address', 'ns', 'nr', 'pf', 'tx_payload_ring')
               if k in packet}}


def _inside_staged_gap(trace, gap):
    # CPU counters are local to this endpoint. If an observation ties a gap
    # endpoint on both counters, do not assign it an order.
    def position(packet):
        return packet['line_frame'], packet['cpu_instructions']

    low, high = position(gap['before']), position(gap['after'])
    return [packet for packet in trace['packets'] if low < position(packet) < high]


def _payload_ring_samples(packets, anchor):
    samples = [(p['line_frame'] - anchor, p['tx_payload_ring']['queued_bytes'])
               for p in packets if 'tx_payload_ring' in p]
    if not samples:
        return None  # Old captures did not record these pointers.
    valid = [(frame, count) for frame, count in samples if count is not None]
    return {'captured': len(samples), 'missing': len(packets) - len(samples),
            'invalid_pointers': len(samples) - len(valid),
            'distinct_valid_line_frames': len({frame for frame, _ in valid}),
            'empty': sum(count == 0 for _, count in valid),
            'nonempty': sum(count > 0 for _, count in valid),
            'max_queued_bytes': max((count for _, count in valid), default=None),
            'first_valid_relative_line_frame': valid[0][0] if valid else None,
            'last_valid_relative_line_frame': valid[-1][0] if valid else None}


def _imodem_submissions(transcript, gap):
    if transcript is None:
        return None
    submissions = [event for event in transcript if event['direction'] == 'sent_data']
    if any(b['instructions'] < a['instructions'] for a, b in zip(submissions, submissions[1:])):
        raise ValueError('I-modem DTE submission counter rewind')
    low = gap['before']['cpu_instructions']
    high = gap['after']['cpu_instructions']

    def describe(event):
        if event is None:
            return None
        match = re.match(r'~CEMU:A:([0-9a-f]{8}):', event['text'])
        return {'cpu_instructions': event['instructions'],
                'sequence': int(match[1], 16) if match else None}

    return {'last_before': describe(next((e for e in reversed(submissions) if e['instructions'] < low), None)),
            'strictly_between': sum(low < e['instructions'] < high for e in submissions),
            'tied_to_endpoint': sum(e['instructions'] in (low, high) for e in submissions),
            'first_after': describe(next((e for e in submissions if e['instructions'] > high), None))}


def _acks_during_staged_gap(packets, restart_ns, anchor):
    """Count CRC-qualified headers with N(R) equal to the resuming N(S)."""
    if restart_ns is None:
        return []
    groups = {}
    for packet in packets:
        if not (packet['kind'] == 'rx_crc_gate' and packet.get('firmware_crc_valid')
                and packet.get('ring_crc_matches_firmware')):
            continue
        d = packet['decoded']
        if d.get('nr') != restart_ns:
            continue
        key = d['type'], d.get('address'), d.get('pf')
        row = groups.setdefault(key, {'type': key[0], 'address': key[1], 'pf': key[2],
                                      'nr': restart_ns, 'count': 0,
                                      'first_relative_line_frame': packet['line_frame'] - anchor})
        row['count'] += 1
        row['last_relative_line_frame'] = packet['line_frame'] - anchor
    return list(groups.values())


def promotion_window(samples):
    """Frame counts covering the historical -0.5 to +6.5 s audit window."""
    if samples <= 0:
        raise ValueError('line frame size must be positive')
    return (4000 + samples - 1) // samples, (52000 + samples - 1) // samples


def compare_window(result, *, before=None, after=None):
    analog = result['analog']['rom_link_errors']
    rate = analog['rate_trace']
    events = [e for e in rate['events'] if e['tag'] == 0x54]
    if not rate['signature_verified'] or rate['counts'].get('rate_request') != 1 or len(events) != 1:
        raise ValueError('expected exactly one signature-verified analog rate request')
    anchor = events[0]['line_frame']
    traces = {'analog': analog['lapm_trace'], 'imodem': result['imodem']['lapm_trace']}
    samples = traces['analog']['line_frame_samples']
    if samples <= 0 or traces['imodem']['line_frame_samples'] != samples:
        raise ValueError('LAPM trace line-frame sizes must match')
    default_before, default_after = promotion_window(samples)
    before = default_before if before is None else before
    after = default_after if after is None else after
    if before < 1 or after < 1:
        raise ValueError('before and after must be positive line-frame counts')
    start, end = anchor - before, anchor + after
    endpoints = {}
    for side, trace in traces.items():
        _check_window(trace, start, end)
        report = analyze(trace, start_line_frame=start, end_line_frame=end)
        gaps = {}
        for direction in ('tx_staged', 'rx'):
            gap = max((g for g in report['i_frame_gaps_at_least_half_second']
                       if g['direction'] == direction), key=lambda g: g['gap_seconds'], default=None)
            if gap is None:
                gaps[direction] = None
                continue
            gaps[direction] = {'seconds': round(gap['gap_seconds'], 6),
                               'before': _header(gap['before'], anchor),
                               'after': _header(gap['after'], anchor)}
            if direction == 'tx_staged':
                packets = _inside_staged_gap(trace, gap)
                gaps[direction]['rx_nr_matching_resuming_ns'] = _acks_during_staged_gap(
                    packets, gap['after'].get('ns'), anchor)
                gaps[direction]['tx_payload_ring_samples'] = _payload_ring_samples(packets, anchor)
                if side == 'imodem':
                    gaps[direction]['host_dte_submissions'] = _imodem_submissions(
                        result.get('imodem_serial_session'), gap)
        endpoints[side] = {'longest_completed_i_gaps_at_least_half_second': gaps,
                           'excluded_rx': report['excluded_rx'],
                           'pf_controls': [{'direction': p['direction'], **_header(p, anchor)}
                                           for p in report['control_frames'] if p.get('pf')]}
    return {'rate_request_line_frame': anchor, 'relative_window': [-before, after],
            'line_frame_samples': samples, 'traffic_verified': result.get('traffic_verified'),
            'diagnostics_verified': result.get('diagnostics_verified'),
            'no_data_compression_requested': result.get('no_data_compression_requested'),
            'endpoints': endpoints,
            'interpretation': 'Completed gaps only. TX is CPU staging, not wire transmission. '
                              'RX requires firmware and independent ring CRC. An N(R) match does '
                              'not establish that firmware advanced its transmit window. Ring '
                              'samples describe packet-hook observations, not continuous occupancy. '
                              'Host submissions are not proof of UART delivery or guest consumption.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results', nargs='+', type=Path)
    parser.add_argument('--before', type=int, help='line frames before request (default: cover 0.5 s)')
    parser.add_argument('--after', type=int, help='line frames after request (default: cover 6.5 s)')
    args = parser.parse_args()
    reports = []
    for path in args.results:
        try:
            report = compare_window(json.loads(path.read_text()), before=args.before, after=args.after)
        except (OSError, KeyError, ValueError) as exc:
            parser.error(f'{path}: {exc}')
        reports.append({'result': str(path), **report})
    print(json.dumps(reports, indent=2))


if __name__ == '__main__':
    main()
