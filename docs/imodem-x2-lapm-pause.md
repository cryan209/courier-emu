# I-modem x2: two-sided LAPM pause investigation

## Result

The sustained x2 failure is reproduced, **not fixed**. A new 60-second local
pair run fails the unchanged five-second maximum-gap gate with a **6.0-second
downstream complete-record gap**. Traffic subsequently resumes. A preceding
60-second run passes, still with a 4.0-second maximum downstream record gap.
Neither outcome establishes repeatable full-rate reliability.

This work fixes an interpreter diagnostic defect that prevented the I-modem's
packet observations from being recorded. Follow-up bearer decoding and a native
receiver capture now place the missing frames **after PCM demapping, before the
CPU CRC gate**. Suppressing the bridge's separate ASIC rate reply does not fix
the pause and was reverted after the source audit.

There is a repeatable **lower-speed operating control**: analog `S15=2` passes
two unchanged 60-second windows with a 0.2-second maximum downstream record gap,
zero BLERs and zero LAPM timeouts. Its actual speed is **32000/24000**, not the
higher initial CONNECT banner. This is not full-rate qualification or a default
change. Firmware, clock ratios, finite banks, payloads and traffic gates remain
unchanged; diagnostic AT-setting controls are identified separately below.

A later **full-rate, compression-disabled operating control** passes three
90-second traffic windows. The latest strictly verifies both ATI6 reports and
return CONNECTs at **52000/31200**, with 1.3/1.5-second maximum gaps. Use the
explicit pair-probe `--no-data-compression` switch; this is not a default change
or a repair of the compression-enabled path. See the longer controls below.

## Compression-enabled board-interrupt repair and controls

The I-modem programs the master PIC with **ICW4=11h**, enabling Special Fully
Nested Mode (SFNM). The Python and native PIC models previously ignored bit 4.
Consequently, an in-service DSP mailbox IRQ13 blocked a higher-priority slave
IRQ10/IRQ11 even when the CPU had enabled interrupts. This is a reproduced board
emulation defect, not a firmware change or a reason to disable compression.

The original IRQ13 wrapper starts with **STI; PUSHA at 40616**. Its original
**BC150..BC167** acknowledgement sequence EOIs the slave, reads its ISR, and
EOIs the master only if no slave ISR bits remain. That sequence supports nested
slave service; the missing master mode prevented it. `courier_emu/pic.py` and
`native/c5x_capi.cpp` now retain ICW4 SFNM and allow an eligible higher-priority
slave through an in-service cascade. Masks, higher-priority master ISR bits,
and the slave's own priority checks still apply. `would_deliver` predicts the
same result without changing registers. Shared PIC state and reports expose
the mode.

`tests/test_pic_special_fully_nested.py` covers both Python and actual native
poll/port paths. The first 14 cases reproduced **12 failures before the fix**;
all 16 current cases pass, including execution of the signature-checked original
firmware EOI sequence. No CPU/DSP/PIT clock, firmware timer, receive gate,
payload, traffic start, or acceptance limit was changed.

**This repair does not resolve the startup pause.** The following fresh local
controls all use V42BIS 2048/32, with both ATI6 reports and return CONNECTs
verified at 52000/31200. The original five-second whole-call limit remains:

| Directory under `artifacts/` | Window | Traffic result | Downstream/upstream maximum gaps |
| --- | --- | --- | --- |
| `imodem-compression-pic-sfnm/` | 60 s | PASS | 4.1 / 3.1 s |
| `imodem-compression-pic-sfnm-90/` | 90 s | **FAIL** | **6.0** / 3.3 s |
| `imodem-compression-pic-sfnm-90-repeat/` | 90 s | PASS | 4.0 / 1.4 s |

The failed 90-second run still closes the analog gate for only
**0.784–0.819 s**. At line frame **3020**, a valid analog RR P=1 advances the
I-modem's last received N(R) **53→54**. The I-modem stages its own poll at
**3167**, receives the final response at **3173**, then resumes recovery.
Thus the two-stage ACK/recovery tail remains with corrected PIC nesting.
This fix must not be represented as a compression-reliability fix based on
its passing controls. Two fresh pre-fix 60-second controls also passed with
3.9/4.0-second downstream gaps (`imodem-compression-harness-recheck*`).

All probes are bounded, completed offline runs, not live SIP/hardware
qualification. Commands, results, failed verdicts, gate-clock analyses, and
production-source hashes/diffs are retained in their artifact directories.

## Missing dynamically installed code hooks

`tools/probe_imodem_analog_pair.py --trace-lapm` constructs the I-modem's
`RomLapmTrace` from its live pump. The interpreter cached code-hook dispatch
locals at entry to `emu_start`. Although adding a hook rebuilt the object-level
caches and native address guards, the Python dispatch loop continued using its
old local tuples. Memory hooks worked; newly installed code hooks did not.

The first reproduction retained **13,496 state changes and zero packet
observations** on the I-modem. Its empty packet trace must not be interpreted
as absence of guest packets. The analog trace was installed before execution
and was not affected by that particular installation race.

`courier_emu/x86_interpreter.py` now refreshes its local code-hook dispatch
cache when the hook count changes. If the clock callback installs hooks at an
instruction boundary, dispatch re-enters before retiring that instruction,
without repeating the clock callback. Adding a global hook also disables native
execution, as it does when the hook is present at run entry. Device callbacks
and transitions from a single global hook to multiple/ranged hooks are covered.

Tests reproduce the original failure in both native-enabled and Python-only
execution. A small actual I-modem instruction/signature fixture verifies that
installing `RomLapmTrace` inside the instruction clock captures a staged header
in the same `emu_start`, not just when `on_code` is invoked manually.

## Retained runs

All three are bounded, local virtual pairs, with no external SIP/hardware call.
Commands, environment, run status, terminal captures, PCM, and reports are in:

| Directory under `artifacts/` | Outcome |
| --- | --- |
| `imodem-failure-followup/` | 60-second gate PASS; I-modem packet hooks missing; analog RX I-frame pause 3.88 s |
| `imodem-failure-followup-hooks-fixed/` | 60-second gate FAIL; both packet traces populated; downstream record gap 6.0 s |
| `imodem-failure-followup-fixed52000/` | Fixed-rate diagnostic (`&U0&N35`) clears before both endpoints complete CONNECT; **not** a completed traffic control |

The first two use coupled clocks, analog DSP-XF routing, S39=8, the original
230400-bps saved I-modem profile, and the original compression-enabled traffic
settings. The third changes only the analog rate setting. It is rejected as a
workaround, not promoted to a default. Different outcomes in these few runs do
not establish that observing the additional hooks caused a modem failure.

The passive packet traces cover the first **30 seconds** from their own online
origins, not all 60 seconds. No dropped-at-limit packet count was observed in
the failing capture. The gap below is inside both trace windows. Full-session
traffic qualification remains separate from those bounded traces.

## What the two-sided trace localizes

Shared line frames are 160 samples / 20 ms. These are observations at CPU
staging and receive-CRC gates, **not proof of wire transmission**.

In `imodem-failure-followup-hooks-fixed/result.json`:

1. The I-modem stages downstream I-frames N(S)=104, 105, 106 at line frames
   2915–2916 (`01d0c6`, `01d2d4`, `01d4d8`). The analog receiver's last I-frame
   before its pause is N(S)=103 at line frame 2917. Its next I-frame CRC-gate
   observation is N(S)=104 at 3211: **5.88 seconds** later.
2. The analog stages upstream N(S)=108 (`03d8d0`) at 2917, and stages it again
   at 3057. The I-modem's receive I-frame gap is 2916–3062 (**2.92 seconds**).
3. The I-modem rejects one upstream frame at line frame 2934. Its independent
   ring CRC agrees with the firmware's bad-CRC result. That rejection occurs
   **after** the start of the downstream receive pause; it is not enough to
   explain the first missing downstream frames.
4. The analog stages a P=1 RR at 3051; the I-modem receives it at 3055 and
   stages an F=1 RR reply, received by the analog at 3057. Later the I-modem
   stages its own P=1 RR at 3202; the analog receives/responds at 3204, and
   the I-modem receives that F=1 reply at 3208. The I-modem resumes I-frame
   staging at 3208; the analog receives an I-frame at 3211.
5. Neither packet trace observes RNR during its bounded window. The failing
   run has **zero analog BLERs and no output-exhaustion trigger**, with zero
   full-status reads in the armed analog output observer. This failure cannot
   simply be assigned to the previously observed six-bank exhaustion.

The I-modem mailbox also changes state at this boundary. Its timeline records:

```
33.3824 reply 0041:0000
33.5684 reply 006e:0001
33.5691 reply 006c:0000
33.5692 reply 006d:0500
33.5697 reply 006a:0c0d
33.5704 reply 0035:1ffe
33.5705 reply 0036:001c
33.6135 reply 0002:0000
34.0611 reply 0003:0000
```

The initial report was `006a:010a`, `0035:03fe`. This is consistent with the
previously documented x2 post-startup rate step; see the post-E discussion in
[x2 protocol selection](x2-v90-protocol-selection.md). Mailbox timestamps use
a different origin from absolute line-frame time and must not be compared as
if both started at zero. This correlation narrows the next boundary to the
rate-step data path and its interaction with LAPM recovery. Those CPU-only
observations alone did not establish whether queued frames were transmitted.
The direct bearer and receiver-bit evidence below closes that particular gap.

The missing downstream frames precede the eventual P/F recovery exchanges;
the multi-second pause is not merely a DTE output-capture limit or a host
traffic sender deciding to stop. The underlying reason for those first
missing frames remains open. Retransmission timers and the five-second traffic
gate were not shortened or relaxed to conceal it.

## Direct startup-bearer proof

`tools/decode_imodem_startup.py` decodes only the nine-level, 32-kbit/s startup
constellation: 24 bits per six codewords, five independent signs and 19 amplitude
bits. It tests all six alignments and requires a unique best alignment with at
least two CRC-valid frames. An out-of-table group or overflowing amplitude word
rejects the entire candidate; it never skips bad groups and joins fragments.
Explicit sample bounds are mandatory. It does not decode the later 52-kbit/s
constellation.

For the failing fixed-hooks recording:

```sh
PYTHONPATH=. .venv/bin/python -m tools.decode_imodem_startup \
  artifacts/imodem-failure-followup-hooks-fixed/imodem-tx.g711 \
  --start-sample 256000 --end-sample 266800 \
  --output /tmp/startup-wire-frames.json
```

The unique alignment is phase **2**. N(S)=104,105,106, with header prefixes
`01d0c6`, `01d2d4`, `01d4d8`, are complete, independently CRC-valid wire frames.
The exact transport audit also finds **zero mismatches across all 629521
compared samples**, including this boundary, at destination offset 200399 and
approximately -5.54 dB gain. The preceding N(S)=103 matches the CPU receiver
frame by full SHA-256; the three missing frames do not.

Retained results: `startup-wire-frames.json`,
`downstream-transport-verification.json` and `startup-boundary-comparison.json`
in `artifacts/imodem-failure-followup-hooks-fixed/`. Group-level sample bounds
are approximate frame boundaries, not sub-symbol timestamps. This excludes
"never put on the bearer" and altered PCM transport for these packets.

## Rejected native rate reply experiment

The native analog 403 CPU sends `0054:000c` from the original rate/control path
at `94041`/`9408f`. The bridge delivers that request to the DSP and separately
models an ASIC reply `0054:0000`. An experiment suppressed that reply under the
hypothesis that the native DSP should own completion.

