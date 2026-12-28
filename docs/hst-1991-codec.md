# 1991 Courier Dual Standard (SUP0305/DSP0529): codec bring-up

**Later result** — [Verified 4096 bytes each way over 9600 bps HST](hst-1991-binary-duplex.md) with 40 ms delay. Earlier experiments below describe the bring-up process.

This is the **80188 + TMS320C25** board, not the later 20 MHz C52
Courier documented in [hst.md](hst.md). The original controller and DSP
programs are run unchanged; the I/O processor and external serial clock
are still models.

## Sample path

The C25 RINT vector at 001Ah reaches E03Eh and dispatches through data
word 0070h. The codec receive word is DRR (data address 0000h), and DXR
(data address 0001h) is the transmit word. The sample hook runs on the actual DRR access, not specifically on RINT: command 3900h enters a mask-20h XINT-only modem path whose firmware reads DRR and writes DXR at EBFC/EBFB. It consumes exactly 100 samples over 25 host transactions. Normal tone writes from the
original DSP reach DXR from E217h (write observed at next PC E218h);
DTMF writes reach it from E23Fh (next PC E240h). Low two word bits are
reserved for codec control; the audio is signed linear PCM aligned to
the upper 14 bits. Control words with nonzero low bits are excluded from
WAV output. Codec setup can still produce transients, so measure signals
after initialisation.

The measured rate is **9600 samples/s**: command 1100h generates a
32-sample repeating tone (7 cycles, 2100 Hz), and 1500h generates
the DTMF digit zero (941 + 1336 Hz). In normal operation the probe
services four receive ticks per 13-bit supervisor/DSP frame. The
controller clock remains approximate (4096 nominal CPU clocks per
frame; 4166.67 would correspond to 2400 frames/s at 10 MHz). This
is not a cycle-accurate board clock.

| DSP command | Measured behaviour |
| --- | --- |
| 1100h | 2100 Hz sinusoid, +/-8800 sample peaks |
| 1200h | ~2225 Hz sinusoid |
| 1300h | 2250 Hz sinusoid |
| 1500h | 941 + 1336 Hz (DTMF 0) |
| 1600h | tone detector; 0B00h with silence, 0B01h with 2100 Hz, 0B02h with 440 Hz / dual dial tone, 0B11h with 2225 Hz |
| 463Fh | 2225 Hz answer tone selected by original SUP0305 ATA |

The command observations are from the original DSP with the existing
boot/command bridge, not manually generated status replies.

## Reproducible runs

After building the controller probe as in [courieremulib README](../courieremulib/README.md),
use mono, signed 16-bit WAV at exactly 9600 samples/s:

```sh
ROMS=.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom
PYTHONPATH=.artifact-archives/modem-emu python3 courieremulib/tools/hst_pair.py \
  courieremulib/build/courier_hst \
  "$ROMS/courier-dual-standard-SUP0305-80188.rom" \
  "$ROMS/courier-dual-DSP0529-tms320c25-words-be.bin" \
  --send ATDT123 --tail-steps 2200000 --pcm-in dialtone.wav --pcm-out dial.wav
```

Input after WAV EOF is silence; no resampling or clipping is hidden in
the CLI. Receive samples are rounded down to the codec's 14-bit
alignment. The longer instruction budget permits observing calls past
the original command probe's 300,000-step timeout. A nonzero controller
return code means the AT command did not complete; a saved WAV is
available even then.

The regression in `tests/test_hst_pair.py` runs two genuine DSP ROMs.
One produces 2100 Hz, and the other's only audio input is the first
ROM's outgoing stream with 64 samples of delay and half amplitude
(6 dB attenuation). The receiver independently returns 0B01h. The same test with 463Fh and 2225 Hz returns 0B11h.
With that exact wire muted it returns 0B00h instead in both cases. The regression
also checks the exact consumed sample sequence and spectral peak.
Nine tests passed including the original coupled ATI7 regression. The subsequent DRR-access-hook change passed all four PCM regressions, including XINT-only clocking and the three DTMF digits.

