"""Check timer hot-path updates against the old quotient/remainder model."""
import random
from courier_emu import timers


def reference_advance(t, tick):
    if not t.enabled or not t.counts_internally:
        t.origin = tick
        return
    elapsed = tick - t.origin
    if elapsed <= 0:
        return
    wraps, t.count = divmod(t.count + elapsed, t.period)
    t.origin = tick
    if not wraps:
        return
    t.max_counts += wraps
    t.control |= timers.CONTROL_MAX_COUNT
    if not t.continuous:
        t.control &= ~timers.CONTROL_ENABLE
        t.count = 0


def test_advance_randomized_state_equivalence():
    rng = random.Random(186)
    for index in range(128):
        actual = timers.Timer(index % 3)
        expected = timers.Timer(index % 3)
        tick = 0
        for _ in range(2000):
            if rng.randrange(10) == 0:
                field = rng.choice(("control", "compare_a", "compare_b", "count"))
                value = rng.randrange(65536)
                actual.write(field, value)
                expected.write(field, value)
            else:
                tick += rng.randrange(600_000)
                actual.advance(tick)
                reference_advance(expected, tick)
            assert vars(actual) == vars(expected)