`artifacts/imodem-rate-boundary-native-ack/` confirms that no bridge tag 54
reply is delivered, but its compression-enabled 60-second window still
**fails with a 6.0-second downstream gap**. The suppression was **reverted**,
along with its speculative regression tests. It is not a sustained-transfer fix.

**Correction to the initial table audit:** using the older resident's assumed
base **8401** incorrectly read **8455 → 8211 (`ret`)** as tag 54. The actual
403 selector at **839E..83A5** computes `tag - 7F + 8468`, i.e. base **83E9**.
Its tag 54 entry is **843D → A456**, the live rate-change handler, not a no-op.
The recorded branch from A45C into F7D8 is therefore directly on the genuine
native host-command path. `resolve_host_dispatch` now derives the base from a
unique original selector signature and reports unknown/ambiguous selectors
without guessing. Tests cover the original resident, the live overlay, and
this exact wrong-table trap. The absence of a no-op does not by itself establish
what separate ASIC reply the hardware needs; that reply remains unchanged.

## Coherent receiver capture at the rate request

The existing opt-in analog LAPM trace now includes `rate_trace` through
`courier_emu/rom_rate_trace.py`. Original CPU instruction signatures are checked.
For the first bounded rate request, the observer retains the last 16
snapshots of the already-armed native 8304 capture, spaced roughly 5 ms
apart. It continues sampling for 200 ms after the request. It reads live
0320/0322 words/counts, the receive state, and bounded native bank history.
It does not arm new guest behavior or alter scheduling, interrupts or memory.

`tools/analyze_rate_trace.py` requires matching overlapping native rows before
joining snapshots. Missing overlap, unverified snapshots and unsupported groups
break continuity. Conflicting overlap fails closed. Leading/trailing fragments
are not fabricated into complete frames.

In `artifacts/imodem-rate-boundary-receiver-capture/`, the request occurs at
line frame **2880**. Forty verified snapshots overlap into one continuous run
of **697 groups / 5576 bits**. The native receiver sees complete CRC-valid
I-frames **N(S)=53,54,55** (`016a2a`, `016c2e`, `016e2e`) before HDLC processing;
none of their full hashes occurs at the CPU CRC gate. The last CPU RX I-frame
is N(S)=52 at 2880; its next is retransmitted N(S)=53 at 3076, **3.92 seconds**
later. This particular measured window passes with a **4.0-second** downstream
gap, not uninterrupted delivery. It still has an I-modem upstream CRC rejection.
The observer does not turn that into a full-rate reliability claim.

This evidence localizes the initial loss downstream of PCM demapping to the
DSP receive gate/deframer/publication or its CPU handoff. A snapshot at 8304
precedes the dispatcher's own enable test; valid input there does **not** prove
that the deframer accepted it or that an output byte was published.

```sh
PYTHONPATH=. .venv/bin/python -m tools.analyze_rate_trace \
  artifacts/imodem-rate-boundary-receiver-capture/result.json \
  --output /tmp/rate-trace-analysis.json
```

The bank-history follow-up, `imodem-rate-boundary-receiver-banks/`, records a
request at line frame **2468**. Native data **006F** changes from **0ECF** to
**08E7** within 48 codec frames (**5 ms at 9600 Hz**), clearing bit 3. Original
instructions `8304..8308` load AR1=006F, test bit 3, and return on NTC before
calling the deframer. The native bank pointer **0327 stays at 0058** throughout
the 200-ms capture. Ten CRC-valid downstream I-frames **N(S)=28..37** reach the
pre-gate capture but none of their full hashes reaches the CPU CRC gate.
This window passes with a 3.9-second downstream record gap; it is still a loss
and recovery, not an uninterrupted-transfer fix.

The follow-up retains the live analog DSP program/data under
`analog-dsp/<worker-pid>/`. This supports a **disabled receive gate**, not bank
exhaustion, for this captured transition. The reason the rate-change sequencer
closes the gate before the in-flight bearer tail drains remains to be repaired.
These first two native captures used the subsequently reverted reply-suppression
experiment. The **restored-ASIC control**, `imodem-rate-boundary-receiver-restored/`,
then reproduces the same gate closure with the original `0054:0000` reply
present: request at **2955**, 006F becomes **08E7** within **5 ms**, and four
CRC-valid pre-gate I-frames **N(S)=11..14** have no CPU CRC-gate match. It passes
the traffic gate with a 4.0-second downstream gap, but still loses the in-flight
tail. This confirms the disabled-gate observation is not an artifact of removing
the ASIC reply.

The dumped native first-execution counters further identify the original
writer in the bank-history capture: **A45C branches to F7D8**, then **F7DE**
ORs `0020` into 006F and **F7E0** ANDs it with `F9F7`. This transforms `0ECF`
into `08E7`, explicitly clearing the receive-enable bit. F7DE/F7E0 first execute
at native instructions **1355054026/1355054027**, between the first two coherent
snapshots (**1355040724**, **1355197526**). No guest code was altered to obtain
that localization. The remaining question is why the rate sequencer enters
that gate-closing path before the in-flight tail has drained, not whether the
mapper received those frames.

## Trigger and recovery follow-up

`imodem-rate-trigger-quality/` and `imodem-rate-trigger-upstream-bits/` retain
normal compression-enabled 60-second failures of **6.0 s** and **5.9 s**.
The new bounded quality observations are taken at the original CPU store
**93FA8**, before it writes the normalized recommendation to 0A17. They capture
AL and working cells without rereading mailbox ports or changing guest state.

At line frame **2880**, the CPU's current index **02B4=1** is still the
provisional startup rate. The native DSP's **0020:000E** report becomes normalized
index **12**: the x2 mapping adds 24, caps at **04F8=36**, then subtracts 24.
The requested word **0A25=12** is selected through the **upshift** callback
**09AC=4BFF → 9405F/9408F**. It is not a CRC-triggered fallback from an already
established full-rate link. After promotion, current index and recommendation
remain 12. The 006F write watch retains only 32 actual flag writes, including
the OR/AND pair that closes the receive gate.

The upstream-bit control has **zero BLERs/CRC rejects on both endpoints** but
still fails with a 5.9-second downstream gap. Thus an upstream CRC rejection is
**not required** for the long pause. No rejection occurred to freeze that run's
armed upstream bit capture; an empty error snapshot is not proof of no input.

Its verified I-modem RX controls explain the additional recovery interval:

| Line frame | Observation |
| --- | --- |
| 2880 | Analog requests the startup-to-final-rate promotion |
| 3017 | I-modem receives analog RR P=1, N(R)=49; previous verified RX N(R)=48 |
| 3017 | Running RAM byte E57F reloads **11 → 30** at original instruction AE828 |
| 3020 | Duplicate RR P=1, N(R)=49; no new E57F reload |
| 3162 | I-modem stages its own RR poll |
| 3168 | I-modem receives the analog final response and resumes recovery |

The first poll advances the acknowledgement by **one**, so the timer restart
is associated with genuine acknowledgement progress, not just any duplicate
poll. The repeated poll does not restart that same byte. This accounts for
another roughly three seconds before the local poll; it does not establish a
bad emulator timer or justify shortening it. `tools/analyze_lapm_trace.py` now
reports the preceding independently verified RX N(R) and its modulo-128 delta;
rejected frames and CPU-staged TX headers cannot supply that context.

## Receive-gate duration versus post-reopen recovery

The retained native 006F write watch and clock timeline now bound the **whole**
gate closure, not just the first 200 ms of bit snapshots. The gate reopens at
observer PC **8C9C** (original OR 0008 at **8C9B**). In the zero-CRC failure it
is closed for only **0.784–0.819 s**. The multi-second pause is therefore not a
receive gate held closed for the entire traffic gap.

`tools/analyze_rate_gate.py` brackets each native write between strict clock
observations in the **same final core epoch**, without interpolating CPU or
DSP instruction counts into time. Durations use the codec-primary sample
counter and its programmed sample rate; they do not mix `frames_clocked`,
20-ms shared line frames, or 100-ms traffic frames. Unwatched/incomplete gate
writes, a missing/disagreeing seed, signature failure, nonmonotonic clocks or
an observed codec-period change fail closed. Valid RX witnesses require both
firmware and independent ring CRC qualification. CPU-staged TX is excluded.

| Capture | Gate closed | First CRC-qualified CPU RX after reopening | First CPU RX I-frame after reopening |
| --- | --- | --- | --- |
| `imodem-rate-trigger-quality/` | 0.784–0.819 s | RR, 2.031–2.066 s | 5.094–5.130 s |
| `imodem-rate-trigger-upstream-bits/` | 0.784–0.819 s | RR, 1.959–1.995 s | 5.005–5.041 s |
| `imodem-lapm-only-gate-clock/` (`&K0` both ends) | 0.766–0.802 s | RR, 0–0.036 s | 3.117–3.153 s |

All three captures have **no qualified RX observations inside the reopen
uncertainty bracket**. The analyzer otherwise reports those observations as
ambiguous, rather than ordering them against the gate write. These are CPU
receive observations, **not reconstructed wire times**. Bounds are retained
in each directory's `gate-clock-recovery.json`.

The new `&K0` control passes the unchanged **60-second** traffic window and
both strict diagnostic sequences. Actual rate is **52000/31200**, maximum
complete-record gaps are **4.1 s downstream / 1.2 s upstream**, and 331/84
records arrive. Both endpoints report zero BLERs and lost characters; the
I-modem reports **one link timeout**, the analog endpoint zero. The native
rate request is at shared line frame 3030. It is a passing full-rate control,
not an error-free call or a compression-enabled repair.

The closure bounds overlap between passing and failing calls. Together with
the verified acknowledgement-progress timer restart above, this localizes the
additional delay to **post-transition LAPM recovery**, not a five-second DSP
receive-gate hold. It does not establish whether loss during the native rate
transition is expected original-hardware behavior or an emulated-board defect.
The next repair target remains preserving/handling the in-flight data and ACK
tail, not shortening LAPM timers or reopening the gate artificially.

Reproduce the read-only analysis on an existing watched capture:

```sh
PYTHONPATH=. .venv/bin/python -m tools.analyze_rate_gate \
  artifacts/imodem-rate-trigger-upstream-bits/analog-result.json \
  --output /tmp/imodem-gate-clock-recovery.json
```

The output is exclusively created; an existing result is not overwritten.

## Full-rate tail versus whole-call acceptance

`imodem-rate-trigger-steady90/` extends the unchanged workload to **90 seconds**;
it does not defer traffic or change any clock, rate setting, bank, payload size,
or five-second gap limit. **The whole-window result remains FAIL**: its initial
downstream gap is **6.0 s**, from traffic frames 208 to 268. Both endpoints have
zero BLERs. ATI6 confirms **52000/31200**, V.42bis, zero lost characters, and one
link timeout.

For the explicit final **60 seconds**, traffic frames **300..900**, the retained
worst-ten gap summary gives conservative complete-record gap bounds:

- Downstream: **at most 0.3 s**.
- Upstream: **at most 0.8 s**.

`tools/analyze_traffic_tail.py` includes every retained intersecting gap, bounds
all omitted gaps by the smallest of the retained worst ten, and includes the
unfinished receive tail. It refuses inconsistent/incomplete summaries. This is
an independent subwindow observation, **not a replacement acceptance result**;
its output explicitly preserves `original_traffic_verified: false`. It shows
that the final-rate data path can sustain another minute after the initial
promotion/recovery; it does not fix that initial loss or qualify repeatability.

