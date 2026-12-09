#!/usr/bin/env python3
"""Correlate downstream LAPM by full-frame hash across saved observation points."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from tools.analyze_rate_trace import analyze as decode_analog
from tools.analyze_upstream_gate import analyze as decode_native
from tools.compare_lapm_promotion import compare_window, promotion_window


def _rx_frames(trace, start, end):
    return [p for p in trace['packets'] if start <= p['line_frame'] < end
            and p['kind'] == 'rx_crc_gate' and p.get('decoded', {}).get('type') == 'I'
            and p.get('firmware_crc_valid') and p.get('ring_crc_matches_firmware')
            and p.get('frame_sha256')]


def _cpu_packet(event, anchor):
    return {'relative_line_frame': event['line_frame'] - anchor, 'decoded': event['decoded'],
            'frame_sha256': event['frame_sha256']}


def _gate_writes(writes, first, last, anchor_instruction):
    before = next((w for w in reversed(writes) if w['instruction'] < first), None)
    during = [w for w in writes if first <= w['instruction'] <= last]

    def describe(write):
        return {'instruction': write['instruction'],
                'relative_to_request_dsp_instruction': write['instruction'] - anchor_instruction,
                'pc_observed': write['pc'], 'word': write['value'],
                'receive_enabled': bool(write['value'] & 8)}

    return {'prior_retained_write': describe(before) if before is not None else None,
            'retained_writes_during_frame': [describe(w) for w in during]}


def _recovery_landmarks(trace, anchor, after):
    # The I-modem is the answering endpoint in this pair: address 3 is a
    # peer command on receive, and its response uses the same address.
    def poll(event):
        h = event.get('decoded', {})
        return (anchor <= event['line_frame'] < anchor + after and h.get('type') == 'RR'
                and h.get('address') == 3 and h.get('pf') == 1)

    packets = iter(trace['packets'])
    first = next((p for p in packets if p['kind'] == 'rx_crc_gate' and poll(p)
                  and p.get('firmware_crc_valid') and p.get('ring_crc_matches_firmware')), None)
    if first is None:
        return None
    reply = next((p for p in packets if p['kind'] == 'tx_staged' and poll(p)), None)
    counts = trace['counts']
    state_complete = counts.get('state_change', 0) == len(trace['states'])
    state_complete = state_complete and not counts.get('unexpected_ds_writes_excluded', 0)

    def describe(state):
        return {'relative_line_frame': state['line_frame'] - anchor,
                'offset': state['offset'], 'old': state['old'], 'new': state['value'],
                'pc_observed': state['pc_observed']}

    writes = None
    if state_complete and reply is not None and first.get('cpu_retired') is not None and reply.get('cpu_retired') is not None:
        writes = [describe(p) for p in trace['states'] if p['offset'] in (0xe57f, 0xe5aa)
                  and p.get('cpu_retired') is not None
                  and first['cpu_retired'] < p['cpu_retired'] < reply['cpu_retired']]
    entry = next((p for p in trace['states'] if state_complete and p['offset'] == 0xe5a5
                  and p['old'] == 3 and p['value'] == 4
                  and first['line_frame'] <= p['line_frame'] < anchor + after), None)
    return {'first_peer_rr_poll_relative_frame': first['line_frame'] - anchor,
            'first_peer_rr_poll_nr': first['decoded']['nr'],
            'next_rr_reply_relative_frame': reply['line_frame'] - anchor if reply else None,
            'ack_and_retry_timer_writes_between_observations': writes,
            'local_recovery_entry': describe(entry) if entry else None}


def correlate(result, *, native_source=None):
    comparison = compare_window(result)
    anchor = comparison['rate_request_line_frame']
    samples = comparison['line_frame_samples']
    before, after = promotion_window(samples)
    analog = result['analog']
    rom = analog['rom_link_errors']
    rate = rom['rate_trace']
    if rate.get('bit_source', 'rx') != 'rx':
        raise ValueError('downstream correlation requires the analog receive profile')
    request, = rate['events']
    if not request.get('capture_complete'):
        raise ValueError('incomplete analog rate bit capture')
    anchor_instruction = request['snapshots'][0]['dsp']['instructions']
    decoded, = decode_analog(rate)
    rx = _rx_frames(rom['lapm_trace'], anchor - before, anchor + after)
    cpu_by_hash = defaultdict(list)
    for p in rx:
        cpu_by_hash[p['frame_sha256']].append(_cpu_packet(p, anchor))
    writes = [w for w in analog.get('dsp_bridge', {}).get('dsp_writes', []) if w['address'] == 0x6f]
    if any(b['instruction'] < a['instruction'] for a, b in zip(writes, writes[1:])):
        raise ValueError('analog gate-write counter rewind')
    source_by_hash = defaultdict(list)
    if native_source is not None:
        if native_source['direction'] != 'downstream':
            raise ValueError('expected an I-modem downstream native source capture')
        recorded = result['imodem'].get('downstream_source_trace')
        end = native_source['capture']
        fields = ('pc', 'armed', 'done', 'rows', 'gaps', 'origin_frame', 'transitions')
        if not recorded or any(recorded[key] != end[key] for key in fields):
            raise ValueError('native capture summary does not match the pair result')
        for event in native_source['events']:
            if (event['crc_valid'] and event['decoded']['type'] == 'I'
                    and event['first_observed_line_frame'] < anchor + before
                    and event['last_observed_line_frame'] >= anchor - before):
                source_by_hash[event['frame_sha256']].append({
                    'first_relative_line_frame': event['first_observed_line_frame'] - anchor,
                    'last_relative_line_frame': event['last_observed_line_frame'] - anchor,
                    'first_instruction': event['first_instruction'],
                    'last_instruction': event['last_instruction']})
    rows = []
    for run in decoded['decoded_runs']:
        for event in run['events']:
            if not event['crc_valid'] or event['decoded']['type'] != 'I':
                continue
            digest = event['frame_sha256']
            first, last = event['first_group_instruction'], event['last_group_instruction']
            rows.append({'decoded': event['decoded'], 'frame_sha256': digest,
                         'analog_first_group_instruction': first, 'analog_last_group_instruction': last,
                         'analog_gate_writes': _gate_writes(writes, first, last, anchor_instruction),
                         'analog_closing_flag_first_group_instruction': event['closing_flag_first_group_instruction'],
                         'analog_closing_flag_gate_writes': _gate_writes(
                             writes, event['closing_flag_first_group_instruction'], last, anchor_instruction),
                         'native_source_hash_matches': (source_by_hash[digest] if native_source is not None else None),
                         'analog_cpu_hash_matches': cpu_by_hash[digest]})
    digest_counts = Counter(row['frame_sha256'] for row in rows)
    for row in rows:
        row['identical_hash_analog_pre_gate_observations'] = digest_counts[row['frame_sha256']]
    return {'rate_request_line_frame': anchor,
            'line_frame_samples': samples,
            'source_relative_window': [-before, before] if native_source is not None else None,
            'cpu_relative_window': [-before, after],
            'analog_pre_gate_capture_runs': decoded['capture_runs'],
            'analog_pre_request_snapshots': len(request.get('pre_request_bit_snapshots', [])),
            'analog_pre_gate_unverified_snapshots': decoded['unverified_snapshots'],
            'analog_pre_gate_unsupported_rows': decoded['unsupported_rows'],
            'source_capture_gaps': native_source['capture']['gaps'] if native_source is not None else None,
            'traffic_verified': result.get('traffic_verified'),
            'diagnostics_verified': result.get('diagnostics_verified'),
            'analog_rx_gap': comparison['endpoints']['analog'][
                'longest_completed_i_gaps_at_least_half_second']['rx'],
            'analog_pre_gate_i_frames': rows,
            'imodem_recovery_landmarks': _recovery_landmarks(result['imodem']['lapm_trace'], anchor, after),
            'interpretation':  'Exact hashes include FCS. Multiple matches stay ambiguous. Absence is '
                              'bounded to the retained observations, not proof of loss outside them. '
                              'Gate writes are retained DSP observations, not a per-bit gate trace. '
                              'Native HDLC source is not proof of emitted PCM.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result', type=Path)
    parser.add_argument('--native-source', type=Path,
                        help='imodem-downstream-source.jsonl from the same virtual call')
    args = parser.parse_args()
    try:
        source = None
        if args.native_source:
            with args.native_source.open() as stream:
                source = decode_native(json.loads(line) for line in stream)
        report = correlate(json.loads(args.result.read_text()), native_source=source)
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
