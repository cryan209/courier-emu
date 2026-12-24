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

## Combined native lane event poll (experimental)

Once the native analogue board is running, the supervisor usually has no
boot or overlay events to replay. Set `COURIER_COMBINED_LANE_POLL=1` (with
both native boot and overlay enabled) to make one native query instead of
two Python-to-C++ queries. If either queue or error is nonempty, the
existing boot-then-overlay replay runs unchanged, before the board state
is refreshed. Prebuilt libraries without the new entry point fall back
to the old path. No timing, port, or interrupt behavior is changed.

A NOP-only core test exercises the bootstrap failure, successful first
overlay half and failed overlay commit, and checks the combined query
against both old queries before and after replay. 83 focused tests
passed, 3 skipped. An older prebuilt C5x library also loaded and served
the separate pending queries. Three one-million-empty-poll process CPU
comparisons (separate/combined) were 0.3350/0.1529, 0.3401/0.1499 and
0.3423/0.1520 seconds. This is a reduction in the query overhead, not an
emulator-wide gain.

Four fresh original 403 firmware board 2 V.90 calls via the serial
socket with native timer enabled transferred the same deterministic
32 KiB file. Alternating separate/combined wall time was 6.127/6.444 s
and 6.391/7.152 s. Every payload matched, all eight G.711 streams matched
their respective earlier reference (199,920 octets per direction), and
each contained 256 128-byte LAPM I frames in a 5.339-second line burst
with no retransmissions, RNR, REJ, SREJ or bad FCS. Native boot and
overlay counters were unchanged (6972 and 9896 respectively). The new
query did not improve measured end-to-end transfer speed. It remains
opt-in, not a recommendation to enable it in Windows 95.

Two longer 256 KiB direct serial-socket calls (combined then separate)
also delivered all 262,144 bytes exactly. The combined run took 84.741 s
(24.75 kbps) and the separate run 97.493 s (21.51 kbps), while unrelated
host CPU load varied substantially. Both produced identical complete
510,000-octet G.711 captures in both directions. Each had 2,069 I frames
including 21 extra transmissions above the 2,048 unique 128-byte payload
frames, two recoverable REJ events at the same simulated times, and no
bad FCS, UART overruns, console drops or line fallback frames. The burst
took 41.737 s of line time, about 50.25 kbps of unique payload. Thus the
larger-transfer recovery and timing are independent of the combined
poll switch. The full emulator is not consistently real-time under load;
keep the optimization opt-in and measure frame-level wall/line pacing
rather than changing modulation parameters.

## Fused C5x board-service mailbox observation

`COURIER_NATIVE_MAILBOX_SERVICE=1` combines the regular C5x cycle-budget
step and immediate mailbox/TDM observations in one native call.
The old loop still owns timing, debt repayment, and IRQ scheduling.
The native result includes elapsed instructions/cycles, write count, TDM
state, and the final mailbox tag/word only when the write count advanced.
It does not acknowledge or consume a pending word. The Python histogram
keeps the previous sampling behavior even when multiple writes occur
between observations. Sub-cycle debt, non-ROM cores and old libraries
use the original path; no change to default behavior is requested.

A randomized 5,000-service comparison includes real DSP OUT instructions,
fractional cycle debt, multiple writes per observation, reset epochs and
TDM state transitions. Complete core state, port statistics, debt, CPI
and mailbox histograms matched on every service. The native service was
accepted over 3,000 times. 91 focused tests passed; the two new tests
also passed after adding the utilization counter. A prebuilt earlier
library passed the no-step fallback test.

Three alternating 100,000-service process CPU benchmarks with genuine
mailbox-writing instructions took 0.6532/0.4014, 0.6395/0.4126 and
0.6248/0.4054 seconds (separate/fused), a 35–39% reduction for that
isolated operation. The whole board service has other costs.