```sh
PYTHONPATH=. .venv/bin/python -m tools.analyze_traffic_tail \
  artifacts/imodem-rate-trigger-steady90/result.json \
  --start-frame 300 --end-frame 900 --output /tmp/tail-gap-bounds.json
```

## AT-setting controls, not full-rate repairs

The earlier controls below retain the same 60-second payload and acceptance gates.
They do not modify the saved EEPROM, CPU/DSP clock ratios or bank capacity.

| Directory under `artifacts/` | Deliberate setting change | Result |
| --- | --- | --- |
| `imodem-rate-boundary-no-compression/` | Append `&K0` to both endpoints | PASS; downstream max gap 4.1 s |
| `imodem-rate-boundary-no-compression-repeat/` | Same | PASS; downstream max gap 4.1 s; one corrected analog BLER |
| `imodem-rate-boundary-no-fallback-register/` | Append analog `S15=2` | PASS; downstream max gap 0.2 s; upstream 0.8 s |
| `imodem-rate-boundary-no-fallback-repeat/` | Same | PASS; downstream max gap 0.2 s; upstream 0.8 s |

The `S15=2` controls retain V.42bis and show **no tag 54 rate request**. ATI6
reports **32000/24000**, zero BLERs, zero timeouts, zero retransmitted blocks,
and zero lost characters in both runs. Their higher initial CONNECT banner
must not be used as actual transfer-rate evidence. The ATI6 fallback field
still says Enabled; the observed absence of rate requests and actual rates are
more precise than that label. This is useful as a local lower-speed operating
profile, not a repaired 52/53-kbit/s path or live SIP qualification.

The earlier `imodem-rate-boundary-no-fallback/` attempt used `S15.1=1`, which
this firmware rejected with ERROR; it was canceled and is not a traffic control.
Use the full-register `S15=2` form for the documented control. No such setting
is silently appended to production defaults.

## Longer full-rate LAPM-only controls

The pair probe now exposes `--no-data-compression`, which appends guest `&K0`
to **both** endpoints after protocol selection. It does not silently change
normal settings, rate ceilings, clocks, payloads, LAPM, receive gates, or the
five-second maximum-gap check. It does not issue `&W`. Unlike the `S15=2`
control, these runs retain the native promotion to full rate.

| Directory under `artifacts/` | Whole-call traffic | Downstream / upstream maximum gap | Post-window diagnostics |
| --- | --- | --- | --- |
| `imodem-full-rate-lapm-only-90/` | PASS, 90 s | 1.3 / 1.4 s | Analog ATI6 timed out; **not** diagnostic-qualified |
| `imodem-full-rate-lapm-only-90-repeat/` | PASS, 90 s | 4.2 / 3.1 s | Analog ATI6 confirms 52000/31200, compression NONE; one link timeout |
| `imodem-full-rate-lapm-only-90-diagnostics/` | PASS, 90 s | 1.3 / 1.5 s | Both ATI6 queries and return CONNECTs verified |

The latest run received **549 downstream / 125 upstream records**. Both ATI6
reports confirm **52000/31200** (opposite order at the I-modem), compression
**NONE**, zero BLERs and zero link timeouts; the I-modem reports one link NAK.
The first run includes one corrected I-modem BLER. These are local virtual-pair
controls, not error-free operation across all repeats or live-SIP/hardware
qualification. Three passing 90-second data windows are useful full-rate
LAPM-only evidence, **not a repair of the compression-enabled failure**.

Two probe correctness fixes accompany these controls:

- One-shot I-modem markers now wait for the original DTE receive callback to
  leave keypress-abort mode, as sustained traffic already did. The probe reads
  original RAM and records `imodem_dte_handoff`; it does not install a callback
  or skip the firmware transition. A complete CONNECT alone is insufficient.
- Requested diagnostics no longer silently succeed when analog ATI6 times out.
  The I-modem diagnostic controller has bounded query/return waits and requires
  a **new, complete CONNECT after ATO**, not merely an enqueued ATO. Results
  expose `imodem_link_diagnostics` and `diagnostics_verified` separately from
  `traffic_verified`. A failed requested diagnostic makes the CLI exit nonzero
  **without rewriting the original traffic verdict**. Unrequested diagnostics
  remain `null`. The first retained 90-second result predates this reporting
  fix; its original exit 0 is not retroactively presented as diagnostic success.

The original guard remains 20M I-modem instructions; query deadlines are
post-window diagnostic limits, not changed firmware/LAPM recovery timers.
`tools/imodem_terminal_diagnostics.py` tests cover stale OK, partial CONNECT,
multiple queries, timeout, rejected commands, and bounded capture. Saved-result
regressions distinguish the initial ATI6 timeout from the latest fully
qualified run.

The separate one-shot control `imodem-marker-handoff-repeat/` delivers both
unique markers, records native callback **46CC**, and completes the I-modem
ATI6/return sequence without CPU/DSP errors. Its short window is still at the
provisional **32000/24000** rate: it tests marker delivery, **not** another
full-rate soak. The initial `imodem-marker-handoff-qualified/` attempt used a
2B analog instruction limit against a 260M I-modem limit and hit the 60-second
child-result collection timeout; it produced no final result and is excluded
from passes. The repeat uses matching 260M limits and exits normally.

## Separate production RTP receive repairs

`courier_emu/rtp.py` now preserves the still-timely tail of a partially late
packet, rather than discarding its whole payload, and validates priming
reordering before rebasing any accepted samples. Reproductions reduce a
one-sample-late packet's idle fill from **160 samples to one**, and prevent a
rejected overlap from inserting an **80-sample gap**. See the receive-integrity
notes in [the inbound SIP guide](imodem-inbound-sip-call.md).

These are real shared SIP receive-path fixes, tested through the session's raw
codeword and decoded-audio paths, without changing playout delay or deadlines.
Additional signalling fixes in `courier_emu/sip.py` keep duplicate/delayed INVITE
responses from resetting the media clock or regressing an established call,
match replies/CANCELs to their transactions, and retain bounded final incoming
replies across local clearing so retransmissions cannot create phantom calls.
The media selector in `courier_emu/sdp.py` now requires a supported 8-kHz mono
mapping and commits valid negotiation atomically; rejected SDP and previous-call
dynamic payload numbers cannot poison a later valid call. Media-section
addresses/mappings no longer bleed into another section.
**They do not fix or explain this local pair's rate-transition pause**: its
transport does not use RTP, and its missing startup frames were already proven
to arrive intact at the native receiver. No live-network qualification follows
from the deterministic receive tests.

## Continuous I-modem upstream receive-gate audit

`--trace-upstream-gate` is an opt-in diagnostic, **not a datapath repair**.
It signature-checks the I-modem's original `84D3` receive gate (`BIT * ,3;
RETC NTC`), then periodically drains the existing native 64-entry capture ring.
The coherent rows retain `006F`, input bits `0320`, and their count `0322`.
Capture stops after 1,500 line frames or 150,000 rows; lost intervals are
explicit barriers, and conflicting overlaps/core replacement fail closed.
It requires a traffic run/output directory and cannot share the native capture
slot with `--trace-link-bits`. No firmware state, clock, gate, timer, payload,
traffic origin or acceptance threshold is changed.

`tools/analyze_upstream_gate.py` independently decodes flags/stuffing/FCS and
never joins a capture gap. Its optional `--imodem-result` comparison only accepts
real CPU receive observations with both firmware and independent CRC checks.
Five-octet supervisory packets fit completely in both observations, including
FCS; duplicate witnesses are reported as ambiguous rather than matched by fiat.
Observation line frames are not interpolated wire timestamps.

Compression-enabled, unchanged 90-second controls:

| Artifact | Traffic / both diagnostics | Largest downstream / upstream record gaps | Capture / exact CPU ACK witnesses |
| --- | --- | --- | --- |
| `imodem-compression-upstream-gate-90` | PASS / verified | 4.0 / 3.2 s | 98,620 groups, no capture gaps; 1,177 unique CRC-qualified ACK witnesses |
| `imodem-compression-upstream-gate-90-repeat` | PASS / verified | 1.3 / 1.5 s | 106,720 groups, no capture gaps; 1,526 unique CRC-qualified ACK witnesses |
| `imodem-compression-upstream-gate-90-third` | **FAIL `analog: traffic stalled`** / verified | **5.9 / 3.0 s** | 98,620 groups, no capture gaps; **all 1,115 ACKs have unique CRC-qualified CPU witnesses** |

The first capture contains 3,532 independently CRC-valid upstream frames, all
with corresponding CRC-qualified CPU header observations in the same immediate
line-frame neighborhood. None of its valid frames overlaps a closed I-modem
receive gate. The I-modem gate changes are observed at line frames 2931/2933;
these are sampling observations, not strict close/reopen clock bounds. The
analog rate request is at 2918. The upstream input around promotion includes an
unaligned fragment and an abort, not a valid ACK silently discarded by that gate.
The third run reproduces failure with the same analog request frame (2918) and
I-modem gate observation frames (2931/2933) as the first pass. It has 3,469 valid
upstream frames, one invalid frame, and one abort; no valid frame overlaps a
closed I-modem gate, and **no valid supervisory ACK disappears between the
native pre-gate input and the CPU**. In particular both RR N(R)=96/P=1 packets
observed at 3052/3055 have CPU witnesses. This rules out that return-path ACK
publication hypothesis in a reproduced failure. It does not prove the
rate-promotion handoff correct, repair compression, or supersede the earlier
retained six-second failure in `imodem-compression-pic-sfnm-90`.

Example read-only analysis (output path must be new):

```sh
PYTHONPATH=. .venv/bin/python -m tools.analyze_upstream_gate \
  artifacts/imodem-compression-upstream-gate-90/imodem-upstream-gate.jsonl \
  --imodem-result artifacts/imodem-compression-upstream-gate-90/result.json \
  --output /tmp/imodem-upstream-ack-witnesses.json
