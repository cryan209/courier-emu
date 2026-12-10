#!/usr/bin/env python3
"""Check original-frame CPU reception in the disposable paced x2 RX lab."""
from argparse import ArgumentParser
from bisect import bisect_left, bisect_right
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import wave

from courier_emu.rom import CourierRom
from tools.analyze_rate_gate import analyze as gate_analysis
from tools.analyze_upstream_gate import analyze as decode_native
from tools.audit_x2_downstream_transition import load, pattern_hits, report_run
from tools.audit_x2_promotion_bearer import _upstream_ack
from tools.audit_x2_receive_order import VR, audit as receive_order_audit, inspect_order, verify_receive_order
from tools.compare_lapm_promotion import promotion_window
from tools.imodem_receive_boundary import hdlc_events
from tools.replay_x2_native_drain import split_pending

STAMP = re.compile(r'^LAB_PACED_RX (\S+) instruction=(\d+) emitted=(\d+) first=(\d+) last=(\d+) queued=(\d+)$', re.M)
ARM = re.compile(r'^LAB_PACED_RX armed instruction=(\d+)$', re.M)


def native_cpu_clock(timeline, snapshots):
    # Request snapshots are same-core samples (5 ms nominal); the longer
    # clock timeline can be coarser. Combine only actual clock observations.
    points = sorted({(r['dsp_instructions'], r['cpu_instructions']) for r in timeline}
                    | {(s['dsp']['instructions'], s['cpu_instructions']) for s in snapshots})
    if not points or any(a[1] > b[1] for a, b in zip(points, points[1:])):
        raise ValueError('native and CPU clock observations are not monotonic')
    dsp, cpu = zip(*points)

    def bound(instruction):
        low, high = bisect_left(dsp, instruction)-1, bisect_right(dsp, instruction)
        if low < 0 or high == len(dsp):
            raise ValueError('missing strict same-core CPU bracket')
        return {'lower': {'cpu_instructions': cpu[low]}, 'upper': {'cpu_instructions': cpu[high]}}

    return bound


def report_frames(events, source_counts, *, arm, last, packet_rows, confirmed, clock, reopen):
    frames = []
    for e in events:
        key = e['frame_sha256']
        if (not e['crc_valid'] or e['decoded']['type'] != 'I' or source_counts[key] != 1
                or e['last_group_instruction'] <= arm):
            continue
        digest_matches = [p for p in packet_rows if p['frame_sha256'] == key]
        on_time, ambiguous = [], []
        for packet in digest_matches:
            arrival = packet['cpu_instructions']
            if clock(e['last_group_instruction'])['upper']['cpu_instructions'] < arrival < reopen:
                on_time.append(packet)
            elif arrival < reopen:
                ambiguous.append(packet)
        advance = confirmed.get(on_time[0]['cpu_retired']) if len(on_time) == 1 and not ambiguous else None
        status = ('not_fed_by_aged_path' if e['last_group_instruction'] > last else
                  'original_advanced_vr' if advance is not None and advance['cpu_instructions'] < reopen else
                  'crc_without_verified_progress' if on_time else
                  'uncertain_clock_order' if ambiguous else 'no_original_cpu_match')
        frames.append(dict(ns=e['decoded']['ns'], frame_sha256=key, status=status,
                           closing_flag_first_instruction=e['closing_flag_first_group_instruction'],
                           closing_flag_last_instruction=e['last_group_instruction'],
                           vr_write=advance,
                           exact_cpu_line_frames=[p['line_frame'] for p in digest_matches],
                           cpu_before_reopen=[dict(line_frame=p['line_frame'], cpu_retired=p['cpu_retired'])
                                              for p in on_time]))
    return frames


