#!/usr/bin/env python3
"""Replay the analog carrier arithmetic and DAC-to-line conversion at promotion."""
import argparse
import json
from math import sqrt
from pathlib import Path
import struct

from courier_emu.resample import CUTOFF, HALF_TAPS, PHASES, TAPS, _kernel_for
from courier_emu.rom_rate_trace import TX_MIXER_CAPTURE
from tools.analyze_rate_trace import merge_captures
from tools.analyze_upstream_gate import analyze as decode_upstream
from tools.audit_x2_promotion_bearer import _linear_wave, audit_transport
from tools.audit_x2_imodem_phase import inspect_writes
from tools.audit_x2_upstream_symbols import signed


def mixer_store(row):
    # B436/B437 seeds the accumulator and adds the previous multiply from
    # B434. B438/B439 subtract the orthogonal product, then B43B adds @0F.
    cos, sin, u, v, input_word, rounding = map(signed, row[8:14])
    accum = ((rounding << 14) + 2 * (cos * u - sin * v) + (input_word << 15)) & 0xffffffff
    return accum, (accum >> 15) & 0xffff


def regular_carrier_sample(row):
    # B430..B435 produces @47 before the separate receive/echo accumulator
    # in B436..B43C. It mixes the captured transmit FIR I/Q with the same
    # two oscillator words, but is not itself the DAC word.
    i, q = map(signed, row[5:7])
    cos, sin = map(signed, row[8:10])
    rounding = signed(row[13])
    return signed((((rounding << 14) + 2 * (cos * i - sin * q)) >> 15) & 0xffff)


def inspect_mixer(trace, *, include_rows=False):
    pc, _, _, cells, dp = TX_MIXER_CAPTURE
    if (not trace.get('signature_verified') or trace.get('bit_source') != 'tx_mixer'
            or trace.get('bit_pc') != pc or trace.get('bit_addresses') != list(cells)):
        raise ValueError('unsupported mixer trace')
    event, = trace['events']
    if not event.get('capture_complete'):
        raise ValueError('incomplete mixer trace')
    snapshots = event['snapshots']
    origin = snapshots[0]['dsp']['cycles']
    runs, skipped = merge_captures([*event.get('pre_request_bit_snapshots', ()), *snapshots], row_width=5 + len(cells))
    if not runs:
        raise ValueError('no mixer rows')
    counts = dict(before_request=0, after_request=0)
    mismatches, first, switch = 0, None, None
    for run in runs:
        previous = None
        for row in run:
            if row[3] != dp or not all(0 <= word < 65536 for word in row[5:]):
                raise ValueError('invalid mixer row')
            relative = row[1] - origin
            continuation = row[14]
            if previous in (0xafc9, 0xb006) and continuation == 0xaeab and switch is None:
                switch = relative
            previous = continuation
            counts['before_request' if relative < 0 else 'after_request'] += 1
            acc, store = mixer_store(row)
            if acc != row[2] or store != row[7]:
                mismatches += 1
                if first is None:
                    first = dict(relative_cycle=relative, expected_acc=acc, observed_acc=row[2],
                                 expected_word=store, observed_word=row[7])
    return dict(request_line_frame=event['line_frame'], capture_runs=len(runs), unverified_snapshots=skipped,
                compared_rows=counts, mismatches=mismatches, first_mismatch=first,
                first_promotion_continuation_relative_cycle=switch,
                **({'raw_run': runs[0]} if include_rows and len(runs) == 1 else {}))


