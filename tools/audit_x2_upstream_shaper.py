#!/usr/bin/env python3
"""Replay the analog transmit FIR from the observed input histories."""
from collections import Counter

from courier_emu.rom_rate_trace import TX_SHAPER_CAPTURE
from tools.analyze_rate_trace import merge_captures
from tools.audit_x2_upstream_symbols import signed


def fir_result(history, coefficients, rounding):
    # The transmit FIR arm uses SPM 1 (product << 1), adds @7B << 15,
    # and stores the high half.  Keep the same signed coefficients but
    # compute the dot product without running any C5x instructions.
    accum = sum(signed(x) * signed(h) * 2 for x, h in zip(history, coefficients, strict=True))
    return ((accum + (signed(rounding) << 15)) >> 16) & 0xffff


def inspect_shaper(trace):
    pc, _, _, cells, dp = TX_SHAPER_CAPTURE
    if (not trace.get('signature_verified') or trace.get('bit_source') != 'tx_shaper'
            or trace.get('bit_pc') != pc or trace.get('bit_addresses') != list(cells)):
        raise ValueError('expected a signature-checked analog shaper capture')
    request, = trace['events']
    if not request.get('capture_complete'):
        raise ValueError('incomplete shaper capture')
    words = request['shaper_coefficient_words']
    if len(words) != 42 or not all(0 <= word < 65536 for word in words):
        raise ValueError('invalid polyphase filter table')
    snapshots = request['snapshots']
    origin = snapshots[0]['dsp']['cycles']
    runs, unverified = merge_captures([*request.get('pre_request_bit_snapshots', []), *snapshots],
                                     row_width=5 + len(cells))
    if not runs:
        raise ValueError('no shaper rows captured')
    counts, compared, mismatches = Counter(), Counter(), Counter()
    cadence, first_mismatch, history_switches = [], None, []
    for run in runs:
        previous = None
        for a, b in zip(run, run[1:]):
            if a[1] >= b[1]:
                raise ValueError('shaper clock regressed')
            cadence.append(b[1] - a[1])
        for row in run:
            phase, i_out, q_out, rounding, continuation, flags = row[5:11]
            t = row[1] - origin
            if row[3] != dp or phase not in (0, 1, 2) or any(not 0 <= word < 65536 for word in row[5:]):
                raise ValueError('unsupported shaper row')
            counts[phase] += 1
            # The third phase performs MACD/DMOV history updates before the
            # join at B425. Do not present an after-update array as its input.
            if phase != 2:
                coeffs = words[phase*14:phase*14 + 14]
                key = 'before_request' if t < 0 else 'after_request'
                compared[key] += 1
                calculated = [fir_result(row[11:25], coeffs, rounding), fir_result(row[25:39], coeffs, rounding)]
                if calculated != [i_out, q_out]:
                    mismatches[key] += 1
                    if first_mismatch is None:
                        first_mismatch = dict(relative_cycle=t, phase=phase, expected=calculated, observed=[i_out, q_out])
            if previous and previous[9] in (0xafc9, 0xb006) and continuation == 0xaeab:
                # Only list words that remained in the same physical history
                # cell on this first observation, not labels for individual
                # mapped symbols.
                unchanged = sum(a == b for a, b in zip(previous[11:], row[11:]))
                history_switches.append(dict(transition_relative_cycle=t, unchanged_history_cells=unchanged,
                                           phase_before=previous[5], phase_after=phase,
                                           flags_before=f'{previous[10]:04x}', flags_after=f'{flags:04x}'))
            previous = row
    return dict(request_line_frame=request['line_frame'], capture_runs=len(runs), unverified_snapshots=unverified,
                rows_by_phase=dict(counts), compared_rows=dict(compared), mismatched_rows=dict(mismatches),
                first_mismatch=first_mismatch, min_cycles_between_samples=min(cadence, default=None),
                max_cycles_between_samples=max(cadence, default=None), history_switch=history_switches,
                interpretation='Matched FIR rows prove the two filtered baseband outputs, not modulation, DAC '
                               'publication, symbol correctness at the peer, or the third FIR arm.')
