#!/usr/bin/env python3
"""Measure the regular analog upstream mapper's cadence across x2 promotion."""
import argparse
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
from statistics import median

from courier_emu.rom_rate_trace import TX_SYMBOL_CAPTURE, TX_SYMBOL_RING_CAPTURE
from tools.analyze_rate_trace import merge_captures
from tools.analyze_upstream_gate import analyze as decode_upstream
from tools.audit_x2_promotion_bearer import _linear_wave, audit_transport
from tools.audit_x2_upstream_tx import raw_continuation, raw_mismatch_location
from tools.decode_server_training_e import descramble
from tools.imodem_receive_boundary import hdlc_events


def signed(word):
    return word - 65536 if word & 32768 else word


def inspect_symbols(trace, *, include_raw=False):
    source = trace.get('bit_source')
    captures = {'tx_symbol': TX_SYMBOL_CAPTURE, 'tx_symbol_ring': TX_SYMBOL_RING_CAPTURE}
    if source not in captures:
        raise ValueError('expected a 403 upstream symbol profile')
    pc, _, _, fields, dp = captures[source]
    if (not trace.get('signature_verified')
            or trace.get('bit_pc') != pc or trace.get('bit_addresses') != list(fields)):
        raise ValueError('expected a signature-checked 403 upstream symbol capture')
    request, = trace['events']
    if not request.get('capture_complete'):
        raise ValueError('incomplete symbol capture')
    snapshots = request['snapshots']
    origin = snapshots[0]['dsp']['cycles']
    runs, unverified = merge_captures([*request.get('pre_request_bit_snapshots', []), *snapshots],
                                     row_width=5 + len(fields))
    if not runs:
        raise ValueError('no symbol rows captured')
    for run in runs:
        if any(row[3] != dp or not all(0 <= value <= 65535 for value in row[5:])
               or any(value > 127 for value in row[7:9]) for row in run):
            raise ValueError('unsupported symbol row')
        if any(a[1] >= b[1] for a, b in zip(run, run[1:])):
            raise ValueError('symbol cycle counter failed to advance')
    all_rows = [r for run in runs for r in run]
    before = [b[1] - a[1] for run in runs for a, b in zip(run, run[1:]) if b[1] < origin]
    if not before:
        raise ValueError('no complete symbol interval before the request')
    tail = runs[-1][-12:]
    phases = []
    for run in runs:
        phase = None
        for point in run:
            # @48 is observed after the current point was selected. Some
            # callbacks install the *next* routine before handing off to B08C.
            if phase is None or phase['continuation'] != f'{point[9]:04x}':
                phase = dict(continuation=f'{point[9]:04x}', symbols=0,
                             first_relative_cycle=point[1] - origin, first_cursors=point[7:9])
                phases.append(phase)
            phase.update(symbols=phase['symbols'] + 1, last_relative_cycle=point[1] - origin,
                         last_cursors=point[7:9])
    # The steady data path alternates AFC9/B006. Preserve boundary rows
    # and transitions near promotion, not hundreds of pre-request alternations.
    phase_near = [p for p in phases if p['last_relative_cycle'] >= -200_000
                  and (p['first_relative_cycle'] < 600_000 or p['continuation'] not in ('afc9', 'b006'))]
    ring = inspect_ring(runs, origin, include_raw=include_raw) if source == 'tx_symbol_ring' else None
    return {
        'request_line_frame': request['line_frame'],
        'runs': [dict(symbols=len(run), relative_cycle_span=[run[0][1] - origin, run[-1][1] - origin])
                 for run in runs],
        'unverified_snapshots': unverified,
        'symbols_after_request_snapshot': sum(r[1] >= origin for r in all_rows),
        'median_pre_request_cycles_per_symbol': median(before),
        'max_pre_request_cycles_between_symbols': max(before),
        'gate_word_runs': [[r[1] - origin, f'{r[10]:04x}'] for i, r in enumerate(all_rows)
                           if i == 0 or r[10] != all_rows[i - 1][10]],
        'mapper_continuations_near_request': phase_near,
        'ring_at_mapper_switch': ring,
        'terminal_points': [dict(relative_cycles=r[1] - origin, iq=[signed(r[5]), signed(r[6])],
                                 read_cursor=r[7], write_cursor=r[8], mapping_phase=r[9]) for r in tail],
        'post_request_snapshot_cycles': snapshots[-1]['dsp']['cycles'] - origin,
    }