A supervisor-driven ATD test with generated 350+440 Hz dial tone reached
0B02h and exercised the original supervisor's pulse-dial I/O commands
(6Bh/4Dh). The erased profile defaults to pulse dial, so use ATDT for
DTMF testing. An ATDT123 run captured 45,771 codec samples and its original controller
sent 1501h, 1502h and 1503h. The actual output contained all three DTMF
pairs: 697+1209, 697+1336 and 697+1477 Hz, in order. The separate ATA run
captured 45,717 samples and the original supervisor sent 0D3Fh then 463Fh;
its actual answer tone measured 2224.95 Hz (not 2100 Hz). These two
runs reached 3.9 million controller instructions with no CPU faults;
the open-loop calls did not reach CONNECT. The samples were collected
with the initial RINT-based tap before the DRR-hook improvement.

This is evidence of live receive and transmit processing by the
original board; it does not yet establish HST training or CONNECT.

## Duplex experiment

`courieremulib/tools/hst_duplex.py` runs two separate original supervisors
and DSPs using a 512-sample delayed, half-amplitude wire. It supplies local
dial tone to the originating ROM until its 0D3Fh post-dial command, then
feeds only the other DSP's signed PCM. The called ROM is sent ATA, not a
synthetic CONNECT; both the raw board logs and codec WAVs are retained.
Any missing wire samples, unfinished AT command, or missing original
CONNECT report is a non-pass. Optional settings files select each board's
own original profile (read-only). This simulated exchange has no physical
telephone network connection.

```sh
PYTHONPATH=.artifact-archives/modem-emu python3 courieremulib/tools/hst_duplex.py \
  courieremulib/build/courier_hst \
  "$ROMS/courier-dual-standard-SUP0305-80188.rom" \
  "$ROMS/courier-dual-DSP0529-tms320c25-words-be.bin" \
  ./hst-duplex-trace
```

The first lockstep run used the same mechanics in a scratch harness;
the standalone CLI is a reusable form, not yet separately qualified.

* Both original controllers ran 6.4 million instructions, zero CPU faults.
* 75,067/75,013 actual DRR sample ticks; 33,856/74,501 samples from the
  other ROM over the PCM wire, zero underruns.
* Caller dialed 123, ended the local dialtone at 4.2932 s (0D3Fh).
* Answerer sent 463Fh at 4.2570 s. Caller returned 0B11h at 4.3353 s
  and continuously thereafter, so the true answer tone is detected.
* No CONNECT. Caller stopped at BB9Ch, waiting for detector bit 08h
  (2225 Hz) to clear in RAM 05E6h; answerer stopped at BA4Bh, polling
  RAM 0117h for bit 40h/80h, after sending the tone. This needs
  investigation of the original controller's tone timing/state logic,
  not an invented carrier flag. Extended run in progress.

Measured times are relative to each DSP's 9.6 kHz sample count, not
physical wall-clock time.

## Remaining

Model the I/O processor's physical line events, complete dial/answer
timing, and connect two supervisor-driven calls over a shared codec
clock. Identify the C25-specific HST startup commands from that trace;
do not reuse C52 command tags without evidence. Qualify negotiated rate,
training completion, and byte-exact payload in both directions.

## Extended masked-wire control and seventh data bit correction

A 10-million-instruction post-command run with the old truncated reply
format still did not connect. Both original controllers executed 11.7M
instructions with zero faults, and the PCM wire delivered 232,581 samples
without underruns. The idle-poll acceleration in the scratch harness
reproduced all 150,080 overlapping PCM samples and every command/reply
line of the first unaccelerated run exactly. That validates the
acceleration for this particular trajectory, not other command paths.

The 13-bit DSP reply is **six tag bits plus seven data bits**, not six
plus six. The earlier bridge threw away the seventh data bit. Direct
ROM output for command 1600h measured:

| Input | Raw DSP reply | Previously truncated reply |
| --- | --- | --- |
| Silence | 0B40h | 0B00h |
| 440 Hz | 0B42h | 0B02h |
| 2100 Hz | 0B41h | 0B01h |
| 2225 Hz | 0B51h | 0B11h |

