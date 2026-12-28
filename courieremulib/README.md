# courieremulib

A USRobotics Courier as a small C++ library with a C interface
([courieremulib.h](include/courieremulib.h)), for putting the modem inside
another program such as 86Box. It runs the modem's own firmware on a model of
the board: both processors, the ASIC's mailbox between them, the codec, the
stored settings and the serial port. The boards are the 403's, with a 20 or a
25 MHz processor, the 3453 B/C's and C's, with V.92, and the I-modem's, on an ISDN
line. There is no Python and
nothing in the firmware is patched. The host supplies two ROMs, which are not
included, and moves serial bytes and 8 kHz line and speaker audio in and out.

    cmake -S . -B build -DCOURIER_ROM=courier-board.rom -DCOURIER_DSP_ROM=c5x-onchip-rom-8k.bin
    cmake --build build
    ctest --test-dir build
    build/courier_at   ROM DSP_ROM - 115200 AT ATI3 ATI4
    build/courier_dial ROM DSP_ROM - ATDT5551234 10 out busy
    build/courier_pair ROM DSP_ROM - 60 5000 speaker.wav
    build/courier_pair ROM,ANSWERER_ROM DSP_ROM,ANSWERER_DSP_ROM - 60 5000 -
    build/courier_session ROM DSP_ROM tests/sessions/remote.txt
    build/courier_update ROM - 57600 SDL0430.XMD|OTHER_ROM NEW_ROM
    build/courier_isdn IMODEM_ROM DSP_ROM 60 5000 'AT*V2=1' 'AT*V2=1'
    build/courier_isdn ROM,IMODEM_ROM DSP_ROM,DSP_ROM 60 5000

`courier_settings_get()` and `courier_settings_set()` read and change a settings
image by AT command name, without running anything.

86Box has a copy of the sources; `vendor.sh` brings it up to date. How it uses
them is in [docs/86box-serial.md](../docs/86box-serial.md).

It finds the computer's speed from the line, keeps its settings, dials,
recognises busy and ringing, answers, and connects to another one at 33600 with
V.42bis or MNP 5. V.90 and x2 work with v90modem, and Class 1 fax from 4800 to
14400. Not tried yet: real telephone lines.

The line is samples with 32767 at +8.75 dBm. Take about 3 dB off between two
modems; far less loss than that overloads the receiver.

The ROM decides which model it is: one with a 20 MHz 80186, or with a 25 MHz one,
which has a different codec that is not modelled. With the same version of the
signal processor's program the latter gets the same speed at x2, but 46666 instead
of 50666 at V.90. Whether that is the codec has not been checked.

## The 3453, the V.92 model

`tools/flash_3453.py` puts its 1 MB flash image and its C52's ROM together from the
dumps. It starts at the reset vector, through its own loader and CRC check. What
differs from the 403's board, and is modelled:

- One flash holds both programs and the settings, and the firmware erases and
  programs it to save them. They are four records at F8000h with a number and a CRC
  each. The first bytes are the features it was sold with: with none of them it says
  `3368` and has no V.90. A new modem's record has all, as the board that was read.
- An Si3034 is both codec and line circuit. Its full scale is 1 V peak, 9.5 dB
  below the AC01's. Its filters hold a sample up by 12 each way, and the firmware
  counts on that: without the delay, its echo canceller is off and it receives V.34
  at 14400 to 21600 instead of 33600.
- The firmware has the Si3034 rectify the ringing, so the ring detector pulses
  twice a cycle.
- The option switches are on other pins, and its carrier detect has one.

Tried with 2.3.33 (C) and 2.2.09 (B/C), settings as new: 33600 with each other and
with a 403, both ways; with v90modem, V.90 to 52000 and V.92 to 52000 down and
38666 up, both ways. 100,000 bytes each way arrive intact in all of these. They have
no fax (`AT+FCLASS=?` says 0) and no x2: an x2 server gets V.34.

A V.92 call *to* v90modem needs a v90modem with the fixes of 2026-12-27. An older
one misses the first PCM upstream and retrains, and the Courier has given up on
V.42 by then (`NONE`). `ME_V92_PRECODER=3` avoids it there.

Without error control (`AT&M0`) an answering 3453 sends the caller some 50 bytes of
its own, one group over and over, before the first real ones. The firmware does it.
Its signal processor starts to send as soon as it has trained (program 2cb8), and
takes the data from the mailbox. The 80186 puts the first there only when the
signal processor says that the caller is there too, 70 ms later. When the mailbox is
empty, 2cfe skips the filling of the ring at data 0288 but not the sending of it. A
longer line makes it more: 57 bytes, then 90, 170, 234 and 252 with 10, 25, 50 and
100 ms each way. A 403 sends none. No board has been asked.

With `AT&B0` the serial port follows the line, and at 33600 it goes to 38400, the
403's too. A program that stays at 115200, or goes to 33600, gets garbage.

`ATS58=64` turns off V.92 and leaves V.90; `ATS58=32` turns off both.

