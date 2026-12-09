#!/usr/bin/env python3
"""Bound gaps in an explicit traffic subwindow; never replace the original gate.

Traffic retains the ten largest complete-record gaps. Every omitted gap is no
larger than the smallest retained gap. Combining that bound with retained gaps
intersecting a requested interval and the observed tail gives a conservative
upper bound, not an exact per-record replay or a new whole-call qualification.
Frames here are Traffic's 100-ms frames, NOT 20-ms line frames.
"""
import argparse
import json
from pathlib import Path


def gap_bound(traffic, start, end):
    if not 0 <= start < end <= traffic['target_frames']:
        raise ValueError('subwindow must lie within the original measured window')
    if not traffic['started'] or traffic['elapsed_frames'] < end or traffic['errors']:
        raise ValueError('incomplete or corrupt traffic window')
    gaps = traffic['largest_receive_gaps']
    received = traffic['received_records']
    if received < 1 or len(gaps) != min(received, 10):
        raise ValueError('incomplete worst-ten gap summary')
    if len({g['sequence'] for g in gaps}) != len(gaps):
        raise ValueError('duplicate gap sequence')
    for gap in gaps:
        if (not 0 <= gap['sequence'] < received
                or not 0 <= gap['start_frame'] <= gap['end_frame'] <= traffic['last_rx_frame']
                or gap['end_frame'] - gap['start_frame'] != gap['gap_frames']):
            raise ValueError('inconsistent retained gap')
    if max(g['gap_frames'] for g in gaps) != traffic['max_gap_frames']:
        raise ValueError('inconsistent maximum gap')
    if not 0 <= traffic['last_rx_frame'] <= traffic['elapsed_frames']:
        raise ValueError('inconsistent receive time')
    omitted_bound = min(g['gap_frames'] for g in gaps) if received > 10 else 0
    intersecting = [g for g in gaps if g['start_frame'] < end and g['end_frame'] > start]
    retained_bound = max((min(end, g['end_frame']) - max(start, g['start_frame'])
                          for g in intersecting), default=0)
    tail = max(0, end - max(start, traffic['last_rx_frame']))
    return dict(start_frame=start, end_frame=end, frame_seconds=.1,
                gap_upper_bound_frames=max(omitted_bound, retained_bound, tail),
                omitted_gap_upper_bound_frames=omitted_bound,
                retained_intersecting_gaps=intersecting, observed_tail_frames=tail,
                original_max_gap_frames=traffic['max_gap_frames'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result', type=Path)
    parser.add_argument('--start-frame', required=True, type=int)
    parser.add_argument('--end-frame', required=True, type=int)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = json.loads(args.result.read_text())
    result = dict(original_traffic_verified=report['traffic_verified'],
                  interpretation='Explicit subwindow gap upper bounds only; original result unchanged.',
                  sides={name: gap_bound(side, args.start_frame, args.end_frame)
                         for name, side in report['traffic']['windows'].items()})
    text = json.dumps(result, indent=2) + '\n'
    if args.output:
        with args.output.open('x') as output:
            output.write(text)
    print(text, end='')


if __name__ == '__main__':
    main()
