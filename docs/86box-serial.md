# The Courier in 86Box

86Box runs the modem itself, or CourierEmu does and 86Box connects to it. Either
way it is the modem's own firmware behind a UART or a Plug and Play card, with no
AT parser or synthetic modem between them. The 86Box side is written for 7.0 and
is in the `courier-modem-v7` branch of the 86Box fork, not in this repository.
The version prepared for 86Box itself has only the modem that 86Box runs: no *Run by*,
and the modem is not offered while its ROM files are missing. What is said below of
CourierEmu is about `courier-modem-v7`.
(`tools/86box_serial_smoke/86box-v6/` has the earlier patches for 6.0; they have
no lamps, sound or reconnection.)

The comparison with upstream v90modem/MC'97 and the proposed selectable
telephone connections is in [86box-line-backends.md](86box-line-backends.md).

## Using it

In 86Box's settings, choose one or both of:

- **External**: *USRobotics Courier V.Everything* on a COM port, under Ports >
  Serial ports.
- **Internal**: *USRobotics Courier V.Everything internal modem* under Other
  peripherals. It has a serial port of its own, beside those of the serial card,
  and the guest assigns its COM port.

### Run by 86Box

86Box contains [courieremulib](../courieremulib/README.md), copied there with
`courieremulib/vendor.sh`. It needs the signal processor's 16 KiB ROM and at least
one version of the 512 KiB flash in `modem/courier` of its ROM directory. This makes
them all from the dumps and update files here:

```sh
.venv/bin/python tools/86box_roms.py "$HOME/Library/Application Support/net.86box.86Box/roms"
```

*Firmware* in the modem's configuration lists the versions whose files are there:

| File | Supervisor, DSP | Date | 56K |
|---|---|---|---|
| `courier403.bin`, the default | 7.4.16, 3.1.2, as changed by ID_SDL 4.03 | 2000 | V.90, x2 |
| `courier767.bin` | 7.6.7, 3.1.2 | December 1998 | V.90, x2 |
| `courier7416.bin` | 7.4.16, 3.0.13 | April 1998 | V.90, x2 |
| `courier7314.bin` | 7.3.14, 3.0.13 | March 1998 | V.90, x2 |
| `courier721.bin` | 7.2.1, 2.2.7 | July 1997 | x2 |
| `courier720.bin` | 7.2.0, 2.2.7 | June 1997 | x2 |
| `courier714.bin` | 7.1.4, 2.2.1 | February 1997 | x2 |
| `courier654.bin` | 6.5.4, 1.3.3 | September 1996 | none |
| `courier403_25.bin`, 25 MHz model | 7.4.16, 3.0.13, as changed by ID_SDL 4.03 | 2000 | V.90, x2 |
| `courier7314_25.bin`, 25 MHz model | 7.3.14, 3.0.13 | March 1998 | V.90, x2 |
| `tms320c5x.bin` | the ROM in the signal processor, for all of them | | |

*Model* chooses which of these the list has; the version for 86Box itself has it, and
`courier-modem-v7` does not. Not there yet: the I-modem, which is a different
computer (80386EX, ISDN).

The V.92 models, the 3453C with 2.3.33 and the 3453B/C with 2.2.09, are in the working
copy of 86Box and in no pushed branch yet. They need `courier3453c.bin` or
`courier3453bc.bin`, and `tms320c52.bin`, all of which `courieremulib/tools/flash_3453.py`
makes under other names. Their settings are in a file of their own, `courier_com1_v92.nvr`,
so changing to one and back loses nothing. *Other end* has V.92 for the call to the
internet. `tools/86box_call_smoke/run.py --firmware v92_3453c --outside tone --standard v92`
connects at 52000.

The stored settings are kept when the version is changed. *Modem settings* has a few
that older versions refuse: `&N38` before 7.3.14, and in 6.5.4 also `&U16`, S61 and S69.
Not every value was tried. Left out are ID_SDL 3.02, which finds no dial tone with these settings until
`AT&F1`, and the other builds of ID_SDL 4.

If a file is missing or is not what it should be, the modem does not run, and 86Box's
log says so. `tms320c5x.bin` starts with the bytes `80 79`; one that starts `79 80` has
its bytes the wrong way round. If the signal processor meets an instruction that
does not exist, it stops until the modem resets it, and the log says that once.

Each modem has a thread that follows the guest's clock and slows the guest if it
cannot keep up. The telephone line is a small exchange shared by the modems of
one machine: a modem that dials another's number rings it, and any other number is
busy, unless *Telephone line* includes the internet and Telnet, or SIP.

**Other 86Box machines.** *Calls to and from* lets a modem call those in other
machines by their numbers, and be called by them. They all start as 5550101, which
is enough for two of them: a modem that dials its own number gets another one that
has it. With more, give each its own.

- *Machines on this computer* needs nothing else.
- *Machines on the network* also looks on the computers in *Addresses of other
  computers*: IP addresses with spaces or commas between them. The one that is
  called needs this choice too, but not the caller's address.

A machine listens on the first free TCP port from 3370 to 3377, so eight on one
computer can be called. On loopback only for the first choice, on every network
interface for the second. Nothing is encrypted or authenticated, so use that on a
network you trust. A number that no other machine has goes to the internet and
Telnet, if the line has those.

The samples go one for one, so the slower machine sets the pace of both. The line
has 60 ms of delay each way to cover the network. With 50 ms each way on the
network itself, calls work but the guests run about 15% slow. If the other machine
is paused, this one slows to a crawl for up to 5 s, and then the call is dropped.
*Processor use: Low* needs to be on at both ends.

**Internet and Telnet.** With that choice, calls to other numbers go to v90modem,
which 86Box already contains for its AC'97 softmodem. The Courier trains with it
over the line as with any modem, and behind it is 86Box's own network code:

- The *Internet telephone number*, 5551234 unless changed, is an internet provider
  with PPP, SLIP or CSLIP. Without a user name it lets anyone in.
