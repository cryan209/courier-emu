# courieremulib

A USRobotics Courier as a small C++ library with a C interface
([courieremulib.h](include/courieremulib.h)), for putting the modem inside
another program such as 86Box. It runs the modem's own firmware on a model of
the board: both processors, the ASIC's mailbox between them, the codec, the
stored settings and the serial port. The boards are the 403's, with a 20 or a
25 MHz processor, and the 3453 B/C's and C's, with V.92. There is no Python and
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

## What is inferred

Inferred, not measured on a board: INT3, the firmware's 5 ms tick, is driven
from timer 0's output; INT0 is driven from the signal processor's XF pin; every
80186 instruction costs the same 5.93 cycles; the 20 dB of its own signal that a
modem hears back; the four speaker volumes; and that it is the ASIC which resets
the board 1.5 s after the firmware stops pulsing bit 40h of port 0.