Four fresh V.90 52,000/31,200 signal-socket calls using the original
403 board 2 firmware, native timer and combined lane poll transferred
the same 32 KiB binary payload. Separate/fused wall times were
11.522/10.879 s and 11.127/10.858 s under concurrent CPU load. All
payloads and complete 199,920-octet G.711 streams each direction were
identical to the earlier reference. All carried 256 full LAPM I
frames over 5.339 s without retries, REJ, RNR, SREJ or bad FCS.
Each produced 779 observed mailbox messages, identical tag histograms
and ordered mailbox logs, and identical boot/overlay counters. The report
counted 595,944 and 595,948 fused service calls in the enabled runs.
The modest wall-time differences are encouraging but do not establish
a repeatable whole-emulator speed gain under variable load. No new
Windows guest benchmark yet; keep this path opt-in.

## Combined lane-event and DSP-PC snapshot (experimental)

`COURIER_NATIVE_LANE_SNAPSHOT=1` combines the native boot/overlay event and
error check with the current C5x program counter. It is applicable only
when both native boot and overlay paths are enabled and the current DSP
is native. The snapshot receives the actual current core handle, not the
lane model's previously configured pointer; a missing handle is marked
invalid. Pending events/errors still take normal boot-then-overlay replay,
and the PC is reread after replay. No PC is saved across service boundaries.
The lane-live predicate retains the existing boot, launch and loader-PC
guards. Older libraries and unsupported cores keep the previous path.

95 focused tests passed, including native loader errors and overlay
events, explicit replacement of the DSP core, the loader's PC boundaries,
and the not-yet-started loader guard. Three alternating one-million
empty-query process CPU measurements (previous combined pending + PC /
packed snapshot) took 0.5308/0.5242, 0.5696/0.5534, and 0.5485/0.4879 s.
This is a small reduction in isolated query cost.

Four new 32 KiB original 403 board 2 V.90 calls with the three earlier
native options enabled transferred the payload exactly. Separate/snapshot
wall times were 10.382/10.723 s and 10.999/6.454 s under variable
concurrent host load. The two snapshot runs counted 2,478,334 and
2,478,309 accepted snapshots and their full G.711 waveforms matched
the established reference in both directions. The first control
matched too; the second control differed after sample 157,757 on RX and
173,702 on TX, with four additional native overlay strobes and a changed
ordered mailbox log. It still contained exactly the same 256 payload
frames over 5.339 s of line time, no LAPM retry, RNR, REJ, SREJ or FCS
errors, and identical received bytes. The difference occurred with the
new snapshot disabled. All four observed 779 DSP mailbox messages and
6972 boot strobes. The host timing varies too much to infer an
end-to-end improvement from the faster snapshot run. Leave opt-in.

## Profile-guided C5x build (experimental)

The native core already uses threaded C++ dispatch. Measure before assuming
that more aggressive optimization will improve integrated execution.
`tools/build_c5x_pgo.py` builds a separate Clang library without replacing
the normal cached library. Example on macOS (use matching Clang and
llvm-profdata versions):

```sh
python3 tools/build_c5x_pgo.py generate /tmp/c5x-training.dylib
export COURIER_C5X_LIBRARY=/tmp/c5x-training.dylib
export LLVM_PROFILE_FILE=/tmp/c5x-training-%p.profraw
# Run representative modem calls normally, with clean process exit.
xcrun llvm-profdata merge -o /tmp/c5x-training.profdata /tmp/c5x-training-*.profraw
python3 tools/build_c5x_pgo.py use /tmp/c5x-pgo.dylib --profile /tmp/c5x-training.profdata
export COURIER_C5X_LIBRARY=/tmp/c5x-pgo.dylib
# Test independent calls and native instruction/interrupt regressions.
# unset COURIER_C5X_LIBRARY to return to the normal build.
```

On Linux use matching llvm-profdata without xcrun and .so output names.
Use the same source revision for both builds; the tool rejects stale or
missing profile data at compile time and refuses to overwrite existing
libraries. Keep the training profiles and firmware local.