- The *Phonebook file* has a number and a `host:port` on each line. Calls to those
  are TCP connections. Any other number is busy.
- With *Answer calls on TCP port*, a connection to that port rings the modem.

There is one v90modem for the whole machine, so a second call at the same time is
busy. *Other end* chooses V.90, x2 or V.34 for calls the guest makes. With the
guest's port below 38400 all calls are V.34, as the Courier does not use the 56K
standards on a slow port. Calls to the guest are V.90 or V.34, not x2.

**SIP.** *Telephone line: Local exchange and SIP* sends other numbers to a SIP
server, such as a PBX, a provider or an analogue adapter, and rings for its calls.
With a user name it registers. The account is part of the machine's configuration
and each modem has its own, so machines can be different extensions of one PBX.
Each needs its own user name there. The password is in `86box.cfg` as plain text:
use one that is for this alone, and take it out before giving the file to anyone.
*Sound coding* is what is asked for first, and should be
what the telephone network there uses: 56K does not survive a conversion.

The tooltip of the modem's lamps says whether the server has accepted the account.
If this computer changes networks, the modem registers again from its new address
within about 10 seconds, or within a minute of the end of a call.

This is SIP over UDP with digest (MD5) sign-in and G.711 over RTP, with no TCP,
TLS, SRTP, STUN or T.38. Behind a router the server has to cope with a private
address, as most do for telephones. The server must not touch the sound: turn off
echo cancelling, silence suppression, jitter-buffer adaptation and any codec but
G.711. The modem keeps to the clock of the far end, with 60 ms in hand each way. A
lost packet is 20 ms of silence, which error control repairs, and loses more in
slow retrains if there are many. *Processor use: Low* only stops the modem while it
is idle, since the far end of a SIP call is another modem.

**Cost.** On an M4, as a share of one core: the modem idle 10%, training 15-20%,
in a call 20-35%; v90modem 1-4% on top, on the emulation thread. A computer with
cores a third as fast will not keep up with a call.

**Processor use: Low** is for such a computer, and is off unless chosen. The
modem sleeps while it is on the hook with nothing to do, and starts on a character,
DTR or a ring. A call is dialled and trained in full, with its sounds and its
`CONNECT` rate. A second after the `CONNECT` both modems stop, and the data goes
straight from one end to the other at the speed of the port. Idle and in a call the
modem then takes about 0.1% of a core; starting, dialling and training cost what
they did, so a slow computer slows the guest for that half minute only. With an XT
and two Couriers in a call with each other, all of 86Box takes 36% of a core rather
than 123%.

The modems stop at the same sample and before they have been given any data, so
they can go on as if no time had passed, and do for the rest of the call on
`+++`, a change of DTR, a break or the end of the call. The accelerated path
holds possible escape characters until the guard time expires. The firmware
then handles the escape once. A literal `+` or `++` after an idle interval can
therefore wait up to 900 ms. While the modems are stopped, call timers and the
inactivity timer (S19) stand still, `ATI6` counts only what the modems carried,
and XON/XOFF (`&I`) passes through as data. The modems carry the call themselves if carrier
detect was already on (`AT&C0`) or, between two Couriers, unless both have the
option. A fax is always carried by the modems, as only one end has carrier at a time.

**Fax.** `AT+FCLASS=1` turns on XON/XOFF (`&H3&I2`) whatever was set before, and the
first frame each end sends in a call loses any 11 or 13 in it. Later frames and the
pages keep theirs. Fax software that sends its own number first, as Microsoft Fax
does, has no trouble; any that starts with the frame that has a 13 needs
`AT&H1&R2&I0` after `AT+FCLASS=1`.

**Settings.** *Configure* has the line, the modem's own number and the option
switches. *Modem settings* there edits what the modem keeps in its EEPROM, which
is what `AT&W` saves: dialling, speaker, error control, speeds, flow control,
stored numbers and every S register. It can also import and export the 512 bytes,
so a dump of a real modem's works. They are kept in the machine's `nvr` directory
as `courier_isa.nvr` and `courier_com1.nvr` to `courier_com4.nvr`. Changes take
effect when the modem next starts. *Restore Defaults* is the profile of the
captured board, not `AT&F`, except for S39, the transmit level. The board had 0
there, which is 3 dB louder than the 8 of `AT&F`, and with that 56K calls crawled
and V.34 failed. A settings file with S39=0 needs `ATS39=8&W`.

A modem that has never been sent an AT command uses the port speed it has stored,
115200, whatever the guest's port is set to.

### Run by CourierEmu

Set *Run by* to CourierEmu, and start the modem on the port 86Box looks for:

```sh
./courier run courier-board.rom --serial-socket 127.0.0.1:3368 \
    --nvram-fixture idsdl403 --board-id 2 --dip-preset default \
    --dsp-batch 1024 --exchange
```

`--board-id 2` is an internal modem and `7` an external one. `--exchange` is a
line with dial tone and a modelled far end; use the SIP options instead for a
real call.

Either order of starting works, and so does restarting or resetting either side.
The modem keeps running when the PC goes: it sees DTR drop. It needs several
seconds to boot, and ignores what is typed before that.

## Lamps and sound

**Lamps** are in the status bar. HS, AA, CD, OH, MR, CS, SYN and ARQ are the
firmware's latches; TR, RS, RD and SD are the cable. HS is lit from 4800 up. It
is set as a call connects and by nothing else, so it stays as the last call was.
The I-modem has its own row, B1 B2 AA CD NS RD SD TR MR RS CS ARQ, without its
SYN, which is not known. The outputs of the 1991 HST are the ones that its lamp
test, `ATY5`, goes through.