The genuine supervisor tag-0Bh handler at BA6Fh tests AL bit 6 **and**
bit 0 before incrementing the counter at 05ECh. After 30 consecutive
qualifying reports (42 under one profile flag), it sets bit 7 of 0550h.
Silently discarding the seventh bit prevents this counter from
qualifying. The controller wire now preserves the whole data field; the
legacy direct-DSP probe API retains its six-bit view by default, with
`preserve_reply_bit6=True` for the true wire. The controller-side frame
validation accepts bit 6 in the data lane but still rejects invalid
upper bits. Raw idle is 3F7Fh; the controller's own ID handler masks
the raw 174Ah to 0Ah. All 14 tests, including original ATI7 and the
new 0B51h detector regression, passed.

Rebuild the probe after changing the reply mask. An older binary rejected
0040h on the first exchange, while the rebuilt probe passed ATI7.

The duplex harness reports each side's longest consecutive qualifying
tag-0Bh run and the local TX sample count when it first reaches 30 and
42 reports. Other tags leave the run unchanged. An empty threshold map
means neither threshold was reached. These observations describe the
wire only. They do not establish the supervisor's internal counter value
or confirm HST CONNECT.

## Native C25 integration and original firmware CONNECT

Claude's native C25 core (commit `798671f`) is now usable by the
supervisor and duplex harnesses through the optional
`courier_hst_dsp` shared library. Build and run it without the Python
DSP dependency:

```sh
cmake -S courieremulib -B courieremulib/build
cmake --build courieremulib/build --target courier_hst courier_hst_dsp
python3 courieremulib/tools/hst_pair.py \
  courieremulib/build/courier_hst "$ROMS/courier-dual-standard-SUP0305-80188.rom" \
  "$ROMS/courier-dual-DSP0529-tms320c25-words-be.bin" \
  --native-dsp courieremulib/build/libcourier_hst_dsp.dylib --send ATI7
python3 courieremulib/tools/hst_duplex.py \
  courieremulib/build/courier_hst "$ROMS/courier-dual-standard-SUP0305-80188.rom" \
  "$ROMS/courier-dual-DSP0529-tms320c25-words-be.bin" ./native-v21-trace \
  --native-dsp courieremulib/build/libcourier_hst_dsp.dylib \
  --delay 2048 --tail-steps 10000000 \
  --caller-setup ATS27=1 --answerer-setup ATS27=1
```

Use .so on Linux or the appropriate DLL on Windows. The C25 model's
on-chip timer is enabled by default; the timer-disabled flag is only a
legacy comparison control. Actual DRR accesses obtain the sample
through a native callback and report preceding DXR. Pending masked
interrupts must not block an enabled serial interrupt; the native
adapter checks the enabled set, rather than all sticky IFR bits.
The controller and codec are still on the approximate legacy
host-frame clock, not cycle-accurate hardware.

The raw seventh-bit correction alone did **not** reach CONNECT: the
11.7M-instruction corrected-wire trace had 232,581 real wire samples
without underruns and identical PCM to the masked control. The
supervisor's tone qualification was then observed directly in RAM:
0550h bit 7 set, but the originating side repeatedly waited for a
different tone criterion, with the answer side still transmitting 2225 Hz.

### First real connection: V.21, not HST

Using original AT commands to set S27=1 (V.21 signalling), the
originating board progressed to 4A3Fh and transmitted the nominal
980 Hz channel, and the answering board progressed to 423Fh (1650 Hz).
Both then entered the original nibble ISR at 0760h. Previously the
interrupt stopped forever at FD0h: FB0h sends F0h|RX nibble to the
IOP and expects a 40h..4Fh transmit nibble. An idle DTE sends 1111
(4Fh); this is a serial-data response, **not** a fabricated carrier
or CONNECT status. A separate pending nibble slot is necessary
because the interrupt's receive loop also dispatches the IOP's
33h output-drain acknowledgement. Overwriting that acknowledgement
left the original firmware waiting at 0EE0h even after printing
CONNECT; the separate slot lets it enter data mode and send 7F0Fh
to the actual DSP.