Not modelled: the ASIC's own serial port, which the firmware did not use up to
115200; the B/C's own flash identity; and countries' line conditions. A board set to
CTR21 takes the American tones of `courier_pair` for busy; dial with `ATX1`.

## The I-modem

Its ROM is the firmware from 40000h, B8000h bytes, which is all that an update has.
The end of the flash, with the loader, has not been read from any board, so the model
begins where the loader would jump to. `AT~X!` with USRobotics' .xmp file updates the
firmware, as that is done by the firmware itself. PCSDL needs the loader and does not
work. After an update that was broken off nothing can start the modem, so a host should
keep only firmware that `courier_rom_whole()` agrees with. A bad block more than 95 s
after the transfer began makes the firmware give up: whether a real one does is not known.
The signal processor's ROM is the 403's.

The board has an 80386EX, an Am79C30A for the line and the ASIC and signal processor
of the others, which here has G.711 octets instead of a codec. The instructions take
the clocks in Intel's tables. The host is the ISDN network, by `courier_isdn_*()`: it
sees the calls and moves the octets, and the library does Q.921 and Q.931. There is one
call at a time, so no MultiLink PPP.

Tried with 3.0.2, each with 10,000 bytes or more both ways and a pause by RTS in the middle:

| Call | Connects |
|---|---|
| from a 403 on a telephone line | 54666, V.90, V.42bis |
| to one, with `*V2=3` | 52000, V.90, V.42bis |
| from one with `&N14` (5,000 bytes) | 28800, V.34 |
| from one, on mu-law (5,000 bytes) | 50666, V.90, V.42bis |
| between two, the caller with `*V2=1`, V.120, or `*V2=6`, X.75 | 64000 |
| between two, the caller with `*V2=2`, V.110 | 19200 |

x2 with a 403 and PPP have not been tried. No real I-modem has been compared.

The line is A-law, `*W=2A`, and the host has to give it speech and modem calls so. By
G.711 the mu-law side of a call converts, but a data call's octets must not be changed.
A modem on mu-law, `*W=2U`, works too, and is what 3.0.2 takes for this kind of
exchange, but A-law is needed for `*V2=0`, how it starts, to answer digital calls.
Two things in 3.0.2, and not in the model, make it so:

- The one that answers hears HDLC and has the signal processor find out which protocol
  it is, but tells it to look (command 6Bh) only on A-law. On mu-law it gives up after
  7 s and resets the signal processor without starting it again. V.110 it does find.
- The one that calls, on A-law with `*V2=0`, looks for flags at 64 and 56 kbit/s while
  its tone detector's oscillator writes over how many it needs, so which it finds first
  is chance: of 70 calls dialled at random moments 16 connected, and of 150 others 89.
  Give it `*V2=1`, `2`, `3` or `6` to say what to call with, and it does not run the
  tone detector: all of 70 with `*V2=1` did, and of 30 with each of the others.

- As a European modem it needs its country as well as the kind of exchange, `*W=4`, ETSI
  NET3: without one, `US/Canada`, it says NO DIAL TONE. An American exchange has the data
  link up all the time, and 3.0.2 asks for that before it dials, but a European one starts
  it with the first call. No command sets the country; `courier_settings_set_country()` does. There it
  gives modem calls to its telephone socket, and rings for them only with `ATS67=8`.
  France's VNx, `*W=6`, and Germany's 1TR6, `*W=5`, need a country too.
- Calls work on all seven kinds of line. A National ISDN-2 one, `*W=3`, needs a service profile,
  `AT*S1=`, before the modem dials, and an AT&T 5ESS, `*W=0`, needs `AT*S1=`, `AT*S2=`, `AT*P1=` and
  `AT*P2=`. Any digits do. They count from the next start, after `AT&W`.
- 3.0.2 gives a call up if the computer sends anything in the first 0.1 ms after CONNECT.
- A new modem's settings are what the firmware stores of its own after `AT&F1`, with
  `&C1&D2` and an ISDN line: National ISDN-1 on A-law, without numbers. The firmware's own
  for an empty flash have no valid kind of exchange, and after a restart it makes no calls.
- The ASIC finds the computer's speed, from the A of AT. It keeps what it hears until
  there is an AT, A/ or A>, and gives the processor an NMI.
- With `&H1&R2` and error control the serial channel works by DMA.
- The processor can take too long over the signal processor's interrupt for 115200
  bit/s without pauses, and would lose a character now and then. Here the next one
  waits until it has read the last. Whether the board loses them is not known.
- The speaker is not modelled.

## What is inferred

Inferred, not measured on a board: INT3, the firmware's 5 ms tick, is driven
from timer 0's output; INT0 is driven from the signal processor's XF pin; every
80186 instruction costs the same 5.93 cycles; the 20 dB of its own signal that a
modem hears back; the four speaker volumes; and that it is the ASIC which resets
the board 1.5 s after the firmware stops pulsing bit 40h of port 0.
