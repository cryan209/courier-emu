#!/usr/bin/env python3
"""Order I-modem DSP phase/gate writes against native descrambler observations."""
import argparse
from bisect import bisect_left
import json
from pathlib import Path
import struct

from tools.analyze_upstream_gate import analyze as decode_native
from tools.audit_x2_promotion_bearer import audit_transport
from tools.audit_x2_upstream_tx import audit as audit_upstream


def inspect_writes(records, writes, request, program, *, address=0x6f):
    """Use I-modem instruction order, never analog/I-modem clock interpolation."""
    rows = [(entry['row'][0], entry['frame'], entry['row'][5], entry['row'][7])
            for entry in records if entry['type'] == 'bits']
    if not rows or any(a[0] >= b[0] or a[1] > b[1] for a, b in zip(rows, rows[1:])):
        raise ValueError('invalid phase bracket in native capture')
    if address not in (0x6f, 0x32f):
        raise ValueError('expected 006F flags or 032F receiver selector')
    if (not writes or any(w['address'] != address or not 0 <= w['value'] <= 0xffff
                          or not 0 <= w['pc'] <= 0xffff for w in writes)
            or any(a['instruction'] > b['instruction'] for a, b in zip(writes, writes[1:]))):
        raise ValueError(f'invalid I-modem {address:04X} write trace')
    lower = next((r for r in rows if r[1] >= request - 2), None)
    upper = next((r for r in rows if r[1] >= request + 20), None)
    if not lower or not upper:
        raise ValueError('native capture does not bracket promotion')
    seed_index = bisect_left(writes, lower[0], key=lambda w: w['instruction'])
    end = bisect_left(writes, upper[0], key=lambda w: w['instruction'])
    if seed_index == 0 or (address == 0x6f and writes[seed_index - 1]['value'] != lower[2]):
        raise ValueError(f'no agreeing {address:04X} seed before promotion')

    report = []
    old = writes[seed_index - 1]['value']
    for w in writes[seed_index:end]:
        new = w['value']
        if new != old:
            index = bisect_left(rows, w['instruction'], key=lambda r: r[0])
            previous, following = rows[index - 1:index + 1]
            # A write's PC is an observer position (after operand fetch for
            # many instructions), not necessarily the opcode's own address.
            pc = w['pc']
            report.append(dict(observer_pc=f'{pc:04x}', instruction=w['instruction'],
                               old=f'{old:04x}', new=f'{new:04x}',
                               gate_changed=bool((new ^ old) & 8) if address == 0x6f else None,
                               group_relative_frame_bracket=[previous[1] - request, following[1] - request],
                               group_instruction_bracket=[previous[0], following[0]],
                               group_width_bracket=[previous[3], following[3]],
                               prior_program_words=[f'{program[(pc + n) & 0xffff]:04x}' for n in range(-4, 0)],
                               program_word_at_observer=f'{program[pc]:04x}'))
            old = new
    if address != 0x6f:
        return report
    # Cross-check the tracked value against every observed group in the
    # bracket, not only the beginning and end. Equal instruction counts can
    # bracket an intra-instruction observation in either order.
    cursor, old = seed_index, lower[2]
    for instruction, _, value, _ in rows:
        if not lower[0] <= instruction < upper[0]:
            continue
        while cursor < end and writes[cursor]['instruction'] < instruction:
            old = writes[cursor]['value']
            cursor += 1
        if value != old and not (cursor < end and writes[cursor]['instruction'] == instruction
                                 and value == writes[cursor]['value']):
            raise ValueError('006F trace disagrees with a descrambler observation')
    return report


def audit(folder):
    result = json.loads((folder / 'result.json').read_text())
    with (folder / 'imodem-upstream-descrambler.jsonl').open() as f:
        records = [json.loads(line) for line in f]
    rx = decode_native(iter(records), include_raw_runs=True)
    ack = audit_upstream(result, rx)
    request = ack['rate_request_line_frame']
    program = struct.unpack('<65536H', (folder / 'dsp-program.bin').read_bytes())
    writes = result['imodem']['dsp_data_trace']
    if not writes:
        raise ValueError('no I-modem DSP writes captured')
    address = writes[0]['address']
    changes = inspect_writes(records, writes, request, program, address=address)
    return dict(**ack, imodem_phase_write_address=f'{address:04x}', imodem_phase_changes=changes,
                transport=audit_transport(folder, result['bridge'], request))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.folder), indent=2))
    except (KeyError, OSError, ValueError, struct.error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
