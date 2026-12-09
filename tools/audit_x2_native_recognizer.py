#!/usr/bin/env python3
"""Order verified native promotion recognition against the downstream marker."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import wave

from tools.audit_x2_downstream_transition import load, pattern_hits, report_run
from tools.audit_x2_pattern_boundary import inspect as inspect_original


def marker_witness(capture, prefix):
    hits = pattern_hits(capture['bits'], prefix, aligned=True)
    if not hits:
        raise ValueError('no downstream marker in the CRC-locked source')
    rx = report_run(capture, hits[0])['analog_rx_witness']
    if (rx['verdict'] != 'aligned' or rx['matching_144_bit_prefix_positions_relative_to_marker'] != [0]
            or rx['first_bit_mismatch_relative_to_marker'] != 144):
        raise ValueError('no fixed-offset analog witness through the marker')
    return rx


def original_order(folder, directory, marker):
    files = (folder/'result.json', directory/'analog-dsp-program.bin', directory/'analog-dsp-first-exec.bin')
    data = [p.read_bytes() for p in files]
    native = inspect_original(json.loads(data[0]), struct.unpack('<65536H', data[1]),
                              struct.unpack('<65536Q', data[2]))
    if (marker['receive_gate_close_instruction'] != native['gate_close']['instruction']
            or marker['native_followup_write_instruction'] != native['promotion_followup_write']['instruction']):
        raise ValueError('native landmarks do not match the PCM/bit witness call')
    match = native['promotion_four_match_instruction']
    return dict(input_sha256={p.name: sha256(raw).hexdigest() for p, raw in zip(files, data)},
                gate_close_instruction=marker['receive_gate_close_instruction'],
                marker_first_instruction=marker['marker_first_instruction'],
                native_four_match_instruction=match,
                marker_last_instruction=marker['marker_last_instruction'],
                native_four_match_relative_to_marker_first=match-marker['marker_first_instruction'],
                native_followup_write_instruction=marker['native_followup_write_instruction'])


def trace_phases(rows):
    # Native PC entries carry ACC before executing the opcode, but have
    # no instruction timestamps. Match the order; never treat PC entries
    # and shifted-word stores as one-to-one until independently checked.
    landmarks = ((0xf7e0, 0x5e80), (0xf80e, 0x9003), (0xf836, 0x7e80), (0xf851, 0x5e80))
    positions = [i for i, row in enumerate(rows) if (row.get('pc'), row.get('op')) in landmarks]
    order = [(rows[i]['pc'], rows[i]['op']) for i in positions]
    windows = [i for i in range(len(order)-2) if tuple(order[i:i+3]) == landmarks[1:]]
    if len(windows) != 1:
        raise ValueError('bounded PC trace lacks one unambiguous native recognition and follow-up')
    i = windows[0]
    match, accepted, followup = positions[i:i+3]
    if i == 0:
        gate = None  # The ring may have evicted the early closure.
    elif order[i-1] == landmarks[0]:
        gate = positions[i-1]
    else:
        raise ValueError('ambiguous first-phase PC trace prefix')
    first_phase = rows[gate if gate is not None else 0:match]
    count = [row['acc'] for row in first_phase if row.get('pc') == 0xf802 and row.get('op') == 0xba04]
    if not count or count[-1] != 4 or any(n not in range(5) for n in count):
        raise ValueError('invalid first-phase match count')
    return dict(gate_close_pc_retained=gate is not None, first_phase_compares=len(count), first_phase_match_count_changes=[
                    dict(compare_index=i, count=n) for i, n in enumerate(count) if not i or n != count[i-1]],
                followup_compare_calls=sum(row.get('pc') == 0xf830 for row in rows[match:accepted]),
                followup_branch_executed=rows[followup]['pc'] == 0xf851)


def time_positive_compares(rows, stores, marker_first):
    """Tie a bounded PC subsequence to the same exact native data-write words."""
    comparisons = [(r['pc'], r['acc'] & 0xffff) for r in rows
                   if (r.get('pc'), r.get('op')) in ((0xf7fc, 0x5f60), (0xf830, 0x5f60))]
    hits = [i for i, read in enumerate(comparisons) if read == (0xf7fc, 0x71c7)]
    if not hits:
        raise ValueError('did not retain a first-phase compare showing the expected word')
    followups = [i for i, (pc, word) in enumerate(comparisons) if pc == 0xf830 and word in (0x71f8, 0x8e07)]
    if len(followups) != 1 or hits[-1] >= followups[0]:
        raise ValueError('follow-up comparison was missing or ambiguous')
    first, stop = max(0, hits[0]-8), followups[0]+1
    values = [word for _, word in comparisons[first:stop]]
    writes = [w['value'] for w in stores]
    offsets = [i for i in range(len(writes)-len(values)+1) if writes[i:i+len(values)] == values]
    if len(offsets) != 1:
        raise ValueError('PC comparison words do not uniquely match consecutive clocked stores')
    offset = offsets[0]
    return [dict(compare_pc=comparisons[i][0], word=comparisons[i][1],
                 store_instruction=stores[offset+i-first]['instruction'],
                 store_instruction_relative_to_marker_first=stores[offset+i-first]['instruction']-marker_first)
            for i in [*hits, *followups]]


def request_scoped(folder, marker):
    result = json.loads((folder/'result.json').read_bytes())
    event, = result['analog']['rom_link_errors']['rate_trace']['events']
    native = event['native_recognizer']
    first, last = marker['marker_first_instruction'], marker['marker_last_instruction']
    writes = native['writes']
    if (not native['start_instruction'] < first <= last < native['end_instruction']
            or any(w['address'] != 0x360 or not native['start_instruction'] <= w['instruction'] <
                   native['end_instruction'] for w in writes)
            or any(a['instruction'] > b['instruction'] for a, b in zip(writes, writes[1:]))):
        raise ValueError('shift-register write watch not on the bounded receiver clock')
    # F7D5 SACL @60 is the second RETD delay slot; the native write
    # watch reports that slot rather than the normal next instruction.
    shifted = [w for w in writes if w['pc'] == 0xf7d5]
    if not shifted or not shifted[0]['instruction'] < first < shifted[-1]['instruction']:
        raise ValueError('native shift-register watch does not bracket marker onset')
    return dict(traffic_verified=result['traffic_verified'], diagnostics_verified=result['diagnostics_verified'],
                record_gap_deciseconds={key: row['max_gap_frames']
                                        for key, row in result['traffic']['windows'].items()},
                diagnostic_errors={name: (result.get(f'{name}_link_diagnostics') or {}).get('error')
                                   for name in ('analog', 'imodem')},
                marker_first_instruction=first, marker_last_instruction=last,
                retained_scoped_write_count=len(writes), retained_pc_rows=len(native['pc_trace']),
                first_retained_shift_store_relative_to_marker_first=shifted[0]['instruction']-first,
                expected_word_shift_stores_before_marker=sum(
                    w['instruction'] < first and w['value'] == 0x71c7 for w in shifted),
                **trace_phases(native['pc_trace']),
                timed_comparator_accumulator_word_stores=time_positive_compares(native['pc_trace'], shifted, first))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('transition_report', type=Path)
    parser.add_argument('--first-exec-dir', type=Path,
                        help='use original coverage and gate watch instead of request-scoped rings')
    args = parser.parse_args()
    try:
        evidence = args.transition_report.read_bytes()
        prefix = list(map(int, json.loads(evidence)['first_shared_groups_bits_lsb_first']))
        if len(prefix) != 144:
            raise ValueError('expected six 24-bit groups')
        capture = load(args.folder)
        marker = marker_witness(capture, prefix)
        observation = (original_order(args.folder, args.first_exec_dir, marker) if args.first_exec_dir
                       else request_scoped(args.folder, marker))
        print(json.dumps(dict(raw_capture_path=str(args.folder), trace_marker_sha256=sha256(evidence).hexdigest(),
                              capture_inputs_sha256=capture['metadata']['input_sha256'], **observation), indent=2))
    except (OSError, KeyError, ValueError, struct.error, wave.Error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
