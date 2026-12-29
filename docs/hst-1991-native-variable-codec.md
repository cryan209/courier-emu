# Native 1991 HST variable-clock calls

**Latest result** — [Verified 4096 bytes each way at 14400 bps HST](hst-1991-binary-duplex.md) with 20 ms delay and hardware flow control. Earlier experiments below describe the bring-up process.

This is the native continuation of the [codec and handshake research](hst-1991-timer-and-handshake.md). `courier_hst_variable_pair` drives two original SUP0305 supervisors and DSP0529 C25 cores directly, in one C++ process. It is not yet part of the general `courier_new()` API. The fixed-rate V.21 test remains separate (`courier_hst_pair`).

## Model

- `src/hst_codec.hpp`: independent RX/TX clocks from the TLC3204x secondary words; rates 9600, 7200, 4800, and 3000 Hz; one-shot timing adjustments in master-clock units; 24-tap interpolation between timestamped sample streams; receive/transmit interrupts and end-of-transmit INT1.
- `tools/courier_hst_variable_pair.cpp`: alternates supervisor host frames (4167 clocks) with 1/2400 s of the DSP, 20 ms delayed bidirectional line by default, records WAVs and actual original ROM text. Caller dial tone is removed only on its original 0D3F command.
- The reconstruction used a 10.08 MHz C25 clock for the results below; it is [8.064 MHz](hst-1991-timer-and-handshake.md), the codec's master clock, inferred from the program. Timing remains a model, not confirmed scope measurements.

## Reproduce

```
cmake -S courieremulib -B build
cmake --build build --target courier_hst_variable_pair
build/courier_hst_variable_pair SUP0305.rom DSP0529.bin trace --highpass-hz 0
build/courier_hst_variable_pair SUP0305.rom DSP0529.bin trace-14400 \
    --highpass-hz 0 --caller-setup 'ATX4&A3&N8' --answerer-setup 'ATX4&A3&N8'
build/courier_hst_variable_pair SUP0305.rom DSP0529.bin trace-muted --gain 0 --highpass-hz 0
```

The tool intentionally exits nonzero for a historical CONNECT followed by a DSP restart or without proven online DTE activity. It prints the original CONNECT text separately. No firmware patches, injected training replies or synthetic data carrier are used.

## Results

At gain 0.5 and 0.2, both original controllers reported `CONNECT 9600/ARQ/HST/HST/V42BIS`. With `&N8` both reported `CONNECT 14400/ARQ/HST/HST/V42BIS`; both still have the same instability. B0, S27=4 and &N6 reproduce 9600. Disabling V.42bis with &K0 gives HST without compression and the same restart. &M0 gives 2400/NONE without a DSP restart, not HST. Muted line: no CONNECT on either board. Across the normal high-speed trials, all DSP instruction faults and delayed PCM underruns stayed at zero. Neither HST payload nor sustained high-speed link is qualified yet.

## Root-cause trace

Caller requests DSP mode 52h at 6.8180 s and enters 3000 Hz TX /7200 Hz RX at 6.8204 s; answerer requests 51h only at 11.9930 s and then switches to 7200 Hz TX /3000 Hz RX. The two boards therefore do not remain in matched HST mode before the caller fails.

At 6.798824 s caller firmware routine 00A5 clears data 0301 as part of mode setup. At 6.820391 s DSP code 0522 sets the indirect state-machine target at 030E to F980. Then at 11.824560 s the firmware's own timer routine ECE1..ECFC decrements 0201 to zero, reloads 2580h, loads F7D5 into 030C and copies **zero** from 0301 into 030E. At 11.904875 s F96B loads 030E and F96C branches to PC 0000. The actual firmware resets, without an unknown opcode or PCM gap. The answerer's mode switch occurs after this, not before. The repeatable timer event is a more specific blocker than raw audio quality, and the original code's delayed answer-side transition needs investigation before changing receiver thresholds or timer behavior. Do not patch the pointer to create an apparent pass.

Tests in `tests/test_hst_variable_pair.py` require stable 9600 and 14400 calls with exact data both ways on the AC-coupled line, and reject the muted line. The DSP restart described above is kept as a control with `--highpass-hz 0`.

```
COURIER_HST_VARIABLE_PAIR="$PWD/build/courier_hst_variable_pair" \
    python3 -m pytest tests/test_hst_variable_pair.py -q
```

## Timing sensitivity and longer carrier hold