```

### Downstream native HDLC source

The mutually exclusive `--trace-downstream-source` profile captures the original
TX formatter at `8487`, after `SACL @00; LT @02` and before the return's shifting
delay slot. It verifies that code signature and **DP=7**, sampling `0380/0382`
(not the receiver's DP=6 cells). The bounds are 1,500 line frames / 300,000 groups.
The decoder labels this as a logical native HDLC source, **not PCM wire proof**;
complete frame hashes permit an independent comparison with the analog input.

`imodem-compression-downstream-source-90-corrected` passes unchanged 90-second
traffic and both diagnostics, with 4.0/3.3-second record gaps. Its source capture
has 143,661 groups, no lost intervals, and 2,887 independently valid frames.
Full frame hashes for N(S)=48,49,50 match the analog's pre-gate decoded input
exactly (`source-to-analog-pre-gate-matches.json`); the frames are emitted at
observed source line frames 2878–2879, before the analog's request at 2880.
The next source I frame is the N(S)=48 retransmission at 3073. This establishes
that the long data-free recovery interval is already present at the native HDLC
source in this control, rather than introduced by the PCM transport.
The repeat passes with 4.1/3.3-second gaps and both diagnostics verified.

The earlier `imodem-compression-downstream-source-90` experiment is **excluded**:
its first diagnostic profile sampled receiver-page cells although the formatter
runs on DP=7. It was stopped, and `capture-exclusion.json` records why it cannot
support a compression verdict. Live DP/count validation now fails closed before
retaining an unsupported stream. No guest or production datapath change follows
from any of these controls. The 5.9-second upstream-audited failure remains open.

## External DTE CTS repair (not established as the compression fix)

The analog terminal already stops starting characters when its modem drops CTS.
The I-modem terminal did not: `SerialChannel.advance()` drained staged host
input regardless of the board's inverted MCR RTS output. Three targeted tests
failed before repair (continued input while stopped, accumulated stop credit,
and input continuing alongside modem output). The host-driver policy now lets
an already-started character finish, holds subsequent bytes, and resumes at
character cadence without a catch-up burst. Modem-to-host output continues
independently. Raw UART clients retain their previous default behavior;
`probe_imodem_analog_pair.py` enables the external terminal policy at the
existing CONNECT/DTE-ready handoff, without moving the traffic origin.

`tests/test_imodem_dte_flow.py` also executes the original assert/deassert
routines at A5EBF/A5F2B in both Python and native x86 execution. Signature-checked
original bytes verify that logical output 022A clears/sets MCR bit 1. Further
cases cover short stops, in-flight completion across poll gaps, loopback,
repeated stops without byte loss or reordering, and deliberate raw UART use.

Unchanged compression-enabled 90-second controls, with both diagnostics verified:

| Artifact | Traffic | Analog / I-modem record gap | CTS stop / blocked polls |
| --- | --- | --- | --- |
| `imodem-compression-dte-flow-90` | PASS | 1.2 / 1.5 s | 0 / 0 |
| `imodem-compression-dte-flow-source-90` | PASS | 4.0 / 1.4 s | 0 / 0 |

These are **not causal evidence of a compression repair**: neither call exercised
CTS backpressure. They retain the original rates, compression, payloads, clocks,
timers, traffic origin and five-second acceptance limit. Earlier whole-call
failures remain failures.

Additional pre-repair source controls are retained separately:
`imodem-compression-downstream-source-90-3` passes traffic (4.0/3.4 s) but
**fails overall diagnostic qualification** because analog ATO return times out;
`imodem-compression-downstream-source-90-4` passes traffic (4.0/3.2 s) and both
diagnostics. Neither establishes reliability.

The upstream-audited failure also distinguishes an earlier ACK boundary: analog
RR N(R)=96/P=0 is CPU-staged at line frame 2918, but no valid decoded upstream
frame acknowledges 96 until RR N(R)=96/P=1 at observed frame 3052. RR95 reaches
the I-modem CPU at 2921. Staging does not prove RR96 was transmitted, and the
invalid/abort interval at 2922–2932 does not independently identify its lost
payload. The 1,115 unique ACK witnesses rule out loss **between valid native
pre-gate input and CPU publication**, not loss before that observation point.
The underlying promotion/recovery harness discrepancy remains unidentified.

## Rate-aligned comparison of saved two-sided traces

`tools/compare_lapm_promotion.py` aligns each call to its own verified analog
rate request, not the start of its trace. It keeps CPU-staged I-frames separate
from independently CRC-qualified receives. In the same −25/+325 line-frame
window (20 ms per frame), the longest completed gaps were:

| Saved call | Traffic | I-modem TX staging gap | Analog RX gap | Upstream I-frames received during the staging gap with N(R) equal to the eventual restart N(S) |
| --- | --- | --- | --- | --- |
| `imodem-compression-upstream-gate-90-third` | FAIL | 5.68 s | 5.76 s | 256 at N(R)=96 |
| `imodem-rate-trigger-steady90` | FAIL | 5.80 s | 5.88 s | 270 at N(R)=60 |
| `imodem-full-rate-lapm-only-90-diagnostics` | PASS | 0.70 s | 0.84 s | 0 |
| `imodem-full-rate-lapm-only-90` | PASS (analog ATI6 timed out) | 0.72 s | 0.80 s | 0 |

In both failures, the I-modem received two P=1 RR commands carrying the
restart N(R), then hundreds of valid I-frames carrying that same N(R). Yet
it did not stage another downstream I-frame until its **own** RR poll received
an F=1 response. The first P=1 RR carrying that N(R) arrived 3.02 and 3.08 s
before I-frame staging resumed, respectively. Neither passing control had a
P/F control exchange in this window. The two failures thus show the same
stall after upstream reception has resumed, not just an extended loss of
upstream frames. The trace does not prove that the firmware accepted the ACK
into its TX window or that the F=1 response caused the restart. It also does
not pin the difference solely on compression; these are separate calls.

### Firmware accepts the early ACK; the final response selects retransmission

The saved I-modem state writes and original `Ie030002.nac` separate the two
RR paths. Both failures accept the first P=1 RR: `AF0CB` advances the cumulative
ACK edge `E5AA` from 95 to 96, or from 59 to 60. The next send cursor `E5A9`
stays at 101 or 64, with only 5 or 4 outstanding against the `E5BC` window of
15. Both snapshots show TX eligibility (`E5B0` bit 0 set and `E5A5=3`). This
excludes an unaccepted first ACK or a full LAPM transmit window at those
observations. It does not establish that the normal TX scheduler visited its
payload check on every poll.

Later, the original `E57F` countdown expires and `AE794` enters recovery
(`E5A5=4`). On the matching F=1 RR, `AF107` clears the outstanding-poll flag
and `AF116` rewinds the send cursor to the already accepted ACK edge; `AF119`
restores state 3. Staging immediately resumes **from a saved frame**, not from
new payload. `tests/test_imodem_lapm_recovery.py` executes the original ACK
handlers and verifies the new-payload versus retransmit branch in both CPU
modes with the two observed sequence-number sets. Its synthetic descriptor
contents are not a replay of the complete failed calls.

The `--trace-lapm` observer records `CA9C` (read), `CA92` (write), modulo-ring
occupancy for valid pointers, and the `E536` compression-flush gate at the
existing packet hooks. The original `AEE0E` path checks availability and may
request a compressor flush before trying again. These snapshots are not
instruction coverage and cannot prove the queue stayed empty between
packets. The older captures did not retain these pointers.

### Matched 90-second virtual calls with payload-ring and DTE evidence

Replayed the saved compression-enabled workload over the local virtual pair,
then ran the same command with only `--no-data-compression` added. Both calls
completed ATI6 and ATO at both endpoints. The five-second maximum record gap
and all original traffic checks were unchanged. See the [compact comparison
and replay commands](../artifacts/imodem-x2-payload-ring-comparison/summary.json).
The raw captures were retained under `/tmp/courier-x2-payload.kMYQyD/`.

| Run | Whole-window traffic | Analog / I-modem record gap | I-modem staging gap | Payload ring during staging gap |
| --- | --- | --- | --- | --- |
| V.42bis | **FAIL**, `analog: traffic stalled` | 5.9 / 3.4 s | 5.68 s | Empty at all 555 samples across 62 observed line frames |
| LAPM only | PASS | 1.3 / 1.5 s | 0.70 s | Nonempty at all 3 samples (up to 254 bytes) |

The failing call's last host submission before the gap was record 127. At
first stall the analog receiver had received exactly 127 complete records
and the first 121 bytes of record 127 (zero-based). The I-modem's simulated
UART queue was empty, with 67,994 bytes admitted: exactly the preceding 26
command bytes plus 128 × 531-byte records. The host submitted **no new I-modem
record** during the gap; record 128 was submitted only after the analog receiver
completed record 127. The empty payload ring therefore does not establish a
compressor failing to process a continued workload: this harness intentionally
waits for the previous record at the peer before originating another.

The first post-gap I-frame, N(S)=89, used the same payload pointer and length
as the copy staged just before promotion. Analog last accepted N(S)=88 before
the pause and next accepted N(S)=89 after that retry. The independent upstream
capture found 1,090 valid supervisory frames with unique CPU witnesses, no
capture gaps, and the same gate close/reopen observations at 2931/2933. Thus
the new run again shows recovery of an outstanding record, not a failed
upstream ACK publication. An open-loop offer can be a separate control, but
must not replace this workload's failure verdict. No modem behavior or timers
changed.

### First missing frame and why recovery took longer

`tools/correlate_lapm_downstream.py` compares **full-frame hashes including
FCS** at the native source, analog pre-gate input, and analog CPU CRC hook.
It reports duplicates as multiple observations, rejects a source capture
whose summary differs from the pair result, and does not fabricate frames
across missing capture groups. Gate-write timestamps are retained DSP
observations; native HDLC source is not a PCM measurement. See the
[compact three-run report and replay commands](../artifacts/imodem-x2-first-missing-frame/summary.json).
The two new raw captures were retained under `/tmp/courier-x2-source.NTOpBH/`.

- **5.9 s failure above (request frame 2918):** the analog pre-gate capture
  decodes original N(S)=89..93 with valid FCS; none of those exact hashes
  appears at its CPU CRC hook. `006F` changes from `0EEF` to `08E7` while
  the native groups for N(S)=89 are arriving, clearing the receive enable.
  The earlier run has an upstream native capture, not a simultaneous
  downstream native source capture.
- **Fresh downstream-source run (request frame 3030):** all nine original
  I-frames N(S)=97..105 have one identical full hash at the native source
  and at analog pre-gate input, without a capture gap. The latest retained
  gate write before each frame has the receive bit clear, and none of the
  nine hashes reaches the CPU hook. Analog accepts N(S)=96 before the
  pause and the N(S)=97 retransmission after it. This run **passes** the
  unchanged five-second traffic gate (4.1 s gap), with both diagnostics
  verified; it is not a no-loss control.
- **Downstream-source repeat (request frame 2880):** original N(S)=52 and
  53 again match end to end from the native source to the analog pre-gate
  capture, with the gate disabled and no matching CPU hashes. The source
  also includes N(S)=51, the first frame accepted after recovery, but the
  analog pre-gate capture does not contain its complete original copy.
  It therefore cannot localize that particular copy. Traffic passes again
  with a 4.1 s gap; overall diagnostics fail because analog ATO times out.

The I-modem state trace explains the different recovery lengths. In the
failure, the first analog RR poll advances `E5AA` from 88 to 89 and refreshes
`E57F` from 11 to 30 at relative line frame +134. The I-modem enters its own
poll recovery at +279. In the shorter run the corresponding ACK edge (97)
was already accepted at +3. The later poll at +137 changes neither the ACK
edge nor its countdown, and the I-modem enters poll recovery at +187. The
repeat also shows no ACK/timer write while handling its first peer RR poll
and enters recovery at +187. The [original-handler test](../tests/test_imodem_lapm_recovery.py) verifies that
an advancing RR refreshes the countdown while a repeated ACK does not. This
is evidence for the difference in recovery length, not a reason to bypass or
shorten the timer. The repair target is the original in-flight data/ACK
handoff at rate promotion.

### Exact bearer audit and the upstream ACK fragment

[Audit both recorded directions](../tools/audit_x2_promotion_bearer.py) using
one unique sample-aligned anchor per direction. The audit applies only the
bridge's recorded gain and G.711 conversion, then compares the same fixed
window (−25/+325 line frames), without re-aligning after the rate change.
All three calls match exactly at **56,000 samples per direction per call**.
This excludes a sample insertion, loss, or corruption between those recording
points, not a defect inside the transmitter or receiver DSP.

Independent decoding of the I-modem's recorded startup waveform recovers
CRC-valid **89–93**, **97–105**, and **51–53**, respectively. These are
full-frame hash matches to the previously witnessed pre-gate frames and,
where retained, the native HDLC source. The important additional frame is
the repeat's **N(S)=51**: its hash matches the native source and its waveform
arrives sample-exact at the analog line, but the bounded pre-gate recorder
still has no complete copy. It is therefore localized to after the analog
line recording, not specifically to the receive gate in that repeat.

In the 5.9-second failure, the analog CPU staged RR **N(R)=89, P=0** at
relative line frame −1. The I-modem's independent upstream pre-gate stream
shows a malformed HDLC abort at +4..+13 starting with **`01 01 B2 51`**: the
same three RR header bytes and first FCS byte. The complete expected frame
is `01 01 B2 51 13`; the abort has `03` instead of `13` and is not a valid
ACK. The capture has no gaps and no valid copy of that RR. The first valid
ACKs carrying 89 are the later P=1 polls at +134 and +137. This ties the
missing ACK to an observed fragment near promotion and rules out the virtual
transport between the recorded line endpoints for this instance. It does not
separate an analog transmitter interruption from I-modem demapper loss.
See the [three-call bearer audit with input hashes](../artifacts/imodem-x2-promotion-bearer/summary.json).

### Analog TX formatter proves the missing acknowledgment was formed

`COURIER_403_RATE_TX_TRACE=1`, with `--analog-trace-lapm`, selects the
original analog formatter at **82B9** in place of the analog receive-bit
capture. `82B8` stores the unshifted word at `03D0`; `82B9` loads its width
from `03D2` on DP=7 before the return's `SATL` delay slot. The B349/B34B path
calls the formatter before its scrambler. The observer signature-checks the
firmware, retains up to 16 pre-request snapshots at roughly 5 ms intervals,
and keeps the normal 200 ms post-request bound. The I-modem can retain its
separate `--trace-upstream-gate` capture simultaneously. Both observers are
passive; this selects the sole analog DSP capture slot and does not change
clocking, firmware state, timers, or traffic checks.

Two 90-second virtual trials reproduced the **5.9 s analog record gap** and
verified both diagnostics. The first capture did not retain a complete
formatter frame near the request and is inconclusive about the missing ACK.
The pre-roll repeat retained 19 CRC-valid formatter frames, of which 18 have
exact full-frame witnesses in the I-modem's native pre-gate input. The lone
exception is the staged **RR N(R)=4/P=0**, whose complete formatter bytes are
`01 01 08 80 09`, including valid FCS. Its formatter group observations
bracket the rate request (`−41,173` to `+36,030` analog DSP instructions).
The preceding RR N(R)=3 is present at the I-modem in line frames +3..+4;
the next pre-gate event is an unaligned fragment spanning +4..+14. There is
no valid copy of RR4/P=0 in that gap-free native capture. The sampled gate
close/reopen are +14/+16, and the first valid RR acknowledging 4 is a later
P=1 poll at +132. A same-call fixed-offset PCM audit matches 56,000 samples
in each direction exactly.

Thus, for the reproduced failure, the missing ACK was **formed in full**;
it is lost after the analog formatter and before I-modem pre-gate HDLC
observation. This rules out a failure to form the ACK, transport loss
between the line recordings, or loss only at the I-modem CPU after a
valid pre-gate frame. It does not prove that the final symbols were
modulated onto the bearer. The remaining boundary is the analog
scrambler/symbol output versus I-modem demapping during promotion.

See [both reports and replay commands](../artifacts/imodem-x2-upstream-native-tx/summary.json).
Raw captures were retained under `/tmp/courier-x2-tx-bits.wqXCfJ/`.

### Scrambled-bit comparison places the loss before I-modem descrambling

`COURIER_403_RATE_TX_TRACE=queue` selects **B360**: the analog DSP has run
its scrambler (`8CB7`) and advanced the modulator bit-ring write cursor.
The offline auditor qualifies the captured bit order and scrambler by
requiring at least two distinct CRC-valid frames with a unique polynomial.
`--trace-upstream-descrambler` selects **9096** on the I-modem instead of
its normal pre-gate hook: `0320` still holds the scrambled input and ACC
contains the descrambled result, before the store. Both profiles are
signature checked and keep the existing capture bounds. The respective
receive gate is observed, not overridden.

In a 90-second compressed run that passed traffic and diagnostics (4.1 s
maximum analog record gap), `RR N(R)=41/P=0` was staged at promotion and
was CRC-valid in the analog queue (`01 01 52 5F F4`). The I-modem's matching
prefix ended in an abort at +4..+6 (`01 01 52 5F B4 A1 5C 23`), with no valid
copy. Starting at the preceding exact `RR N(R)=40`, a fixed-offset comparison
matched the first **159 scrambled bits** then diverged **47 bits after the
RR41 opening flag began**, within its final FCS octet. Six of the 169 bits
compared through the expected closing flag disagreed. These are differences
at the I-modem's *input* to the descrambler, not errors introduced by LAPM,
the receive gate, or the descrambler itself. Recorded line transport was
exact for 56,000 samples in each direction. This is a frame-loss witness in
a passing call, not a second localization of the five-second failure.

The other two queue trials did not capture the corresponding complete RR:
initial queue-only tracing passed traffic and diagnostics; the paired repeat
failed traffic at 5.9 s, passed diagnostics, and contained no staged
RR126/P=0 near promotion. It cannot establish that the longer failure loses
its ACK at the same point. See the [three reports, commands and input hashes](../artifacts/imodem-x2-upstream-scrambled/summary.json).

### The modulator read the intact ACK in a passing call

`COURIER_403_RATE_TX_TRACE=dequeue` captures at **B38E** in the `B37E`
ring-read helper, before the `RETD` delay slots finish combining and shifting
the words. The offline decoder reconstructs the returned bit group from
the advanced cursor (`03AF`), the width (`03FF`), and the ring words. It
checks the model against both ACC and AR2 on every row and splits at cursor
breaks. The first attempted hook at `B390` returned no rows because native
PC capture does not observe instructions executed inside delay slots; it
is not evidence of a silent transmitter.

In a paired queue-read/`9096` capture, **RR N(R)=124/P=0** was staged at the
request and was read out of the modulator ring intact (`01 01 F8 0F FE`).
The I-modem instead observed `01 01 F8 0F 22 D4 75 12…` in an abort. From the
preceding exact RR123, the fixed-offset scrambled comparison matched **284
bits**. The first difference was 43 bits from RR124's opening flag (in the
last FCS octet), in an I-modem group observed at +4 with the receive gate
**still open**. Seven bits disagreed through the expected closing flag.
All 56,000 recorded PCM samples compared per direction matched. This call
passed traffic and diagnostics, with a 1.2 s maximum analog record gap;
the gap's resumption sequence was not the number in the damaged ACK.

A repeat passed with a 4.0 s record gap. It matched 495 scrambled bits
from the preceding exact I-frame before the first difference at +4, again
with the gate open. The next I-frame began with the expected header but
aborted pre-gate. The bounded ring read did not decode a complete copy of
that frame, so this is a repeat of the early bit divergence, not a second
complete ACK witness. See the [reports, replay commands and hashes](../artifacts/imodem-x2-upstream-dequeue/summary.json).

This witness rules out a post-enqueue ring drop for RR124: the mismatch is
after the ring read, but before the I-modem's descrambler. It does not yet
separate analog symbol generation/PCM output from I-modem symbol recovery,
or prove that the 5.9 s failure shares this exact boundary. Comparing the
analog mapper output with the I-modem demapper input is the next useful
observation, rather than changing the LAPM recovery timer or gate.

### Analog transmission switches to the firmware's promotion waveform

The passive **B08C** symbol capture (`COURIER_403_RATE_TX_TRACE=symbol`)
observes the I/Q point just before the firmware copies it into the
pulse-shaping history. At the rate request the points initially still come
from the regular `AFC9/B006` data mapper. At +107,863 DSP cycles the observed
continuation becomes `AEAB`, followed by `AF03` and `AF6F`. These alternate
callbacks feed the point generator from control state or the rate sequence
(e.g. `AEAB` derives the index from `@49`; `AF03` scrambles a constant `000F`),
not the regular data-ring reader. The read and write cursors stayed at 20/48
through the captured alternate phases, even though the mapper was still
producing points. This run passed traffic and diagnostics (4.0 s record gap).

The analog TX waveform did not go silent. Aligned by one exact PCM anchor
near promotion, the call shares **1,807–1,826 consecutive identical samples**
(226–228 ms) with four previous calls with different data. Two of those
calls independently failed the unchanged 5 s traffic gate. The shared
waveform begins roughly 22–34 ms after the coarse request frame in these
recordings. These are recorded waveform offsets, not symbol timestamps or
an independent V.34 decode. They show that a repeatable transmit waveform
replaces traffic; they do not show whether the preceding data symbols were
all emitted correctly.

A simultaneous symbol/ring capture (`COURIER_403_RATE_TX_TRACE=symbol-ring`)
verified that **28 bits remained unread** when `AEAB` took over and the ring
contents and both cursors remained frozen through the approximately 200 ms
capture. The unread fragment did not contain a complete CRC-valid frame.
The preceding five complete ring-read frames all match exact CRC-valid
I-modem pre-gate frames. From the last exact one, I-modem scrambled input
agreed through 368 bits and first diverged **62 bits before the ring-read
boundary in the aligned bitstream**, with the I-modem receive gate still
open. A stalled read cursor therefore cannot by itself explain the
corruption of the consumed suffix. This call passed traffic (4.0 s) but
failed the analog ATI6 diagnostic; those verdicts remain separate.

The next discriminating test is to compare the last data points at the
analog pulse shaper with the I-modem's symbol decisions just before it
recognizes the deterministic promotion waveform. A repair must preserve the
consumed data tail as well as account for unread bits, without bypassing
native training or changing LAPM recovery. See the
[paired reports, commands and input hashes](../artifacts/imodem-x2-upstream-symbol-handoff/summary.json).

### The regular I-modem slicer stops without a preceding residual spike

Two unchanged 90-second compressed calls with `--trace-upstream-slicer`
both reproduced the **5.9 s traffic failure** and passed diagnostics. The
signature-checked **BD90** hook samples the four decision-directed residuals
before the receiver's energy accumulator, as well as its LAPM receive-gate
bit and descrambler-ring cursors. Both captures had zero capture gaps.

The last groups on this path at +4 still had their receive gate open. Their
maximum residual energies were **3,780 and 4,300**, below their pre-request
baseline maxima of 7,206 and 7,486. There were no BD90 observations at
+5..+12 in either call; the path resumed at +13 with the gate closed and
much larger residuals. The observed gap was **7.53–7.56 million I-modem DSP
cycles**. This is a pause in this particular decision path, not proof that
the ADC or every receive path was idle. Decision-directed distance also
cannot certify a correct decision. The evidence does not show an increasing
error burst on the path before it stopped.

The second call simultaneously captured analog **B425** with
`COURIER_403_RATE_TX_TRACE=shaper`. An independent integer FIR replay from
original coefficient words and observed histories reproduced both native
filtered outputs for **1,795 rows** (547 before, 1,248 after the request),
with zero mismatches. The audit does not replay the third polyphase arm:
that arm has already updated part of its history by B425. At the first
observed `AEAB` continuation, 26 of 28 history words were unchanged from
the preceding sample; there was no wholesale shaper history reset. Both
calls again passed the exact fixed-offset comparison of 56,000 recorded
PCM samples per direction.

This shifts the next check to the I-modem's **receive phase selection**:
identify which continuation takes over from BD90 and whether it discards
still-buffered regular symbols when it recognizes the promotion waveform.
The filtered baseband comparison does not yet exclude a later modulation
or DAC issue. No modem behavior or verdict rules changed. See
[the two failure captures, commands and input hashes](../artifacts/imodem-x2-upstream-slicer-shaper/summary.json).

### The first bad bit can be the first group from the promotion demapper

Two unchanged 90-second loopback calls paired the analog queue-read trace
with the I-modem descrambler input and a native DSP write watch. Both passed
traffic and diagnostics, with record gaps of 4.0 and 4.1 s; neither is a
repair or a new witness of the 5.9 s failure.

- In the `006F` watch, the first differing scrambled bit was in the first
  **2-bit** group after the matching regular **8-bit** groups, at +4. The
  native `A8D5` `APL *, #F9F3` (observer PC `A8D6`) cleared the receive gate
  at +5, **1,100,596 I-modem instructions after** that first differing group.
  `9037` reopened it at +15. Thus the gate was not the switch that introduced
  the bad bits.
