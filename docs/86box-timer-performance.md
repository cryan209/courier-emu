# Analog Courier timer service performance

The 403 internal Courier signal-aware serial socket was exercised against a
real v90modem digital answerer, 10 ms media frames, DTE 115200 8N1, V.90
52,000/31,200 bps and LAPM. The 32 KiB downstream payload was deterministic
binary (all byte values). A data-only cProfile run found 287,518 periodic
board services and 862,557 calls to Timer.advance; the profile itself changes
host speed, so it is not an elapsed-time benchmark.

Timer.advance now uses the existing control word directly and avoids divmod
when the next max count is not reached. The timer origin, count, control and
max-count tally update identically. No clock ratios, service interval, IRQ
recognition interval or firmware state were changed. The randomized regression
compares 256,000 transitions with the original property/quotient/remainder
model, including direct writes, alternate and external clocks, single-shot
and continuous timers. 104 other focused clock/native/serial tests passed.

On Apple M4 macOS, alternating 1.5-million-advance microbenchmarks took
0.763/0.517, 0.761/0.504, 0.756/0.540 seconds (old/new). This isolates
the timer routine only; it is not a 30% modem speedup.

| Signal socket test | Payload | Data wall time | Bit-exact |
| --- | ---: | ---: | --- |
| Candidate | 32,768 | 8.767 s | Yes |
| Original | 32,768 | 9.630 s | Yes |
| Candidate repeat | 32,768 | 12.095 s | Yes |

The three runs' 199,920 octets of G.711 RX and TX were bit-identical in each
direction. Each had 256 full 128-octet LAPM I-frames spanning 5.339 s
(first-to-last frame start), zero retries, REJ, RNR or bad FCS, and all
32,768 bytes matched the original. Host wall-clock results varied and
do not establish a sustained end-to-end speed increase. Keep the
cooperative service path and existing scheduling defaults.