A sweep of 5, 10, 20, 30, 35, 40, 45, 50 and 100 ms simulated line delay found a significant difference at **40 ms**. At 5/10/20/30/35/45/50/100 ms the caller still restarted. At 40 ms it did not. Two independent runs of 50.18 s with `ATX4&A3` produced both original 9600 HST CONNECT reports, zero DSP restarts, faults or PCM underruns; both codec clocks remained complementary at the end (caller 3000 TX / 7200 RX, answerer 7200 TX / 3000 RX). The caller and answerer entered HST at 6.965386 and 7.018972 seconds, only 54 ms apart rather than over five seconds. The last 30 one-second PCM blocks remained active in both directions (caller RMS 5925–5944, answerer 6422–6585 on signed 16-bit PCM). This demonstrates an extended matched-carrier hold, not a verified data transfer. The same 40 ms test forced to 14400 with &N8 still restarts. Do not make 40 ms a magic default: the initialization timing mismatch remains unresolved.

The carrier-only 40 ms run intentionally exits 1 without a payload. The high-speed IOP uses a separate byte path and reports zero V.21 idle nibbles. The new regression checks the extended matched-carrier condition separately.

## Byte-exact native HST data mode

The 9600 HST data path is now qualified at the same 40 ms line delay, with the original SUP0305/DSP0529 programs running unmodified. The high-speed DTE path is not the V.21 nibble interface:

- Port 80h receives DTE bytes with the data interrupt asserted; original code 109Bh..10AAh dispatches through RAM E2h, which points at 298Fh in online mode. Firmware stores the byte in its input ring at 1A00h..1FFFh. No DTE input is injected until the original CONNECT report and online handler are in place.
- Remote bytes arrive via the firmware's received-data ring, 1800h..18FFh. The OUT 80h at 1022h (return IP 1024h) is genuine data output, including 00h. It must not be mistaken for the NUL drain command sent by the command/data-mode transition at 0EC3h.
- The input queue honours the supervisor's stop/resume controls. The line still consists only of sampled codec audio; expected payload is never fed into the opposite board.

A first bidirectional ASCII exchange (28/26 bytes) was exact. Three further independent calls at 9600/ARQ/HST/HST/V42BIS transferred **256, 1024 and 2048 bytes in each direction**. Every possible byte value was included, with distinct pseudorandom tails in the longer transfers. The 62-second simulated calls had zero DSP resets, instruction faults or PCM underruns. Each TX capture was independently compared against the opposite RX capture with `cmp`.

```
cmake --build build --target courier_hst_variable_pair
build/courier_hst_variable_pair SUP0305.rom DSP0529.bin trace-2048 \
  --delay-ms 40 --highpass-hz 0 --tail-steps 50000000 --payload-size 2048
# Alternatively use files for a custom binary exchange:
build/courier_hst_variable_pair SUP0305.rom DSP0529.bin trace-custom \
  --delay-ms 40 --highpass-hz 0 --tail-steps 50000000 --hst-check caller.bin answerer.bin
cmp trace-2048/board-0.tx trace-2048/board-1.rx
cmp trace-2048/board-1.tx trace-2048/board-0.rx
```

The native executable returns success only if both original ROMs report HST, both DTE queues have consumed their source bytes, both independently captured receive streams match exactly, and neither DSP restarts nor the PCM wire underruns. Training is still sensitive to line timing; 14400 remains unqualified. The high-speed IOP handling is a model of actual observed messages, not an independently emulated IOP processor.


## AC coupling removes the fragile delay dependency

The [timer and handshake investigation](hst-1991-timer-and-handshake.md)
identified the missing physical behavior: the caller temporarily parks DXR
at a DC value while waiting for HST training. A real transformer-coupled
telephone line blocks it. The answerer must hear silence to leave 2400 mode.
The native receive path now applies a one-pole high-pass at 100 Hz by default,
using elapsed receiver time so its pole follows the firmware's changing codec
rate. Supply `--highpass-hz 0` to reproduce the old DC-permitting failure.

At 20 ms delay, all six independent 256-byte duplex trials at 30, 100 and
200 Hz passed at both 9600 and 14400. At 100 Hz, separate 62-second 2048-byte
trials at **both rates** also passed byte-perfect in both directions with no
DSP restarts, unknown instructions, or PCM gaps. External `cmp` matched
the separate transmitted and received files. The 9600 call sometimes reverses
the high-speed/low-speed directions as traffic flows, a normal HST capability.
The format and rates come from the original firmware, not a synthesized modem.

```
build/courier_hst_variable_pair SUP0305.rom DSP0529.bin trace-14400-ac \
  --delay-ms 20 --highpass-hz 100 --tail-steps 50000000 --payload-size 2048 \
  --caller-setup 'ATX4&A3&N8' --answerer-setup 'ATX4&A3&N8'
```

A separate 182-second DC-permitting 40 ms call at 9600 with 600 baud DTE
pacing transferred 4096 pseudorandom bytes each way, all exact with zero
resets/faults/gaps. This validates extended data service, not sustained
application-layer throughput at the negotiated HST rate.

The earlier unqualified/failed results above are historical controls, not
claims about the current AC-coupled model. The actual modem library API and
hardware interoperability still need work.