- In the `032F` watch, `A8B9` installed **`B8B6`** in place of regular data
  continuation `BA16`. The first differing group followed only **2,589
  I-modem instructions** later; the bracket changes directly from 8 to 2
  bits with the gate still open. The original `B8B6` code derives the group
  from the signs of its inputs, sets the width to two at `B8C2`, and calls
  the same descrambler. The subsequent continuation writes were `A45A`,
  `B8B6` again, and `BA16` via `AAD3` at the return to eight-bit input.
  `A54D` also installs `B8B6`, but it was **not** the first selector write in
  this capture.

Replaying four earlier paired traces with group widths attached finds two
more first mismatches on the 8→2 boundary and one within the ensuing two-bit
stream. In the failed replay there is no mismatch in the available 512-bit
comparison; it does not span the damaged frame. The new watches identify
an intentional firmware demapper change, not an analog-to-digital transport
error. They do not show whether the modem changed modes at the correct
received-symbol boundary or whether its transmit peer had already ceased
emitting the remaining regular symbols.

A useful repair test must show that the last regular group/HDLC closing
flag survives before the `A8B9` handoff; merely closing the HDLC gate earlier
would hide the abort without recovering the ACK. The original promotion and
retransmission timings are unchanged. See the
[watch reports](../artifacts/imodem-x2-upstream-phase/summary.json) and
[prior-capture replay](../artifacts/imodem-x2-upstream-phase/prior-capture-replay.json).

