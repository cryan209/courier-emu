#!/usr/bin/env python3
"""Decode passive I-modem HDLC groups, never joining capture discontinuities."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from hashlib import sha256
import json
from pathlib import Path

from courier_emu.rom_lapm_trace import decode_header
from tools.imodem_receive_boundary import hdlc_events
from tools.imodem_upstream_gate import (BUFFER_FIELDS, BUFFER_READER_SIGNATURE, DESCRAMBLER_PC,
                                        DESCRAMBLER_SIGNATURE, FIELDS, PC, SIGNATURE, TX_FIELDS, TX_PC,
                                        TX_SIGNATURE)


def analyze(records, *, include_raw_runs=False, include_complete_frames=False):
    records = list(records)
    if len(records) < 2:
        raise ValueError('incomplete receive-gate capture')
    header, end = records[0], records[-1]
    downstream = header.get('pc') == f'{TX_PC:04x}'
    descrambler = header.get('pc') == f'{DESCRAMBLER_PC:04x}'
    buffer = descrambler and header.get('fields') == list(BUFFER_FIELDS)
    if buffer and header.get('ring_reader_signature') != [f'{v:04x}' for v in BUFFER_READER_SIGNATURE]:
        raise ValueError('missing or unverified receive bit-ring reader signature')
    pc, fields, signature = ((TX_PC, TX_FIELDS, TX_SIGNATURE) if downstream else
                             (DESCRAMBLER_PC, BUFFER_FIELDS if buffer else FIELDS, DESCRAMBLER_SIGNATURE) if descrambler else
                             (PC, FIELDS, SIGNATURE))
    if (header.get('type') != 'header' or header.get('pc') != f'{pc:04x}'
            or header.get('fields') != list(fields)
            or header.get('signature') != [f'{v:04x}' for v in signature]
            or end.get('type') != 'end' or not end.get('armed') or not end.get('done')
            or end.get('pc') != header.get('pc') or end.get('error')):
        raise ValueError('missing, unverified or failed receive-gate capture')
    runs, current = [], []
    previous_instruction = previous_frame = -1
    gaps = 0
    for record in records[1:-1]:
        frame = record['frame']
        if frame < previous_frame:
            raise ValueError('line counter regressed')
        previous_frame = frame
        if record['type'] == 'gap':
            if current:
                runs.append(current)
                current = []
            gaps += 1
            continue
        if record['type'] != 'bits':
            raise ValueError('unknown capture record')
        row = record['row']
        if (len(row) != len(fields) or row[3] != (7 if downstream else 6) or not 1 <= row[7] <= 16
                or row[0] <= previous_instruction):
            raise ValueError('unsupported bit row or counter rewind')
        previous_instruction = row[0]
        current.append((frame, row))
    if current:
        runs.append(current)
    if sum(map(len, runs)) != end['rows'] or gaps != end['gaps']:
        raise ValueError('capture totals disagree')
    events, raw_runs, raw_group_ranges = [], [], []
    for run_index, run in enumerate(runs):
        bits, starts = [], []
        raw = []
        for _, row in run:
            starts.append(len(bits))
            word = row[2] if descrambler else row[6]
            bits.extend((word >> b) & 1 for b in range(row[7]))
            if descrambler and include_raw_runs:
                raw.extend((row[6] >> b) & 1 for b in range(row[7]))
        if descrambler and include_raw_runs:
            raw_runs.append(raw)
            raw_group_ranges.append([(bit, frame, bool(row[5] & 8), row[0], row[7])
                                     for bit, (frame, row) in zip(starts, run)])
        for event in hdlc_events(bits):
            first = bisect_right(starts, max(0, event['start_bit'])) - 1
            last = bisect_right(starts, event['end_bit'] - 1) - 1
            packet = bytes.fromhex(event['complete_hex'] if include_complete_frames else event.pop('complete_hex'))
            event.update(run=run_index, octets=len(packet), header_hex=packet[:8].hex(),
                         frame_sha256=sha256(packet).hexdigest(),
                         first_observed_line_frame=run[first][0],
                         last_observed_line_frame=run[last][0],
                         first_instruction=run[first][1][0], last_instruction=run[last][1][0],
                         closed_gate_groups=sum(not (row[5] & (4 if downstream else 8))
                                                for _, row in run[first:last+1]),
                         decoded=decode_header(packet[:-2]) if event['crc_valid'] else None)
            events.append(event)
    return dict(capture=end, runs=len(runs), events=events,
                **({'raw_runs': raw_runs, 'raw_group_ranges': raw_group_ranges}
                   if descrambler and include_raw_runs else {}),
                direction='downstream' if downstream else 'upstream',
                interpretation=('CRC-qualified native HDLC source, not proof of emitted PCM; '
                                if downstream else 'CRC-qualified descrambler output before the receive gate; '
                                if descrambler else 'CRC-qualified pre-gate input, not proof of CPU publication; ')
                               + 'line frames are observation bounds, not interpolated wire times.')


def cpu_ack_witnesses(analysis, trace):
    """Find exact CRC-qualified CPU ACKs near pre-gate observation brackets.

    Duplicate ACKs are explicitly ambiguous: this is not a one-to-one wire
    reconstruction. Unlike an I-frame prefix, a five-octet supervisory frame
    fits completely in both observations, including its independently valid FCS.
    """
    if (analysis.get('direction') != 'upstream'
            or not trace.get('signature_verified') or trace.get('profile') != 'imodem'
            or trace.get('line_frame_samples') != 160):
        raise ValueError('unsupported CPU LAPM witness trace')
    packets = [p for p in trace['packets'] if p['kind'] == 'rx_crc_gate'
               and p.get('firmware_crc_valid') and p.get('ring_crc_matches_firmware')]
    witnesses = []
    for event in analysis['events']:
        if (not event['crc_valid'] or event['octets'] != 5
                or event['decoded'].get('type') not in ('RR', 'RNR', 'REJ')):
            continue
        frames = [p['line_frame'] for p in packets
                  if p['header_hex'] == event['header_hex']
                  and event['first_observed_line_frame'] - 2 <= p['line_frame']
                  <= event['last_observed_line_frame'] + 2]
        witnesses.append(dict(header_hex=event['header_hex'], decoded=event['decoded'],
                              first_observed_line_frame=event['first_observed_line_frame'],
                              last_observed_line_frame=event['last_observed_line_frame'],
                              cpu_line_frames=frames,
                              verdict=('missing' if not frames else
                                       'unique' if len(frames) == 1 else 'ambiguous')))
    return witnesses


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--imodem-result', type=Path,
                        help='pair result.json for exact, independently CRC-qualified CPU ACK witnesses')
    args = parser.parse_args()
    with args.capture.open() as source:
        result = analyze(json.loads(line) for line in source)
    if args.imodem_result:
        trace = json.loads(args.imodem_result.read_text())['imodem']['lapm_trace']
        result['cpu_ack_witnesses'] = cpu_ack_witnesses(result, trace)
    text = json.dumps(result, indent=2) + '\n'
    if args.output:
        with args.output.open('x') as sink:
            sink.write(text)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
