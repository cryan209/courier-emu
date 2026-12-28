# 1991 Courier HST binary transfer over PCM

## 14400 bps HST with hardware flow control

Both original SUP0305 supervisors reported `CONNECT 14400/ARQ/HST/HST/V42BIS`.
Each receiver recovered the opposite board's 4096-byte binary input exactly.
The inputs differ and each covers all 256 byte values. The 62.2-second call
had zero supervisor faults, DSP faults, DSP restarts and PCM underruns.
See the [summary](../artifacts/hst-1991-14400-pcm-duplex/summary.log),
[hashes](../artifacts/hst-1991-14400-pcm-duplex/SHA256SUMS) and
[recordings and controller logs](../artifacts/hst-1991-14400-pcm-duplex).

Run from the repository root with a fresh output directory.

```sh
cmake -S courieremulib -B courieremulib/build -DCMAKE_BUILD_TYPE=Release
cmake --build courieremulib/build --target courier_hst_variable_pair
R=.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom
A=artifacts/hst-1991-14400-pcm-duplex
courieremulib/build/courier_hst_variable_pair \
  "$R/courier-dual-standard-SUP0305-80188.rom" \
  "$R/courier-dual-DSP0529-tms320c25-words-be.bin" hst-14400-replay \
  --caller-setup 'ATX4&A3&N8&H1' --answerer-setup 'ATX4&A3&N8&H1' \
  --require-hst-rate 14400 --delay-ms 20 --highpass-hz 100 --gain 0.5 \
  --tail-steps 50000000 --dte-baud 4800 --hst-check "$A/board-0.tx" "$A/board-1.tx"
cmp "$A/board-0.tx" hst-14400-replay/board-1.rx
cmp "$A/board-1.tx" hst-14400-replay/board-0.rx
```

`&N8` selects 14400 bps. The optional `--require-hst-rate` check independently
requires the specified rate and HST in both firmware reports. Use extended
results (`X4&A3`) so the probe can see the rate and modulation.
`&H1` lets each firmware pause and resume input as its buffers fill.
Without it, at 4800 baud, the caller received only 4019 of 4096 bytes.
With it, both sides issued C5h and C4h and switched high-speed direction
six times. A repeat produced identical WAV files. An additional trial
at 19200 baud DTE also passed both byte comparisons. These are serial
input settings. The 14400 bps figure describes the negotiated high-speed
channel, not continuous throughput in both directions. A muted control
with `--gain 0` produced no connections and empty RX files.

## Earlier 9600 bps HST run

Both original SUP0305 controllers reported `CONNECT 9600/ARQ/HST/HST/V42BIS`.
Each board transmitted a different 4096-byte file containing all 256 byte
values. Both received files matched the opposite inputs. The 62.2-second
simulation recorded zero supervisor faults, DSP faults, DSP restarts and
PCM underruns. See the [run summary](../artifacts/hst-1991-9600-pcm-duplex/summary.log)
and [input and receive hashes](../artifacts/hst-1991-9600-pcm-duplex/SHA256SUMS).

### Reproduce the 9600 bps call

Use a fresh output directory. Board 0 originates and board 1 answers.

```sh
cmake -S courieremulib -B courieremulib/build -DCMAKE_BUILD_TYPE=Release
cmake --build courieremulib/build --target courier_hst_variable_pair
R=.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom
A=artifacts/hst-1991-9600-pcm-duplex
courieremulib/build/courier_hst_variable_pair \
  "$R/courier-dual-standard-SUP0305-80188.rom" \
  "$R/courier-dual-DSP0529-tms320c25-words-be.bin" hst-replay \
  --delay-ms 40 --gain 0.5 --tail-steps 50000000 --dte-baud 4800 \
  --hst-check "$A/board-0.tx" "$A/board-1.tx"
cmp "$A/board-0.tx" hst-replay/board-1.rx
cmp "$A/board-1.tx" hst-replay/board-0.rx
```

For a self-contained data pattern, replace the last option and both file
names with `--payload-size 1024`. Use `--gain 0` for the negative control.
The muted run should fail with no connections and empty receive files.
The WAVs contain each side's transmitted audio resampled to 9600 Hz for
inspection. The live [codec model](hst-1991-native-variable-codec.md)
exchanges delayed, attenuated PCM at firmware-selected rates. Each DSP
switched between 3000/7200 and 7200/3000 Hz six times after entering HST.

## Online serial interface

After the supervisor drains its HST CONNECT response and selects the
298Fh input handler, the harness presents local bytes on port 80h with
the INT1 data strobe. The ROM dispatch at 10AAh routes each byte into
the 1A00h input ring. The receiver records the ROM's data writes at
1022h from its 1800h output ring. This separates arbitrary binary bytes
from the result-code routine's NUL drain requests at 0F1Ah. Each
controller sees only its own input file. Comparison happens after the
run and fails on extra, missing or differing bytes.

The 4800-baud setting paces each host's serial input at about 480
characters per second. The 9600 bps result is the negotiated HST rate,
not a measured application throughput. The initial 1000-step input
cadence lost 526 trailing bytes in one direction on the 4096-byte trial.
The 2083-step cadence passed. The harness also honors C5h/C4h stop and
resume indications. A separate &H1 setup changed the training timing
and encountered a DSP restart. The verified call uses ATX4&A3 on both
sides, 40 ms one-way delay and gain 0.5. These tests predate the AC-coupled line correction; see [verified 9600 and 14400 data at 20 ms](hst-1991-native-variable-codec.md#AC-coupling-removes-the-fragile-delay-dependency). To reproduce the original DC-permitting case, use `--highpass-hz 0`.