Apple Clang 17 (arm64) instrumented a stock 403 board 2 call with the
native timer, mailbox and lane options enabled. The 32 KiB payload
and G.711 streams matched the established reference, 256 complete
128-byte I frames, zero retries/bad FCS. Front-end profile counts
included 374,470,090 step retirements and 799,950,197 condition snapshots
(including nested/repeated operations); these are execution counts, not
a time breakdown.

Four independent fresh V.90 calls (normal / PGO / normal / PGO)
all negotiated 52,000 downstream, 31,200 upstream and delivered the exact
32 KiB payload with identical full G.711 streams across those four
runs; 256 I frames and 5.339 s of modem line time in each, zero LAPM
retries/REJ/RNR/SREJ/bad FCS. CPU time is the Courier worker's CPU time
(not guest elapsed time); host load and core assignment varied.

| Build | Worker CPU through CONNECT (s) | Worker CPU for data (s) | Data wall (s) |
|---|---:|---:|---:|
| Normal | 25.73 | 5.84 | 5.885 |
| Profile-guided | 26.18 | 5.95 | 5.983 |
| Normal | 32.93 | 7.71 | 7.760 |
| Profile-guided | 32.50 | 6.57 | 6.694 |

The first pair is slightly slower with PGO, the second somewhat faster.
No reliable end-to-end speedup is established. Do not enable by default;
these builds are optional and the test is direct modem-to-modem, not a
Windows guest download.

### Direct XC status-flag packing

The profile pointed to `condition_state()`, used at instruction entry
and cycle accounting. OV, C and TC are initialized or assigned only
0/1 (arithmetic, LST and interrupt-shadow restore). An experimental
build packs them directly without three redundant nonzero comparisons.
It retains the existing delayed-transfer and one-cycle-early XC
semantics. Build it explicitly:

```sh
python3 tools/build_c5x_pgo.py baseline /tmp/c5x-flags.dylib --direct-flags
COURIER_C5X_LIBRARY=/tmp/c5x-flags.dylib python3 -m pytest -q tests/test_c5x_xc_sampling.py
```

The 48 new status-load cases cover every combination of OV, C and TC
and each positive/negative XC predicate. The full focused native suite
passed 229 tests with the direct-flags library and 229 with PGO.
The directly compiled flag experiment and the tool-built version both
passed the same suite.

A synthetic status-load/arithmetic/conditional/store/branch loop ran
40 million requested cycles per comparison. Three alternating normal /
direct-flags process-CPU times were 0.164878/0.157153,
0.158603/0.141586 and 0.146895/0.147515 s, identical final state,
memory and retired instruction/cycle counts. This is a small,
workload-specific improvement, not a universal speedup.

Two further fresh stock 403 V.90 calls using the flag experiment and
normal library respectively delivered the same 32 KiB with matching
full 199,920-byte G.711 streams in both directions. Both had 256 I frames,
5.340 s line time, zero retries, REJ, RNR, SREJ or bad FCS. This paired
run differed in waveform from the earlier PGO pair (first difference
after the CONNECT boundary), not from each other. The worker consumed
5.73 versus 6.58 CPU seconds for data (about 13% less); wall data time
5.761 versus 6.614 s (45.5 versus 39.6 kbps). CPU before CONNECT was
29.18 versus 29.46 s. Each observed 779 mailbox messages, 6972 boot
strobes and 9896 overlay strobes. This single live pair is encouraging
but needs replication, including in the Windows guest. Leave the
compile-time option off by default.

### Windows 95 with all current C++ options

An isolated clone of the previous 486 Windows 95 test disk was booted
with the internal ISA PnP Courier at COM2/IRQ3 and no guest NIC. The
original 403 firmware dialled the local v90modem peer using the normal
Windows Dial-Up Networking initialization. The caller library was the
non-PGO `--direct-flags` build, with native timer, combined lane poll,
fused mailbox service and native lane snapshot enabled. It loaded the
experimental library and reported 2,283,515 native mailbox services
and 9,233,432 lane snapshots.

The Windows Winsock client negotiated V.90 52,000/31,200/LAPM,
authenticated PAP, established IPCP, and received the following local
HTTP files. Both were read back from the actual guest FAT disk after
the test ended and matched the original SHA-256 hashes.

