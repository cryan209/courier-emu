#!/usr/bin/env python3
"""Order the last observed old-mode HDLC flag against the native promotion match."""
import argparse
import json
from pathlib import Path
import struct

from tools.analyze_rate_trace import analyze

SIGNATURES = {
    0xf7e0: (0x5e80, 0xf9f7),
    0xf7fc: (0x5f60, 0x71c7, 0x6934, 0x207b, 0xe500, 0x9034, 0xba04, 0xe388, 0xf80e),
    0xf80e: (0x9003, 0xb16f, 0x4a80, 0xb941, 0xe500, 0xb942, 0x7a80, 0x83b1),
    0xf851: (0x5e80, 0xf9f3),
}


def inspect(result, program, first_exec):
    if any(tuple(program[pc:pc+len(words)]) != words for pc, words in SIGNATURES.items()):
        raise ValueError('unrecognized analog DSP promotion routine')
    analog = result['analog']
    rate = analog['rom_link_errors']['rate_trace']
    event, = rate['events']
    if (not event.get('capture_complete') or event['tag'] != 0x54 or event['data'] != 12
            or not event['snapshots'][0]['signature_verified'] or not event['snapshots'][0]['dsp_cells']['006f'] & 8):
        raise ValueError('expected a complete native startup upshift with receive enabled at request')
    writes = [w for w in analog['dsp_bridge']['dsp_writes'] if w['address'] == 0x6f]

    def matched_write(pc):
        candidates = [w for w in writes if w['pc'] == pc + 1 and w['instruction'] + 1 == first_exec[pc]]
        if len(candidates) != 1:
            raise ValueError('first-execution counter and same-core gate write do not agree')
        return candidates[0]

    close, finish = matched_write(0xf7e0), matched_write(0xf851)
    # Native first-execution counters are one-based; write-watch counters are not.
    match = first_exec[0xf80e] - 1
    request = event['snapshots'][0]['dsp']['instructions']
    if not request <= close['instruction'] < match < finish['instruction'] or close['value'] & 8:
        raise ValueError('unexpected native recognition order')
    d, = analyze(rate)
    if d['bit_source'] != 'rx' or d['capture_runs'] != 1 or d['unverified_snapshots'] or d['unsupported_rows']:
        raise ValueError('expected one gap-free analog pre-gate capture')
    run, = d['decoded_runs']
    if not run['first_instruction'] < close['instruction'] < match < run['last_instruction']:
        raise ValueError('bit run does not bracket both native landmarks')
    frames = [e for e in run['events'] if e['crc_valid'] and close['instruction'] < e['last_group_instruction'] < match]
    if not frames:
        raise ValueError('no valid old-mode frame ending between closure and promotion match')
    return dict(rate_request_line_frame=event['line_frame'], traffic_verified=result.get('traffic_verified'),
                diagnostics_verified=result.get('diagnostics_verified'), gate_close=close,
                promotion_four_match_instruction=match, promotion_followup_write=finish,
                retained_gate_writes_between_close_and_match=[w for w in writes if close['instruction'] < w['instruction'] < match],
                gap_to_match_after_last_observed_valid_flag=match-frames[-1]['last_group_instruction'],
                capture_end_instruction=run['last_instruction'],
                frames=[dict(decoded=e['decoded'], frame_sha256=e['frame_sha256'],
                             flag_first_instruction=e['closing_flag_first_group_instruction'],
                             flag_last_instruction=e['last_group_instruction']) for e in frames],
                interpretation='Same-core instruction ordering only. The four-match branch is not the first '
                               'training symbol, and absence of additional valid HDLC frames is not a safe '
                               'drain cutoff. No gate behavior was changed.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result', type=Path)
    parser.add_argument('dsp_dump_directory', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(json.loads(args.result.read_text()),
            struct.unpack('<65536H', (args.dsp_dump_directory / 'analog-dsp-program.bin').read_bytes()),
            struct.unpack('<65536Q', (args.dsp_dump_directory / 'analog-dsp-first-exec.bin').read_bytes())), indent=2))
    except (OSError, KeyError, ValueError, struct.error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
