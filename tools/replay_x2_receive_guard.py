#!/usr/bin/env python3
"""Test, offline only, whether a bounded HDLC lookahead can retain the old-rate tail."""
import argparse
from collections import Counter, deque
from hashlib import sha256
import json
from pathlib import Path

from courier_emu.v120 import crc16
from tools.audit_x2_downstream_transition import load
from tools.imodem_receive_boundary import hdlc_events


def replay(groups, marker):
    """Release entire groups, holding back enough bits to discard a full marker.

    The marker is deliberately only a lab predicate. It can occur inside a
    legitimate frame. Capture end is not an instruction to flush the tail.
    """
    if not marker:
        raise ValueError('empty marker')
    pending, released = deque(), []
    size = peak = consumed = 0
    for group in groups:
        if not 1 <= len(group) <= 16:
            raise ValueError('invalid demapper group width')
        pending.append(group)
        size += len(group)
        consumed += len(group)
        peak = max(peak, size)
        while size >= len(marker):
            prefix = [bit for entry in pending for bit in entry][:len(marker)]
            if prefix == marker:
                return dict(bits=released, consumed_bits=consumed, peak_buffer_bits=peak,
                            detected=True, marker_starts_after_bits=len(released))
            oldest = pending.popleft()
            size -= len(oldest)
            released.extend(oldest)
    return dict(bits=released, consumed_bits=consumed, peak_buffer_bits=peak,
                detected=False, marker_starts_after_bits=None)


def counterexample_frame(marker):
    """Construct an ordinary CRC-valid I-frame carrying one group-aligned marker."""
    if len(marker) % 8:
        raise ValueError('counterexample requires an octet-aligned marker')
    payload = bytes(sum(marker[i+b] << b for b in range(8)) for i in range(0, len(marker), 8))
    data = bytes((1, 0, 0)) + payload + b'old-rate data'
    packet = data + (crc16(data) ^ 0xffff).to_bytes(2, 'little')
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    bits = list(flag)
    ones = 0
    for octet in packet:
        for i in range(8):
            bit = (octet >> i) & 1
            bits.append(bit)
            ones = ones + 1 if bit else 0
            if ones == 5:
                bits.append(0)
                ones = 0
    bits.extend(flag)
    return packet, payload, bits


def counterexample(marker):
    packet, payload, bits = counterexample_frame(marker)
    result = replay([bits[i:i+8] for i in range(0, len(bits), 8)], marker)
    intact, = [event for event in hdlc_events(bits) if event['crc_valid']]
    return dict(payload_marker_hex=payload.hex(), intact_frame_sha256=sha256(packet).hexdigest(),
                intact_frame_crc_valid=bytes.fromhex(intact['complete_hex']) == packet,
                guarded_frame_crc_valid=any(e['crc_valid'] for e in hdlc_events(result.pop('bits'))),
                **result)


def assess(report):
    marker = list(map(int, report['first_shared_groups_bits_lsb_first']))
    rows = []
    for r in report['runs']:
        folder = Path(r['raw_capture_path'])
        row = dict(raw_capture_path=str(folder), role=r['role'])
        w = r['analog_rx_witness']
        if (w['verdict'] != 'aligned' or w['matching_144_bit_prefix_positions_relative_to_marker'] != [0]
                or w['first_bit_mismatch_relative_to_marker'] != len(marker)):
            rows.append(dict(row, verdict='no_complete_receiver_marker_witness'))
            continue
        capture = load(folder)
        if capture['metadata']['input_sha256'] != r['input_sha256']:
            raise ValueError(f'{folder}: capture hashes changed')
        rx = capture['analog_rx']
        if rx is None:
            raise ValueError(f'{folder}: missing retained receiver run')
        bits = rx['raw_bits']
        starts = [start for start, _ in rx['raw_groups']] + [len(bits)]
        groups = (bits[a:b] for a, b in zip(starts, starts[1:]))
        cutoff = ((r['marker_first_group_sample'] - capture['first']) * 4 - 23
                  + w['fixed_source_to_rx_bit_offset'])
        observed = replay(groups, marker)
        released = observed.pop('bits')
        valid = Counter(sha256(bytes.fromhex(e['complete_hex'])).hexdigest()
                        for e in hdlc_events(released) if e['crc_valid'])
        late = w['exact_frames_closing_after_gate_before_marker']
        verdict = ('exact_old_rate_prefix' if observed['detected'] and released == bits[:cutoff]
                   and len(released) == cutoff and all(valid[e['frame_sha256']] == 1 for e in late)
                   else 'candidate_failed')
        rows.append(dict(row, verdict=verdict, released_bits=len(released), expected_cutoff_bit=cutoff,
                         crc_valid_i_frames_after_stock_gate_replayed=sum(
                             e['decoded']['type'] == 'I' and valid[e['frame_sha256']] == 1 for e in late),
                         **observed))
    return dict(runs=rows, counterexample=counterexample(marker),
                interpretation='Offline demapper-group replay only. No firmware, CPU or LAPM state was changed. '
                               'A content-only guard loses the valid synthetic frame; a native state predicate '
                               'would still be required to arm a bounded drain.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('transition_report', type=Path)
    args = parser.parse_args()
    raw = args.transition_report.read_bytes()
    print(json.dumps(dict(transition_report=str(args.transition_report),
                          transition_report_sha256=sha256(raw).hexdigest(),
                          **assess(json.loads(raw))), indent=2))


if __name__ == '__main__':
    main()
