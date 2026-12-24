# The Courier in 86Box

CourierEmu runs the modem; 86Box supplies the PC, and a UART or a Plug and Play
card to reach the modem through. No AT parser or synthetic modem sits between
them. The 86Box side is written for 7.0 and is in the `courier-modem-v7` branch
of the 86Box fork, not in this repository. (`tools/86box_serial_smoke/86box-v6/`
has the earlier patches for 6.0; they have no lamps, sound or reconnection.)

The comparison with upstream v90modem/MC'97 and the proposed selectable
telephone connections is in [86box-line-backends.md](86box-line-backends.md).

## Using it

Start the modem on the port 86Box looks for:

```sh
./courier run courier-board.rom --serial-socket 127.0.0.1:3368 \
    --nvram-fixture idsdl403 --board-id 2 --dip-preset default \
    --dsp-batch 1024 --exchange
```

`--board-id 2` is an internal modem and `7` an external one. `--exchange` is a
line with dial tone and a modelled far end; use the SIP options instead for a
real call. Then in 86Box, under Settings > Ports > Serial ports, choose one of:

- **External**: *USRobotics Courier (CourierEmu)* on a COM port.
- **Internal**: *USRobotics Courier V.Everything Internal (CourierEmu)* as the
  serial card. The guest assigns its COM port. A machine without serial ports on
  its mainboard then has no others, as there is one serial card.

Either order of starting works, and so does restarting or resetting either side.
The modem keeps running when the PC goes: it sees DTR drop. It needs several
seconds to boot, and ignores what is typed before that.

**Lamps** are in the status bar. AA, CD, OH, MR, CS, SYN and ARQ are the
firmware's latches; TR, RS, RD and SD are the cable. HS is missing because the
output that drives it is not known.

**Sound** is a device of its own under Tools > Sound > Sound gain. It is the signal at
the codec's analogue input, which has both directions of the line in it, and it
follows the firmware: `ATM` opens and closes the gate, and on an internal board
`ATL` sets the level. The size of the `ATL` steps is assumed. An emulator that
cannot keep up leaves gaps in it; `--dsp-batch 1024` is what kept a dial at real
time on an M4.

## The cable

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

With 86Box 7.0 (25 December 2026), Mac only:

- `tools/86box_isa_smoke/run.py`: an 8088 guest isolates the card, runs `AT`,
  `ATI3`, `ATI4` and `ATI7` on it across a move from COM3 to COM4, with the modem
  started after the PC, and does it again after a hard reset.
- `tools/86box_serial_smoke/run_pnp.py`: a guest reads the firmware's 61-byte
  serial PnP identifier by sequencing DTR and RTS on COM1. No AT command is sent.
- Windows 95 OSR2.5 found the card by itself, installed its own *Standard Modem*
  driver on COM3 and listed it as `ISAPNP\USR0101`; Phone Dialer then dialled
  into `--exchange` and the call was heard through 86Box. In Modems > More Info
  some replies are shown against the wrong command.

With the 6.0 patches only: Windows 95 matched the card to *Courier V.Everything
INT PnP* from the vendor's MDMIDSDL.INF, and a call between two 403 modems over
the external cable carried PPP at 33600/V.34/LAPM.

Not checked: Windows or Linux hosts, a data call through the internal card, and
Windows 3.1.

Notes for Windows 95: its DOS boxes do not map COM3, and its detector picks
*Standard Modem* over an installed USR INF, so choose the model by hand. Work on
a copy of the disk.
