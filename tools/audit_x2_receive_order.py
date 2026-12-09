#!/usr/bin/env python3
"""Distinguish a verified analog CRC arrival from an in-order LAPM receive."""
import argparse
from bisect import bisect_left, bisect_right
import json
from pathlib import Path

from courier_emu.rom import CourierRom
from tools.compare_lapm_promotion import compare_window

VR = 0x0b78
VR_WRITER_NEXT_PC = 0x8d624
ROM_PATH = Path('dumps/courier-board-21210-capture-403/courier-board.rom')
ORDER_SIGNATURES = {
    0x8d60e: bytes.fromhex('8ac2d0e83a06780b752ec6067e0b00fec0247fa2780b'),
    0x8d646: bytes.fromhex('8a1ec203e89e77f6067e0b017401c3c606650b01'),
}


def verify_receive_order(rom):
    if any(rom.at(pc, len(sig)) != sig for pc, sig in ORDER_SIGNATURES.items()):
        raise ValueError('unrecognized 403 LAPM receive-sequence handler')


def inspect_order(trace, start, end):
    """Require the original V(R) writer after this packet, before the next hook."""
    if not trace.get('signature_verified') or trace.get('profile') != '403':
        raise ValueError('expected a signature-verified analog 403 trace')
    packets, states, counts = trace['packets'], trace['states'], trace['counts']
    if (len(states) != counts.get('state_change', 0) or counts.get('unexpected_ds_writes_excluded')
            or counts.get('unexpected_ds_packets_excluded')):
        raise ValueError('receive-sequence state is incomplete')
    if not packets or packets[-1]['line_frame'] < end:
        raise ValueError('no subsequent packet hook beyond the analysis window')
    vr_writes = [w for w in states if w['offset'] == VR]
    packet_order = [p.get('cpu_retired') for p in packets]
    write_order = [w.get('cpu_retired') for w in vr_writes]
    for order in (packet_order, write_order):
        if any(not isinstance(v, int) for v in order) or any(a > b for a, b in zip(order, order[1:])):
            raise ValueError('missing or nonmonotonic retired-instruction order')
    confirmed, out_of_order, uncertain = [], [], []
    for i, p in enumerate(packets[:-1]):
        hdr = p.get('decoded', {})
        if (not start <= p['line_frame'] < end or p['kind'] != 'rx_crc_gate'
                or not p.get('firmware_crc_valid') or not p.get('ring_crc_matches_firmware')
                or hdr.get('type') != 'I'):
            continue
        state = bytes.fromhex(p['state_hex'])
        offset = VR - p['state_base']
        if not 0 <= offset < len(state) or state[offset] > 127 or not 0 <= hdr['ns'] <= 127:
            raise ValueError('unrecognized LAPM receive-sequence state')
        expected, ns = state[offset], hdr['ns']
        event = dict(line_frame=p['line_frame'], cpu_retired=packet_order[i], ns=ns, expected_ns=expected,
                     frame_sha256=p.get('frame_sha256'))
        low = bisect_right(write_order, packet_order[i])
        high = bisect_left(write_order, packet_order[i+1])
        changes = vr_writes[low:high]
        if ns == expected and len(changes) == 1 and (changes[0]['old'], changes[0]['value'],
                changes[0]['pc_observed'], changes[0]['size']) == (ns, (ns+1)&127, VR_WRITER_NEXT_PC, 1):
            confirmed.append(dict(**event, vr_write_retired=changes[0]['cpu_retired'],
                                  vr_write_line_frame=changes[0]['line_frame']))
        elif ns != expected and not changes:
            out_of_order.append(event)
        else:
            uncertain.append(event)
    return dict(confirmed=confirmed, out_of_order=out_of_order, uncertain=uncertain)


def audit(result, rom):
    verify_receive_order(rom)
    comparison = compare_window(result)
    anchor = comparison['rate_request_line_frame']
    start, end = (anchor + v for v in comparison['relative_window'])
    samples = comparison['line_frame_samples']
    trace = result['analog']['rom_link_errors']['lapm_trace']
    report = inspect_order(trace, start, end)
    before, after = max(zip(report['confirmed'], report['confirmed'][1:]),
                        key=lambda pair: pair[1]['vr_write_line_frame'] - pair[0]['vr_write_line_frame'],
                        default=(None, None))
    gap = None
    if before is not None:
        delta = after['vr_write_line_frame'] - before['vr_write_line_frame']
        inside = lambda e: before['vr_write_retired'] < e['cpu_retired'] < after['cpu_retired']
        uncertain = [e for e in report['uncertain'] if inside(e)]
        gap = dict(seconds_between_confirmed_advances=delta * samples / 8000,
                   before=before, after=after, out_of_order_in_gap=[e for e in report['out_of_order'] if inside(e)],
                   uncertain_in_gap=uncertain)
    return dict(rate_request_line_frame=anchor, line_frame_samples=samples,
                traffic_verified=comparison['traffic_verified'], diagnostics_verified=comparison['diagnostics_verified'],
                crc_arrival_gap=comparison['endpoints']['analog']['longest_completed_i_gaps_at_least_half_second']['rx'],
                analog_order_counts={k: len(v) for k, v in report.items()}, longest_receive_advance_gap=gap,
                interpretation='Confirmed V(R) advance is protocol receive progress, not verified DTE delivery. '
                               'A CRC-valid out-of-order frame does not end that gap. '
                               'Unconfirmed arrivals are retained rather than treated as dropped.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result', type=Path)
    parser.add_argument('--rom', type=Path, default=ROM_PATH)
    args = parser.parse_args()
    try:
        print(json.dumps(audit(json.loads(args.result.read_text()), CourierRom.load(args.rom)), indent=2))
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
