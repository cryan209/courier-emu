#!/usr/bin/env python3
"""Bound the downstream x2 startup tail using a CRC-locked, fixed sample phase."""
import argparse
from bisect import bisect_right
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import wave

from courier_emu.rom_lapm_trace import decode_header
from tools.analyze_rate_trace import analyze
from tools.audit_x2_promotion_bearer import audit_transport
from tools.decode_imodem_startup import TABLE, inspect
from tools.decode_server_training_e import decode, descramble
from tools.imodem_receive_boundary import hdlc_events

DIGIT = {v & 0x7f: i for i, v in enumerate(TABLE)}


def scan(data, start, seed_end, stop):
    """Lock on old-mode frames, then walk once to the first impossible group."""
    if not 0 <= start < seed_end < stop <= len(data):
        raise ValueError('invalid seed or scan interval')
    seed = inspect(data, start_sample=start, end_sample=seed_end)
    first = seed['first_sample']
    for sample in range(seed['end_sample'], stop - 5, 6):
        group = data[sample:sample+6]
        digits = [DIGIT.get(v & 0x7f) for v in group]
        if None in digits:
            reason = 'amplitude_outside_startup_table'
        elif sum(v * 9**i for i, v in enumerate(digits)) >= 1 << 19:
            reason = 'amplitude_word_overflow'
        else:
            continue
        break
    else:
        raise ValueError('no impossible startup group within scan limit')
    bits, _, _, _ = decode(data[first:sample], TABLE, 5)
    return first, sample, reason, descramble(bits)


def common_suffix(streams):
    """Compare backward from the independently located impossible group in each call."""
    if len(streams) < 2:
        raise ValueError('need separately anchored calls')
    for length, column in enumerate(zip(*(reversed(s) for s in streams))):
        if len(set(column)) != 1:
            return length
    raise ValueError('left edge of shared suffix is outside capture')


def receiver_witness(bits, events, capture, marker, writes, request_instruction):
    if capture is None:
        return {'verdict': 'no_continuous_analog_rx_capture'}
    source, received = defaultdict(list), defaultdict(list)
    for rows, by_packet in ((events, source), (capture['events'], received)):
        for e in rows:
            if e['crc_valid']:
                by_packet[e['complete_hex']].append(e['end_bit'])
    anchors = [(ends[0], received[packet][0] - ends[0]) for packet, ends in source.items()
               if len(ends) == len(received[packet]) == 1 and ends[0] <= marker]
    if len(anchors) < 2 or len({offset for _, offset in anchors}) != 1:
        return {'verdict': 'no_unique_fixed_bit_offset', 'exact_frame_anchors': len(anchors)}
    anchor, offset = min(anchors)
    rx = capture['raw_bits']
    stop = min(len(bits), len(rx)-offset)
    fields = dict(exact_frame_anchors=len(anchors), fixed_source_to_rx_bit_offset=offset,
                  captured_bits_at_or_after_marker=max(0, stop-marker))
    prefix = bits[marker:marker+144]
    if stop < marker + len(prefix) or len(prefix) != 144:
        return dict(fields, verdict='rx_capture_ends_before_full_marker')
    mismatch = next((i for i in range(anchor, stop) if bits[i] != rx[i+offset]), None)
    group_starts, instructions = zip(*capture['raw_groups'])

    def instruction(pos):
        return instructions[bisect_right(group_starts, pos+offset)-1]

    first, last = instruction(marker), instruction(marker+143)
    close = [w['instruction'] for w in writes if w['address'] == 0x6f and w['pc'] == 0xf7e1
             and not w['value'] & 8 and request_instruction < w['instruction'] < first]
    followup = [w['instruction'] for w in writes if w['address'] == 0x6f and w['pc'] == 0xf852
                and last < w['instruction']]
    hits = [i-marker-offset for i in pattern_hits(rx, prefix)]
    closed_tail = []
    if len(close) == 1 and hits == [0] and (mismatch is None or mismatch >= marker+144):
        for e in capture['events']:
            packet = e['complete_hex']
            end = e['end_bit']
            if (e['crc_valid'] and source[packet] == [end-offset] and received[packet] == [end]
                    and close[0] < e['last_group_instruction'] < first):
                closed_tail.append(dict(decoded=e['decoded'], frame_sha256=e['frame_sha256'],
                    closing_flag_first_instruction=e['closing_flag_first_group_instruction'],
                    closing_flag_last_instruction=e['last_group_instruction']))
    return dict(fields, verdict='aligned', first_bit_mismatch_relative_to_marker=(
                    mismatch-marker if mismatch is not None else None),
                marker_first_instruction=first, marker_last_instruction=last,
                matching_144_bit_prefix_positions_relative_to_marker=hits,
                receive_gate_close_instruction=close[0] if len(close) == 1 else None,
                native_followup_write_instruction=followup[0] if len(followup) == 1 else None,
                exact_frames_closing_after_gate_before_marker=closed_tail)


