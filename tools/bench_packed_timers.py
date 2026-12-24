#!/usr/bin/env python3
"""Compare timer scheduler CPU time and final state with native packed storage.

Run from the repository root with PYTHONPATH=. python tools/bench_packed_timers.py.
This exercises the same 64-instruction poll interval as a Courier ROM with XF.
It is an isolated timer benchmark, not a modem/guest performance measurement.
"""
import argparse
from dataclasses import fields
from time import process_time

from courier_emu.timers import (
    CONTROL_CONTINUOUS, CONTROL_ENABLE, CONTROL_INTERRUPT, Timer, TimerBlock,
)


def trial(mode, polls):
    block = TimerBlock()
    if mode == "dict":
        block.enable_native_tick()
    else:
        block.enable_packed_tick()
        assert hasattr(block, "_packed_storage"), "packed kernel unavailable"
    for i, timer in enumerate(block.timers):
        timer.control = (CONTROL_ENABLE | CONTROL_INTERRUPT | CONTROL_CONTINUOUS) if i != 1 else 0
        timer.compare_a = 25200 if i == 0 else 12800
    start = process_time()
    for i in range(polls):
        block.tick(i * 64)
        if i % 127 == 0:
            block.take_interrupt()
    elapsed = process_time() - start
    state = ([tuple(getattr(t, f.name) for f in fields(Timer)) for t in block.timers],
             block._pending, block.status())
    return elapsed, state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--polls", type=int, default=1000000)
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()
    for i in range(args.trials):
        modes = ("dict", "packed") if i % 2 == 0 else ("packed", "dict")
        result = {mode: trial(mode, args.polls) for mode in modes}
        a, b = result["dict"], result["packed"]
        assert a[1] == b[1], "timer/IRQ state mismatch"
        print(f"dict={a[0]:.6f}s packed={b[0]:.6f}s "
              f"reduction={100 * (1 - b[0] / a[0]):.1f}% exact")


if __name__ == "__main__":
    main()
