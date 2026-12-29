# Courier HST at 14,400 bps over PCM

## Corrected DSP clock

The C25 sometimes finished an instruction past its 4,200-cycle frame
budget. Starting the next budget at that completion time accumulated
extra DSP cycles relative to the supervisor. In 24 seconds the caller
gained 2.365 ms, almost six high-speed words. The emulator now advances
a cumulative deadline so each overrun counts against the next budget.
The largest observed overrun in the new transfers was 256 cycles (25.4 µs).

A 16 KiB diagnostic trace showed errors before PCM modulation. Between
12 and 25 seconds the supervisor emitted 327 valid HDLC frames, including
168 exact repeats. Only 323 of 328 nonempty candidates sampled at the
DSP input passed the frame check. With the correction all 225 passed
there and the supervisor emitted only three exact repeats. The faster
transfer finished earlier within that window.

| Serial baud | Transfer | KiB | Previous bps | Corrected bps | Middle 75% bps |
|---:|---|---:|---:|---:|---:|
| 19,200 | Caller → answerer | 128 | 7,994 | 12,550 | 13,764 |
| 19,200 | Answerer → caller | 128 | 7,596 | 13,100 | 13,750 |
| 19,200 | Concurrent caller → answerer | 64 | 1,815 | 3,164 | 3,031 |
| 19,200 | Concurrent answerer → caller | 64 | 1,743 | 3,108 | 3,224 |
| 19,200 | Concurrent combined | 128 | 3,487 | 6,215 | — |
| 38,400 | Caller → answerer | 128 | 7,340 | 12,549 | 13,763 |
| 38,400 | Answerer → caller | 128 | 7,100 | 13,101 | 13,761 |

All five corrected calls negotiated 14,400 HST on both ends. All six
files (640 KiB total) matched byte for byte and by SHA-256, with zero
processor faults, DSP restarts or PCM underruns. The combined rate uses
the full 168.7115 seconds until both files arrived, including 46 channel
reversals. One-way startup latency of 5.52 and 2.15 seconds respectively
accounts for part of the difference between whole-file and sustained rates.

[Corrected captures and verification scripts](../artifacts/hst-14400-clock-fix)
· [Transfer progress](../artifacts/hst-14400-clock-fix/progress.svg)

## Historical baseline with accumulated clock drift

Five calls transferred 640 KiB of pseudorandom binary data. Each original
controller reported `CONNECT 14400/ARQ/HST/HST/V42BIS` on every call.
All six files matched their sources byte for byte and by SHA-256. There
were no DSP restarts, processor faults, or PCM underruns.

| Serial baud | Transfer | KiB | Seconds | File bps | Middle 75% bps |
|---:|---|---:|---:|---:|---:|
| 19,200 | Caller → answerer | 128 | 131.17 | 7,994 | 8,368 |
| 19,200 | Answerer → caller | 128 | 138.04 | 7,596 | 7,989 |
| 19,200 | Concurrent caller → answerer | 64 | 288.84 | 1,815 | 1,924 |
| 19,200 | Concurrent answerer → caller | 64 | 300.71 | 1,743 | 1,740 |
| 19,200 | Concurrent combined | 128 | 300.71 | 3,487 | — |
| 38,400 | Caller → answerer | 128 | 142.86 | 7,340 | 7,750 |
| 38,400 | Answerer → caller | 128 | 147.69 | 7,100 | 7,558 |

![One-way and simultaneous file progress](../artifacts/hst-14400-throughput/progress.svg)

The high-speed channel changed direction 74 times on the simultaneous call.
It changed once on each caller-only call and stayed with the answerer on
each answerer-only call. Doubling serial baud did not improve the observed
one-way rates. These are single trials per configuration on a simulated
line. They do not establish a hardware performance ceiling or isolate the
cost of channel reversal, retries or compression.

## Timing and verification

The harness timestamps the supervisor's first read of local file data
and the peer's last online data write to the IOP. Elapsed time uses the
emulated supervisor clock (12 clocks per instruction step at 10 MHz).
File rate is eight times verified bytes divided by elapsed simulated
seconds. It includes flow-control stalls and final delivery, excludes
training and omits the two-second check for trailing data. Concurrent
aggregate uses the earliest send and latest receive across both files.
The middle rate uses the receiver's 12.5% and 87.5% checkpoints.
This excludes the first and last eighths of the file while retaining
mid-transfer pauses. The 14,400 bps number is the negotiated line rate.

The [capture directory](../artifacts/hst-14400-throughput) includes TX and
RX files, controller logs, WAVs and the run summaries. Board 0 calls board 1.
Run `python3 verify.py` there to independently recheck the original files,
recompute [rates](../artifacts/hst-14400-throughput/throughput.csv) and
[checkpoints](../artifacts/hst-14400-throughput/progress.csv), then
`python3 plot.py` to regenerate the figure. The file seeds for Python
`random.Random(seed).randbytes(131072)` are 14400 and 14401. Each shorter
file is the first half of its side's 128 KiB input.

## Reproduction

The commands use the corrected clock. To reproduce the historical baseline,
use a separate output directory with the same inputs and add
`--legacy-frame-clock` to the pair command. The historical 40 ms
DC-coupled 9,600 bps bypass also requires that flag. With the corrected
clock that experimental configuration restarts during training.

From the repository root, build the native harness and use fresh output directories.
The dash selects a receive-only endpoint. The tail limit is a timeout in
supervisor steps. A failed or incomplete comparison exits nonzero without
reporting a measured rate.

```sh
cmake -S courieremulib -B courieremulib/build -DCMAKE_BUILD_TYPE=Release
cmake --build courieremulib/build --target courier_hst_variable_pair
R=.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom
A=artifacts/hst-14400-clock-fix
run_hst_transfer() {
  courieremulib/build/courier_hst_variable_pair \
    "$R/courier-dual-standard-SUP0305-80188.rom" \
    "$R/courier-dual-DSP0529-tms320c25-words-be.bin" "$1" \
    --benchmark --require-hst-rate 14400 --delay-ms 20 --gain 0.5 --highpass-hz 100 \
    --caller-setup 'ATX4&A3&N8&H1' --answerer-setup 'ATX4&A3&N8&H1' \
    --tail-steps "$2" --dte-baud "$3" --hst-check "$4" "$5"
}
run_hst_transfer caller 200000000 19200 "$A/side0-128.bin" -
run_hst_transfer answerer 200000000 19200 - "$A/side1-128.bin"
run_hst_transfer duplex 380000000 19200 "$A/side0-64.bin" "$A/side1-64.bin"
run_hst_transfer caller38400 200000000 38400 "$A/side0-128.bin" -
run_hst_transfer answerer38400 200000000 38400 - "$A/side1-128.bin"
```