| Payload | Windows elapsed time | Payload rate | Exact |
|---|---:|---:|---|
| 16 KiB | 8.595 s | 15.25 kbps | Yes |
| 64 KiB | 32.116 s | 16.32 kbps | Yes |

Zero PPP FCS errors and 693 LAPM I frames, zero retries, REJ, RNR,
SREJ or bad FCS. The 64 KiB burst contained 542 consecutive I frames,
69,304 information octets over 11.334 s of sample-derived modem time
(48.92 kbps). The 32.116 s guest completion time is 2.83 times the
main modem burst. The preceding native-timer-only run took 40.598 s
for 64 KiB; earlier 10 ms control completed in 27.051 s. The current
host was heavily loaded with unrelated processes, so the single new
run proves stable actual Windows interoperability, not a controlled
speedup. The bottleneck remains outside raw modem line throughput.
Keep the options experimental pending a same-clone CPU-controlled A/B.

### Automated native RAS dial, matched clone test

The [Win95 HTTP smoke tool](../tools/86box_win95_http_smoke/README.md)
now dials with the original guest's RasDialA (ANSI legacy 0x41c struct)
instead of requiring navigation through Dial-Up Networking. It downloads
two files, records guest timing, calls RasHangUpA and logs its result.
The optional Microsoft Networking login still appeared after IPCP and
was cancelled in both runs; the guest's startup/display dialogs were
also handled manually. This is not yet completely unattended. The
host verifier independently walks the FAT16 chains and checks all bytes.

Two clones of the same previous Windows disk ran the same executable,
86Box configuration, firmware, 8N1, V.90 52,000/31,200, 10 ms framing,
and native timer/mailbox/lane options, with only the direct XC flag
build toggled. Both RasDialA and RasHangUpA returned zero and files
were byte-exact. The guest executable rebuilt from the published
source had byte-identical .text to the tested binary.

| Core | 16 KiB guest time | 64 KiB guest time | 64 KiB rate |
|---|---:|---:|---:|
| Normal flag packing | 8.957 s | 26.499 s | 19.79 kbps |
| Direct flag packing | 8.952 s | 35.340 s | 14.84 kbps |

Both had 693 LAPM I frames, no retries, REJ, RNR, SREJ or FCS errors,
and zero PPP FCS errors. In the 64 KiB burst the normal core sent 542
frames / 69,303 information bytes over 11.335 s sample time; direct
flags sent 542 frames / 69,308 information bytes over 11.336 s. Both
were near 49 kbps line time. The earlier manual optimized run was
32.116 s. The isolated interpreter benchmark does not translate into a
demonstrated Windows application speedup. Host load varied and the
optimized run was also sampled, so this is not a clean CPU-controlled
performance comparison. Keep direct flag packing experimental.

A macOS 5 ms interval stack sample during the optimized 64 KiB GET
showed 161 samples on the Courier worker main thread. 31 were in the
fused mailbox C++ service, of which 30 were in C5x run_cycles; 67 had
the Python evaluation loop at the top of the stack. The 86Box
emulation main thread had 127 samples, 94 beneath exec386, including
timer and socket processing. This short, contended sample is not a CPU
time distribution, but confirms real work in both emulator processes.
The next useful optimization is the Python board scheduling boundary
or guest execution/polling, rather than assuming further C5x opcode
changes will fix the entire download rate.

## Combined lane and XF interrupt observation (experimental)

`COURIER_NATIVE_LANE_XF_SNAPSHOT=1` (with the combined lane snapshot
enabled) reads the native lane queue/error state, DSP PC, XF falling-edge
count and reset epoch in one C++ query. It is used only in an online
non-Quad service with no DTE receive byte or active receive wire, no
legacy serial handler, and no pending/in-service INT0. The sample is
passed explicitly through that service, not cached across scheduler
boundaries. An event/error queue requires ordinary replay and invalidates
the observation; a replacement core also requires a fresh read. UART
advance, timer polling, interrupt masks, EOI ordering, XF coalescing and
the original fallback frame clock remain unchanged. Older libraries
without the export retain the earlier path.

