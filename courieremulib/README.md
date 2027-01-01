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

## The 1991 Courier HST Dual Standard

`courier_new()` also runs SUP0305 with its DSP program DSP0529. The library wants the
two DSP chips as one 128 KiB file, a byte of LO, a byte of HI, and so on. The modem's
80451 has the serial port, switches, relays and settings; its program has never been
read, so `hst_board.hpp` does what the 80188's program needs of it.

Calls between two of these connect with HST and with V.32bis at 14400, 9600 and 4800,
and at 2400, 1200 and 300 (Bell 103 and V.21), and every byte arrives. So they do both
ways in V.32bis with a 403, 7.1.4, 7.3.14 and 7.4.16, the 3453s and the Megahertz cards,
and in HST with a 403. As on the modem, `B0` is V.32 and `B1` is HST, and with `&B0` its
port follows the line's speed after `CONNECT`.

V.32 needs the modem to hear 20 dB of its own signal back from the line circuit, as the
later boards do: without that every sixth call or so between two trained badly. With it
one of 35 line delays still does, 60 samples each way, and only on a line without any noise.
On very long lines, 190 ms and more each way, most connect, but at 190 and 250 ms they did not
reach 14400.

Write to it no faster than its port, 38400 at most. It drops CTS when its buffer fills, but
what already waits in the library still goes in, and is lost.

    cmake -S . -B build -DHST_ROM=sup0305.bin -DHST_DSP_ROM=dsp0529.bin
    cmake --build build
    ctest --test-dir build -R hst- -j8

## 1990–91 HST controller probe

