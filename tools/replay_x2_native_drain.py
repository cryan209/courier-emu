#!/usr/bin/env python3
"""Offline causal replay of a bounded downstream drain with native confirmation."""
from argparse import ArgumentParser
from bisect import bisect_left
from collections import deque
from hashlib import sha256
import json
from pathlib import Path

from tools.audit_x2_downstream_transition import load, pattern_hits, report_run
from tools.imodem_receive_boundary import hdlc_events
from tools.replay_x2_receive_guard import counterexample_frame

FLAG = [0, 1, 1, 1, 1, 1, 1, 0]
# Space for the 168 bits observed through the native follow-up, 48 bits
# of possible lead-in, and four complete flags (32 bits) plus alignment.
RESERVE_BITS = 256
IDLE_LOOKBACK_BITS = 48
MIN_IDLE_FLAGS = 4


def split_pending(pending, marker):
    starts, bits = [], []
    for group in pending:
        starts.append(len(bits))
        bits.extend(group)
    start_set = set(starts)
    hits = [i for i in pattern_hits(bits, marker) if i in start_set]
    if len(hits) != 1:
        return None, 'missing_or_ambiguous_marker'
    marker_at = hits[0]
    idle = FLAG * MIN_IDLE_FLAGS
    endings = [i + len(idle) for i in range(max(0, marker_at-IDLE_LOOKBACK_BITS-len(idle)),
                                          marker_at-len(idle)+1) if bits[i:i+len(idle)] == idle]
    # Only release complete native groups before a bona fide flag run ends.
    if not endings:
        return None, 'missing_idle_flags'
    end = max(endings)
    # If exactly at a group boundary, include the whole preceding group.
    cut = max((i for i in starts if i <= end), default=0)
    return dict(bits=bits[:cut], idle_end_in_pending=end, marker_in_pending=marker_at), 'confirmed_idle_cut'


def drain(groups, marker, *, arm, confirm=None, reserve_bits=RESERVE_BITS):
    """Use only groups already observed when the native follow-up arrives.

    Unarmed groups go straight through. A marker without confirmation never
    causes a cut; normal group arrival keeps draining the bounded FIFO.
    An ambiguous confirmation is reported, not guessed or retried. This is
    a lab replay, not an implementation of failure recovery in the guest.
    """
    if not marker or reserve_bits < len(marker) or (confirm is not None and confirm <= arm):
        raise ValueError('invalid guard bounds')
    pending, output = deque(), []
    size = peak = consumed = 0
    last = -1

    def finish():
        split, verdict = split_pending(pending, marker)
        before = len(output)
        if split is not None:
            output.extend(split['bits'])
        return dict(verdict=verdict, bits=output, confirmed=True, peak_held_bits=peak,
                    held_at_confirmation_bits=size, bits_seen_at_confirmation=consumed,
                    idle_end_bit=(before+split['idle_end_in_pending'] if split else None),
                    observed_marker_bit=(before+split['marker_in_pending'] if split else None))

    for instruction, group in groups:
        if instruction <= last or instruction == arm or instruction == confirm or not 1 <= len(group) <= 16:
            raise ValueError('ambiguous group order or unsupported width')
        if confirm is not None and instruction > confirm:
            return finish()
        last = instruction
        consumed += len(group)
        if instruction < arm:
            output.extend(group)
            continue
        if len(group) > reserve_bits:
            raise ValueError('group exceeds reserve')
        while size + len(group) > reserve_bits:
            oldest = pending.popleft()
            size -= len(oldest)
            output.extend(oldest)
        pending.append(group)
        size += len(group)
        peak = max(peak, size)
    if confirm is not None:
        return finish()
    # A capture end is not a reason to unconditionally flush anything.
    return dict(verdict='no_native_confirmation', bits=output, confirmed=False,
                peak_held_bits=peak, held_at_end_bits=size)


