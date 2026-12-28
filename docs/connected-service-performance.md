# Connected-data boundary profiling: snapshot transfer rejected

## Outcome

No new runtime optimization was retained. Batching successful worker-arming
scalar assignments into the x86 extension did not improve either the complete
replay or its DTE-data-mode window. Production Python and native sources were
restored to `e84e324` after measurement. No live calls were made, and CT127 was
returned to its original **stopped** state.

The strict 600-second V.34 acceptance test was **not run**: this experiment did
not establish the meaningful connected-path headroom improvement required
before that test. Sustained authenticated PPP and V.90 qualification remain open.

## What the phase measurement actually covers

The existing socket-free 300-million-instruction replay contains a firmware
`CONNECT` result, data output, and a subsequent `NO CARRIER`. A diagnostic-only
wrapper around `_capture_serial` observes the existing `online_mode`
transitions, enabling cProfile at the first transition and disabling it at the
second. Separate unprofiled children record process CPU/wall timestamps at
those same transitions. The observer does not schedule work or change clocks,
firmware, PCM, queues, or acceptance conditions.

Every measured run had the same bounds:

- DTE data mode entered at instruction **115,494,142** (the CONNECT prefix).
- DTE data mode left at instruction **151,377,538** (the NO CARRIER CR).
- The window therefore spans **35,883,396 instructions**.

The full UART report independently contains `\r\nCONNECT\r\n`, subsequent data,
and the NO CARRIER result. The start marker precedes the end of the CONNECT
line; it is not a PPP-authentication marker or proof of sustained carrier.
These are machine-published instruction counters observed during serial
capture, not an independently sampled electrical carrier timestamp.

This fixture does **not** provide a sustained 600-second data workload, genuine
bidirectional PPP echo traffic, SIP pacing, or RTP codec work. Its phase cost
must not be presented as live connected-call headroom. An initial working
estimate of 7.2 emulated seconds assumed the wrong instruction rate; the exact
instruction bounds above are the measurement, not that estimate.

## Baseline phase profile on vmhost

The separate control cProfile run recorded 6,693,057 calls and 5.756 profiled
seconds inside the bounded window. Selected rows:

| Function | Calls | Own seconds | Cumulative seconds |
| --- | ---: | ---: | ---: |
| Native DSP `step_cycles` binding | 8,692 | 0.692 | 0.695 |
| Native x86 `run_cpu` | 67,206 | 0.666 | 1.378 |
| Worker `arm` | 34,091 | 0.331 | 0.612 |
| Python x86 `emu_start` | 11,101 | 0.300 | 5.560 |
| Native wrapper `execute` | 67,206 | 0.152 | 1.895 |
| `refresh_native_lanes` | 41,242 | 0.132 | 0.296 |
| Nonempty `after_run` | 22,366 | 0.077 | 0.077 |
| Timer `ticks_to_max_count` | 86,532 | 0.040 | 0.068 |

Cumulative times overlap and must not be added. Profiling explains where to
investigate; only the unprofiled children below determine retention. In
particular, successful arming and its eligibility/deadline calculations remain
substantial work after the retained rejection gate.

## Rejected candidate

The candidate used optional extension functions to prepare scalar-copy plans
from the actual ctypes field offsets, then transfer two groups of snapshot
fields under the GIL. It avoided duplicating the worker structure's C++ ABI.
The common frame-clock/XF group and bridge clock group replaced 16 Python
attribute-to-ctypes assignments. Eligible arming checks, deadlines, stack
handling, device service, and nonempty publication remained in Python.

Plans retained field names, not borrowed machine or native-state pointers.
The existing Python assignments remained available for old extensions and a
candidate-only disable control. Exact-class eligibility limited installation.
Focused differential tests covered field values, absent optional attributes,
identity-dependent XF fields, numeric conversion/overflow, getter ordering,
exceptions/partial snapshots, and layout rejection: **517 local tests passed**,
including 26 candidate-specific tests. That evidence was not a performance gate
or a reason to retain the candidate.

## Full-original control and unprofiled measurements

The control was a complete package snapshot at `e84e324`, with both native
libraries built from that revision's original sources. All control package and
native source hashes were checked against the revision. The candidate used a
separate package and both separately built libraries. The unchanged DSP
libraries were byte-identical; the x86 libraries differed. This was not a
candidate-disable comparison sharing a modified x86 binary.

Environment: Debian CPython 3.11.2, Clang 19.1.7, `-O3`, Linux x86-64. The DSP
build also used `-fno-semantic-interposition`; the x86 build used
`-Wall -Wextra`. Allowed CPUs were `[0, 3, 8, 10]`; every child was pinned to
CPU0, advertised maximum 4.4 GHz. Do not compare absolute times to earlier
series pinned to other cores.

Eight fresh, unprofiled children ran in ABBA/BAAB order. Medians:

| Measurement | Original | Candidate | Candidate change |
| --- | ---: | ---: | ---: |
| Whole replay CPU | 29.485023 s | 29.764993 s | **0.95% slower** |
| Whole replay wall | 29.495656 s | 29.775748 s | **0.95% slower** |
| DTE window CPU | 3.352862 s | 3.389132 s | **1.08% slower** |
| DTE window wall | 3.354006 s | 3.390189 s | **1.08% slower** |

Small timing differences remain subject to host variation. The relevant
conclusion is **no demonstrated improvement**, not a precisely established
regression magnitude. The candidate failed both retention measurements.

All eight complete report files and both canonical WAVs matched exactly;
both separate profile runs also matched the reports, audio, and phase bounds.
The native CPU batch, arming-attempt, lane-refresh, and nonempty-publication
counts were unchanged between phase profiles.

Canonical SHA256:

- RX: `55a7640af4ec1d159334bb39969fbdbb0d82689e5b78959c8c11a641517013c0`
- TX: `6f4b2418571c7bdf0abe2014e5ae1c8a7cc70e430df8be281bfa14b0de93caa1`

After restoring the original production sources and removing candidate-only
tests from collection, the existing focused suite passed **491 tests**.
Unrelated captures and artifact deletions were left untouched.

## Evidence and next boundary

Remote isolation:
`/root/courier-perf-followup/perf-connected-boundary/` in CT127. Retrieved local
evidence is under `tmp/connected-boundary/`, including `results/manifest.json`,
`times.json`, `summary.json`, phase marker JSON, complete reports, canonical
WAVs, and separate control/candidate pstats. The scratch `replay.py` supports
`REPLAY_PHASE_PROFILE` and `REPLAY_PHASE_TIMING`. The runner and archived
candidate are retained locally for reproducing the rejected experiment.
Remote setup initially failed on an unavailable CPU pin and the isolated
package's missing mask-ROM path; both were corrected before the eight-run
series. Each setup failure also restored CT127 to stopped.

Moving a few ctypes assignments is insufficient. A subsequent substantial
candidate should consolidate successful arming's eligibility/deadline/snapshot
lifecycle, or a complete service/publication boundary, rather than add another
small marshalling wrapper. It still needs an original-package/two-library
control and exact-output checks. Before claiming live headroom, obtain a longer
phase verified against sustained authenticated data, rather than extrapolating
from this short DTE-data-mode fixture. Only a qualifying improvement should
advance to the unchanged strict 600-second V.34 gate.