def ring_bits(row, start, width):
    return [(row[11 + (i & 127) // 16] >> (i & 15)) & 1 for i in range(start, start + width)]


def inspect_ring(runs, origin, *, include_raw=False):
    """Split consumed bits from unread bits where the data mapper yields."""
    regular = (0xafc9, 0xb006)
    for run in runs:
        for switch in range(1, len(run)):
            old, new = run[switch - 1:switch + 1]
            if not (old[9] in regular and new[9] == 0xaeab and new[1] >= origin):
                continue
            if old[7:9] != new[7:9] or old[11:] != new[11:]:
                raise ValueError('ring changed during the observed mapper switch')
            start = switch - 1
            while start and run[start - 1][9] in regular:
                start -= 1
            bits = []
            for a, b in zip(run[start:switch - 1], run[start + 1:switch]):
                consumed = (b[7] - a[7]) & 127
                remain = (b[8] - b[7]) & 127
                # Reject ambiguity instead of inventing bits across a wrap or
                # cursor reset. The active mapper reads at most ~33 in a row.
                if consumed > 64 or consumed + remain > 127:
                    raise ValueError('ambiguous ring cursor between mapped symbols')
                overlap = min(consumed, (a[8] - a[7]) & 127)
                if ring_bits(a, a[7], overlap) != ring_bits(b, a[7], overlap):
                    raise ValueError('ring overlap disagrees across mapped symbols')
                bits.extend(ring_bits(b, a[7], consumed))
            unread = (old[8] - old[7]) & 127
            tail = ring_bits(old, old[7], unread)
            if len(bits) < 23:
                raise ValueError('insufficient consumed bits for scrambler history')
            decoded = descramble(bits + tail, tap=5)
            split = len(bits) - 23
            events = hdlc_events(decoded)
            if len({event['complete_hex'] for event in events
                    if event['crc_valid'] and event['end_bit'] <= split}) < 2:
                raise ValueError('ring reconstruction lacks two distinct CRC-valid frames')
            freeze_end = new
            for point in run[switch + 1:]:
                if point[7:9] != new[7:9] or point[11:] != new[11:]:
                    break
                freeze_end = point
            return dict(first_alternate_relative_cycle=new[1] - origin, read_cursor=old[7],
                        frozen_until_relative_cycle=freeze_end[1] - origin,
                        write_cursor=old[8], unread_bits=unread,
                        unread_descrambled_bits=''.join(map(str, decoded[split:])),
                        complete_unread_or_crossing_frames=[e for e in events if e['end_bit'] > split],
                        last_complete_consumed_frames=[e for e in events if e['crc_valid']
                                                       and e['end_bit'] <= split][-5:],
                        **({'raw': bits + tail, 'read_boundary_raw_bit': len(bits)} if include_raw else {}))
    return None


def inspect_pcm(samples, center):
    # Inspect the waveform, not just its equality across the bridge. These
    # window statistics do not independently decode V.34 symbols.
    block = 80  # 10 ms at 8 kHz
    start, end = center - 80 * 4, center + 80 * 30
    if start < 0 or end > len(samples):
        raise ValueError('truncated PCM around request')
    windows = []
    for base in range(start, end, block):
        data = samples[base:base + block]
        windows.append(dict(relative_sample=base - center, rms=round(sqrt(sum(x*x for x in data) / block), 2),
                            peak=max(map(abs, data)), distinct_values=len(set(data))))
    return windows


def shared_pcm(left, right, left_request, right_request):
    """Find one exact nonconstant anchor, then extend without realigning."""
    anchor = left_request + 640
    length = 160
    bound = 320
    if not (0 <= anchor < anchor + length <= len(left)
            and 0 <= right_request + 640 - bound < right_request + 640 + length + bound <= len(right)):
        raise ValueError('truncated PCM around cross-call anchor')
    needle = left[anchor:anchor + length]
    if len(set(needle)) < 3:
        raise ValueError('unusable cross-call PCM anchor')
    matches = [i for i in range(right_request + 640 - bound, right_request + 641 + bound)
               if right[i:i + length] == needle]
    if len(matches) != 1:
        raise ValueError('no unique cross-call PCM anchor')
    offset = matches[0] - anchor
    start, end = anchor, anchor + length
    while start > max(0, -offset) and left[start - 1] == right[start - 1 + offset]:
        start -= 1
    while end < min(len(left), len(right) - offset) and left[end] == right[end + offset]:
        end += 1
    return dict(samples=end - start, sample_rate=8000,
                left_relative_sample_span=[start - left_request, end - left_request],
                right_relative_sample_span=[start + offset - right_request, end + offset - right_request])


def compare_recordings(folder, other, frame):
    result = json.loads((other / 'result.json').read_text())
    trace = result['analog']['rom_link_errors']['rate_trace']
    request, = trace['events']
    return shared_pcm(_linear_wave(folder / 'analog-tx.wav'), _linear_wave(other / 'analog-tx.wav'),
                      frame * 160, request['line_frame'] * 160)


def audit(folder):
    result = json.loads((folder / 'result.json').read_text())
    symbols = inspect_symbols(result['analog']['rom_link_errors']['rate_trace'], include_raw=True)
    frame = symbols['request_line_frame']
    transport = audit_transport(folder, result['bridge'], frame)
    pcm = inspect_pcm(_linear_wave(folder / 'analog-tx.wav'), frame * 160)
    with (folder / 'imodem-upstream-descrambler.jsonl').open() as stream:
        rx = decode_upstream((json.loads(line) for line in stream),
                             include_raw_runs=symbols['ring_at_mapper_switch'] is not None)
    summary = result['imodem']['upstream_descrambler_trace']
    fields = ('pc', 'armed', 'done', 'rows', 'gaps', 'origin_frame', 'transitions')
    if summary['pc'] != '9096' or any(summary[k] != rx['capture'][k] for k in fields):
        raise ValueError('upstream trace summary does not match pair result')
    ring = symbols['ring_at_mapper_switch']
    if ring:
        raw, split = ring.pop('raw'), ring.pop('read_boundary_raw_bit')
        ring['consumed_suffix_alignment'] = None
        for tx in reversed(ring['last_complete_consumed_frames']):
            digest = sha256(bytes.fromhex(tx['complete_hex'])).hexdigest()
            witnesses = [event for event in rx['events'] if event['crc_valid'] and event['frame_sha256'] == digest
                         and -25 <= event['first_observed_line_frame'] - frame < 25]
            if len(witnesses) != 1:
                continue
            witness = witnesses[0]
            anchor = tx['start_bit'] + 23
            comparison = raw_continuation(raw, rx['raw_runs'][witness['run']], anchor, witness['start_bit'], len(raw))
            comparison.update(raw_mismatch_location(comparison, rx, witness, frame))
            ring['consumed_suffix_alignment'] = dict(anchor_header_hex=tx['complete_hex'][:16],
                                                    read_boundary_from_anchor=split - anchor, **comparison)
            break
    near = [dict(relative_frame_range=[e['first_observed_line_frame'] - frame,
                                       e['last_observed_line_frame'] - frame],
                 kind=e['kind'], crc_valid=e['crc_valid'], header_hex=e['header_hex'],
                 closed_gate_groups=e['closed_gate_groups']) for e in rx['events']
            if 0 <= e['first_observed_line_frame'] - frame < 20]
    return dict(traffic_verified=result['traffic_verified'], diagnostics_verified=result['diagnostics_verified'],
                analog_symbols=symbols, analog_pcm_10ms=pcm, transport=transport,
                imodem_capture_gaps=rx['capture']['gaps'], imodem_pre_gate_near_request=near,
                interpretation='B08C observes the regular mapper path, not all possible PCM sources. '
                               'PCM energy cannot establish that the intended symbols were emitted.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--compare-pcm', action='append', default=[], type=Path,
                        help='compare the promotion waveform with another pair capture')
    args = parser.parse_args()
    try:
        report = audit(args.folder)
        frame = report['analog_symbols']['request_line_frame']
        report['cross_call_shared_pcm'] = {str(other): compare_recordings(args.folder, other, frame)
                                           for other in args.compare_pcm}
    except (KeyError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