The additional `COURIER_VERIFY_LANE_XF_SNAPSHOT=1` debug mode compares
every reused sample with a fresh live core read at the IRQ poll and
raises if the state changed. It is not a performance option.

70 focused tests passed, including native queue/error replay, multiple
XF edges, reset epochs, core replacement, stale-snapshot detection,
frame cadence, timers and DTE flow; older library fallback passed nine
tests with one skipped. Three alternating one-million-query process CPU
measurements (separate/combined) were 1.298/0.986, 1.320/0.955 and
1.308/0.976 s. The isolated query is 24–28% cheaper, not the full service.

Four fresh stock 403 board 2 signal-socket V.90 calls negotiated 52,000
down / 31,200 up and each delivered 32 KiB exactly; 256 I frames, zero
retries, REJ, RNR, SREJ or bad FCS, about 5.34 s line time. All observed
779 mailbox messages, 6972 boot strobes and 9896 overlay strobes.
The verification run captured 250,131 fused lane/XF observations and
successfully compared 245,014 reused samples against live state. The
performance run captured 250,829 fused observations.

| Mode | Worker data CPU (s) | Data wall time (s) |
|---|---:|---:|
| Separate | 9.63 | 9.695 |
| Fused + fresh-read verification | 6.43 | 6.493 |
| Separate | 9.46 | 9.584 |
| Fused | 10.76 | 11.159 |

The host was heavily and variably loaded. Each 199,920-byte PCM direction
matched one of the established earlier full-waveform variants, with the
first control matching the last enabled run and the verification run
matching the second control (different data-start timing by 10 ms).
Neither payload nor line throughput changed. The verified state matches
are strong correctness evidence, but the live timings do not establish
a whole-emulator speed increase. With about 250,000 relevant polls per
call the isolated saving is only about 0.08 CPU seconds; leave opt-in.
No new Windows guest timing claim.

### Native packed timer-state storage (opt-in)

`COURIER_NATIVE_PACKED_TIMERS=1` replaces the three private board timer
records with one contiguous signed-64-bit buffer shared by their Python
register accessors and the C++ polling kernel. This supersedes
`COURIER_NATIVE_TIMER_TICK=1` if both are set. The six state fields plus
index of each timer have a single authoritative value: no periodic
Python-dictionary import/export, delayed count updates or new IRQ
scheduling. The original and packed C++ paths use the same transition
function. Timer register reads/writes, max-count IRQ queue ordering, mask
delivery, timebase changes and UART/INT0 arbitration retain the reference
behavior. Non-native values, replaced timer objects and out-of-range
arithmetic fall back to Python without consuming an edge or modifying
another timer. An older extension without the packed entry point selects
the dictionary-based kernel.

The randomized test compares 100,000 mixed operations with ordinary Python
timers, including controller masks, register reads/writes, dequeue order
and next-deadline calculations. Separate tests cover count wrap while
masked, board identification, out-of-range state, recovery and timer
replacement. Reproduce the isolated benchmark with
`PYTHONPATH=. python tools/bench_packed_timers.py`.

Three one-million-poll process CPU measurements (dictionary C++ / packed
C++) were 0.677/0.323, 0.678/0.337 and 0.693/0.323 seconds, with exact
counts and IRQ state. This saves 50–53% of isolated timer polling CPU, not
50% of the emulator. In a 403 XF-paced run there are roughly 2.47 million
64-instruction service intervals from reset through a 32 KiB transfer;
the isolated saving would be about 0.8 CPU seconds if every interval took
the packed path. Register access and the rest of the board/DSP remain
separate costs.

Four fresh original-firmware board 2 signal-socket V.90 calls, using the
same other native options and 10 ms media frames, each delivered 32 KiB
downstream byte-exact at 52,000/31,200 bps. All had 256 full 128-byte
LAPM I frames, zero retries, bad FCS, REJ, SREJ or RNR, zero UART overruns
and 35 timer interrupts. Line time was 5.339–5.340 s (49.1 kbps payload).

