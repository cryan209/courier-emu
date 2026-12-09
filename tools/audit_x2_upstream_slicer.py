#!/usr/bin/env python3
"""Summarize native I-modem upstream symbol-decision residuals near promotion."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median

from tools.audit_x2_promotion_bearer import audit_transport
from tools.audit_x2_upstream_shaper import inspect_shaper
from tools.audit_x2_upstream_symbols import inspect_symbols, signed
from tools.imodem_upstream_gate import SLICER_FIELDS, SLICER_PC, SLICER_SIGNATURE


def inspect_slicer(records, summary, origin):
    header = next(records, {})
    pc = f'{SLICER_PC:04x}'
    if (header.get('type') != 'header' or header.get('pc') != pc
            or header.get('fields') != list(SLICER_FIELDS)
            or header.get('signature') != [f'{word:04x}' for word in SLICER_SIGNATURE]):
        raise ValueError('unsupported slicer capture header')
    windows = defaultdict(list)
    rows, gaps, last_frame, last_instruction, last_cycle, end = 0, 0, -1, -1, -1, None
    for record in records:
        if end is not None:
            raise ValueError('unexpected record after slicer capture footer')
        kind = record['type']
        if kind == 'end':
            end = record
            continue
        frame = record['frame']
        if frame < last_frame:
            raise ValueError('slicer frame counter regressed')
        last_frame = frame
        if kind == 'gap':
            gaps += 1
            continue
        if kind != 'bits':
            raise ValueError('unexpected slicer record type')
        row = record['row']
        if (len(row) != len(SLICER_FIELDS) or row[3] != 6 or row[0] <= last_instruction
                or row[1] <= last_cycle or not all(0 <= val <= 65535 for val in row[5:])):
            raise ValueError('invalid slicer row or regressed DSP counter')
        last_instruction, last_cycle = row[:2]
        rows += 1
        relative = frame - origin
        if -25 <= relative <= 35:
            values = [signed(v) for v in row[6:10]]
            windows[relative].append((sum(v*v for v in values), bool(row[5] & 8), row[10:12], row[1]))
    if (not end or not end.get('armed') or not end.get('done') or end.get('error') or not rows
            or rows != end['rows'] or gaps != end['gaps']
            or not summary or any(end.get(k) != v for k, v in summary.items())):
        raise ValueError('missing, failed or incomplete slicer capture')
    baseline = [energy for frame, groups in windows.items() if -25 <= frame < -5
                for energy, gate, _, _ in groups if gate]
    if not baseline:
        raise ValueError('no open-gate pre-promotion baseline')
    maximum = max(baseline)
    return dict(capture_rows=rows, capture_gaps=gaps, baseline_rows=len(baseline),
                baseline_median_error_energy=median(baseline), baseline_max_error_energy=maximum,
                windows=[dict(relative_frame=frame, groups=len(values),
                              open_gate_groups=sum(gate for _, gate, _, _ in values),
                              median_error_energy=median(e for e, _, _, _ in values),
                              max_error_energy=max(e for e, _, _, _ in values),
                              groups_above_baseline_max=sum(e > maximum for e, _, _, _ in values),
                              open_groups_above_baseline_max=sum(e > maximum and gate
                                                                 for e, gate, _, _ in values),
                              first_bit_ring_cursors=values[0][2], last_bit_ring_cursors=values[-1][2],
                              first_cycle=values[0][3], last_cycle=values[-1][3])
                         for frame, values in sorted(windows.items())])


def audit(folder):
    result = json.loads((folder / 'result.json').read_text())
    trace = result['analog']['rom_link_errors']['rate_trace']
    is_shaper = trace.get('bit_source') == 'tx_shaper'
    analog = inspect_shaper(trace) if is_shaper else inspect_symbols(trace)
    frame = analog['request_line_frame']
    with (folder / 'imodem-upstream-slicer.jsonl').open() as source:
        slicer = inspect_slicer((json.loads(line) for line in source), result['imodem']['upstream_slicer_trace'], frame)
    return dict(traffic_verified=result['traffic_verified'], diagnostics_verified=result['diagnostics_verified'],
                **{'analog_shaper' if is_shaper else 'analog_symbols': analog},
                imodem_slicer=slicer, transport=audit_transport(folder, result['bridge'], frame),
                interpretation='Native residuals are decision-directed distances, not independently known symbol '
                               'errors. This hook reports only the active BD90 path and cannot qualify an HDLC frame.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.folder), indent=2))
    except (KeyError, OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