def payload_control(marker, reserve_bits):
    packet, payload, bits = counterexample_frame(marker)
    # Let ordinary group arrivals drain the frame, without synthetic
    # confirmation or relying on a capture-end flush.
    traffic = bits + FLAG * ((reserve_bits+16)//8 + 1)
    result = drain(((i+1, traffic[i:i+8]) for i in range(0, len(traffic), 8)), marker,
                   arm=0, reserve_bits=reserve_bits)
    released = result.pop('bits')
    frames = [e['complete_hex'] for e in hdlc_events(released) if e['crc_valid']]
    return dict(exact_payload_frame_released=frames == [packet.hex()], payload_marker_hex=payload.hex(), **result)


def assess(report, *, reserve_bits=RESERVE_BITS, holdout=(), holdout_only=False):
    marker = list(map(int, report['first_shared_groups_bits_lsb_first']))
    work = [] if holdout_only else [(r, None) for r in report['runs']]
    seen = {r['input_sha256']['imodem-tx.g711'] for r in report['runs']}
    for folder in holdout:
        capture = load(folder)
        digest = capture['metadata']['input_sha256']['imodem-tx.g711']
        if digest in seen:
            raise ValueError('holdout duplicates a previously analyzed recording')
        seen.add(digest)
        hits = pattern_hits(capture['bits'], marker, aligned=True)
        run = report_run(capture, hits[0] if hits else None)
        work.append((dict(run, role='new_holdout'), capture))
    runs = []
    for row, loaded in work:
        witness = row['analog_rx_witness']
        folder = Path(row['raw_capture_path'])
        evidence = dict(raw_capture_path=str(folder), role=row['role'], input_sha256=row['input_sha256'],
                        traffic_verified=row['traffic_verified'], diagnostics_verified=row['diagnostics_verified'])
        if (witness['verdict'] != 'aligned' or witness['matching_144_bit_prefix_positions_relative_to_marker'] != [0]
                or witness['first_bit_mismatch_relative_to_marker'] != len(marker)):
            runs.append(dict(evidence, verdict='no_receiver_marker_witness'))
            continue
        arm = witness['receive_gate_close_instruction']
        confirm = witness['native_followup_write_instruction']
        if arm is None or confirm is None:
            runs.append(dict(evidence, verdict='no_native_gate_landmarks'))
            continue
        t = loaded if loaded is not None else load(folder)
        if t['metadata']['input_sha256'] != row['input_sha256']:
            raise ValueError(f'{folder}: capture hashes changed')
        rx = t['analog_rx']
        if rx is None or not t['request_instruction'] < arm < confirm < t['request_capture_end_instruction']:
            raise ValueError(f'{folder}: native landmarks are not in the complete receiver capture epoch')
        writes = [w for w in t['writes'] if w['address'] == 0x6f]
        signed = {arm: 0xf7e1, confirm: 0xf852}
        for inst, pc in signed.items():
            if len([w for w in writes if w['instruction'] == inst and w['pc'] == pc and not w['value'] & 8]) != 1:
                raise ValueError(f'{folder}: no matching retained native gate write')
        if any(w['value'] & 8 for w in writes if arm < w['instruction'] < confirm):
            raise ValueError(f'{folder}: intervening native gate enable')
        bits = rx['raw_bits']
        raw_groups = rx['raw_groups']
        ends = [s for s, _ in raw_groups[1:]] + [len(bits)]
        replay = drain(((inst, bits[start:end]) for (start, inst), end in zip(raw_groups, ends)),
                       marker, arm=arm, confirm=confirm, reserve_bits=reserve_bits)
        released = replay.pop('bits')
        expected_marker = ((row['marker_first_group_sample']-t['first']) * 4 - 23
                           + witness['fixed_source_to_rx_bit_offset'])
        old = [e for e in rx['events'] if e['crc_valid'] and e['end_bit'] <= expected_marker]
        output = [e for e in hdlc_events(released) if e['crc_valid']]
        exact = [e['complete_hex'] for e in old] == [e['complete_hex'] for e in output]
        late = witness['exact_frames_closing_after_gate_before_marker']
        qualified = (exact and replay['verdict'] == 'confirmed_idle_cut'
                     and replay['observed_marker_bit'] == expected_marker and len(released) <= expected_marker)
        result = dict(evidence, arm_instruction=arm, confirm_instruction=confirm,
                      released_bits=len(released), all_old_crc_frames_exact_in_order=exact,
                      qualified=qualified, expected_marker_bit=expected_marker, crc_valid_old_frames=len(old),
                      marker_bits_released=max(0, len(released)-expected_marker),
                      bits_after_last_valid_flag_group_before_confirmation=(
                          replay['bits_seen_at_confirmation'] - ends[bisect_left(ends, old[-1]['end_bit'])]
                          if old else None),
                      exact_late_data_frames=(sum(e['decoded']['type'] == 'I' for e in late) if qualified else 0),
                      **replay)
        if replay['observed_marker_bit'] is not None:
            result['bits_not_released_before_known_marker'] = expected_marker-len(released)
        runs.append(result)
    return dict(reserve_bits=reserve_bits, idle_lookback_bits=IDLE_LOOKBACK_BITS,
                min_idle_flags=MIN_IDLE_FLAGS, runs=runs, payload_control=payload_control(marker, reserve_bits),
                interpretation='Uses only native receive groups observed by F851, armed by F7E0. '
                               'Idle cut is a lab hypothesis, not a proof of first training symbol '
                               'or a change to guest acceptance, timeout, or CPU delivery.')


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('transition_report', type=Path)
    parser.add_argument('--reserve-bits', type=int, default=RESERVE_BITS)
    parser.add_argument('--holdout', nargs='+', type=Path, default=[])
    parser.add_argument('--holdout-only', action='store_true')
    args = parser.parse_args()
    if args.holdout_only and not args.holdout:
        parser.error('--holdout-only requires --holdout')
    raw = args.transition_report.read_bytes()
    print(json.dumps(dict(transition_report=str(args.transition_report),
                          transition_report_sha256=sha256(raw).hexdigest(),
                          **assess(json.loads(raw), reserve_bits=args.reserve_bits,
                                   holdout=args.holdout, holdout_only=args.holdout_only)), indent=2))


if __name__ == '__main__':
    main()
