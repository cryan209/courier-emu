import random

import pytest

from courier_emu.resample import CUTOFF, HALF_TAPS, PHASES, TAPS, _kernel_for
from tools.audit_x2_analog_dac import carrier_to_dac, fit_bounded_dac, mixer_store, summarize


def test_native_mixer_replay_keeps_signed_words_and_store_shift():
    # @42=300, @43=-100, @76=200, @77=400, @0F=-7, @7B=1.
    row = [0] * 8 + [300, 65536 - 100, 200, 400, 65536 - 7, 1, 0]
    acc = (16384 + 2 * (300 * 200 + 100 * 400) - (7 << 15)) & 0xffffffff
    assert mixer_store(row) == (acc, (acc >> 15) & 0xffff)


def test_mixer_alignment_never_shifts_to_hide_a_sample_slip_at_promotion():
    rng = random.Random(71)
    carrier = [rng.randrange(-500, 500) for _ in range(1200)]
    dac = [0] * 40 + [2*x for x in carrier]
    dac.insert(40 + 630, 0)
    result = carrier_to_dac(carrier, dac, 580, 580, switch=630)
    assert result['native_delay_samples'] == 40
    assert result['calibration']['gain'] == 2
    assert result['last_32_startup_samples']['correlation'] == 1
    assert result['first_32_promotion_samples']['correlation'] < 0.5


def test_dac_alignment_stays_fixed_after_calibration_and_detects_a_mutation():
    rng = random.Random(42)
    raw = [rng.randrange(-2000, 2000) for _ in range(2300)]
    kernel = _kernel_for(CUTOFF * 8000 / (2 * 9600))
    position = 250.22
    line = []
    for i in range(1200):
        center, phase = divmod(round((position + 1.2 * i) * PHASES), PHASES)
        base = center - HALF_TAPS + 1
        line.append(round(sum(a*b for a, b in zip(raw[base:base + TAPS], kernel[phase]))))
    line[500] += 120
    start, errors = fit_bounded_dac(raw, line, 9600, 0)
    assert start == pytest.approx(position, abs=1 / PHASES)
    assert summarize(errors, 96, 400)['max_error'] <= 1
    assert abs(errors[500]) > 115
    assert summarize(errors, 550, 650)['max_error'] <= 1
