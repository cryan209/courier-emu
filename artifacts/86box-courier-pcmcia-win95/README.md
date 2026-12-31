# Courier V.Everything PCMCIA in Windows 95

## Original hardware identity

This was a USRobotics model, not a name made up for 86Box. The archived
`sdl0716.exe` supplies the [firmware's own identification](firmware-profile.txt):
`ATI0` returns `3367`, and `ATI7` describes a US/Canada PCMCIA model with
supervisor 7.1.6 (May 14, 1996) and DSP 1.4.2 (April 29, 1996).
`3367` is an AT identifier; a physical label or retail part number has
not been verified.

The extracted ROM contains a complete CIS at `0x7d849..0x7d919` inclusive.
Its product strings are `USRobotics`, `PCMCIA V.Everything`, and `V7.1`.
The unmodified chain produces `PCMCIA\USRobotics-PCMCIA_V.Everything-3D75`,
matching `%Modem38%` in the original `MDMUSRCR.INF` from `22597sdl.exe`.
The corrected emulator serves this chain directly, with COR, CCSR and PRR
at `1E6h`, `1E8h` and `1EAh`. The advertised indices are 1 → `3F8h`,
2 → `3E8h`, 3 → `2F8h`, and 4 → `2E8h`. The 86Box `pcmcia_cis_tests`
binary can take the extracted SDL0716 ROM as its optional argument and
check this identity. The initial Windows tests used a synthesized CIS that
matched the same INF entry. With the original CIS, all six boot-floppy
V.34/HST pairings passed again, as did a fresh
[two-call Windows PPP run](ppp-original-cis.png) using the installed driver
([carrier](ppp-original-cis-carriers.txt), [HTTP](ppp-original-cis-http.txt)).

## Driver setup and AT probe

The 86Box `courier-pcmcia` worktree was tested with an IBM 325AX, Cirrus PD6722,
and one `courier_pcmcia` card in socket A. Windows 95 already had PC Card
support enabled. COM1 and COM2 were in use, so Windows allocated COM3 at
`3E8h`, IRQ 10, and saw a 16550-compatible UART.

1. Boot Windows without a floppy in A:. Insert a disk with the original
   `MDMUSRCR.INF` from `docs/usrdl/22597sdl.exe` when the driver wizard opens.
   The wizard [matches](driver-match.png) **Courier V.Everything PCMCIA**.
2. `control modem.cpl` → Diagnostics lists that modem on COM3. Windows'
   built-in **More Info** [failed to get a response](more-info-failed.png).
3. The [Win32 probe](serial-probe.png) explicitly opened COM3 at **115200 8N1**
   and got `OK` for `ATV1Q0` and `USRobotics Courier V.Everything PCMCIA` for
   `ATI3`. The same probe got no replies at 57600, 38400, 19200, 9600,
   or 2400 baud on the tested setup. That establishes driver/card resource
   assignment and Win32 serial I/O, not a Windows dial-up connection or the
   cause of the built-in probe failure.

To reproduce the Win32 serial check, use a terminal on COM3 at 115200 8N1, or
build `pcprobe.c` with the following command (from this directory) and run the
result inside the guest. This links only Win95-era system imports, not a
modern C runtime. If Windows assigns another port, change `COM3` in the probe.

```sh
i686-w64-mingw32-gcc -Os -fno-stack-protector -fno-builtin -nostdlib \
  -Wl,--entry,_start,--subsystem,windows:4.0,--major-os-version,4,--minor-os-version,0 \
  pcprobe.c -o PCPROBE.EXE -lkernel32 -luser32
```

## Data call using Windows serial I/O

With a Courier 4.03 on COM1 and the PC Card on COM3 in the same VM, `pccall.c`
uses Win32 serial I/O to set up both modems, dial, require the requested
carrier from both ends, and compare 2,000 binary bytes in each direction.
It passed at **33,600 bps V.34/LAPM/V.42bis** with the
[card dialing](v34-card-to-desktop.png) and with the
[desktop dialing](v34-desktop-to-card.png). Both passed at
**16,800 bps HST** too: [card dialing](hst-card-to-desktop.png) and
[desktop dialing](hst-desktop-to-card.png).
This uses Windows' actual COM ports but not Dial-Up Networking, TAPI, or PPP.

Configure the 86Box VM (merge these settings into existing sections):

```ini
[Ports (COM & LPT)]
serial1_device = courier

[USRobotics Courier V.Everything #1]
firmware = v403
number = 5550101

[PCMCIA]
controller = pcic_pd6722
socket_a = courier_pcmcia

[USRobotics Courier V.Everything PCMCIA #1]
firmware = sdl0716
number = 5550103
```

Keep COM1 and COM2 enabled so the PC Card can take COM3, or change the port
names in `pccall.c` to match the guest's assignment. Use the same build
command as for `pcprobe.c`, replacing its source and output with `pccall.c`
and `PCCALL.EXE`. The card dials by default; add `-DREVERSE=1` for the desktop
caller or `-DHST=1` to require 16,800 bps HST instead of V.34.

## Dial-Up Networking and PPP

A separate Windows 95 run used the stock PC Card modem entry with `RasDialA`,
then Winsock over PPP, with no emulated network card. The 86Box software
answerer reported **33,600 bps V.34 in both directions**. The initial
[download test](ppp-download.png) checked all 32,768 bytes against the host
pattern, required a clean HTTP close, and hung up. The
[two-call test](ppp-transfer-redial.png) then passed both transfers, hangups,
and redial. See the [carrier log](ppp-carriers.txt) and
[server-side upload checks](ppp-http.txt).

To run the two-call upload/download test, enable Dial-Up Networking and TCP/IP
for the Dial-Up Adapter in the guest. Add these settings under the existing
`[USRobotics Courier V.Everything PCMCIA #1]` section. This is an isolated test
line and these are test credentials:

```ini
line = 2
internet_number = 5551234
modem_standard = 6
username = ppp
password = ppp
```

Run `python3 ppp_server.py` on the host; it listens only on loopback port
8080. Build the guest app with the same compiler options as above, using
`pcppp.c`, output `PCPPP.EXE`, and add `-lwsock32`. Run it in the guest. It
creates a DUN entry named `Courier PC Card Lab`, dials the local PPP peer,
and reaches the host server at `10.0.2.2:8080`. Each call uploads 16,384
bytes that the server checks and downloads 32,768 bytes that the guest
checks. It waits for RAS to release the first call before redialing.

The separate [boot-floppy test](../../firmware/README.md#running-early-v34-and-x2-couriers)
verifies bidirectional data under V.34 and HST without Windows.