### Native DAC conversions reach the bearer without a sample slip

`COURIER_403_RATE_TX_TRACE=mixer` retains a bounded native DAC conversion
run and samples the **B43D** carrier/echo arithmetic. An integer replay
matches the separate `03FF` store and accumulator on **5,385 rows** across
two calls. That store isn't the DAC word. The transmit FIR I/Q and
oscillator words also reconstruct the earlier `B435` transmit carrier
value. Fitting one gain and integer delay before the request gives a
**19-native-sample delay** in both calls. Holding those values fixed, its
correlation with the actual DAC stays above **0.995** in both the final 32
regular samples and the first 32 promotion samples. This is not a bit-exact
reconstruction of the downstream gain/filter stages and cannot certify an
individual V.34 symbol.

Independently, fixing the DAC-to-line delay and fractional phase using only
96 pre-request samples lets the 9,600-to-8,000 Hz FIR replay predict all
**1,504 held-out 8 kHz samples exactly in each call**, including the
promotion interval. The prior transport check remains exact for 56,000
samples per direction per call. In the second call an independent `032F`
write watch again shows `A8B9` switching from `BA16` to `B8B6`, directly
between eight- and two-bit descrambler groups.

Both calls passed traffic (4.0 s and 3.9 s); the second failed analog
`ATO` diagnostics. These witnesses weigh against a DAC/resampler sample
slip, not against every possible transmitter or receiver error in the 5.9 s
failure. An independent upstream V.34 decode would allow the final regular
symbols in the waveform to be compared to the I-modem's handoff, rather
than inferring their contents from waveform correlation. See
[reports, replay commands and input hashes](../artifacts/imodem-x2-upstream-dac/summary.json).
The first separate `v90_upstream_replay` attempt at 3200 baud/24000 bps
reported a high-carrier B1 acquisition, but its bit output contained **no
CRC-valid HDLC frames**. Low-carrier and forced CP-prime probes also supplied
no frame witness. This does not qualify the external decoder on this tap,
and cannot be used to decide whether the last regular symbols were valid.

### A failed call shows correct bits stranded in the I-modem receive ring

`--trace-upstream-buffer` observes the 9096 descrambler input and output,
plus the receive selector, ring words and write/read cursors. It checks
both the descrambler and the original `C09D` ring-reader signatures. In a
new unchanged 90-second call, traffic failed at a **6.0 s** analog record
gap while diagnostics passed. No capture gap or PCM transport mismatch
was observed.

The last regular octet (`FB`) independently agrees with the bits at the
previous read position in the captured ring. Immediately before `A8B9` installed `B8B6`, the cursors were **74/72**:
**two already-demapped scrambled bits (`10`)** were unread. The preceding
72 scrambled bits agree at fixed alignment with the analog transmit ring
read, and those two unread bits match the next two analog bits. The first
training group instead supplied `01` to the descrambler with the HDLC gate
still open. The old cursor pair and unread bits were still present at the
last training observation; the first regular observation after `AAD3` had
cursors **77/8**. This directly witnesses the original handoff abandoning a
correct sub-octet tail, not just an error at the DAC or a gate that closed
on a valid complete frame.

That does **not** make flushing those two bits a fix. An offline control
feeds only the two real unread bits through the established descrambler
history; it completes **no CRC-valid frame**. Moreover, the analog CPU
never staged the expected `RR N(R)=126/P=0` near promotion in this call.
The original downstream I-frame `N(S)=126` was independently decoded
CRC-valid from the startup waveform just before the request (source sample
span −259..−175), survived exact PCM transport, but its complete hash was
absent from the analog CPU CRC gate. This run used the analog TX capture
slot, so it cannot say where inside the analog receive path that copy was
lost. An upstream-only drain would not recover the unstaged ACK or the
original downstream frame.

The next repair test needs to preserve the final complete data group and
HDLC closing flag in **both** directions, and must repeat the original
failed workload rather than treating the two recovered bits as a pass.
See [the matched failure report and replay command](../artifacts/imodem-x2-upstream-buffer/summary.json).

### Downstream closing-flag witnesses

The downstream report now identifies the first and last analog pre-gate
capture groups spanning the closing flag and compares the retained `006F`
writes on that same DSP clock. In the archived **5.9 s** record-gap failure, original
`N(S)=89` has a unique full hash match between independently decoded startup
PCM and the analog pre-gate bits. `F7E0` (write observer PC `F7E1`) cleared
bit 3 during the original frame, **260,578 DSP instructions before the first
captured group of its closing flag**. The retained gate state was closed
through the flag and the exact frame hash never appears at the analog CPU
CRC gate. Four subsequent original I-frames have the same pre-gate/CPU
split. The separately staged `RR89/P=0` was also malformed before the
I-modem receive gate, so this does not reduce the original stall to a
single-direction defect.

With RX pre-roll and the independent I-modem framer capture, a new call
matched the complete original `N(S)=50..58` frames at the framer, startup
PCM and analog pre-gate, with the retained gate state closed throughout
all nine closing flags and no exact analog CPU match. The three preceding
frames `47..49` have all four witnesses, including the CPU CRC gate. That
call **passed** the traffic check (3.9 s record gap) and diagnostics. The
analog capture had one continuous run with 16 pre-request snapshots and
no unverified snapshots or unsupported rows. The missing original's
closing flag did not just miss the gate by one bit in either call. A repeat
passed both checks (4.1 s record gap) and again matched the original first
missing frame, this time `N(S)=38`, at the framer, startup PCM and pre-gate
capture. The gate closed during that frame and before its closing flag.
The report retains CPU times for exact-hash matches: the following `N(S)=39`
matched at **+197 line frames**, during recovery, not during promotion.

A clean checkout of `2213558` reproduced the **5.9 s** record-gap failure
with passing diagnostics. The original `N(S)=125` matched by full hash in
the I-modem framer, startup PCM and analog pre-gate capture, but not at the
analog CPU CRC gate. The analog gate closed during the frame, **259,582 DSP
instructions before the first closing-flag group**. Both PCM directions
matched all 56,000 compared samples. This run verifies the failure on the
published source, independently of other local worktree edits. It predates
the `185bf37` CTS pacing follow-up, which addresses host input bursts, not
the DSP promotion gate.

[Report, input hashes and replay commands](../artifacts/imodem-x2-downstream-flag/summary.json).

### Smaller virtual line batches do not preserve the downstream tail

The socket pair defaults to 20 ms exchanges. With 10 ms exchanges, the
same receiver-paced 90-second workload still loses complete original
frames before the analog CPU, even though both tested calls recover below
the 5 s traffic limit. The LAPM observer now records the actual line grid;
the trace horizon is 30 seconds at either cadence, and the promotion audit
keeps its −0.5/+6.5 s window and fixed-offset 56,000-sample PCM comparison.
A packet cap strictly after the audit window does not invalidate that
window when the trace accounts for all omitted packets.

- **10 ms, socket window 1:** traffic and diagnostics passed (3.9 s analog
  record gap). Original `N(S)=84..90` matched the native framer, decoded PCM
  and analog pre-gate CRC/hash, with the gate closed through each closing
  flag and no matching analog CPU CRC-gate observation.
- **10 ms, socket window 2** (one extra exchange of modeled transit delay):
  traffic passed (3.4 s record gap); I-modem diagnostics timed out while
  querying. Original `N(S)=105..111` had the same three exact witnesses, a
  closed gate at each closing flag and no exact CPU match.

Two further unchanged-workload runs reproduced the longer failure:
**5.8 s at 5 ms/window 1** and **5.9 s at 10 ms/window 1**. Diagnostics
passed in both. Original `N(S)=125` and `N(S)=88`, respectively, matched
at the framer, startup PCM and analog pre-gate, but not at the analog CPU.
In these two failures the gate closed during the frame, **43,288** and
**88,647** analog DSP instructions before the first closing-flag group.

All four calls matched all 56,000 compared PCM samples per direction.
Reducing the 20 ms socket batch is therefore not sufficient to prevent the
long stall or the original loss. Passing traffic in the other two calls
means recovery within the limit, not payload continuity across the
handoff or evidence to change default batching.
[Line-grid reports and replay commands](../artifacts/imodem-x2-line-grid/summary.json).

### Delaying delivery of the native rate command can change recovery, not prevent loss

A disposable checkout held only the committed `0054:000c` mailbox word,
kept the host slot busy, then passed the word and the normal ASIC response
through the original paths. The native rate handler, receive gate, training,
LAPM timers, and 90-second record checks were unchanged. The actual holds
were 115 and 461 codec frames at 9,600 Hz (about 12 and 48 ms). This is an
experiment in when the command and its response are delivered, not a claim
that real hardware has either delay. The patch is not in the shipped bridge.

At the default 20 ms line cadence, the zero-hold control passed traffic and
diagnostics with a **4.0 s** downstream record gap. The first 12 and 48 ms
calls also passed both, at **1.2 s**. The 48 ms run had four original
I-frames (`N(S)=24..27`) with exact framer, waveform and pre-gate hashes and
CRC-valid CPU observations strictly between the bracketed request and gate
close. It still lost original frames `28..34`. The first 12 ms run likewise
lost original frames `90..96`, with the gate closed through their closing
flags. Both PCM directions matched all 56,000 compared samples in all
three calls.

