#!/usr/bin/env python3
"""Decode passive 403 rate-transition captures without joining missing intervals."""
import argparse
from bisect import bisect_right
from hashlib import sha256
import json
from pathlib import Path

from courier_emu.rom_lapm_trace import decode_header
from courier_emu.rom_rate_trace import BIT_CAPTURES
from tools.decode_server_training_e import descramble
from tools.imodem_receive_boundary import hdlc_events


def merge_captures(snapshots, *, row_width=7):
    """Require identical overlapping rows; a missing overlap starts a new run."""
    runs, current = [], []
    excluded = 0
    for snapshot in snapshots:
        rows = snapshot.get('rows', [])
        if not snapshot.get('signature_verified'):
            if current:
                runs.append(current)
                current = []
            excluded += 1
            continue
        if not rows:
            if current:
                runs.append(current)
                current = []
            continue
        if any(len(row) != row_width for row in rows):
            raise ValueError('unsupported coherent capture row')
        if any(a[0] >= b[0] for a, b in zip(rows, rows[1:])):
            raise ValueError('capture instructions must increase')
        if not current:
            current = list(rows)
            continue
        positions = {row[0]: i for i, row in enumerate(current)}
        start = positions.get(rows[0][0])
        if start is None:
            if rows[0][0] <= current[-1][0]:
                raise ValueError('capture instruction order regressed')
            runs.append(current)
            current = list(rows)
            continue
        overlap = min(len(current) - start, len(rows))
        if current[start:start + overlap] != rows[:overlap]:
            raise ValueError('overlapping capture rows disagree')
        if rows[-1][0] < current[-1][0]:
            raise ValueError('capture instruction order regressed')
        current.extend(rows[overlap:])
    if current:
        runs.append(current)
    return runs, excluded


def decode_run(rows, *, tap=None, include_raw_runs=False):
    bits, starts = [], []
    for row in rows:
        starts.append(len(bits))
        bits.extend((row[5] >> b) & 1 for b in range(row[6]))
    skip = 0 if tap is None else 23
    events = hdlc_events(bits if tap is None else descramble(bits, tap=tap))
    for event in events:
        data = bytes.fromhex(event['complete_hex'])
        first = bisect_right(starts, max(0, event['start_bit']) + skip) - 1
        last = bisect_right(starts, event['end_bit'] - 1 + skip) - 1
        event.update(decoded=decode_header(data[:-2]), frame_sha256=sha256(data).hexdigest(),
                     first_group_instruction=rows[first][0], last_group_instruction=rows[last][0])
        if event['kind'] in ('frame', 'unaligned'):
            flag_first = bisect_right(starts, event['end_bit'] - 8 + skip) - 1
            event['closing_flag_first_group_instruction'] = rows[flag_first][0]
    return dict(first_instruction=rows[0][0], last_instruction=rows[-1][0],
                groups=len(rows), bits=len(bits), events=events,
                **({'raw_bits': bits, 'raw_groups': list(zip(starts, (row[0] for row in rows)))}
                   if include_raw_runs else {}))


def analyze(trace, *, include_raw_runs=False):
    source = trace.get('bit_source', 'rx')
    capture = BIT_CAPTURES.get(source)
    if not trace.get('signature_verified') or capture is None or source in ('tx_symbol', 'tx_symbol_ring', 'tx_shaper', 'tx_mixer'):
        raise ValueError('unsupported rate trace')
    pc, _, _, addresses, dp = capture
    if trace.get('bit_pc') != pc or trace.get('bit_addresses') != list(addresses):
        raise ValueError('unsupported rate trace')
    results = []
    for event in trace['events']:
        history = event.get('pre_request_bit_snapshots', [])
        runs, excluded = merge_captures([*history, *event['snapshots']], row_width=5 + len(addresses))
        supported_runs, unsupported, cursor_breaks = [], 0, 0
        for run in runs:
            supported = []
            previous_cursor = None
            for row in run:
                if (row[3] != dp or not 1 <= row[6] <= 16
                        or (source == 'tx_dequeue' and not 0 <= row[5] <= 127)):
                    if supported:
                        supported_runs.append(supported)
                        supported = []
                    previous_cursor = None
                    unsupported += 1
                    continue
                if source == 'tx_dequeue':
                    cursor = row[5]
                    start = (cursor - row[6]) & 127
                    if previous_cursor is not None and start != previous_cursor:
                        supported_runs.append(supported)
                        supported = []
                        cursor_breaks += 1
                    previous_cursor = cursor
                    index = start >> 4
                    low, high = row[8 + index], row[8 + ((index + 1) & 7)]
                    # RETD's ADD reads AR2; ACC already holds the next word
                    # in its high half. Validate both against the ring.
                    if row[7] != 0x22a + index or row[2] != high << 16:
                        raise ValueError('TX dequeue ring words disagree with DSP state')
                    row = [*row[:5], (row[2] | low) >> (start & 15), row[6]]
                supported.append(row)
            if supported:
                supported_runs.append(supported)
        tap = None
        if source in ('tx_queue', 'tx_dequeue'):
            candidates = {n: [decode_run(run, tap=n, include_raw_runs=include_raw_runs)
                              for run in supported_runs] for n in (5, 18)}
            qualified = [(n, decoded) for n, decoded in candidates.items()
                         if len({e['frame_sha256'] for r in decoded for e in r['events'] if e['crc_valid']}) >= 2]
            if len(qualified) != 1:
                raise ValueError('no unique TX ring descrambler with two distinct CRC-valid frames')
            tap, decoded = qualified[0]
        else:
            decoded = [decode_run(run, include_raw_runs=include_raw_runs) for run in supported_runs]
        results.append(dict(pc=event['pc'], data=event['data'], line_frame=event['line_frame'],
                            bit_source=source, descrambler_tap=tap,
                            capture_runs=len(runs), unverified_snapshots=excluded,
                            unsupported_rows=unsupported, cursor_breaks=cursor_breaks, decoded_runs=decoded))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = json.loads(args.capture.read_text())
    if 'analog' in report:
        report = report['analog']['rom_link_errors']['rate_trace']
    text = json.dumps(analyze(report), indent=2) + '\n'
    if args.output:
        with args.output.open('x') as output:
            output.write(text)
    print(text, end='')


if __name__ == '__main__':
    main()