def fit_bounded_dac(samples, line, rate, line_anchor):
    """Fit delay and phase only before promotion; hold both fixed afterwards."""
    if not 7000 <= rate <= 11000 or len(samples) < 1500:
        raise ValueError('unsupported DAC rate or short capture')
    step = rate / 8000
    if not 0 <= line_anchor < line_anchor + 96 <= len(line):
        raise ValueError('invalid line calibration window')
    expected = line[line_anchor:line_anchor + 96]
    if len(set(expected)) < 32:
        raise ValueError('unusable line calibration window')
    # Search only the part of the DAC capture that can also leave 80 ms for
    # forward validation. Use a cheap approximate interpolator to locate the
    # point; independently replay the full FIR at the refined position.
    def linear(pos):
        n = int(pos)
        frac = pos - n
        return samples[n] * (1 - frac) + samples[n + 1] * frac

    high = int(len(samples) - HALF_TAPS - 640 * step)
    low = HALF_TAPS + 1
    if high <= low:
        raise ValueError('insufficient DAC replay span')
    candidates = sorted((sum((linear(start / 2 + k * step) - expected[k]) ** 2 for k in range(0, 96, 2)), start / 2)
                        for start in range(2 * low, 2 * high))
    coarse = candidates[0][1]
    # Require a unique pre-transition match, not an arbitrary phase of a
    # repeated training tone. Adjacent near-equal positions are the same peak.
    rival = next((cost for cost, pos in candidates if abs(pos - coarse) > 2), None)
    if rival is None or rival <= candidates[0][0] * 1.2:
        raise ValueError('ambiguous line delay')
    kernel = _kernel_for(CUTOFF * min(rate, 8000) / (2 * rate))

    def render(position):
        quantized = round(position * PHASES)
        center, phase = divmod(quantized, PHASES)
        base = center - (HALF_TAPS - 1)
        if base < 0 or base + TAPS > len(samples):
            raise ValueError('replay falls outside DAC recording')
        value = sum(a * b for a, b in zip(kernel[phase], samples[base:base + TAPS]))
        return max(-32768, min(32767, round(value)))

    def cost(position):
        return sum((render(position + k * step) - expected[k]) ** 2 for k in range(0, 96, 3))

    _, center = min((cost(p), p) for p in (coarse + i / PHASES for i in range(-384, 385)))
    # Successive output instants can be on different sides of a rounded
    # kernel phase. Fit more finely than a single phase-table bin.
    _, position = min((cost(p), p) for p in (center + i / (8 * PHASES) for i in range(-12, 13)))
    count = min(len(line) - line_anchor, int((len(samples) - HALF_TAPS - 2 - position) / step))
    errors = [render(position + k * step) - line[line_anchor + k] for k in range(count)]
    return position, errors


def summarize(errors, start, end):
    selected = errors[start:end]
    if not selected:
        raise ValueError('empty DAC replay window')
    return dict(compared_samples=len(selected), exact_samples=selected.count(0),
                max_error=max(map(abs, selected)), rms_error=round(sqrt(sum(e*e for e in selected) / len(selected)), 4))


def carrier_to_dac(carrier, dac, first, native_center, *, switch=None):
    """Compare at one pre-fitted integer delay and one gain, with no re-fit."""
    if first < 400 or len(carrier) - first < 400:
        raise ValueError('insufficient mixer pre-roll or follow-up')
    shift = native_center - first
    left, right = first - 400, first - 80
    x = carrier[left:right]
    norm = sum(a*a for a in x)
    if not norm:
        raise ValueError('zero carrier calibration energy')

    def stats(a, b, delay, gain=None):
        i = a + shift + delay
        j = b + shift + delay
        if not (0 <= a < b <= len(carrier) and 0 <= i < j <= len(dac)):
            raise ValueError('mixer window outside native DAC capture')
        x, y = carrier[a:b], dac[i:j]
        xy = sum(u*v for u, v in zip(x, y))
        xx, yy = sum(u*u for u in x), sum(v*v for v in y)
        if not xx or not yy:
            raise ValueError('empty mixer correlation energy')
        if gain is None:
            gain = xy / xx
        corr = xy / sqrt(xx * yy)
        residual = sqrt(sum((gain*u-v)**2 for u, v in zip(x, y)) / yy)
        return dict(samples=b-a, gain=gain, correlation=round(corr, 8), relative_rms_error=round(residual, 8),
                    peak_error=round(max(abs(gain*u-v) for u, v in zip(x, y)), 2))

    delay, fit = max(((n, stats(left, right, n)) for n in range(-64, 65)),
                     key=lambda item: item[1]['correlation'])
    if fit['correlation'] < 0.9:
        raise ValueError('no coherent carrier-to-DAC alignment before promotion')
    return dict(native_delay_samples=delay, calibration=fit,
                held_out_startup=stats(right, first, delay, fit['gain']),
                held_out_promotion=stats(first, first + 400, delay, fit['gain']),
                last_32_startup_samples=stats(switch - 32, switch, delay, fit['gain']) if switch else None,
                first_32_promotion_samples=stats(switch, switch + 32, delay, fit['gain']) if switch else None)