**Sound** is a device of its own under Tools > Sound > Sound gain. It is the signal at
the codec's analogue input, which has both directions of the line in it, and it
follows the firmware: `ATM` opens and closes the gate, and on an internal board
`ATL` sets the level. The size of the `ATL` steps is assumed. An emulator that
cannot keep up leaves gaps in it; `--dsp-batch 1024` is what kept a dial at real
time on an M4.

## The cable to CourierEmu

A TCP connection on loopback only (nothing authenticates the peer), or a Unix
socket if `--serial-socket` is given a path. Each record is two bytes, a tag and
a value:

| Tag | To the modem | From the modem |
|---|---|---|
| 0 | data byte | data byte |
| 1 | DTR 0x01, RTS 0x02, BREAK 0x40 | CTS 0x10, DSR 0x20, RI 0x40, DCD 0x80 |
| 2, 3, 4 | data bits, parity, stop bits | |
| 5-8 | baud rate, low byte first | |
| 9 | extras wanted: lamps 1, speaker 2 | lamps, AA CD OH MR CS SYN ARQ from bit 0 |
| 10 | | speaker sample, mu-law at 8000 Hz |

A client that never sends tag 9 gets neither 9 nor 10. Sound is the only thing
dropped when the client falls behind. DSR is inferred from the firmware's
companion handshake latch, and break has no waveform.

## The internal card

The real 2805 is a TL16PNP550A with a 93C66 of its own for the resource data.
That part has not been read, so the card's resource data is a reconstruction:
the IDs are the vendor INF's (`USR0101`, or `USR0009`, compatible with
`PNPC107`), and the resources are the standard COM assignments plus the
I-Modem's alternates ([imodem-at-interface.md](imodem-at-interface.md)).

Board IDs 2, 9 and 12 make the 403 firmware report `Internal`; 7 reports
`External`. The external serial PnP response needs capability bit 0x02, which
the internal codes lack. ID 2 is a consistent choice, not a measured strap.

## What has been checked

With 86Box 7.0 (25 December 2026) on a Mac, and where it says so on Linux (Debian 13,
GCC 14, Qt 6, x86-64). Run by 86Box:

- `tools/86box_call_smoke/run.py`: an 8088 guest dials from a Courier on COM1 to
  one on COM2, and 2000 bytes each way arrive intact over V.34 and LAPM. With
  `--outside` it calls a TCP server with tones or pulses, is called over TCP, or
  gets a busy number. The XT guest defaults to 9600. For faster ports, use
  `--at /path/to/325ax.nvr` with the CMOS configuration described in `--help`.
  With `--port-speed 115200 --count 32768`, the 325AX guest exchanged 32 KiB
  each way at 33600/ARQ/V34/LAPM/V42BIS with and without `--direct`.
  The XT lost characters at that port speed even during the CONNECT report.
- Both programs in `tools/86box_*_smoke`, with all the kinds of call above, on Linux.
- On the rebuilt v7 fork with direct mode enabled, Windows 95 Dial-Up Networking
  connected over V.90 at 53333 down and 31200 up. A Winsock client fetched
  16 KiB and 64 KiB of random data from a local HTTP server over PPP. Both
  files matched the originals byte for byte and `RasHangUpA` returned success.
- Windows 95 dials the internet with the internal card: 53333/V.90, PPP, and a
  200,000-byte download from the host intact at 6.2 KB/s, or 11 KB/s with
  *Processor use: Low*.
- V.90 and x2 to and from the Courier, with data both ways, outside 86Box.
- Each older standard between two Couriers, outside 86Box, with exact data: HST,
  V.32terbo, V.32bis, V.22bis, V.22, V.21 and Bell 103, and MNP over V.34. V.34 is
  kept off with `S56=192S58=33`; `S56=192` alone does not. At 300 bps the answering
  end needs `B1`, or both `S27=1`.
- Class 1 fax between two machines, with *86box_call_smoke/fax.py*, which any Courier or
  the Sportster Vi can take part in. The Sportster has 2400 to 9600 only, and the last 6
  to 15 bits it sends are lost, which are in the end-of-line codes after a page.
- Microsoft Fax in Windows 95 with the Sportster Vi, to and from a Courier in another
  machine. Without error correction, six pages to it at 7200, one at 4800 and six back
  at 9600. With it, files to it at 7200 and 9600. Every bit as sent up to the padding
  after a page. Windows calls the Sportster a *Standard Modem*.
- Class 1 fax, outside 86Box: a page between two Couriers at each speed from 4800 to
  14400, and to and from spandsp 0.0.6 in V.27ter, V.29 and V.17. In 86Box's board
  code, 20,000 bytes with *Processor use* at either setting. Class 2.0 was
  not tried. Two faults at the V.27ter speeds look like the
  firmware's own; no real Courier was tried to confirm it:
  - *Receiving at 2400 usually gets the first 0.9 s wrong*, from either sender,
    though spandsp receives the Courier's 2400 without an error. The DSP measures
    the signal to set its gain, then starts again from samples it kept, and `df97`
    stores those at twice the size it measured. So training starts 6 dB too loud,
    in every Courier firmware here from 2.1.1 to 2.3.33. At 4800 the equalizer
    just stands that. At 2400 it overflows and settles on a false answer, and only
    trains again when the error check fails. A gain 5% lower was enough to cure it.
    Its arithmetic was worked out again outside the emulator and agrees. Whether a
    call trains turns on the line and the phase it arrives with: over cable of 3,
    6, 8 and 10 dB, 0, 4, 0 and 6 of 6 did. No loss is right for all, so the line
    was left as it is.
  - *Receiving at 2400 and 4800 sometimes misses the end of the signal*, and the
    modem keeps sending data until it is told to stop. About three page lengths in
    ten do it, repeating every 80 symbols: 5 of 16 at 4800. The level is looked at
    every 20 ms and the error every 80 symbols. If the error check is the first to
    see the end, it starts training again and forgets there was a carrier, so its
    loss is never reported.
