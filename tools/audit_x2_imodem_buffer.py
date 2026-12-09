#!/usr/bin/env python3
"""Compare the demapped but unread upstream bits against the analog source."""
import argparse
import json
from pathlib import Path
import struct

from tools.analyze_upstream_gate import analyze as decode_native
from tools.audit_x2_imodem_phase import inspect_writes
from tools.audit_x2_promotion_bearer import audit_transport
from tools.audit_x2_upstream_tx import audit as audit_upstream
from tools.decode_imodem_startup import inspect as decode_downstream
from tools.decode_server_training_e import descramble
from tools.imodem_receive_boundary import hdlc_events
from tools.imodem_upstream_gate import BUFFER_FIELDS


def bit_ring(row, start, width):
    return [(row[11 + (i & 127) // 16] >> (i & 15)) & 1 for i in range(start, start + width)]


def replay_unread(regular_rows, unread):
    """Hypothetically drain only actual recovered data, never training bits."""
    plain, raw = [], []
    for row in regular_rows:
        size = row[7]
        plain.extend((row[2] >> i) & 1 for i in range(size))
        raw.extend((row[6] >> i) & 1 for i in range(size))
    if len(raw) < 23:
        return None
    suffix = descramble(raw[-23:] + [int(v) for v in unread], tap=5)
    split = len(plain)
    return dict(added_plain_bits=''.join(map(str, suffix)),
                newly_completed_crc_frames=[e['complete_hex'] for e in hdlc_events(plain + suffix)
                                            if e['crc_valid'] and e['end_bit'] > split])


def inspect_buffer(records, phase, comparison):
    if not records or records[0].get('fields') != list(BUFFER_FIELDS):
        raise ValueError('expected the extended I-modem ring profile')
    exits = [p for p in phase if p['old'] == 'ba16' and p['new'] == 'b8b6']
    if len(exits) != 1:
        raise ValueError('expected one native BA16-to-B8B6 transition')
    switch = exits[0]
    records = [r for r in records if r['type'] == 'bits']
    left, right = switch['group_instruction_bracket']
    regular = next((r for r in records if r['row'][0] == left), None)
    training = next((r for r in records if r['row'][0] == right), None)
    if not regular or not training:
        raise ValueError('missing receive groups around the switch')
    pre, post = regular['row'], training['row']
    if (pre[7] != 8 or pre[10] != 0xba16 or post[7] != 2 or post[10] != 0xb8b6
            or any(not 0 <= v <= 127 for v in (*pre[8:10], *post[8:10]))
            or any(not 0 <= word <= 65535 for word in (*pre[11:], *post[11:]))):
        raise ValueError('unrecognized regular-to-training ring state')
    write, read = pre[8:10]
    previous = bit_ring(pre, read - 8, 8)
    previous_octet = sum(bit << i for i, bit in enumerate(previous))
    if previous_octet != pre[6] & 0xff:
        raise ValueError('ring word disagrees with last C09D descrambler input')
    unread = (write - read) & 127
    tail = ''.join(map(str, bit_ring(pre, read, unread)))
    boundary = (comparison or {}).get('first_two_bit_group', {})
    expected = boundary.get('analog_continuation', '')
    qualified = (boundary.get('imodem_instruction') == right and boundary.get('regular_prefix_matches')
                 and len(expected) >= unread and unread > 0)
    prefix = [r['row'] for r in records if regular['frame'] - 3 <= r['frame'] <= regular['frame']
              and r['row'][0] <= left and r['row'][10] == 0xba16]
    restored = next((r['row'] for r in records if r['row'][0] > right and r['row'][10] == 0xba16), None)
    before_restore = None
    if restored:
        before_restore = next(r['row'] for r in reversed(records) if r['row'][0] < restored[0])
    return dict(selector_change_instruction=switch['instruction'], regular_group_instruction=left,
                first_training_group_instruction=right, last_regular_octet=f'{previous_octet:02x}',
                pre_switch_write_cursor=write, pre_switch_read_cursor=read,
                unread_bits_before_switch=tail, unread_complete_octets=unread // 8,
                first_training_write_read_cursors=post[8:10],
                unread_ring_bits_still_present=(tail == ''.join(map(str, bit_ring(post, read, unread))))
                if unread else None,
                training_group_bits=''.join(str((post[6] >> k) & 1) for k in range(2)),
                last_training_write_read_cursors=before_restore[8:10] if before_restore else None,
                resumed_regular_write_read_cursors=restored[8:10] if restored else None,
                unread_bits_still_present_at_last_training=(tail == ''.join(map(str, bit_ring(before_restore, read, unread))))
                if before_restore and unread else None,
                source_comparison_qualified=bool(qualified),
                analog_continuation=expected if qualified else None,
                unread_matches_analog_continuation=(expected[:unread] == tail) if qualified else None,
                offline_drain_control=replay_unread(prefix, tail))


def audit(folder):
    result = json.loads((folder / 'result.json').read_text())
    with (folder / 'imodem-upstream-descrambler.jsonl').open() as f:
        records = [json.loads(line) for line in f]
    rx = decode_native(iter(records), include_raw_runs=True)
    if rx['capture']['gaps']:
        raise ValueError('receive-bit capture has gaps')
    upstream = audit_upstream(result, rx)
    frame = upstream['rate_request_line_frame']
    program = struct.unpack('<65536H', (folder / 'dsp-program.bin').read_bytes())
    phase = inspect_writes(records, result['imodem']['dsp_data_trace'], frame, program, address=0x32f)
    transport = audit_transport(folder, result['bridge'], frame)
    # This capture slot is used by analog TX, not analog pre-gate RX.
    # Independently decode the bounded startup PCM and compare at CPU only.
    near = frame * 160 - transport['downstream']['fixed_destination_offset_samples']
    waveform_error = None
    try:
        waveform = decode_downstream((folder / 'imodem-tx.g711').read_bytes(),
                                     start_sample=near - 12000, end_sample=near + 1280)
    except ValueError as exc:
        waveform, waveform_error = {'events': []}, str(exc)
    seq = upstream['analog_rx_gap']['after']['ns']
    analog = result['analog']['rom_link_errors']['lapm_trace']['packets']
    downstream = []
    for e in waveform['events']:
        if not e['crc_valid'] or e['decoded'].get('ns') != seq or e['end_group_sample'] < near - 25 * 160:
            continue
        digest = e['frame_sha256']
        downstream.append(dict(decoded=e['decoded'], frame_sha256=digest,
                               relative_source_sample_span=[e['first_group_sample'] - near, e['end_group_sample'] - near],
                               analog_cpu_relative_frames=[p['line_frame'] - frame for p in analog
                                   if p['kind'] == 'rx_crc_gate' and p.get('firmware_crc_valid')
                                   and p.get('ring_crc_matches_firmware') and p.get('frame_sha256') == digest]))
    return dict(**upstream, imodem_phase_changes=phase, transport=transport,
                downstream_startup_decode_error=waveform_error,
                downstream_resuming_ns_startup_waveform_witnesses=downstream,
                buffer_handoff=inspect_buffer(records, phase, upstream['analog_tx_dequeue']['raw_tail_from_last_exact_neighbor']))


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
