# 1991 Courier Dual Standard: C25 timer, codec clock and handshake

**Later result** — [Verified 4096 bytes each way over 9600 bps HST](hst-1991-binary-duplex.md) with 40 ms delay. Earlier experiments below describe the bring-up process.

**Corrected 2026-12-29** — the DSP runs at 8.064 MHz, not 10.08, and there are two of
them; see the next section. What follows was measured with the DSP at 10.08 MHz.

Companion to [hst-1991-codec.md](hst-1991-codec.md), for the same SUP0305
controller and DSP0529 programs. The native core used here is
`courieremulib/src/c25.hpp`; it is not connected to the probe yet.

## The DSP's clock, its link and the second C25

**8.064 MHz, the codec's master clock.** In a call the DSP loads PRD with 0D1Fh and
exchanges one word with the 80188 at each timer interrupt. It trims PRD by one count
to keep its queue of received symbols level, and does not check for an empty queue, so
the timer must run at the symbol rate: 3360 cycles in 1/2400 s. At rest it exchanges
2400 words a second from the codec's clock instead. At 10.08 MHz the timer gave 3000,
reports piled up between the two chips, and V.32 lost its data.

The DSP starts each exchange, and the end of it is the 80188's INT0. Report 36h asks
the 80188 to leave out a word: one more is taken, and the one after it is skipped. So
the two have to stay in step to the word.

**The second C25** makes V.32's transmit symbols and cancels the echo; HST does without
it. The first copies its program at boot from ROM 49FFh (17EDh words) to data 6000h.

| First C25 | Second C25 |
| --- | --- |
| data 6000h-7FFFh | program and data 0000h-1FFFh, one 8K RAM (its data 0-3FFh is internal) |
| page 0FFh | page 03Fh, for commands: word 70h is the command, 75h-77h the rate word, 7Ch the round trip |
| XF low asks for the RAM | held |
| BIO high | says that it is held |

Both hear the codec. The first skips the copy if BIO stays low, which must be a modem
with HST only. That the second waits in reset for the first hold is inferred.

## Faults in modem-emu's C25 core

- **ADDH (48h) and SUBH (44h)** take the high word as unsigned. An operand of
  8000h or more should be negative, so OV is wrong and OVM can saturate the
  wrong way. DSP0529 meets this at E055h on the first audio sample. Fix:
  `s16(d) << 16`, carry rules unchanged.
- **There is no timer.** DSP0529 loads PRD and TIM with 1F7Fh at about 00D3h and
  enables TINT, whose handler is at E05Fh. The period is PRD + 1 = 8064 cycles:
  1000 Hz at 8.064 MHz.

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

## The controller measures its own clock

SUP0305 supports three controller speeds and works out which it has at boot
(05A2h-0662h). It counts DSP messages over 20 timer ticks in word 00C6h:

| Count | Speed (as ATI7 prints it) | Timer 2 compare | Timer 1 |
| --- | --- | --- | --- |
| 205 or more | 10.0Mhz | 12500 | 41Ch |
| 164-204 | 12.5Mhz | 15625 | 523h |
| 50-163 | 16.0Mhz | 20000 | 693h |

The compare values make timer 2 exactly 200 Hz at each speed. The thresholds fit
only if the messages come at 2400 a second (240, 192 and 150 counts). A faster
controller also gets option bits in 054Eh (08h for 12.5, 20h for 16) and more
wait states. The 1990 U15 ROM knows only 10.0 and 12.5.

The DSP side does not change. The probe confirmed the
reported speed by varying the message period.

Pairs with 10, 12.5 and 16 MHz controllers all connect at 14400 HST, as do mixed
10 and 16 MHz pairs. Eight one-way transfers of 24 KiB were byte-exact, at 5,800
to 6,700 bit/s. The faster controllers were quicker in most runs but not all, and
these are single runs. `courier_hst_variable_pair` takes `--caller-mhz` and
`--answerer-mhz`.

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