`courier_hst` runs the original 64 KiB 80188 supervisor ROM for the 1990
HST/V.32 U15 or 1991 Dual Standard SUP0305. It is a separate boot probe, not
an AT modem. Use the controller file,
not the DSP image, from [D-Modem/firmware](https://github.com/D-Modem/firmware/tree/447a5b3975b3694fb6027c6264e76ec1beb22d58/usr).

    cmake -S . -B build -DCOURIER_HST_ROM=/path/to/supervisor.rom
    cmake --build build --target courier_hst
    ctest --test-dir build -R hst-
    build/courier_hst /path/to/supervisor.rom
    build/courier_hst /path/to/supervisor.rom 4096

The probe runs from reset with 8 KiB (U15) or 32 KiB (SUP0305) of RAM,
the 80188 peripheral block and a minimal host-port model at 80h/81h. It
acknowledges command 01h and returns erased data for 34h and 38h. Other
external inputs float high. A successful reset test means that the supervisor
relocated its peripheral registers, serviced interrupts and read at least
eight host bytes without a CPU fault in two million steps. It does not mean
the firmware finished initialization.

The optional argument supplies a synthetic INT0 period in CPU clocks. The
12-clock instruction timing and external clock are experimental. With 4096,
U15 also reads its 128-byte profile. Without the DSP, SUP0305 reaches
diagnostic 0Fh: the routine at 1375h sends command 01h and times out waiting
for RAM byte 00EFh to change. The probe stops there with status 1.

### Coupled SUP0305 and DSP0529 (1991 only)

`tools/hst_pair.py` uses the Python C25 core from a separate checkout of
[D-Modem/modem-emu](https://github.com/D-Modem/modem-emu/tree/635dae9b67538b9497550bc93dd9e0ad2868846f).
Use Python 3.10+ and the interleaved big-endian DSP image, not the HI/LO halves.
From `courieremulib/`, with both upstream checkouts in `../.artifact-archives/`:

    ROMS=../.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom
    PYTHONPATH=../.artifact-archives/modem-emu python3 tools/hst_pair.py build/courier_hst \
        "$ROMS/courier-dual-standard-SUP0305-80188.rom" \
        "$ROMS/courier-dual-DSP0529-tms320c25-words-be.bin" --send ATI7

The DSP copies its interrupt handlers through shared data/program RAM at
E000h. The bridge shifts commands into DSP port 6 and replies out of port 5,
13 bits per frame. The original programs exchange the ID and both checksum
words: the supervisor reads `0a`, `c8be` and `7adf` and proceeds to read the
512-byte profile. The two sums are independently checked in `tests/test_hst_pair.py`.

`--send` accepts one AT command per boot. The modeled serial front end sends
control 30h for the AT prefix, the body and a NUL as data, then acknowledges
output drains with control 33h. The supervisor parses the body and produces
the text. `AT` returned `OK`; `ATI7` returned `Configuration Profile...`,
`External`, `HST`, a 10.0 MHz clock, 32 KiB RAM, supervisor 3.0 (03/05/91),
DSP revision 10 (05/29/91), and `OK`. The I/O processor itself is **not**
emulated: its version and date still read `F.F` and `FF/FF/FF`.

Run the opt-in coupled firmware regression from the repository root:

    PYTHONPATH=.artifact-archives/modem-emu COURIER_HST_PROBE=courieremulib/build/courier_hst \
        python3 -m pytest -q tests/test_hst_pair.py

For the experimental signed 9.6 kHz codec WAV path, optional native C25
backend and genuine V.21 two-board CONNECT, see
[1991 HST codec bring-up](../docs/hst-1991-codec.md). The duplex harness verifies
byte-exact V.21 traffic in both directions with `--v21-check`. For 9600 bps HST, use
[the variable-rate binary transfer](../docs/hst-1991-binary-duplex.md).

This is a board probe, not real-time emulation. It approximates the serial
interrupt timing, uses erased configuration storage, and has no complete telephone
line model. The 1990 U15 image is not paired with the 1991 DSP.

### Standalone native HST pair

`courier_hst_pair` links the original SUP0305 80188 and DSP0529 C25 cores,
codec callbacks and delayed PCM line in a single C++ process. It alternates
boards at host-frame boundaries, without Python, pipes, or worker threads.
It writes board logs and signed 9600 Hz PCM WAVs to a new trace directory.
The probe uses erased settings; the full I/O processor and normal modem
library API are still separate work.

    cmake --build build --target courier_hst_pair
    build/courier_hst_pair SUP0305.rom DSP0529.bin trace \
        --caller-setup ATS27=1 --answerer-setup ATS27=1
    build/courier_hst_pair SUP0305.rom DSP0529.bin trace-data \
        --tail-steps 24000000 --v21-check 'Calling Courier' 'Answering Courier'

The first command reproduces the older native DSP/Python coordinator's audio
byte-for-byte. The second uses the fixed serial-edge clock (`--clock-serial`)
and verifies actual V.21 UART bytes at both controllers; it never feeds the
expected text to the receiving UART. Both modes fail on PCM underrun. A muted
line (`--gain 0`) must fail the call. Tests supplied with the original ROMs:

    COURIER_HST_NATIVE_PAIR="$PWD/build/courier_hst_pair" \
        python3 -m pytest ../tests/test_hst_inprocess.py -q

Three original-ROM calls produced identical PCM to the prior coordinator,
137,928 and 138,233 samples respectively. The serial-clock variant transferred
128 ASCII characters in both directions with no byte errors or PCM underruns.

### High-speed HST over PCM

For timed transfers use `--benchmark` with `--hst-check`. A dash in either
file position makes that modem receive only. The [large-file measurements](../docs/hst-14400-throughput.md)
cover 128 KiB one-way and simultaneous 64 KiB files at 14,400 bps.

`courier_hst_variable_pair` verified 4096 binary bytes each way over
14400 bps HST with the 1991 ROMs, a 20 ms AC-coupled line and hardware
flow control. Use `--require-hst-rate 14400` to reject fallback.
See [reproduction commands and data checks for 14400 and 9600](../docs/hst-1991-binary-duplex.md)
and [codec timing](../docs/hst-1991-native-variable-codec.md).

## The external Sportster 33600 Fax

`courier_new()` also runs model 839, firmware V4.3.179 and V4.11.3, from USRobotics' own
update files. It is the Megahertz cards' design with a serial port, eight switches, a 93C66
and a bigger mask ROM. `tools/sportster_dsp_rom.py` makes that ROM from two updates; past
0de3h it has not been compared with a chip's.

Calls between two of them, and with a 403, 7.6.7 and a Megahertz card, bring every byte,
up to 33600.

Two later boards with the same mask ROM work as well:

- 11.1.17, a 56K Fax, has a 512 KB flash and a ring detector, and looks at no switches.
- V5.6.1 (33600) and V5.11.2 (56K Fax, product 00568603) have the 3453s' Si3034 instead of an
  AC01, hear ringing through its serial data, and save in a bottom-boot flash at 6000h. With
  an AC01 they said "DAA FAILURE" or made no call above 2400.

With an I-modem (`courier_isdn`) V5.11.2 connected at 49333 with V.90 and 11.1.17 at 38666.

A new 56K one starts from the factory settings, whatever `AT&W` saved, until `ATY0&W` tells
it to use them. In 86Box all of these are the serial device "US Robotics Sportster".
Class 1 faxes pass between two of each at 9600 and 14400 bps.

The internal Sportster Vi talks during a data call in 86Box when `modem/sportster/vi_voice.bin`
is there: its telephone in the status bar lifts the handset, and "Sound input as microphone"
gives it one. Each end needs `AT-SSE=1-SSN1-SSB2-SAD2` before the call, which `AT&W` does not
store. `AT-$` lists these commands.

The first board has no ring detector, but hears the ringing current through its codec; how much
of it gets there is a guess. Its lamps are on port 8059, low to light: bit 7 AA, 6 ARQ.

### With voice

The Voice 56000 (10.1.29, x2) and 56K Voice (12.1.0, V.90) are nearer to the cards: the
early 3453B's DSP ROM and a ring detector. They look at no switches. `AT#CLS=8` starts a second AC01
as slave on the first one's serial port, and the low bit of each received word says whose
it is. The master has the telephone line, the slave the microphone and earpiece, and
ports 805ah and 805bh the loudspeaker, which 8059h bit 5 mutes in every mode.

Tones, playing and recording work on the line and locally, in IMA ADPCM, GSM and G.721. The
G.721 is louder than others have it: ffmpeg overloads on a strong recording. An `AT#VLS=2` recording comes from the first codec, which here
is always the line. Between two of them, and with a 403, calls run at 33600. With an I-modem
(`courier_isdn`) they connected at 49333 with x2 and 45333 with V.90.

`AT#VLS=6` and then `ATA`, or a number with no `;`, is the speakerphone, on the second codec. It
turns one end down while the other talks, and takes a steady tone for noise. The MessagePlus has it
too, but silent until `AT#VGR=128` and `AT#VGT=128`, though it says they are 128 already.
They tell touch-tones, fax and data calling tones and busy tones on the line, and with `AT#VSP` silence
while recording, but 10.1.29 only in GSM: its ADPCM detector is set up and never called. Caller ID is not in 11.1.17,
10.1.29, 12.1.0 and 12.1.12, whose `AT#CID=?` answers 0 whatever the settings; the other Sportsters have it.
The first three also come with S0=1.

`AT#VLS=1` is a telephone in the modem's own socket, for playing and recording, also during a call; it is
not joined to the line. 12.1.0 and 12.1.12 switch a relay for it, 8059h bit 0 low. No input tells any of
them whether it is lifted. `courier_set_buttons()` has the volume buttons of all three.

### With messages

The Sportster MessagePlus, or 56K Message Modem, firmware 12.1.12, is an answering machine with
the computer off. It has the 33600's processor and mask ROM, the voice models' second AC01, and
2 MB of flash for greetings, messages and faxes: a byte at each data address from 8000h, in 64
pages chosen by port c000h. The Am29F016 there is a guess, but the firmware sends AMD's commands
to anything that is not Intel's. `courier_messages()` and `courier_set_messages()` are for the
host to save it, along with the settings.

`AT+MCS=1` starts it, `AT+MVR=0` records the greeting until a key is pressed, `AT+MSI` lists what
came and `AT+MVP=1` plays the first. A steady tone from a caller is a dial tone to it, and it
hangs up, as it does after about four seconds of silence.

In 86Box it is a model of the "US Robotics Sportster", and keeps its messages in the machine's nvr
folder, `sportster_com1_message_v12_1_12_messages.bin` on COM1. With the local exchange another
modem or machine can leave one. To the software modem it connected at 50666 with V.90.

With `AT+MCF=1` it takes faxes too: two pages arrived at 4800, 9600 and 14400 bit/s. It hears the
calling tone only once it records, so each also leaves a few seconds of voice marked bad. A page lacks
its first 200 ms, which can be a centimetre or more. That is the firmware's own doing: it waits so long
after its `CONNECT` before it keeps anything (5:8ffa).

With `AT+MCD=1` and a password, `AT+MCP=2718`, its owner can telephone. Pressed during the greeting, the
password gives a beep for each new message. Then 1 plays those, 2 all, 0 counts again and * hangs up; a
key pressed during or after playback can just end it. A third wrong password ends the call.

`COURIER_LAMP_MESSAGE` is its green lamp: steady with no messages, blinking once for each new one, and out
with `AT+MCS=0`. It blinks fast from about 92% of the memory used. That holds some 19 minutes of speech:
then the modem ends the call, and later callers hear the message of `AT+MVR=1`.
`courier_set_buttons()` has its two buttons. Together they start playing or end it, and then up is the next
message and down the one before; otherwise they are the volume of the loudspeaker. The sound of playing is
on the earpiece.

## The 3453, the V.92 model

`tools/flash_3453.py` puts its 1 MB flash image and its C52's ROM together from the
dumps. With just an output directory it writes `3453c.flash`, `3453bc.flash`
and `c52.bin`. To use a 3453C release instead, supply `--xmf` once per image:

    python3 tools/flash_3453.py build --xmf ../MAIN_2.3.12.XMF --xmf ../2_3_33.XMF
    build/courier_at build/3453c-2.3.12.flash build/c52.bin - 115200 AT ATI3 ATI7

This needs only the C bootmodem and C52 dumps. The tool identifies releases by
content. Versions 2.3.12, 2.3.15, 2.3.31 and 2.3.33 booted and answered all three
commands. Each also connected to another copy of itself at 33600 with V.34,
LAPM and V.42bis, and transferred 100,000 correct bytes each way.

The **early 3453B** uses a different 16 KiB [DSP mask ROM](https://github.com/D-Modem/firmware/tree/447a5b3975b3694fb6027c6264e76ec1beb22d58/usr/courier-3453b-dsp-mask-rom),
read from a 2.1.1 board. Neither the 403 ROM nor the C52 ROM works in its place.
Supply the file with `--b-dsp` or put the firmware checkout under
`../.artifact-archives/d-modem-firmware/`. The tool verifies its SHA-256.

    python3 tools/flash_3453.py build --xmf ../main211.xmf --xmf ../main2205.XMF \
        --b-dsp /path/to/3453b-dsp-mask-rom-0000-1fff.bin
    build/courier_at build/3453b-2.1.1.flash build/3453b-dsp.bin - 115200 AT ATI3 ATI7
    build/courier_pair build/3453b-2.2.05.flash build/3453b-dsp.bin - 90 100000 -

Both B releases use the captured B/C bootmodem for emulation, not hardware
updates. Their C51-class DSP loads its resident at `8000`. The model drives BIO
from the host's reset-time NMI pulse, inferred from the loader's two BIO tests,
not a measured pin connection. Both versions answered the commands above and
connected to another copy at 33600 (V.34/LAPM/V.42bis), transferring 100,000
correct bytes each way. The hybrid 2.2.09 still uses the C52 and low RAM.

The modem starts at the reset vector, through its own loader and CRC check. What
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
from timer 0's output; INT0 is driven from the signal processor's XF pin; the
80186's times, which are Intel's table with its queue and wait states (the HST's
is still an average); the 20 dB of its own signal that a
modem hears back; the four speaker volumes; and that it is the ASIC which resets
the board 1.5 s after the firmware stops pulsing bit 40h of port 0.