- Microsoft Fax in Windows 95, from one 86Box machine to another with the internal
  card: it finds Class 1 and all the speeds by itself, sends and answers. A page at
  each of 4800, 7200, 9600 and 12000, and seven pages at 14400, all without error
  correction: every bit of every page as sent. With error correction, a page
  at 14400, and with *Processor use: Low* a text file sent as a file.
- *Processor use: Low*, outside 86Box, between two Couriers and to v90modem: data
  both ways, `+++`, `ATI6`, `ATO` and data again, `ATH`, DTR, RTS, `AT&C0`, `ATQ1` and
  the other end hanging up. In 86Box, the call test with `--direct`.
- Calls between two machines on one computer: `run.py --machines`, with and without
  `--direct`. Outside 86Box, between two programs, also `+++` and `ATO`, delays of
  10 to 50 ms, a busy and an unknown number, one end killed or paused, and the
  network choice through the computer's own address. A Mac also called a
  Linux computer 20 ms away, with and without `direct`.
- SIP, all on one computer. Outside 86Box: v90modem as the server, with a password,
  at 53333/V.90 in mu-law and 54666/V.90 in A-law; two Couriers through a test
  exchange at 33600/V.34, with 35 ms of jitter, 0.2% of the packets or a quarter of
  the SIP messages lost, a change of address and an offer of T.38 during the call,
  cancelling, an unknown number, a wrong password and no server. Data was exact in
  each call. In 86Box: a call between two machines through that exchange.
- SIP through Asterisk 22.5: two Couriers at 33600/V.34 in mu-law and A-law, `+++`
  and `ATO`, a busy and an unknown number, hanging up, a wrong password, and 145 s
  with a session timer of 90 s. With 0.6 ms to it no packet was lost; over a VPN with
  24 ms and a few lost the data was still exact. In 86Box: a Mac called a Linux
  computer. v90modem answered at 50666/V.90. Not with a provider or an analogue
  adapter.
- A change of this computer's address before a SIP call, and a server that comes up
  a minute late, outside 86Box on Linux. Two modems with the same number calling each
  other between two programs, and a settings file that cannot be written at first.
- The settings windows, the lamps and the speaker, on Linux with X11 and PulseAudio.
- The modem, SIP and the link between machines built for Windows, outside 86Box and
  under Wine 10: linked calls, also with Linux at either end, with `direct` and with
  one end killed; SIP through Asterisk.
- 86Box for 64-bit Windows, as GitHub builds it, under Wine 10: the call test between
  two modems, between two machines, with `--direct`, `--outside incoming` and `busy`,
  the speaker, the settings windows and SIP through Asterisk. Wine 10 needs a stand-in for `mscms.dll`, as it
  lacks a function that Qt 6.12 calls. The build for Windows on ARM was not run.
- SIP calls from v90modem to the Courier through the exchange: 53333/V.90,
  33600/V.34 and 14400/V.32bis.
- V.34 to and from v90modem, outside 86Box: 33600 at the first try, in mu-law and
  A-law, and a connection at each of the other symbol rates, with exact data.
- Closing a modem in a call and opening it again, as a reset does, over SIP and
  between machines: the other end hangs up within 2 s, and the next call works.
- Each version of the firmware, 26 December 2026, on a Mac: `run.py --firmware`, between
  two external modems. Outside 86Box, each called itself and called and was called by
  403 at 33600/V.34 with exact data.
- The Courier HST of 1991 (`courier_hst`), 29 December 2026: `run.py --firmware hst`, with itself,
  both ways with a 403, in two machines, with `--direct`, and both ways with 86Box's modem. V.32bis
  and HST connect at 14400 with a 38400 port, 20,000 bytes each way exact. Its ROMs are
  `modem/courier/sup0305.bin`, `dsp0529_lo.bin` and `dsp0529_hi.bin`; `AT&W` goes to `courier_com1_hst.nvr`.
- HST and V.FC, 27 December 2026, with 86Box's `version/next` at 4a42524d4: `run.py --setup`,
  between two modems at 16800/HST and 28800/V.FC, in one machine and in two, with and
  without `--direct`, 6.5.4 calling the 25 MHz model, HST at 4800, and an HST modem falling
  back to V.32terbo. Outside 86Box, with exact data, each version of the firmware with itself,
  six mixed pairs, HST at each speed from 4800 and V.FC at each from 14400 to 26400.
  - *HST* needs `B1` at the answering end; the caller finds it by itself.
  - *V.FC* is only used if V.32 and V.34 are off at one end: `S27=4S34=135S54=192S56=96S58=33`, or
    `AT+SSF` in ID_SDL. With V.34 alone off the firmware takes V.32terbo.
  - *V.FC at 9600 and 12000, and HST with `&M0`, do not connect*, in 6.5.4 or 4.03. `B1&M0` gives
    2400 bps. This looks like the firmware's own rule; no real Courier was tried.
- Remote access and dial security, 27 December 2026: `tools/86box_call_smoke/session.py` types
  the scripts of `courieremulib/tests/sessions` at two modems in two machines. In 86Box:
  a login and a changed setting, a password asked for and sent by itself, wrong passwords, and
  dialling back to a stored and to a typed number. In the library all eleven scripts pass with
  4.03 on both models and with 7.6.7.
  - *Remote access* needs `AT%P1=word` and `S41` above 0 at the far end; `~~~~` with a pause
    around it starts it. `%P0` is a password to look only, but 6.5.4 lets it change registers.
  - *Dial security* is `S53=1`, or `S53=3` to ask callers for a password, with accounts as
    `AT%A0=word,Y,Y,N,5550101`: in use, dial back, may give a new number, number. It dials back a
    minute after hanging up, whatever `S7` is.
  - *The password sent by itself* needs the same account, `AT%V=PW1` and `S53=1` at the caller.
  - *6.5.4 cannot call a later version that has security on* unless its own `S53` is 1 or 3: it
    hangs up with `XID Timeout`, at V.34 or V.32. Without security, or the other way round, the
    same pairs connect. This looks like the firmware's own; no real Courier was tried.