def audit(folder):
    result = json.loads((folder / 'result.json').read_text())
    trace = result['analog']['rom_link_errors']['rate_trace']
    mixer = inspect_mixer(trace, include_rows=True)
    rows = mixer.pop('raw_run', None)
    if rows is None:
        raise ValueError('mixer-to-DAC alignment needs one continuous capture run')
    request, = trace['events']
    capture = request['native_dac_capture']
    start, end, samples = capture['start'], capture['end'], capture['samples']
    clocks = capture['clock_events']
    if (not (0 <= start < request['native_dac_request_index'] < end)
            or len(samples) != end - start or any(not -32768 <= sample <= 32767 for sample in samples)
            or not clocks or clocks[0][0] > start
            or any(a[0] >= b[0] for a, b in zip(clocks, clocks[1:]))
            or any(start < index < end for index, _ in clocks)):
        raise ValueError('invalid or retuned DAC replay span')
    rate = [value for index, value in clocks if index <= start][-1]
    frame = request['line_frame']
    line = _linear_wave(folder / 'analog-tx.wav')
    anchor = frame * 160 - 320
    fitted, errors = fit_bounded_dac(samples, line, rate, anchor)
    cover = min(len(errors), 320 + 8 * 160)
    first = mixer['compared_rows']['before_request']
    switch = next((i for i in range(first, len(rows)) if rows[i][14] == 0xaeab), None)
    alignment = carrier_to_dac([regular_carrier_sample(row) for row in rows], samples, first,
                               request['native_dac_request_index'] - start, switch=switch)
    with (folder / 'imodem-upstream-descrambler.jsonl').open() as source:
        observed = [json.loads(line) for line in source]
    rx = decode_upstream(iter(observed))
    if any(rx['capture'].get(k) != v for k, v in result['imodem']['upstream_descrambler_trace'].items()):
        raise ValueError('unmatched I-modem descrambler summary')
    phase = None
    if writes := result['imodem'].get('dsp_data_trace'):
        words = struct.unpack('<65536H', (folder / 'dsp-program.bin').read_bytes())
        phase = inspect_writes(observed, writes, frame, words, address=writes[0]['address'])
    malformed = [dict(kind=e['kind'], header_hex=e['header_hex'],
                      relative_frame_range=[e['first_observed_line_frame'] - frame, e['last_observed_line_frame'] - frame])
                 for e in rx['events'] if not e['crc_valid'] and 0 <= e['first_observed_line_frame'] - frame < 20]
    return dict(traffic_verified=result['traffic_verified'], diagnostics_verified=result['diagnostics_verified'],
                analog_mixer=mixer, carrier_to_dac=alignment, imodem_phase_changes=phase,
                imodem_capture_gaps=rx['capture']['gaps'], imodem_malformed_near_request=malformed, dac_replay=dict(input_rate=rate, native_sample_span=[start, end],
                    comparison_relative_sample_span=[-320, cover - 320], fitted_first_native_index=start + fitted,
                    native_request_index=request['native_dac_request_index'],
                    fitted_native_index_at_request_line_frame=start + fitted + 320 * rate / 8000,
                    calibration=summarize(errors, 0, 96), held_out_startup=summarize(errors, 96, 320),
                    held_out_promotion=summarize(errors, 320, cover)),
                transport=audit_transport(folder, result['bridge'], frame),
                interpretation='DAC replay fits one delay and phase before promotion. Carrier arithmetic and '
                               'DAC replay are separate checks; neither independently decodes V.34 symbols.')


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