def audit(folder, marker, rom, *, expected_reserve=32):
    raw = (folder/'result.json').read_bytes()
    result = json.loads(raw)
    analog = result['analog']
    log_path = folder/'analog-stderr.log'
    native_log = log_path.read_text(errors='replace')
    arms, stamps = ARM.findall(native_log), STAMP.findall(native_log)
    base = dict(raw_capture_path=str(folder), traffic_verified=result['traffic_verified'],
                diagnostics_verified=result['diagnostics_verified'],
                record_gap_deciseconds={k: v['max_gap_frames'] for k, v in result['traffic']['windows'].items()},
                diagnostic_errors={k: (result.get(f'{k}_link_diagnostics') or {}).get('error')
                                   for k in ('analog', 'imodem')},
                analog_log_sha256=sha256(log_path.read_bytes()).hexdigest(),
                result_sha256=sha256(raw).hexdigest())
    if len(arms) != 1 or len(stamps) != 1:
        return dict(base, verdict='no_single_lab_epoch', arm_markers=arms, terminal_markers=stamps)
    arm = int(arms[0])
    reason, end, emitted, first, last, queued = stamps[0]
    end, emitted, first, last, queued = map(int, (end, emitted, first, last, queued))
    lab = dict(arm_instruction=arm, end_instruction=end, reason=reason, emitted_groups=emitted,
               first_input_instruction=first, last_input_instruction=last, queued_groups=queued)
    if reason != 'native-followup' or not emitted or queued != expected_reserve:
        return dict(base, verdict='lab_path_did_not_finish', lab=lab)
    t = load(folder)
    hits = pattern_hits(t['bits'], marker, aligned=True)
    witness = report_run(t, hits[0] if hits else None)['analog_rx_witness']
    if (witness['verdict'] != 'aligned' or witness['matching_144_bit_prefix_positions_relative_to_marker'] != [0]
            or witness['first_bit_mismatch_relative_to_marker'] != 144
            or (arm, end) != (witness['receive_gate_close_instruction'], witness['native_followup_write_instruction'])):
        return dict(base, verdict='no_same_core_native_marker_witness', lab=lab, witness=witness)
    groups = [inst for _, inst in t['analog_rx']['raw_groups']]
    passed = [i for i in groups if first <= i <= last]
    if (len(passed) != emitted or passed[0] != first or passed[-1] != last
            or not arm < first <= last < witness['marker_first_instruction'] < end):
        return dict(base, verdict='unsafe_or_unaccounted_group_range', lab=lab, witness=witness)
    # Verify that every retained raw group after arm up to F851 is accounted
    # for by either the pre-marker aged prefix or the discarded reserve.
    rx = t['analog_rx']
    pending = [rx['raw_bits'][lo:hi] for (lo, inst), hi in zip(
        rx['raw_groups'], [lo for lo, _ in rx['raw_groups'][1:]] + [len(rx['raw_bits'])]) if last < inst < end]
    if [i for i in groups if arm < i < end][:emitted] != passed or len(pending) != queued:
        return dict(base, verdict='lab_prefix_or_reserve_mismatch', lab=lab, witness=witness)
    idle, reason = split_pending(pending, marker)
    if idle is None:
        return dict(base, verdict='no_idle_boundary_in_held_reserve', lab=lab, witness=witness,
                    reserve_verdict=reason)
    gate, = gate_analysis(analog)['requests']
    timeline = analog['rom_link_errors']['clock_timeline']
    rows = [r for r in timeline if r['epoch'] == gate['core_epoch']]
    event, = analog['rom_link_errors']['rate_trace']['events']
    clock = native_cpu_clock(rows, event['snapshots'])
    reopen = gate['reopen_clock']['lower']['cpu_instructions']
    trace = analog['rom_link_errors']['lapm_trace']
    samples = t['metadata']['line_frame_samples']
    before, after = promotion_window(samples)
    frame = t['metadata']['rate_request_line_frame']
    verify_receive_order(rom)
    order = inspect_order(trace, frame-before, frame+after)
    packets = [p for p in trace['packets'] if frame-before <= p['line_frame'] < frame+after
               and p['kind'] == 'rx_crc_gate' and p.get('firmware_crc_valid')
               and p.get('ring_crc_matches_firmware') and p.get('frame_sha256')]
    source = Counter(sha256(bytes.fromhex(e['complete_hex'])).hexdigest()
                     for e in hdlc_events(t['bits']) if e['crc_valid'])
    raw_old = [e for e in rx['events'] if e['last_group_instruction'] < witness['marker_first_instruction']]
    last_valid = max((e['last_group_instruction'] for e in raw_old
                      if e['crc_valid'] and source[e['frame_sha256']] == 1), default=None)
    trailing_groups = sum(last_valid < i < end for i in groups) if last_valid is not None else None
    vr_rows = {w['cpu_retired']: w for w in trace['states'] if w['offset'] == VR}
    confirmed = {r['cpu_retired']: {k: vr_rows[r['vr_write_retired']][k]
                 for k in ('cpu_instructions', 'cpu_retired', 'line_frame', 'old', 'value')}
                 for r in order['confirmed']}
    frames = report_frames(raw_old, source, arm=arm, last=last, packet_rows=packets,
                           confirmed=confirmed, clock=clock, reopen=reopen)
    upstream = None
    tap = folder/'imodem-upstream-gate.jsonl'
    if frames and tap.exists():
        try:
            with tap.open() as stream:
                decoded = decode_native(json.loads(line) for line in stream)
            upstream = _upstream_ack(result, decoded, frame, (frames[-1]['ns']+1) & 127, frame_samples=samples)
        except (OSError, KeyError, ValueError) as exc:
            upstream = {'evidence_error': str(exc)}
    native_tx = folder/'imodem-downstream-source.jsonl'
    if frames and native_tx.exists():
        with native_tx.open() as stream:
            decoded = decode_native(json.loads(line) for line in stream)
        retained = result['imodem']['downstream_source_trace']
        if (decoded['direction'] != 'downstream' or decoded['capture']['gaps']
                or any(decoded['capture'][k] != retained[k] for k in retained)):
            raise ValueError('downstream native UART-independent source witness is incomplete')
        source_hashes = Counter(e['frame_sha256'] for e in decoded['events'] if e['crc_valid']
                               and frame-before <= e['last_observed_line_frame'] < frame+before)
        for old in frames:
            old['native_source_exact_matches_near_request'] = source_hashes[old['frame_sha256']]
    order_report = receive_order_audit(result, rom)
    return dict(base, verdict='audited', lab=lab, rate_request_line_frame=frame,
                idle_prefix_held_before_marker_bits=idle['marker_in_pending'],
                groups_after_last_valid_flag_before_followup=trailing_groups,
                upstream_ack_for_last_old_frame=upstream,
                analog_receive_order=order_report['longest_receive_advance_gap'],
                input_sha256=t['metadata']['input_sha256'], first_marker_instruction=witness['marker_first_instruction'],
                downstream_transport=t['metadata']['transport'], upstream_transport=t['upstream_transport'],
                stock_reopen_write=gate['reopen_write'],
                original_frames=frames, frame_status_counts=dict(Counter(f['status'] for f in frames)),
                nonunique_or_missing_pcm_hashes=[dict(ns=e['decoded']['ns'], frame_sha256=e['frame_sha256'],
                    pcm_matches=source[e['frame_sha256']]) for e in raw_old if e['crc_valid']
                    and e['decoded']['type'] == 'I' and e['last_group_instruction'] > arm
                    and source[e['frame_sha256']] != 1],
                interpretation='Exact full-frame hashes from startup PCM through original CPU CRC and '
                               'V(R) verification. Same-core raw rows account for the aged prefix and '
                               'held reserve. This is not an upstream ACK or training qualification.')


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument('folder', type=Path)
    p.add_argument('transition_report', type=Path)
    p.add_argument('rom', type=Path)
    p.add_argument('--expected-reserve', type=int, choices=(32, 128, 512), default=32,
                   help='expect the selected lab reserve in 8-bit groups')
    args = p.parse_args()
    try:
        data = json.loads(args.transition_report.read_bytes())
        marker = list(map(int, data['first_shared_groups_bits_lsb_first']))
        print(json.dumps(audit(args.folder, marker, CourierRom.load(args.rom),
                               expected_reserve=args.expected_reserve), indent=2))
    except (OSError, ValueError, KeyError, wave.Error) as exc:
        p.error(str(exc))


if __name__ == '__main__':
    main()
