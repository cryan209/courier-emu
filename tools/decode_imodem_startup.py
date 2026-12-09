#!/usr/bin/env python3
"""Read-only decoding of the I-modem's 32-kbit/s post-E startup bearer.

Only the nine-level, 24-bit/six-codeword startup constellation is supported,
not the final negotiated constellation. Invalid codeword groups are rejected,
never omitted and joined into a fabricated continuous HDLC stream.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from tools.decode_server_training_e import decode, descramble
from tools.imodem_receive_boundary import hdlc_events
from courier_emu.rom_lapm_trace import decode_header

TABLE = [0xA5, 0xA8, 0xAB, 0xAE, 0xB3, 0xB9, 0xBF, 0xCB, 0xDF]


def inspect(data: bytes, *, start_sample: int = 0, end_sample: int | None = None):
    end_sample = len(data) if end_sample is None else end_sample
    if not 0 <= start_sample < end_sample <= len(data):
        raise ValueError('sample interval must be nonempty and inside the recording')
    candidates = []
    for phase in range(6):
        start = start_sample + phase
        count = (end_sample - start) // 6 * 6
        if count <= 0:
            continue
        bits, maximum, bad, groups = decode(data[start:start + count], TABLE, 5)
        if bad:
            continue  # Never decode across a removed/out-of-constellation group.
        if maximum >= 1 << 19:
            continue  # Startup amplitude word is exactly 19 bits.
        events = hdlc_events(descramble(bits))
        good = sum(e['crc_valid'] for e in events)
        candidates.append((good, phase, start, count, groups, events))
    if not candidates or max(c[0] for c in candidates) < 2:
        raise ValueError('no startup alignment with at least two CRC-valid frames; '
                         'choose an interval wholly before the rate transition')
    best = max(c[0] for c in candidates)
    winners = [c for c in candidates if c[0] == best]
    if len(winners) != 1:
        raise ValueError('ambiguous startup alignment')
    good, phase, start, count, groups, events = winners[0]
    for event in events:
        raw = bytes.fromhex(event['complete_hex'])
        # Descrambling needs 23 preceding bits. Bounds bracket complete
        # six-codeword groups; do not imply sub-symbol timing precision.
        event.update(first_group_sample=start + (event['start_bit'] + 23) // 24 * 6,
                     end_group_sample=start + (event['end_bit'] + 23 + 23) // 24 * 6,
                     frame_sha256=sha256(raw).hexdigest(),
                     decoded=decode_header(raw[:-2]) if event['kind'] == 'frame' else None)
    return dict(constellation='post-E startup only', sample_rate=8000,
                bits_per_group=24, codewords_per_group=6,
                requested_start_sample=start_sample, requested_end_sample=end_sample,
                alignment_phase=phase, first_sample=start, end_sample=start + count,
                codeword_groups=groups, out_of_table_groups=0,
                crc_valid_frames=good, events=events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recording', type=Path)
    parser.add_argument('--start-sample', type=int, required=True)
    parser.add_argument('--end-sample', type=int, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error('refusing to overwrite existing evidence')
    try:
        result = inspect(args.recording.read_bytes(), start_sample=args.start_sample,
                         end_sample=args.end_sample)
    except ValueError as error:
        parser.error(str(error))
    text = json.dumps(result, indent=2) + '\n'
    if args.output:
        args.output.write_text(text)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
