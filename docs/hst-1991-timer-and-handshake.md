# 1991 Courier Dual Standard: C25 timer, codec clock and handshake

**Later result** — [Verified 4096 bytes each way over 9600 bps HST](hst-1991-binary-duplex.md) with 40 ms delay. Earlier experiments below describe the bring-up process.

Companion to [hst-1991-codec.md](hst-1991-codec.md), for the same SUP0305
controller and DSP0529 programs. The native core used here is
`courieremulib/src/c25.hpp`; it is not connected to the probe yet.

## Faults in modem-emu's C25 core

- **ADDH (48h) and SUBH (44h)** take the high word as unsigned. An operand of
  8000h or more should be negative, so OV is wrong and OVM can saturate the
  wrong way. DSP0529 meets this at E055h on the first audio sample. Fix:
  `s16(d) << 16`, carry rules unchanged.
- **There is no timer.** DSP0529 loads PRD and TIM with 1F7Fh at about 00D3h and
  enables TINT, whose handler is at E05Fh. The period is PRD + 1 = 8064 cycles:
  1250 Hz if CLKOUT1 is 10.08 MHz (inferred, not measured).

With ADDH and SUBH corrected and the timer held off, both cores agree on
160,000 random instructions and about 520,000 steps of DSP0529 in each of
three runs.

## The codec sets its own sample rates

The probe's fixed 9600 Hz is wrong, and it is why the calls failed: each modem
heard the other at the wrong pitch. DSP0529 programs a codec with TI TLC3204x
registers, and transmit and receive can run at different rates.

A transmit word (DXR) whose low two bits are 11 is followed by a control word:

| Low bits | Control word |
| --- | --- |
| 00 | TA in bits 13-9, RA in bits 6-2 |
| 10 | TB in bits 14-9, RB in bits 7-2 |
| 01 | TA' and RA', signed, in the same places as TB and RB |
| 11 | control; bit 5 set means receive runs on the transmit clock |

Rate = 8.064 MHz / (2 x A x B). The master clock is inferred: start-up loads
A=15 and B=28, which gives 9600 Hz. Rates seen in calls are 9600, 7200, 4800
and 3000 Hz.

Low bits 01 or 10 on an ordinary sample make that one period longer or shorter
by 2 x A' master clocks. Multiplying that by B as well, or reversing its sign,
breaks training.

RINT comes at the receive rate and XINT at the transmit rate. INT1 has to come
with every transmitted word too, or start-up hangs at 012Ch; it is probably the
codec's end-of-transmit pin. Interrupts are latched even while masked. The line
between two boards has to convert between the rates.

## Tone detector (command 1600h)

It runs at 7200 Hz. Frequencies measured with a 9600 Hz clock are 4/3 too high.

| Bit | Measured at 9600 | Real | Signal |
| --- | --- | --- | --- |
| 2 | 2775-2825 Hz | about 2100 Hz | ITU answer tone |
| 3 | 2950 Hz and up | about 2225 Hz | Bell answer tone |
| 4 | 2175-2225 Hz | about 1650 Hz | V.21 answer tone |
| 5 | 1725-1775 Hz | about 1300 Hz | V.23 |

Command 56h, measured as 2800 Hz, is likewise the 2100 Hz answer tone.

## The calls

Two boards with erased profiles, dialled with ATDT and answered with ATA, over
a 20 ms line. With `X4&A3` both controllers report, for B1 at line levels of 0.5,
0.2 and 0.1 and for B0 at 0.5 and 0.2:

    CONNECT 9600/ARQ/HST/HST/V42BIS

The modems first train at 2400 bit/s (command 46h answering, 4Eh calling), then
move to HST: the answerer sends at 7200 samples/s and receives at 3000, the
caller the reverse. Typed text arrives intact both ways at once.

**The line must block DC.** After switching to HST the caller parks its
transmitter until it hears the answerer's training. DXR keeps the last codec
word (60A2h), so the codec puts out a steady voltage. The line transformer
removes that and the answerer hears silence, drops 2400 and starts HST about
0.1 s later. If the model passes DC, the answerer stays at 2400. After 12,000
symbols (5 s) the caller gives up, skips the code at EC52h that saves its symbol
routine's address, and jumps to 0000h at F96Bh, which looks like a DSP crash. A
one-pole high-pass on the line at 30, 100 or 200 Hz cures it.

Supervisor RAM: 0300h is S27, 0307h is S34 and 0321h is the B setting.