Three consecutive cold, native runs at S27=1 obtained genuine CONNECT
on both original supervisors, with zero CPU faults and PCM underruns.
Each ran roughly 14.4 simulated seconds in 2.44–2.85 seconds wall time,
with 137,928/138,233 codec samples and 95,429/136,185 propagated
wire samples respectively. Both controller probes returned success
only with a genuine CONNECT line and serviced data nibbles.
Disabling the native C25 timer was a negative control: no connection.
The native ROM/checksum, 2100/2225-Hz detector, ATI7, and two-board
CONNECT regressions are available through COURIER_HST_NATIVE_DSP and
COURIER_HST_PROBE.

A scratch diagnostic supplied long mark/space blocks through the real
IOP nibble protocol. The remote ROMs' RX nibble streams changed in both
directions (5,559 and 7,067 all-zero received nibbles respectively);
actual transmit PCM changed. Sending 300-baud UART-framed byte sequences
recovered some known bytes including eight consecutive 55h bytes in
one direction but produced other incorrect bytes. This is **not** a
byte-exact payload test. The current scheduling produces small
sample-count variations when masks/timers change; a physical
fixed-clock experiment is still unqualified (one-side CONNECT 1200
with garbage in one test). Do not promote it or claim faster data
modes from result text alone.

The high-speed HST path remains open: B1/S27=0, B0 controls and
forced &N6/&N8 plus S27=4/5 did not connect. Continue by tracing
which HST-specific detector flag and DSP entry advance the native
supervisor, then qualify true bytes in both directions. All observations
use original firmware and simulated line samples, no phone-network
connection or hardware changes.

### Byte-exact V.21 over PCM

From the repository root, use a fresh trace directory for each run.

```sh
cmake -S courieremulib -B courieremulib/build -DCMAKE_BUILD_TYPE=Release
cmake --build courieremulib/build --target courier_hst courier_hst_dsp
ROMS=.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom
python3 courieremulib/tools/hst_duplex.py \
  courieremulib/build/courier_hst "$ROMS/courier-dual-standard-SUP0305-80188.rom" \
  "$ROMS/courier-dual-DSP0529-tms320c25-words-be.bin" ./v21-data-trace \
  --native-dsp courieremulib/build/libcourier_hst_dsp.dylib \
  --v21-check 'Calling Courier 123' 'Answering Courier 456'
```

The check sets ATS27=1 on both original supervisors, enables the native
serial clock and defaults to 14 million tail instructions and a delay of
2048 samples. The simulated IOP holds marks for 12,000 polls after each
board starts exchanging nibbles. It sends one 8N1 character every 12 bit
periods at 300 baud. Each receiver samples bit zero of the incoming IOP
nibble eight times per bit. The decoder independently finds each start
edge, samples the data and checks the stop bit. The harness compares the
entire decoded stream with the opposite board's message after the call.
Longer messages may require more tail instructions.

With `--clock-serial`, the native adapter shifts one PCM sample per XINT
even when the DSP skips a DRR read. It schedules interrupt opportunities
1008 DSP cycles apart, one eighth of the observed 8064-cycle timer period,
and carries instruction overshoot forward. This is an experimental timing
model. The legacy instruction-count scheduler remains the default for
other probes.

The caller issued 4A3Fh and the answerer issued 423Fh. The TX recordings
show 980 Hz and 1650 Hz marks. Both supervisors reported CONNECT with
zero CPU faults. The two directions delivered 142,830 and 183,400 wire
samples with zero underruns. Board 0 received all 21 answer bytes and
board 1 received all 19 caller bytes. A repeat produced identical TX WAV
and RX files. A separate run passed with distinct 64-byte messages in
both directions. With `--gain 0`, neither supervisor connected and both
RX files were empty.

High-speed HST remains unresolved. In a separate scratch experiment,
sampling the caller's E7B3h detector at 7200 Hz moved the 2225 Hz answer
tone from 0B51h to 0B49h and advanced the caller to 4E3Fh. Some trials
reported different speeds at the two ends and produced garbage. Forced
B1 &N6 trials did not establish a usable link. The detector rate remains
a hypothesis and is excluded from the verified V.21 path.