| Timer state | Worker CPU before data (s) | Worker data CPU (s) | Data wall (s) |
|---|---:|---:|---:|
| Dictionary C++ | 30.41 | 6.23 | 6.273 |
| Packed C++ | 28.79 | 6.30 | 6.350 |
| Dictionary C++ | 36.47 | 10.18 | 11.401 |
| Packed C++ | 49.36 | 10.73 | 12.033 |

The first A/B pair's full 199,920-byte PCM directions were identical.
The second control had the established alternate data-start timing; the
second packed run had the first pair's identical TX waveform and its RX
matched through sample 176,408 before the final data/ACK sequence
differed (one fewer RR observed before termination). The file and all
LAPM checks still passed. The machine was under changing CPU contention
during the tests (other work was not interrupted). There is no demonstrated
whole-emulator speedup, and no new Win95 download measurement. The mode
remains experimental and defaults are unchanged.

229 focused native interpreter, board-clock, timer, IRQ, serial and DTE
regressions passed with the packed mode enabled.

### Fused native timer and UART clock (opt-in)

When `COURIER_NATIVE_PACKED_TIMERS=1` is already in use, setting
`COURIER_NATIVE_PACKED_UART=1` combines the periodic timer and integrated
80C186EB UART clock service in the C++ interpreter extension. Firmware
register reads/writes retain the ordinary EbSerial Python state, not a
second shadow UART. The native kernel converts the current instruction
clock to timer ticks in the same arithmetic order, advances the three
packed timers, then updates the UART clock and both transmit slots. TI
asserts at the original stop-bit boundary; a second byte begins at the
first frame end even if a poll crosses both deadlines. C++ reports a
coalesced TI edge to the Python request latch before board interrupt
arbitration. RX delivery, CTS, status clearing, priority, XF, and all
INT0/INT1/EOI behavior remain in their original paths. Separate MMIO UART
advancement also remains unchanged, as do the existing quiet worker and
fast-service paths.

The kernel reports separate completion of the timer and UART parts, so a
declined UART cannot cause a second timer tick. A changed timer list or
unsupported clock declines both; an unsupported UART value leaves the
UART unchanged for the reference path. Old libraries lacking the entry
point use the separate scheduler. The option is disabled by default.
`COURIER_COUNT_PACKED_UART=1` adds diagnostic counters for accepted timer
and UART services; not a performance setting.

The first experimental packed UART property-proxy design took
1.019–1.057 s versus 0.900–0.934 s separate for one million mixed polls.
It was abandoned. A dictionary-backed quiet-only kernel also cost more.
The final dictionary-backed kernel handles actual transmit events and
performs the timer time conversion inside the same call. Three
one-million-poll CPU-time comparisons (separate packed timer + Python
UART / fused C++) took 0.816/0.653, 0.766/0.685, and 0.832/0.705 s, an
11–20% reduction in this isolated mixed scheduler workload. All final
states, UART requests and timer IRQ state matched. Reproduce using
`PYTHONPATH=. python tools/bench_packed_board.py`.

The randomized 100,000-operation regression covers UART divisor/control
writes, TX buffering, RX delivery, read-to-clear status, independently
timed MMIO, timer register accesses and controller mask/IRQ operations.
Additional tests cover both TX slots crossing a single poll, RX-before-TX
priority, old extension fallback, unsupported UART state after a valid
timer tick, and 25 MHz/fractional clock conversion.

Four fresh stock 403 board 2 V.90 signal-socket calls, alternating separate
packed timer + Python UART and fused C++ board clock, delivered the same
32 KiB binary payload exactly, 52,000/31,200 bps. All four full G.711
streams were byte-identical in each direction (199,920 octets per
direction). All 256 full-size LAPM I frames arrived without retries,
bad FCS, REJ, SREJ or RNR; line time 5.340 s, about 49.1 kbps payload.
Each call recorded 35 timer interrupts and zero UART overruns. The final
diagnostic run counted 2,468,079 fused timer polls, with all 2,468,079 UART
clocks successfully handled by the extension.