The faster runs followed a different, observable recovery path. The first
post-switch I-frame acknowledging the last intact downstream frame
advanced `V(A)` **88→90** at +21 line frames (12 ms hold) or **24→28** at
+22 (48 ms hold). The control's analogous ACK at +19 was a duplicate; its
`V(A)` was already 125. In the delayed runs, fresh out-of-order downstream
I-frames reached the analog CPU after reopening. The analog staged a REJ
for the missing sequence at +54, the I-modem saw it CRC-valid at +58/+59,
and the original sequence was retransmitted successfully at +60/+61 with
a different full hash. The shorter user gap was therefore not uninterrupted
original-frame delivery. These are different calls, not counterfactual
replays of one identical trace.

The compressed 12 ms repeat and a separate LAPM-only 12 ms control both
passed traffic and diagnostics at **4.0 s**. In the compressed repeat,
the RR for `N(R)=37/P=0` staged at the request arrived intact at the I-modem
pre-gate and CPU at +4 and advanced `V(A)` **36→37**. Its delivery was not
sufficient to prevent the stall: downstream originals `37..39` still
missed the analog CPU, and no REJ for `37` reached the I-modem. A blind
mailbox delay is therefore not a repair. The remaining handoff needs to
keep the downstream source and receiver in data mode long enough to finish
original frames, not just make one ACK or the recovery path more favorable.

[Lab patch, commands and exact witnesses](../artifacts/imodem-x2-mailbox-delay/summary.json).

### The first good CRC is not necessarily delivery of the missing sequence

The original 403 receive path compares `N(S)` with `V(R)` at `8D612`,
branches away on a mismatch, and increments `0B78` modulo 128 at `8D621`
only on the in-order path (write observer `8D624`). The new
`tools/audit_x2_receive_order.py` verifies those instructions against the
ROM and requires the associated `V(R)` write strictly after the CRC hook
and before the next packet hook. A CRC-valid out-of-order frame can elicit
REJ but is not receive progress; a missing or ambiguously ordered state
write is not treated as proof of delivery.

| Capture | Gap between good CRC arrivals | Gap between verified `V(R)` advances | First out-of-order → first in-order after the gap |
| --- | ---: | ---: | --- |
| 12 ms command hold | 0.80 s | **1.18 s** | 97 → 90 |
| 48 ms command hold | 0.82 s | **1.18 s** | 35 → 28 |
| 10 ms line / window 2 | 0.80 s | **1.17 s** | 112 → 105 |
| Clean 5.9 s record-gap failure | 5.82 s | **5.82 s** | none → 125 |

The fast trials still recovered earlier, but the older CRC-only reports
could pick the wrong target for the ACK audit (`N(R)=97` instead of 90,
for example). `tools/audit_x2_promotion_bearer.py --order-rom` now uses the
verified in-order sequence instead; without the ROM it labels the fallback
as unverified. This changes no traffic verdict, guest behavior, or retry
timer. [Checked sequence reports](../artifacts/imodem-x2-receive-order/summary.json).

### Analog DSP service batch and trace-free controls

The pair probe can forward `--analog-dsp-batch N` to the analog worker;
leaving it unset preserves the worker default. The test changes how often
the worker services the C50, not the CPU/DSP cycle ratio, 20 ms line
exchanges, negotiated settings, workload, or verification limits.

- **Default 256, traces off:** the unchanged compressed workload failed
  with a **6.1 s** analog record gap and passing diagnostics. The ROM
  LAPM/error observers, DSP write watch, and continuous native capture
  were off. This reproduces the traffic failure without the diagnostic
  hooks; it does not independently identify a missing frame.
- **Batch 1024:** traffic and diagnostics passed with a **4.4 s** record gap.
  Original `N(S)=31..40` decoded CRC-valid before the analog gate and had
  no exact CPU match. `V(R)` progress paused **3.78 s**.
- **Batch 64:** the first call passed both verdicts with a **1.3 s** record
  gap, but originals `16..23` still missed the analog CPU. Out-of-order
  `24/25` appeared before `16` advanced `V(R)` **1.20 s** after the last
  in-order frame. This is faster recovery, not preservation of the tail.

- **Batch 64 repeat:** traffic failed at **6.0 s** with passing diagnostics.
  Original `N(S)=12..14` decoded CRC-valid upstream of the analog gate but
  had no exact CPU match. No `RR12/P=0` was staged at the analog CPU near
  the request. In the bounded receive capture, raw ADC queue depth was
  **58–191 line samples**, and the cumulative empty-frame counter did not
  advance across the request.

There were zero reported connected analog ADC empty frames in all four
calls. Each traced call matched 56,000 samples per PCM direction. Reducing
the service batch is not a reliable remedy; the default is unchanged.
[Batch controls and replay commands](../artifacts/imodem-x2-dsp-quantum/summary.json).

### Native peer-pattern recognition comes later than valid old-mode frames

A separate replay of the archived 6.0 s quality-trigger failure matches
both the `F7E0` and `F851` first-execution counters to their `006F` writes
on one analog DSP clock. The gate was closed before all four observed
valid closing flags (`N(S)=48..51`) and no retained gate write intervened
before `F80E`. The native four-match branch (`F7FC` tests `71C7`, `F802`
checks count four) was first taken **3,352,886 DSP instructions after** the
last observed valid flag. This is a later protocol landmark, not the first
training symbol or proof that the intervening bits were all user data. The
next boundary to test is the first peer mode-change symbol: that is a
better candidate for a safe receive handoff than a fixed hold or the later
four-match branch. [Verified native timeline, with hashes for the local raw capture](../artifacts/imodem-x2-pattern-boundary/summary.json).

### The downstream peer sends a recognizable pre-transition sequence

`tools/audit_x2_downstream_transition.py` locks the I-modem's startup phase
using pre-request CRC witnesses, then scans forward without rephasing or
skipping a group. Eight calls share **4,344 consecutive descrambled bits**
(181 complete groups, 135.75 ms) immediately before the first group that
cannot represent a startup symbol. This suffix contains no HDLC flag.
Its first six 24-bit groups all decode to `A4000D` (LSB first).

The same six-group prefix was tested without fitting it to six more calls:
a LAPM-only control, a stock failure and four shorter line-grid controls.
Each had the two adjacent source hits expected from seven repetitions of
the 24-bit word. The first hit fell **90–1,122 samples (11.25–140.25 ms)**
after the last CRC-valid frame's complete closing group across all 14
calls. The hit itself moved from +687 to +1,305 line samples relative to
the request frame; neither a fixed mailbox delay nor the first impossible
group locates it reliably.

At the analog pre-gate tap, full-frame hashes with FCS establish one fixed
bit offset per call. **All 13 captures that reached the prefix** matched
through all 144 bits, uniquely at the expected position, and first
diverged on bit 145. The 48 ms hold capture ended before the prefix and
cannot confirm the receiver side. The early `F7E0` gate write preceded
those observations; the `F851` follow-up write came about 31–35 thousand
DSP instructions after the final matching group. Across the 13 paired
witnesses, **81 I-frames** matched source PCM and analog pre-gate, and closed
between `F7E0` and the prefix. They are not evidence of CPU delivery.

This is a measured receiver-side boundary, not yet a gate guard. A
six-group detector without lookahead would deliver the first 144 bits
before recognizing them. Conversely, matching this pattern in a bounded
set of calls does not certify it against arbitrary LAPM payload. A narrow
next experiment should observe the native recognition state while checking
whether the downstream tail can be drained without passing those bits to
HDLC. The upstream ACK handoff remains separate.
[Discovery and holdout replays](../artifacts/imodem-x2-downstream-transition/summary.json).

### A bounded drain is possible in replay, but payload is not a gate guard

`tools/replay_x2_receive_guard.py` walks the retained analog demapper groups
in order, holding up to **144 bits** (4.5 ms at the 32 kb/s startup rate)
before releasing whole groups. In all 13 qualified replays it reproduced
the exact old-rate prefix, including the **81 CRC-valid I-frames** that
closed after the stock gate. It released none of the observed marker. This
never fed guest firmware and does not demonstrate live CPU delivery.

The check also constructs an ordinary CRC-valid HDLC I-frame containing
`0d 00 a4` repeated six times in its payload. The marker is group-aligned
and survives HDLC bit stuffing. The same guard stops at that payload and
loses the valid frame. The lookahead size is practical for these captures;
the content-only stop decision is not.
[Offline replay and counterexample](../artifacts/imodem-x2-receive-guard/offline-lookahead.json).

In the archived call with exact `F80E` first-execution evidence, that branch
ran **75,300 DSP instructions after** the analog tap's first marker group
and before its last matching group. The native four-match result is too
late to close an unbuffered receive path at the start of the marker.
[Same-core ordering](../artifacts/imodem-x2-receive-guard/archived-native-order.json).

A new stock-timing call retained the native recognizer rings **at the end
of the request window**, not at hangup, when later activity had evicted
these entries. `tools/audit_x2_native_recognizer.py` uniquely matched a
consecutive sequence of `F7FC`/`F830` accumulator words to the clocked
`F7D5` shift-register stores on the same DSP. The first retained `71C7`
word associated with `F7FC` came **27,264 DSP instructions after** the
first pre-gate marker group, followed by two more at +50,482 and +73,254.
The `71F8` follow-up was at +146,313. No retained `F7D5` store had `71C7`
before the marker. The PC ring still did not reach the initial gate write,
and the first retained compare count was already one; this does not date
its initialization or rule out a different earlier signal. Traffic passed
at 4.0 s, but the analog `ATO` diagnostic timed out and diagnostics failed.

The known native recognition comes **inside** the marker rather than
before it. A live lab candidate would need to confirm native promotion
while holding the relevant demapper groups, and let those groups continue
as data when the prefix occurs in a frame without that confirmation.
It must also preserve native timeout behavior and test the upstream ACK
path independently. No guard is installed in the emulator.
[Request-scoped native trace audit](../artifacts/imodem-x2-receive-guard/request-scoped-native-order.json).

### Native-confirmed lookahead retains the last idle flags in replay

The decoder output just before the known marker is not always a clean run
of flags. Stopping exactly at the marker would therefore pass an uncertain
lead-in. `tools/replay_x2_native_drain.py` arms on the observed `F7E0` write
and holds at most **256 bits** (8 ms at the startup bearer rate). Only the
native `F851` write authorizes a cut. At that instant it considers only
receiver groups already observed, requires one complete marker and a
preceding run of four consecutive flags, and releases whole groups only
through that idle interval. It releases older groups in order as new ones
arrive; the synthetic valid frame containing the marker passes unmodified
when there is no native confirmation. Missing, late, or ambiguous evidence
gets an explicit replay verdict, not a guessed cutoff or an EOF flush.

The 256-bit replay preserved every complete old-rate frame in order and
held back **24–32 bits before the marker** in all 14 qualified archived
calls (85 delayed I-frames); one capture ended before the marker. A smaller
224-bit reserve retained too little of the idle proof in nine of the
13 comparable calls. Confirming the marker alone is not enough to place
the cutoff.

Two fresh stock-timing calls were captured after choosing the replay rule:

| Control | Stock maximum analog record gap | Diagnostics | Exact original I-frames reproduced offline |
| --- | ---: | --- | --- |
| V.42bis + LAPM | 4.0 s (pass) | pass | 77–79 |
| LAPM-only (`&K0`, confirmed `NONE` in ATI6) | 6.0 s (fail) | pass | 115–120 |

The listed originals matched the analog pre-gate capture but had no exact
CPU match; neither call had the corresponding restarting `RR/P=0` staged
near the request. Both directions matched the fixed PCM transport window.
The LAPM-only traffic failure shows compression is not necessary for the
long pause. The new replay did not change either call's traffic verdict.

