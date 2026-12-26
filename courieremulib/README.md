# courieremulib

A USRobotics Courier as a small C++ library with a C interface
([courieremulib.h](include/courieremulib.h)), for putting the modem inside
another program such as 86Box. It runs the modem's own 403 firmware on a model
of the board: both processors, the ASIC's mailbox between them, the codec, the
settings EEPROM and the serial port. There is no Python and nothing in the
firmware is patched. The host supplies two ROMs, which are not included, and
moves serial bytes and 8 kHz line and speaker audio in and out.

    cmake -S . -B build -DCOURIER_ROM=courier-board.rom -DCOURIER_DSP_ROM=c5x-onchip-rom-8k.bin
    cmake --build build
    ctest --test-dir build
    build/courier_at   ROM DSP_ROM - 115200 AT ATI3 ATI4
    build/courier_dial ROM DSP_ROM - ATDT5551234 10 out busy
    build/courier_pair ROM DSP_ROM - 60 5000 speaker.wav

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

Inferred, not measured on a board: INT3, the firmware's 5 ms tick, is driven
from timer 0's output; INT0 is driven from the signal processor's XF pin; every
80186 instruction costs the same 5.93 cycles; the 20 dB of its own signal that a
modem hears back; and the four speaker volumes.