| Board clock | Worker CPU before data (s) | Worker data CPU (s) | Data wall (s) |
|---|---:|---:|---:|
| Separate | 45.30 | 9.27 | 9.364 |
| Fused | 41.05 | 6.42 | 6.454 |
| Separate | 26.92 | 6.47 | 6.529 |
| Fused + diagnostic count | 43.21 | 9.22 | 9.491 |

Host contention varied, and the diagnostic run includes counting overhead.
No reliable whole-emulator or Win95 throughput improvement is claimed.

Final guarded code passed 128 focused timer, UART, native service, frame
IRQ, port model and serial PnP regressions with the fused mode enabled.
The published benchmark repeated with the final exact-timebase guard:
0.797/0.679, 0.791/0.676, and 0.789/0.667 seconds, or 14.6–15.5% less
isolated scheduler CPU; all final state comparisons matched.

### Guarded native board hardware IRQ entry (opt-in)

`COURIER_NATIVE_BOARD_IRQ=1` lets the existing native 80186 interpreter
enter a board-dispatched hardware interrupt in one extension call instead
of Python register/memory calls. This is distinct from the worker's
earlier `inject_interrupt` path: it preserves the current board
dispatcher semantics, including IF-only clearing, real-mode 16-bit SP
wrap, reading the vector *after* the pushes (even if the stack aliases
the vector), and entering a zero vector as the reference does. Software
INT/fault handling and 386EX stay on the existing path. The Python board
still tracks the exact controller in-service stack, EOI, pending sources
and arbitration. Link-error tracing uses the original path so recording
the interrupted PC/flags is unaffected.

Native entry checks the exact 1 MiB read/write mapped memory and actual
vector/stack memory hooks before modifying registers or RAM; a watched
access, invalid boundary, unsupported state or older extension returns
to Python without a partial push. There is no new interrupt source or
changed service cadence. `COURIER_COUNT_BOARD_IRQ=1` reports native entries
and declines in the line summary for diagnostics.

A 20,000-transition randomized regression compares every register, stack
word and vector read with the reference including intentionally aliased
stack/vector tables. Additional checks cover hook declines, global hooks,
out-of-range mappings, odd physical wrap, a zero vector, TF preservation,
old extension fallback, and the separate 386EX profile.
Three isolated 300,000 IRQ benchmarks with board-style memory hooks took
0.642/0.076, 0.637/0.078 and 0.641/0.076 s (Python/native), about 8.2–8.5x
faster for entry itself. Reproduce with
`PYTHONPATH=. python tools/bench_board_irq.py`. Firmware runtime and
overall guest download throughput are separate measurements.

Four fresh stock 403 board 2 signal-socket V.90 calls using the previous
native timer/UART/DSP options delivered 32 KiB each at 52,000/31,200 bps.
All were byte-exact, with 256 full LAPM I frames, zero retries, FCS errors,
REJ, SREJ or RNR, 35 timer interrupts and zero UART overruns. G.711 length
was 199,920 bytes per direction in every call. The first control and
enabled run and the second control had identical full PCM in both
directions; the final enabled run had the other previously observed
data-start timing variant (10 ms earlier). In the diagnostic run the
native path entered 166,167 board IRQs with zero declines.

| Hardware entry | Worker CPU before data (s) | Worker data CPU (s) | Data wall (s) |
|---|---:|---:|---:|
| Python | 24.91 | 5.73 | 5.764 |
| Native | 24.76 | 5.23 | 5.227 |
| Python | 26.59 | 8.54 | 8.811 |
| Native + counting | 24.46 | 5.18 | 5.173 |

The first paired run indicates about 9% less worker data CPU, and both
native calls completed 32 KiB in about 5.2 s host time (49.1 kbps on the
simulated line; simulation can run faster than real time). Host load
changed during the second pair, so this does not establish a repeatable
overall speedup or a Windows guest download improvement.