This does not yet prove that firmware can safely consume delayed groups.
`F836` calls the native setup routine before `F851`; an implementation must
keep the old deframer continuation and its partial-octet state separate
from that setup and preserve the DSP-to-CPU receive-bank checks at `8320`.
Simply bursting held groups into `8304` at `F851` would not test that
contract. No live receive guard was enabled.
[Archived and prospective replay evidence](../artifacts/imodem-x2-native-drain/summary.json).

### Original deframer and bank-credit component test

`tools/replay_x2_native_banks.py` runs the original 403 `8304` deframer and
`8320` output check in an isolated C50. It feeds the retained startup
receive groups and reads/acknowledges the native six-word bank through
PA `58..5D`. Only the call trampoline, initial receive state, and CPU credit
schedule are supplied by the component harness; the actual analog worker
and firmware image are unchanged. With the stock gate transition the
component publishes exactly the full pre-close frames in every capture
(**130**). With the replay cutoff and modeled CPU credits it publishes all
**264** captured CRC-valid frames in order across the 16 qualified captures,
including both data and supervisory frames. The 48 ms hold remains excluded
because its capture does not reach the marker.

There is a useful simplification for these calls: **all 264 frames are
already complete before the final held groups need releasing**. Feeding
only groups that aged out of the lookahead before `F851` gives exactly
those frames through the original deframer. The seven or eight remaining
old-side groups account only for `FF00` idle/closing words. Submitting
those groups as an unserviced burst fills all six banks and omits one or
two idle words, although the CRC payload checks still pass. In a separate
valid-frame control with data held in the tail, the same burst loses data
and the closing word; no CRC-valid frame reaches the bank reader. Modeled
credits preserve it. Thus a burst at `F851` is unsafe, and an unconditional
drop of the held tail has not been justified for arbitrary traffic.

The next isolated live change can focus on feeding **aged groups at the
native receive cadence**, rather than replaying a burst after DSP setup.
It still needs to prove live receive-bank service, preserve the original
partial-frame state, and handle a last frame that ends inside the held
tail. This component test does not exercise native CPU LAPM acceptance,
training, or the upstream ACK handoff.
[Original-ROM bank replay and credit controls](../artifacts/imodem-x2-native-banks/summary.json).

### Disposable live test: paced old-rate groups reach the analog CPU

The [lab-only patch](../artifacts/imodem-x2-paced-receive/candidate.patch)
was applied to a detached checkout, not to the emulator on `main`. It
recognizes the original `F7E0`/`F851`/`8304` instruction signatures and
keeps a 32-octet lookahead. It feeds one aged group per native `8304`
invocation while leaving the shared `006F` state unchanged, and restores
the current demapper word on return. No groups are burst at `F851`. The
observed caller was `E3E1` (return `E3E3`); all three calls fed 598 aged
groups and dropped the 32 held groups at native follow-up. The lab has
fail-stops for unrecognized entries, insufficient bank credit, and a
bounded DSP deadline. This is not a production fallback.

| 90-second receiver-paced call | Stock analog record gap | Paced lab analog record gap | Exact originals advancing `V(R)` before stock reopen |
| --- | ---: | ---: | --- |
| V.42bis + LAPM | 4.0 s | 1.1 s | 85–92 |
| LAPM-only | 6.0 s (fail) | 1.0 s | 75–80 |
| LAPM-only repeat with native I-modem source capture | same control | 1.0 s | 79–86 |

These are separate calls with matched settings, not the same payload
sequence or the same training instant. All three lab calls passed exact
traffic and diagnostics. The repeat also matched each of its eight
originals at the I-modem's native `8487` source tap. `tools/audit_x2_paced_receive.py` matches full hashes from
startup PCM through the pre-gate stream and CPU CRC gate. It requires the
original `V(R)` write and strictly brackets both CPU milestones before
stock gate reopening. Same-core 5 ms snapshots tighten those clock
brackets without interpolating. Each direction matched the 56,000-sample
transport window. The retained 32 groups contained the marker and its
preceding idle flags; no aged group reached that marker. In the two calls
with the I-modem upstream tap, the RR acknowledging the last old frame
was not observed staged near the change. These downstream successes do
not test upstream ACK preservation. To reproduce, apply the patch with
`git apply --unidiff-zero` to its recorded base in a disposable checkout,
rebuild the native library there, and use the recorded environment and
pair commands.

The experiment unconditionally discards the held reserve at follow-up.
That happened to withhold only idle and transition bits in these calls;
there is no live proof for a complete data frame ending inside the
reserve, an ambiguous marker, or a missed native confirmation. Do not
turn this into a default on the strength of short gaps. The next lab
qualification must protect those tail cases and recheck the upstream ACK
handoff independently.
[Live lab runs and replay commands](../artifacts/imodem-x2-paced-receive/summary.json).

### Deliberate tail stress and piggybacked upstream acknowledgments

A fourth 32-group lab call passed traffic and diagnostics at **1.1 s**, with
eight more original downstream I-frames (`115..122`) advancing `V(R)` before
stock reopen. Two deliberately oversized LAPM-only lab reserves tested the
assumption that the held tail was idle:

| Held groups | Maximum analog record gap | Diagnostics | Original downstream frames |
| ---: | ---: | --- | --- |
| 128 | 1.0 s | analog `ATO` timeout | `49..54` advanced `V(R)` before reopen |
| 512 | 1.4 s | pass | `104..106` advanced; **`107..111` were withheld and discarded** |

These are lab controls, not alternate defaults. The 512-group run passed
exact traffic despite losing five CRC-valid originals, so the short gap
alone is still not a preservation verdict. Replaying that same input through
the original 403 deframer with modeled bank credits recovered **24/24**
qualified frames. An unserviced burst at confirmation recovered **19/24**,
exactly as many as discarding the held data. Live tail recovery still needs
paced receive-bank service that does not change training. In 21 previous
qualified replays the smallest observed interval from the last valid
closing group to native confirmation was **536 bits** (67 groups), enough
for a 32-group reserve in those calls, not a protocol guarantee.

The 403 LAPM observer now signature-checks the original `C000..CFFF` TX
ring reader and records a complete staging hash with expected FCS for
I-frames. `tools/audit_x2_upstream_ack_carriers.py` compares these against
independent I-modem pre-gate and CPU CRC witnesses, and verifies `V(A)`
writes against the original NAC. Absence of a standalone RR does not mean
absence of an acknowledgment:

- In the 32-group call the analog staged upstream `I N(S)=71/N(R)=123` at
  **+15** line frames. At **+21** the I-modem received the exact copy and
  advanced `V(A)` **115→123**. The first observed closed-gate group was
  at +14. The 128-group control likewise advanced **49→55** via a data
  frame at +21. These acknowledged downstream progress after handoff;
  they are not evidence that the old upstream tail survived.
- Upstream `I N(S)=69` and `70`, carrying `N(R)=115`, were staged at the
  request in the 32-group run but never matched the peer in the bounded
  window. The same complete payloads later reached the peer at **+57**
  carrying `N(R)=124` and `125`. Rebuilding the original headers and FCS
  over those later payloads reproduced the original staging hashes. The
  original ACK-bearing copies are still unaccounted for; the trace does
  not establish whether the native formatter emitted them.

[Stress and ACK witness reports](../artifacts/imodem-x2-paced-tail/). No
live firmware or emulator behavior from either lab patch is enabled on
`main`.

### Isolating the held-tail continuation from final-mode setup

`tools/replay_x2_tail_isolation.py` saves only `0323..0326` (ones count,
partial octet, bit count, and continuation) at the end of the aged prefix.
A fresh original-403 `8304` instance resumes from those four words and
reproduces the uninterrupted native word stream exactly. This separate
instance uses private banks. A second original-ROM instance publishes the
qualified tail through `8320`, at most one word per modeled tick, with the
publisher cursor carried from the aged prefix. It does not write old
continuation into the final-mode deframer. The input qualification still
requires the native follow-up and a unique marker preceded by idle flags;
no unqualified held tail enters this replay. The publisher stops at the
last verified closure, avoiding a long train of redundant idle words.

- The normal 32-group capture needed no additional bank words. The first
  512-group capture needed **381** words for all five held frames; all
  arrived with modeled service every six or seven ticks. Service every
  16 ticks did not finish by the modeled cutoff. With no service, the
  publisher occupied six banks, did not overwrite them, and explicitly
  reported the undelivered tail. These ticks do not specify live timing.
- A second, observer-only 512-group lab call again discarded five originals
  (`50..54`), despite traffic and diagnostics passing at **4.0 s**. The
  separated replay recovered all five exact hashes with **322** words.
  Three state words (`0324..0326 = C800/0002/8345`) matched the live
  snapshot on both sides of `F836` setup. The old deframer still held two
  bits at `F851`; the first regular open-gate group saw zero. The PA6
  credit bitmap went from `31` to `3F` and the DSP cursor remained `5C`.
  In this call the native `8C9C` gate reopen was **20,082,208 DSP
  instructions** after `F851`. This is a measured window, not a deadline
  or a guarantee that the CPU preserves its partial frame during setup.

The next live lab needs to prove CPU cursor and partial-frame continuity
and finish the credited tail before final-mode traffic can overtake it.
The isolated publisher's incomplete verdict is not a tested live fallback.
[Continuation, bank schedules, and live observer evidence](../artifacts/imodem-x2-tail-isolation/).

```sh
.venv/bin/python -m tools.compare_lapm_promotion \
  artifacts/imodem-compression-upstream-gate-90-third/result.json \
  artifacts/imodem-rate-trigger-steady90/result.json \
  artifacts/imodem-full-rate-lapm-only-90-diagnostics/result.json \
  artifacts/imodem-full-rate-lapm-only-90/result.json
```

## Validation

- Latest DTE, I-modem, serial, native-port, PIC, clock, bearer, SIP/RTP and
  trace/analysis regression batch: **685 passed, one skipped**.
- Latest continuous-capture/analysis and pair-probe focused batch: **55 passed**,
  including the saved 5.9-second failure with all 1,115 ACK publications intact.
- The wider batch including the new observers/analyses: **653 passed, one skipped**.
  These are offline regressions,
  not a claim of compression reliability.
- Earlier **630 focused tests pass, one optional test skips**, in the wider
  combined batch, including Python/native PIC nesting and original-firmware
  EOI execution, SDP/SIP negotiation and transaction lifecycle, RTP/SIP receive
  repairs and media clocks, gate-clock bounds, the new probe and
  diagnostic regressions alongside SIP playout, interpreter clock hooks,
  native LAPM/rate observers, startup decode, and traffic/trace analyses.
- Earlier **210 focused tests passed**. That batch also covers interpreter clocks, native service reentry,
  LAPM/error/rate observers, startup decoding, overlap-safe trace analysis,
  bridge acquisition/rates, ASIC/XMF transport and SIP codec/data clocks.
- Synthetic tests independently encode HDLC stuffing, scrambling and startup
  symbols; optional saved-recording tests cover the original wire loss and
  both experimental/restored-ASIC coherent receiver captures.
- Earlier focused I-modem timing, traffic, virtual-clock, XF routing, bearer
  and SIP regressions also remain recorded above.
- `git diff --check` is clean.

No full-suite or live-network qualification is claimed. The bounded supervisors
completed and their owned worker processes exited; the rejected bit-syntax
control was explicitly canceled. The latest trigger trace establishes that
A45C/F7D8/F7E0 is reached by the genuine startup-to-final-rate upshift. The
remaining boundary is in-flight data and acknowledgement handling across that
promotion, and distinguishing expected original-firmware recovery from an
emulator defect. A gate bypass, moved traffic start, or shortened recovery timer
has not been promoted as a fix.
