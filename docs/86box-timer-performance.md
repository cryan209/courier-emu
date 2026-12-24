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

## Experimental native three-timer poll

Set `COURIER_NATIVE_TIMER_TICK=1` to use the existing C++ interpreter
extension for the three-timer periodic poll. This does not switch either
processor's emulation engine. The Python timer model continues to own
register reads/writes, clock conversion, interrupt arbitration, and status;
the C++ kernel updates the same timer objects and pending IRQ list in one
call. Unusual timer lists, subclasses, out-of-range values, and unsupported
state decline before mutation and use the Python reference. With the switch
unset the original Python method is unchanged.

A randomized 100,000-operation test checks real register reads/writes,
advancement and interrupt dequeue ordering against Python, and asserts the
native path accepted more than 50,000 polls. Separate tests verify huge
origins fall back without partial updates and a replaced timer is not stale.

Three alternating one-million-poll process-CPU-time comparisons with two
continuous timers and one disabled timer took 0.806/0.629, 0.895/0.623,
and 0.887/0.593 seconds (Python/native). Both variants produced the same
3,765 and 1,757 max counts and pending IRQs 8 and 19. These measure only
the timer block, not complete modem throughput. 83 focused tests passed,
3 skipped.

Four fresh signal-socket V.90 runs with the original 403 board 2 firmware
sent the same deterministic 32 KiB binary file through LAPM. The native
runs took 12.524 s (heavily contended host), 6.010 s and 5.960 s; a Python
control ran in 6.495 s. All payloads matched, and both G.711 streams were
identical (199,920 octets per direction) across all four runs and the
earlier timer reference. Each carried 256 full 128-byte I frames over
5.339 s with zero retries, REJ, RNR or FCS errors. The faster two native
runs achieved 43.62 and 43.98 kbps of payload in wall time, but CPU load
varied and this is not a guaranteed throughput gain. These were the
direct serial-socket harness, not new Win95 HTTP runs. Native tick remains
opt-in until end-to-end Win95 testing.

### Windows 95 native-timer integration regression

With the experimental kernel enabled, the isolated Windows 95 486 guest
enumerated the internal Courier, sent its normal AT initialization over
COM2, dialled the local v90modem answerer, negotiated V.90 52,000/31,200
and LAPM, and established PPP with PAP and IPCP. The actual Windows
Winsock test fetched two deterministic binary files through the guest's
modem (no guest NIC). Both files were read back from the test guest's
disk and matched the HTTP server's original bytes exactly.

| Payload | Native timer guest time | Payload rate | Exact |
| --- | ---: | ---: | --- |
| 16 KiB | 7.622 s | 17.20 kbps | Yes |
| 64 KiB | 40.598 s | 12.91 kbps | Yes |

PPP reported zero FCS errors. The answerer's LAPM trace contained 693
I frames, zero retries, REJ, RNR, SREJ or bad FCS. The main downstream
64 KiB transfer burst contained 542 I frames and 69,305 information octets
over 10.783 s of sample-derived time (~51.4 kbps), versus a previous
Python trace of 539 frames, 68,979 octets over 11.272 s (~49.0 kbps).
The Windows client took 40.598 s for the 64 KiB file despite the near
line-rate modem burst, compared with previous 27–31 s controls. Host
load and execution timing varied; the native timer passed functional
integration but did not establish an application throughput improvement.
Keep the kernel opt-in. Focus further work on the board scheduler,
execution pacing and application wall-clock versus simulated line time.
