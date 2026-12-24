#!/usr/bin/env python3
"""Measure separate versus fused native timer/UART service CPU and exact state.

Run with PYTHONPATH=. python tools/bench_packed_board.py from the project root.
This is a scheduler microbenchmark, not a full modem speed measurement.
"""
import argparse
from dataclasses import fields
from time import process_time
from courier_emu.timers import TimerBlock, Timer
from courier_emu.uart import EbSerial, B0CMP, S0CON, S0TBUF, S0STS


def trial(fused, polls):
    timers = TimerBlock()
    timers.enable_packed_tick()
    uart = EbSerial(timed_transmit=True)
    uart.write(B0CMP, 2, 0x8015)
    uart.write(S0CON, 2, 0x21)
    for i, timer in enumerate(timers.timers):
        timer.control = 0xa001 if i != 1 else 0
        timer.compare_a = 25200 if i == 0 else 12800
    start = process_time()
    for i in range(polls):
        now = i * 64
        if fused:
            result = timers.tick_packed_board(uart, now)
            if result != 2:
                if not result:
                    timers.tick(now)
                uart.advance(now, timers.timebase.cycles_per_instruction)
        else:
            timers.tick(now)
            uart.advance(now, timers.timebase.cycles_per_instruction)
        if i % 11 == 0:
            uart.write(S0TBUF, 2, i & 255)
        if i % 7 == 0 and uart.pending:
            uart.take_interrupt()
            uart.read(S0STS, 2)
        if i % 127 == 0:
            timers.take_interrupt()
    elapsed = process_time() - start
    state = ([tuple(getattr(t, f.name) for f in fields(Timer)) for t in timers.timers],
             timers._pending, tuple(getattr(uart, f.name) for f in fields(EbSerial)))
    return elapsed, state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--polls", type=int, default=1000000)
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()
    for i in range(args.trials):
        order = (False, True) if i % 2 == 0 else (True, False)
        results = {mode: trial(mode, args.polls) for mode in order}
        separate, fused = results[False], results[True]
        assert separate[1] == fused[1]
        print(f"separate={separate[0]:.6f}s fused={fused[0]:.6f}s "
              f"reduction={100*(1-fused[0]/separate[0]):.1f}% exact", flush=True)


if __name__ == "__main__":
    main()