- Self tests and reports, 27 December 2026: six more scripts, `selftest`, `loopback*` and
  `diagnostics`. All pass in 86Box with 4.03, and in the library with all ten versions.
  - *`AT&T0` after `&T8` stopped versions 7.1 to 7.6 for good.* Their code for it (`a5ce8` in 4.03)
    takes two words too many off the stack, and ends in the loop that flashes an error
    on the lamps. Nothing feeds the watchdog there, bit `40` of port 0, so the board should reset
    itself about 1.5 s later. That is now modelled. The firmware pulses it at least every
    0.4 s in all ten versions and on the 3453s, at rest and in calls. The real 7.4.16 board
    missed the first command after `&T0` and answered the next
    (`artifacts/io-port-loopback-01`), which fits; a reset was not seen directly.
    `ATZ`, or a time in `S18`, ends the test without this.
  - *`&T6` and `&T7`* are refused with `ERROR` above 2400 bps, by the firmware. `&T7` counts one
    error, after 4 s or 25 s alike.
  - *`+++` hangs up* unless `S14=0`; only 4.03 starts with that.
  - *A call given up just before V.34 training spoils the next one.* The next call never
    connects; the one after does. It takes a key, or DTR dropped, in the half second or so
    between the end of V.8 and the loading of the DSP's V.34 code. The code to load is named in
    RAM `d28h` (4.03), which giving up does not clear, so the idle loop (`892d5`) loads it
    100 ms after the DSP was given its normal code again. Nothing outside the 80186's RAM has a
    part in it. Seen in 4.03 and 7.4.16, and in calls from 7.1.4, 7.3.14 and 7.6.7 to 4.03.
    In 4.03 `ATZ` before dialling prevents it; `ATH` and `AT&F1` do not.
  - *V.32bis between two HSTs of 1991 can fail at 100 ms or more each way.* The caller looks for the
    answerer's phase reversal in windows of 20 ms and misses one in the first 1.5 ms of a window,
    7.5% of the time; both try again every 1.5 s. No failure was seen at 10 ms.
  - *The 3453s did not hear themselves* in `&T1` and `&T8`. Their firmware powers the line side of the
    Si3034 down for these, and then the chip sends SDI back on SDO, 0.9 dB down (its data sheet, 5.26).
    That is now modelled.
- Option switches, 27 December 2026: each input pin was pulled low in turn and the firmware's own
  report, `ATY15`, says which switch it is. On port 12h: 3 is bit `01`, 2 `02`, 5 `04`, 4 `08`,
  7 `10`, 9 `20`, 8 `40`, 10 `80`; 6 is port 14h bit `04` and 1 is P2.6. The external modem has
  7 and 10 the other way round. The same in all versions tried; 6.5.4 names 7 and 10 wrongly in
  the report on the internal board. This was wrong and is put right:
  - 8, which makes the modem obey `AT` commands, was taken for DTR. So a modem with DTR overridden
    by switch 1 still took no commands without it.
  - 7 and 10 did each other's work on the external modem.
  - 6, 8 and 9 could not be set. 86Box now has them.
  - *Switch 5 does nothing if 7 is on, on the internal board*: the firmware's own rule (`807bf`).
  - The 3453s have 8 and 9 on the same pins. Their switch 7 has not been found.
  Tested by `courier_test` for each switch on both boards, and by calls in the scripts `switches`,
  also in 86Box with 6.5.4 and 4.03 on both models, and `dtr`.
- Leased line, 27 December 2026, in the library only: 86Box has no such line. Set up as chapter 16 of
  the manual says (`leased`), 4.03 on both models, 6.5.4, 7.4.16 and 7.6.7 go off hook when switched
  on, connect at V.34 in about 9 s, and after a dead line hang up and connect again by themselves,
  about 26 s after they hung up. *Option switch 5 has to make one end the caller*: `S0=0` stored with
  `&W` is 1 again after a power cycle, as on the real pair, and then both ends answer.
- Caller ID, 27 December 2026. The firmware listens between the rings without switching anything,
  so the line now reaches the AC01 on hook too. The 3453s set the Si3034's bit for that (register 5,
  bit 3). 86Box's exchange sends date, time and number after the first ring, by GR-30.
  - 6.5.4 to 7.3.14 and both 3453s show it as the manual does, with `#CID=1`, `2` and `4` and in
    `ATI15`, down to 36 dB below the usual level. 7.4.16 and 7.6.7 have no `#CID`. 4.03 is ID_SDL,
    which takes `#CID=1` but shows nothing; it has the Russian system instead.
  - *Russian Caller ID* (`russian-id`): with `S0=2` and `+S64=1` 4.03 on both
    models answers, asks with 500 Hz, shows `CallerID: 5550101:1` before `CONNECT`, and then connects.
    The digit after the colon is the subscriber's category. Eleven numbers came through exactly.
    Of two digits alike, the firmware wants the second *as one reads the number* sent as "repeat"
    (1300+1700 Hz), although the number is sent backwards. No recording of a real exchange was
    at hand to compare with. `+S62`, the number of requests, is 5 as delivered; 0 turns it off.
    86Box has it as *Caller ID: Russian*, by the called modem's settings: two modems in one machine,
    with and without *Low* processor use, two machines, and SIP. Numbers become seven digits, short
    ones with twos in front, and the category is always 1. Without a number `ATI15` says `Unknown`.
  - In 86Box with 6.5.4: two modems in one machine, two machines, and calls over SIP with a
    number, a withheld one (`PRIVATE`) and a name for a number (`OUT OF AREA`).
  - `S0` has to be 0 or at least 2: at 1 the modem answers before the number comes.