A further 256 KiB fresh-call transfer with the same native IRQ mode
completed all 262,144 bytes exactly. The answerer logged one recovered
REJ, 2,063 full-size I frames (15 above the 2,048 required), no bad FCS,
RNR or SREJ, and zero UART overruns. The run entered 524,591 native board
IRQs with no declines. It took 104.17 s host wall time under changing
CPU contention (61.10 s worker data CPU); not a sustained real-time
throughput result.

206 focused interpreter, native service, UART/timer, serial PnP and IRQ
regressions passed with the new board IRQ mode enabled. The published
benchmark using explicit reference register reads repeated at
0.829/0.114, 0.822/0.109 and 0.827/0.113 s (7.3–7.5x faster, exact state).

### Keep isolated online frame interrupts in the interpreter (opt-in)

With `COURIER_NATIVE_BOARD_IRQ=1`, the new
`COURIER_INLINE_FRAME_IRQ=1` option tries an inline INT0 entry on the normal
80186 ROM full-service callback. It applies only during online data mode,
when INT0 is the sole pending source, IF is set, no serial/timer/CPU
fault or software interrupt is pending, and no device action, interrupt
shadow, trace or halt requires the outer dispatcher. The service first
defers only the final stop; the tick suffix and fixed-input refresh still
run in their original order. It checks all guards again afterwards,
including a competing external tick or an earlier stop. If any guard or
the native stack/vector entry declines, it stops and uses the original
outer loop with the same pending interrupt.

The guarded redirect entry rejects an IRQ that would land on the same
physical PC before modifying memory. The interpreter recognizes the
new successful clock-boundary re-entry before dispatching code hooks at
the old PC, returns to the new CS:IP, and charges no retired instruction
for the IRQ itself. This differs from a normal charged code-hook
redirect, and leaves the earlier fast-service and native worker polling
modes unchanged. Old libraries without the explicit redirect export,
Quad/386EX, legacy serial mode, HLT and link-error tracing retain the
original behavior.

Synthetic checks compare clock callbacks, CPU registers, every memory
byte, instruction count and old/new PC hook observations between the
outer-stop and inline paths at 1, 4, 16 and 64 instruction intervals.
A separate check ensures same-PC targets and missing native exports
decline without partial stack changes. The option is off by default.

First fresh V.90 A/B pair (32 KiB, 52,000/31,200 bps) delivered identical
full 199,920-byte G.711 streams in both directions and byte-exact data.
Both used 256 LAPM I frames with zero retries, FCS errors, REJ/RNR/SREJ,
and 35 timer IRQs. The candidate entered 10,060 frame IRQs inline, with
21 deferred attempts returning to the original outer dispatcher.

The second control/candidate pair repeated the same result. All four
calls had bit-identical full G.711 streams in each direction, exact
32 KiB data, 256 LAPM I frames, zero retries, REJ/RNR/SREJ or bad FCS,
35 timer interrupts, and zero UART overruns. The second candidate
handled 10,077 frame IRQs inline with 21 deferred fallbacks. Neither
candidate had a native stack/vector entry decline.

| Mode | Worker CPU before data (s) | Worker data CPU (s) | Data wall (s) |
|---|---:|---:|---:|
| Outer | 57.20 | 11.61 | 13.310 |
| Inline | 55.50 | 11.31 | 12.199 |
| Outer | 55.62 | 11.42 | 12.571 |
| Inline | 56.40 | 11.30 | 12.733 |

These runs were on a heavily contended host. Worker data CPU was
slightly lower in each candidate; wall time varied. No reliable
whole-emulator or new Win95 throughput improvement is established.

The complete focused regression run with inline, native board IRQ,
packed timer and UART modes enabled passed 215 tests. A synthetic
300,000-instruction CPU-loop benchmark (18,750 hardware IRQs) compared
outer stop/resume with inline entry: 0.093/0.058, 0.092/0.057,
0.101/0.057 s, or 38–44% less process CPU for that IRQ-heavy synthetic
workload, with exact final registers, RAM, deadlines and interrupt counts.
Reproduce with `PYTHONPATH=. python tools/bench_inline_irq.py`.