def pattern_hits(bits, prefix, *, aligned=False):
    start, step = ((-23) % 24, 24) if aligned else (0, 1)
    return [i for i in range(start, len(bits)-len(prefix)+1, step) if bits[i:i+len(prefix)] == prefix]


def report_run(t, marker=None, *, source_marker_hits=None):
    first, boundary, bits = t['first'], t['boundary'], t['bits']
    fields = dict(t['metadata'], locked_phase=first % 6,
                  first_impossible_group_sample=boundary, first_impossible_group_reason=t['reason'],
                  first_impossible_relative_to_request_sample=boundary-t['request'],
                  source_marker_hits=source_marker_hits)
    if marker is None:
        return dict(fields, analog_rx_witness={'verdict': 'no_source_marker'})
    guard = first + (marker+23)//24*6
    events = []
    decoded = hdlc_events(bits)
    for e in decoded:
        if not e['crc_valid']:
            continue
        packet = bytes.fromhex(e['complete_hex'])
        # end_bit is exclusive and includes the closing flag; restore the
        # omitted 23-bit descrambler history and round out to the group end.
        flag_end = first + ((e['end_bit'] + 23 + 23) // 24) * 6
        events.append(dict(decoded=decode_header(packet[:-2]), frame_sha256=sha256(packet).hexdigest(),
                           closing_flag_group_end_sample=flag_end))
    if not events:
        raise ValueError('no qualified CRC-valid tail')
    last = events[-1]
    return dict(fields, marker_first_group_sample=guard,
                marker_start_relative_to_request_sample=guard-t['request'],
                last_crc_valid_frame=last, valid_frames_ending_after_marker=[
                    e for e in events if e['closing_flag_group_end_sample'] > guard],
                samples_from_last_valid_flag_group_to_marker=guard-last['closing_flag_group_end_sample'],
                analog_rx_witness=receiver_witness(bits, decoded, t.get('analog_rx'),
                    marker, t.get('writes', ()), t.get('request_instruction')))


def report(tails, holdout=()):
    streams = [t['bits'] for t in tails]
    shared_bits = common_suffix(streams)
    full_groups = shared_bits // 24
    if full_groups < 6:
        raise ValueError('fewer than six full groups in common suffix')
    pattern = streams[0][-shared_bits:]
    needle = [0, 1, 1, 1, 1, 1, 1, 0]
    pattern_flags = sum(pattern[i:i+8] == needle for i in range(len(pattern)-7))
    prefix = pattern[-full_groups*24:][:144]
    result = []
    for index, t in enumerate([*tails, *holdout]):
        discovery = index < len(tails)
        hits = pattern_hits(t['bits'], prefix, aligned=True)
        expected = len(t['bits']) - full_groups*24
        # Discovery is anchored from the rejection; holdouts use only the
        # prefix and fixed startup phase, not the distance to rejection.
        marker = expected if discovery else (hits[0] if hits else None)
        result.append(dict(report_run(t, marker, source_marker_hits=hits),
                           role='discovery' if discovery else 'holdout'))
    return dict(common_descrambled_suffix_bits=shared_bits, common_complete_groups=full_groups,
                common_suffix_sha256_one_byte_per_bit=sha256(bytes(pattern)).hexdigest(),
                hdlc_flag_patterns_in_shared_suffix=pattern_flags,
                first_shared_groups_bits_lsb_first=''.join(map(str, prefix)), runs=result,
                interpretation='One fixed phase per call, verified on a pre-request seed. A shared non-HDLC '
                               'suffix is an offline landmark; its left edge is not a certified first training '
                               'symbol or a causal receive trigger. Request-relative sample indices use the '
                               'fixed transport offset, not a DSP-instruction-to-PCM timestamp.')


def load(folder):
    result_path = folder / 'result.json'
    pcm_path = folder / 'imodem-tx.g711'
    raw_result, data = result_path.read_bytes(), pcm_path.read_bytes()
    result = json.loads(raw_result)
    rate = result['analog']['rom_link_errors']['rate_trace']
    event, = rate['events']
    if not rate['signature_verified'] or event['tag'] != 0x54 or event['data'] != 12:
        raise ValueError('expected one verified 0054:000c rate request')
    frame, size = event['line_frame'], result['bridge']['line']['frame_samples']
    transport_report = audit_transport(folder, result['bridge'], frame, frame_samples=size)
    transport = transport_report['downstream']
    if transport['mismatches']:
        raise ValueError('downstream fixed-offset transport did not match')
    request = frame * size - transport['fixed_destination_offset_samples']
    first, boundary, reason, bits = scan(data, request-4000, request, request+52000)
    if not transport['source_sample_window'][0] <= first < boundary+6 <= transport['source_sample_window'][1]:
        raise ValueError('startup scan fell outside fixed-offset transport check')
    analog_rx = None
    if rate.get('bit_source', 'rx') == 'rx':
        d, = analyze(rate, include_raw_runs=True)
        if (event.get('capture_complete') and d['capture_runs'] == len(d['decoded_runs']) == 1
                and not d['unverified_snapshots'] and not d['unsupported_rows']):
            analog_rx, = d['decoded_runs']
    bridge = result['analog']['dsp_bridge']
    return dict(first=first, boundary=boundary, reason=reason, bits=bits, request=request,
                analog_rx=analog_rx, writes=bridge.get('dsp_data_events', bridge.get('dsp_writes', ())),
                upstream_transport=transport_report['upstream'],
                request_instruction=event['snapshots'][0]['dsp']['instructions'],
                request_capture_end_instruction=event['snapshots'][-1]['dsp']['instructions'],
                metadata=dict(raw_capture_path=str(folder), rate_request_line_frame=frame,
                              line_frame_samples=size, transport=transport,
                              traffic_verified=result.get('traffic_verified'),
                              diagnostics_verified=result.get('diagnostics_verified'),
                              input_sha256={p.name: sha256(p.read_bytes()).hexdigest() for p in
                                  (result_path, pcm_path, folder/'analog-rx.wav', folder/'analog-tx.wav',
                                   folder/'imodem-rx.g711')}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('captures', type=Path, nargs='+')
    parser.add_argument('--holdout', type=Path, nargs='+', default=[],
                        help='check the first six shared groups without fitting the marker to these calls')
    args = parser.parse_args()
    try:
        paths = [p.resolve() for p in [*args.captures, *args.holdout]]
        if len(set(paths)) != len(paths):
            raise ValueError('duplicate capture directory')
        tails = [load(p) for p in paths]
        if len({t['metadata']['input_sha256']['imodem-tx.g711'] for t in tails}) != len(tails):
            raise ValueError('duplicate downstream recording')
        split = len(args.captures)
        print(json.dumps(report(tails[:split], tails[split:]), indent=2))
    except (OSError, KeyError, ValueError, wave.Error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