- One call after another (`again` in the library's sessions): three, dialled from either end and
  ended by DTR at each end and by `ATH`, with commands taken in between. All boards pass, 4.03 to
  7.6.7 and both 3453s. The 3453C (2.3.33) used to take no commands after its first call, and kept
  loading its signal processor. The model started that processor as soon as its reset pin rose,
  but it takes 17 cycles more (SPRU056D 4.9). The 80186 pulses NMI about 30 cycles after the pin.
  The handler of the last program ends in `rete`, which without saved registers clears ARP, and
  that has to be before the mask ROM's loader sets it (`0f54`). After it, the loader wrote the
  program through AR0, from address 0 up and over PMST. The B/C did this as well, and got away.
- All of the library's scripts on both 3453s, 27 December 2026. They run in the test suite there too, 27
  tests for the C and 26 for the B/C. What was wrong:
  - *The factory options.* The settings begin with a byte that says which of the next four are given:
    features, country, and two more. We gave the first only. The 3453C that was read has `c0 08 1f 07 1e`.
    Without bit 2 of the last (RAM `0a33`), which the C's firmware tests in some hundred places, it
    refuses `%P` (remote access) and `ATY15`, and it saves `S42` and `S43` as 0. Now `c2 00 1f 07 1e`,
    which leaves the country out.
  - The 3453s have 80 accounts, so `ATI10` stops at each page for a key.
  - *Not solved: a leased line with a B/C (2.2.09) at either end.* Two Cs pass `leased` at the first try.
    Two B/Cs always fail their first training after V.34's phase 2: the answerer, which has to
    send first in phase 3, stays silent, and the caller starts by itself 0.3 s later. In 60 s a later
    try got through in 0 of 6 runs with no delay on the wires, and in 3 of 6 with 5 ms and with 30 ms.
    A B/C and a C did not connect in 60 s in any of 6. The level is not it (half of it, or `S39=10` or
    `13`, only got a later try through), nor are x2, V.90 and V.92 (`S58=97` still fails the first).
    Dialled calls between the same two always work.
  - *V.34 calls from a 3453C to v90modem* failed at most line delays, at 9600 to 33600: no error control and
    damaged data. V.34 has a modem send ones for a whole data frame before its data (B1, 10.1.3.1). The
    3453's DSP sends 69, and then its transmit ring, which the 80186 may not have filled yet: whether
    those are ones too depends on when the far end's signal arrives. v90modem calibrated itself on that
    frame and lost the signal. It now places the rest on the constellation's grid. The fix is in
    v90modem (`abe83a0c`) and in the V.92 copy of 86Box, not pushed. The 403 sends all of B1. No real 3453
    was asked. `pcm_call.cpp`, with the line's delay changed from 240 to 1200 samples, shows it.
- USRobotics' own updates, 27 December 2026. The 20 and 25 MHz models now have the Intel 28F400 they
  are built with, and the modem rewrites it. 86Box keeps the result in the machine's `nvr` folder as
  `courier_com1_courier403.bin` and the like, one for each modem and firmware choice, and leaves the
  ROM files alone. Delete it to go back.
  - DOS, 57600 bit/s, external modem: `SDL0430.EXE` took 6.5.4 to 7.4.16 (V.90) and 4.03 to 7.4.16,
    the April 1996 `SDL.EXE` took 4.03 to 6.5.0, and `SDL0430N.EXE` did the 25 MHz model. What the
    first left is USRobotics' `.XMD`, but for the loader's checksum words and byte `7fffd`. `ATI7`
    says so from DOS after 86Box is started again.
  - The 20 MHz loader refuses a 25 MHz modem, in its own words.
  - An update cut off six tenths of the way leaves `MODEM FIRMWARE IS CORRUPTED`, and
    `SDL0430.EXE` puts that right.
  - `AT~X!` and XMODEM: `courier_update`, eight updates among six ROMs. Going from 7.4.16 to
    7.6.7 leaves exactly the 7.6.7 dump. The international `SV_49.XMD` is refused by our modem,
    whose country is US/Canada.
  - *The external modem's board number was 7 and is now 13.* The firmware calls both external, but
    every update file is for 2, 9, 12 and 13 only.
  - A real modem usually wants a power cycle after an update; this one does not. Straight after
    `AT~X!`, with and without one, 6.5.4 to 7.4.16 and 4.03 to 6.5.4 both connect at 33600 with data
    both ways (in the library). In 86Box a hard reset is the power cycle: right after the loader
    reports success it keeps the new firmware, and in the middle of an update the old.
  - The firmware takes no command in the first 10 ms or so after DTR goes on.
  - Not tried: the internal modem, `FREELSD.EXE`, and Windows with USRobotics' `.INF` files.
- What the modem was sold with, 27 December 2026: `FEATURES` of `courier_settings_set()`, and the *Features*
  page of 86Box's settings window (not pushed). Only what changes a call or a command is there. Each
  was tried on and off with 6.5.4, 7.1.4, 7.3.14, 4.03 and both 3453s, except as noted:
  - *Fax* is bit 0 of record 3 of `ATY14`, not bit 1 of record 2, which does nothing. Without it
    `AT+FCLASS=?` says 0 alone, in every version from 6.5.4, and `ATI7` has no fax options.
  - *V.32terbo*, record 2, 4: 21600 becomes 14400 (6.5.4, 7.3.14, 4.03). The 3453s stay at 21600.
  - *x2 and V.90*, record 2, 16: 33600/V.34 without it. 7.4.16, 7.6.7 and 4.03 have both always.
    A 3453 without it has no V.92 either, though `ATI7` still names it.
  - Not offered: *V.34 and V.FC*, 8, only leaves them out of `ATI7`, and calls still use V.34
    (`S56` turns it off); *HST*, 1, does nothing seen.
  - In 86Box, `run.py --settings FILE`: 7.3.14 50666/V90 and 33600/V34, 3453C 37333/V92 and 33600/V34.
- Countries, 27 December 2026: `COUNTRY` of `courier_settings_set()` is record 1 of `ATY14` (`0xCB` in
  the EEPROM, byte 1 in a 3453), and `courier_rom_country()` has the names from the firmware's own table.
  - 4.03 and 7.4.16 have 25, 7.6.7 one more (Malaysia), both 3453s 28 in another order: the UK is
    4 there and 1 here. 6.5.4 to 7.3.14 have a table of 18, but set for any but US/Canada they answer
    `OK` to all that begins with AT and obey none of it. 86Box offers only the countries of the
    chosen firmware, and puts one that it lacks back to US/Canada.
  - The list has to come from the firmware the modem runs, which after an update is the copy in `nvr`, not
    the ROM file. 86Box as merged reads the ROM file: 6.5.4 updated to 7.4.16 is offered no country, and
    4.03 taken back to 6.5.4 is offered 25 that it does not obey. Its fallback to US/Canada also leaves
    the other country's `S39` and dialling times. Both are fixed in a later change (`run.py --flash`).
    The fallback is not saved, so the country is there again with firmware that has it.
  - It takes effect at power on. `ATI7` names it. `AT&F1` loads its defaults: pulse ratio, guard tone, S registers.
    Some also change what is allowed. `ATH1` in Germany, France and Austria: `OFF HOOK RESTRICTED`
    on 4.03. The 3453s say `OK` but stay on hook, in the UK, Italy, CTR21 and Turkey too. `NUMBER BLACKLISTED` in Sweden and
    the Netherlands on 4.03 after a busy number, and `WAITING` before the next call in others.
  - The line has the dial, busy and ringing tones and the bell of the modem's country, from the
    ITU's list of 2010 (`telephone.hpp`). In every country of 4.03 and the 3453C the modem dials, sees
    ringing and hears its bell, and says `BUSY` but for one: 4.03 as Singapore does not know that
    country's busy tone of 750 ms, and as US/Canada neither. Set as Italy both say `NO DIAL
    TONE` on an American line, and dial on an Italian one.
  - 4.03 names itself *Russia (ex. US/Canada)*. Set as US/Canada and seven others it dials, hears
    `BUSY` and `RINGING` and its bell on a Russian line, which is what 86Box gives it with
    *Caller ID: Russian*.
  - The country alone leaves the American S registers stored. Germany, 4.03, then says `NO DIAL TONE`: it
    needs `S6=3`, not 2. `courier_settings_set_country()` therefore also stores `S6`, `S7`, `S8` and `S11`
    from the table, checked against what `AT&F1&W` stores for each country of six versions. All 25
    countries of 4.03 then dial and connect to an American one without `AT&F1`.
  - *4.03 as New Zealand often says `BUSY` to another 4.03* that answers: the second asks for the caller's
    number with 500 Hz, the Russian way, and the first takes that for busy. With those requests taken
    out, or 6.5.4, 7.3.14, 7.4.16 or 7.6.7 at either end, it connects. With `+S62=0` at the called one
    it connected in the three cases that said `BUSY` without. The UK, with the same ringing, is not affected.
  - *The level has to go with the country too.* Byte 48 of the table makes the signal louder by that many dB,
    7 for most countries of a 3453 and up to 15 on 4.03, and `S39`, byte 49, takes it back. With the
    American `S39=0` a 3453C set to any country with such a boost did not connect when it answered.
    With its own `S39` all 28 answer at 33600, and all 25 of 4.03. The function stores it as well;
    where the table has 0 it is the factory's, 8 on the older boards, as `S39=0` is too loud there.
  - That found a fault in the library: as the UK the hook relay's latch reads `FFh`, which was taken
    for one not written yet, so the modem never was off hook.
  - In 86Box, `run.py --settings FILE`: 4.03 as Italy and the UK, the 3453C as Italy, and 7.3.14 with
    the UK in its settings all connect to a modem of the US/Canada.
- The x2 upgrade, 27 December 2026: `tools/86box_call_smoke/x2_upgrade.cpp`, in the library, not in
  86Box. In 1997 x2 was an extra: load the code, call USRobotics, `AT&F1S0=0&W`, power off and on.
  D-Modem (`eceac3b`) does the host's part with `AT+X2UP=2`. A modem with its feature record at 15:
  - 7.1.4, 7.2.1 and 7.3.14 called it at 33600/V.34, and it set the record to 31. `ATI7` shows x2
    only after a power cycle, on 7.3.14 with V.90. x2 calls to v90modem then connect at 52000, 50666
    and 46666, and V.90 on 7.3.14 at 52000; before the upgrade all of these were 33600/V.34.
  - After 7.1.4 it needs `ATS30=1`. 7.3.14 without it: `REFUSED`, and still no x2.
  - 7.4.16 and 4.03 have x2 whatever the record says; the upgrade only changes the record.
  - The firmware writes the record without the checksum at the end of the settings, which `&W` puts
    right. x2 was on after the power cycle without that too.
  - *D-Modem loses many calls from a Courier with x2 on:* 4.03, 7.3.14. The Courier's carrier stops
    so near the end of V.8's CJ that the last bit of its third zero octet is lost, and D-Modem goes
    on with its JM until the time is up. Taking CJ one bit sooner (`v8_rx_bit()`, `v8_bits == 8`)
    in a copy of D-Modem let all twelve calls tried connect: V.34 33600, V.90 45333-50666, x2 49333.
    D-Modem itself is not changed. No real Courier was asked.
  - *Not solved:* 7.1.4 and 7.2.1 with x2 on do not connect to D-Modem at x2. The CJ is good; it
    loses the signal in x2's training. They do connect to v90modem.
- V.90 and x2 with each version, 26 December 2026: `tools/86box_call_smoke/pcm_call.cpp`,
  which has the line of 86Box's board code between courieremulib and 86Box's v90modem.
  Each kind of call was made four times with 10,000 bytes each way, exact in all,
  and once more with 150,000 bytes for those at 56K and for 6.5.4 with x2:

  | Version | V.90, from the Courier | V.90, to it | x2, from the Courier |
  |---|---|---|---|
  | 403 | 53333 | 53333 | 52000 |
  | 7.6.7 | 53333 | 53333 | 50666-52000 |
  | 7.4.16 | 46666-50666 | 44000-54666 | 46666 |
  | 7.3.14 | 44000-52000 | 44000-54666 | 46666 |
  | 7.2.1, 7.2.0 | 33600/V.34 | 33600/V.34 | 50666, see below |
  | 7.1.4 | 33600/V.34 | 33600/V.34 | 52000 |
  | 6.5.4 | 33600/V.34 | 33600/V.34 | 33600/V.34 |

  - 6.5.4 has no x2. v90modem set to x2 used to end the call; since 26 December
    2026 it falls back to V.34, which takes 8 s longer than when set to V.90 or V.34.
  - *7.2.0 and 7.2.1 could lose a long x2 call,* from a fault in v90modem, put right on
    26 December 2026. After each change of rate they asked for a full retrain, which
    stops the data for some 10 s, and v90modem gives up at the third
    (`ME_X2_SERVER_MAX_RETRAINS`). With 150,000 bytes, two starts in four ended so, at
    46 and 82 KB, and the others had one retrain.
    - v90modem's rate record is 85 bits and then zeros to the end of a frame of B+MD
      bits. In a change of rate B is 19 and MD is what the Courier asked for: 5 from
      the other versions, so 96 bits, but 3 from these two, so 88. v90modem always
      sent 96.
    - The Courier (7.2.1, DSP `eae4`-`eb0a`) works out the zeros to skip, 3 here, and
      then takes a frame of ones as the order to change. It finds 8 more zeros, goes
      back to looking for a record (`a4b7`), which does not know that order, and stays
      at the old rate while v90modem sends at the new one. Some 2 s later it retrains.
    - `x2_record_length()` now gives the length, 85 rounded up to a multiple of B+MD.
      Both versions then passed all four starts with no retrain, going up to 53333, and
      the other x2 versions two each, as before. Emulated only, not tried on hardware.
- A signal processor ROM of random bytes, which could end 86Box until 26 December 2026,
  leaves a modem that answers commands and has no dial tone.
- Random and malformed SIP, RTP and machine-link messages, 6 million rounds under
  the address and undefined-behaviour sanitizers, and SIP calls under the thread
  sanitizer: nothing found.
- `tools/86box_isa_smoke/run.py`: an 8088 guest isolates the internal card, runs `AT`,
  `ATI3`, `ATI4` and `ATI7` on it across a move from COM3 to COM4, and does it again
  after a hard reset. Use `--serial-board` on `courier-modem-v7`. Builds with
  a separate internal modem can use `--beside` to add an external Courier too.
- On Windows 11, 27 December 2026, a build with Qt 6 and AUTOMATION=ON: the internal card
  alone and with `--beside`; `services.py` with PPP (no login, CHAP, MS-CHAPv2 and a wrong
  password), SLIP, CSLIP, Telnet both ways and `tcp-close`; and `sip_pause.py` with a
  machine paused for 20 s and with `--slow`. All passed. The guest's COM2 is a named pipe there.
- `HOW=escape zsh tools/86box_board_stress/run.sh` uses two 403 modems to check
  literal plus signs and a guarded escape. The caller must get `OK` and the
  peer must get exactly three plus signs.
- `tools/86box_board_stress/run.sh`, 27 December 2026: the modem's thread, exchange and
  SIP line without 86Box, under the thread, address and undefined-behaviour sanitizers,
  with a machine that stalls, calls cut off at any moment and malformed network input.
- `tools/86box_call_smoke/services.py CASE`, 26 December 2026: PPP without a login
  and with PAP, CHAP and MS-CHAPv2, SLIP and CSLIP with and without one, wrong
  passwords, and Telnet and plain TCP calls both ways. The script is the guest's
  end of PPP, SLIP and TCP. All pass, after these faults in 86Box's shared modem
  code were put right:
  - When the far end closed the connection, the call ended at once and what the
    guest had not received was lost, all of 21,000 bytes in the test. Now it ends
    when that has crossed the line, or after 10 s in which the guest takes nothing.
  - CSLIP, and PPP with header compression, sent the padding of short Ethernet
    frames as if it were data, so every bare TCP acknowledgement was spoilt.
  - *Telnet protocol* did not double a 255 from the guest, which the server then
    took for a command, and showed the guest the servers' option messages.
  - A SLIP frame of more than 64 KB stopped all later ones. Read, not tested.
- Windows 95 finds the internal card as "Courier V.Everything INT PnP (V.90&x2)",
  sets it up and dials with it.

Run by CourierEmu:

- `tools/86box_serial_smoke/run_pnp.py`: a guest reads the firmware's 61-byte
  serial PnP identifier by sequencing DTR and RTS on COM1. No AT command is sent.
  The probe checks the external connection and accepts the recorded identifiers
  for IDSDL302 (`USR0100`) and 403 (`USR0054`).
- Windows 95 OSR2.5 found the card by itself, installed its own *Standard Modem*
  driver on COM3 and listed it as `ISAPNP\USR0101`; Phone Dialer then dialled
  into `--exchange` and the call was heard through 86Box. In Modems > More Info
  some replies are shown against the wrong command.

With the 6.0 patches only: Windows 95 matched the card to *Courier V.Everything
INT PnP* from the vendor's MDMIDSDL.INF, and a call between two 403 modems over
the external cable carried PPP at 33600/V.34/LAPM.

Not checked: Windows or Linux hosts (the modem's sources compile for Windows),
and Windows 3.1.

Notes for Windows 95: its DOS boxes do not map COM3, and its detector picks
*Standard Modem* over an installed USR INF, so choose the model by hand. Work on
a copy of the disk.
