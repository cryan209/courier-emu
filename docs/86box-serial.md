# 86Box serial integration (initial command-mode test)

86Box 6.0 on macOS/Linux can connect its Named Pipe (COM) device directly
to a character device, including CourierEmu's existing raw slave PTY. No
DSP changes or replacement AT-command parser are necessary.

1. Run `./courier run /path/to/your/firmware.xmf --serial-pty --dte-framing 8N1`.
2. In 86Box, enable a COM port and select **Named Pipe**, Auto mode; use the
   printed `/dev/ttys...` (macOS) or `/dev/pts/...` (Linux) as the pipe path.
3. Open the guest's terminal at 9600 8N1 with hardware flow control disabled
   for this first experiment. Try `AT`, `ATI3`, `ATI4`, and `ATI7`.
4. Stop the guest before stopping CourierEmu.

See [86Box ports documentation](https://86box.readthedocs.io/en/v6.0/settings/ports.html).

## Reproducible initial smoke test

The source-only test harness builds a 360 KiB floppy containing a tiny 8088
boot sector. This boots an isolated IBM XT in official 86Box 6.0 and programs
the actual virtual COM1 UART at 9600 8N1. It polls the UART LSR and only issues
the next AT command after seeing the complete CR/LF-delimited OK line.
The host records the actual bytes in both directions via a raw PTY relay.
It does not inject AT commands itself. The VM has no network or hard disk.

Prerequisites: 86Box 6.0 executable and matching BIOS ROMs supplied by the
user, a working CourierEmu checkout and its firmware, clang with i386 target,
and llvm-objcopy.

```sh
python3 tools/86box_serial_smoke/run.py \
  --box /path/to/86Box.app/Contents/MacOS/86Box \
  --roms /path/to/86box/roms \
  --firmware /path/to/main211.xmf \
  --objcopy /opt/homebrew/opt/llvm/bin/llvm-objcopy
```

The test writes a new temporary VM and evidence directory, leaving existing
VMs and firmware files alone. Neither firmware nor BIOS images are included.

## What is and isn't proven

On Dec 23 2026, an official 86Box v6.0 build 9001 on Apple M4 booted an IBM
XT and completed six commands (AT, ATI3, ATI4, ATI7, ATS0?, AT). A stricter
retest recorded 27 guest bytes, 1615 modem reply bytes, six complete OK lines,
zero Courier console drops, and no pending output. ATI4 confirmed
PARITY=N and WORDLEN=8; ATI7 reported the firmware's actual configuration.
The byte relay proves command-mode communication, not a telephone call.

Named Pipe/PTYS do not faithfully convey DTR, RTS, CTS, DCD, DSR, or RI.
Full Windows dial-up networking will require these signals and virtual
UART pacing/backpressure to be tested end-to-end. For DOS, start with a
real communications program (e.g. Kermit) using this path, then attach the
existing Courier line backend to a software answerer. For Windows 3.1/95,
use a proper character-device integration with modem-control callbacks;
prove DTR hangup, carrier drop/ring, and data-mode hardware flow control,
then PPP and byte-exact transfers. Do not substitute synthesized result
codes for firmware responses.

No native 86Box modem integration, DSP call, Windows installation, or
live dial-up networking has been claimed by the smoke test.

## Native internal ISA PnP option

Two separate device identities should not be conflated:

- An external modem on an existing COM port can respond to serial modem
  detection and serial PnP enumeration. See `courier_emu/uart.py`: the
  firmware's DTR/CTS enumeration sequence is known, but the current host
  serial adapter does not model those transitions faithfully.
- An internal modem card owns a PnP logical serial device and ISA I/O/IRQ
  resources. The recovered I-Modem resource table in
  [imodem-at-interface.md#the-irq5-device-is-the-isa-plug-and-play-responder](imodem-at-interface.md#the-irq5-device-is-the-isa-plug-and-play-responder)
  identifies USR009E, compatible PNPC10F, name USRobotics Courier I-Modem INT.
  Preferred resources are COM2 02F8h/IRQ3, then COM1 03F8h/IRQ4,
  COM3 03E8h/IRQ4 or COM4 02E8h/IRQ3; additional alternatives allow IRQ5/7.
  Do not reuse this exact ID for other Courier variants.
- The physical 2805 analog Courier uses TI TL16PNP550A (ISA 16550) per
  [asic-pinout.md](asic-pinout.md#what-replaces-the-eia-section). Its host
  UART pins are documented; its exact card ID and resource descriptors
  should come from its own EEPROM or Windows INF, not from the I-Modem.

86Box 6.0 has existing character-device interfaces (`src/char/char.c`,
`src/include/86box/char.h`), virtual UART (`src/device/serial.c`), and ISA
PnP infrastructure (`src/device/isapnp.c`, `src/include/86box/isapnp.h`).
Build on those rather than add a second UART implementation. A Courier
character-device adapter must bridge both data and modem-control signals
from the virtual UART to the existing Courier firmware worker. For the
internal variant, create an ISA PnP logical device that activates and
remaps its UART according to resource selection. Do not attach it to an
ordinary COM port that also occupies those resources.

Acceptance: DOS terminal in a stock OS, Win3.1 terminal/communications
application, Win95 serial modem detection; then Win95 Device Manager PnP
enumeration, actual INF matching, resource reassignment, and full dial,
carrier, PPP, flow-control and hangup tests. Test both directions and
multiple redials without reboot.

## Windows 95 follow-up

The existing Windows 95 VM's installed Microsoft Courier INF (`MDMUSRCR.INF`)
includes stock discovery IDs for Courier V.Everything, including
`UNIMODEM1252C879`, `UNIMODEMA388E589` and `UNIMODEMB8355EDC`. These
are installed INF entries, **not** identities observed from the emulator
by Windows. The Microsoft Windows 95 Reviewer's Guide, chapter 12,
describes the legacy query-and-match approach separately from serial
Plug and Play enumeration.

The next fixture is `tools/86box_serial_smoke/win95probe.c`, a native
32-bit Windows serial test. It uses only KERNEL32 APIs, declares a PE 4.0
Windows subsystem, configures COM1 at 9600 8N1, logs the actual
GetVersion and modem status, then waits for complete AT result lines.
Build with the i686 MinGW cross-compiler:

```sh
i686-w64-mingw32-gcc -Os -fno-builtin -fno-stack-protector -nostdlib \
  -Wl,--entry,_start@0,--subsystem,windows:4.0,--major-os-version,4,--minor-os-version,0 \
  -o COURIER.EXE tools/86box_serial_smoke/win95probe.c -lkernel32
```

Run it **inside a disposable copy** of a Windows 95 guest with CourierEmu
attached to COM1. The program creates C:\COURIER.LOG. The user can run it
from the Windows desktop or startup; it must not be mistaken for the
Unimodem detector itself. Test actual Control Panel modem discovery after
the Win32 serial path is confirmed. Do not change an original VM or
redistribute Windows disk/INF files.

Dec 23: the existing 486/8 MB VM's cloned disk reached MS-DOS boot, sent
`AT\r\n` from AUTOEXEC through the virtual COM1 and received the genuine
firmware's `AT\r\r\nOK\r\n\n` reply. No native Win32 result or modem
wizard detection had been verified at the time of this entry.

### December 24: actual Windows 95 setup wizard

The Chaintech 325AX guest clamps a 32 MiB request to 16 MiB. Its AMI BIOS
stopped at a CMOS memory-size mismatch; opening standard setup and saving
the detected values allowed the copied disk to boot. DOS MEM reported
640 KiB conventional and 14,336 KiB extended memory. The original VM
was not modified.

In normal Windows 95, the actual Modems control panel's automatic detector
sent ATE0Q0V1 and ATI0 through ATI10 over COM1. The firmware returned ATI0
3368, ATI1 CE8E, the Courier V.Everything EXT ATI3 identification,
ATI4 settings showing 9600/8N1, and ATI7 product ID 00345302 with
supervisor/DSP 2.1.1. ATI9 returned the real firmware's serial PnP
identity: USR00BA, compatible class PNPC107, and Courier V.Everything EXT.
The wizard found a modem and installed it as **Standard Modem**, not a
Courier-specific automatic match. ATI10 is a paginated report; the
detector sent repeated q and fallback AT probes. Capture this sequence
in future detection regression tests.

The vendor's genuine Windows 95-compatible 3453v92.inf (2004-09-01,
2.01.00.1) was downloaded from:
https://support.usr.com/support/3453c/3453c-files/3453v92.inf
SHA-256: 4d765024e6909e07162ebcf1905934c19089b03a96f266fc3ba8d71e28c7b692.
It maps SERENUM\\USR00BA and legacy detect IDs UNIMODEM39BAC9E9 /
UNIMODEMCB74761D to its Courier model. A read-only driver floppy image
was added to the isolated VM, the generic modem removed, and Have Disk
successfully installed **U.S. Robotics Courier V.Everything EXT** on
COM1. This is manual INF selection; automatic matching and actual
serial/ISA PnP enumeration are separate tests. The subsequent More Info
diagnostic repeatedly transmitted ATE0Q0V1 without a reply at the time
of observation, after the preceding detection sequence had sent ATZ.
Investigate reset/autobaud and UART control-state handling before
claiming a diagnostic or dial-up pass. No calls have been made.

### Reset failure isolated

A standalone PTY reproduction (ATE0Q0V1, ATI3, ATZ,
ATE0Q0V1, ATI3) previously emitted the reset OK and then never
responded. Waiting eight seconds after the OK did not help. The guest
entered its fatal error routine at 5B5E:0000, with 1FD5 at the top of
its stack: the return address of the UART ISR's call word [02AE].
This is independent of Windows, the PTY bridge, and DSP execution.
The guest cleared this acknowledgement callback while leaving its RX
callback installed. The legacy front-end readiness check now includes
the acknowledgement vector; pending DTE input waits while it is null,
and the existing main-loop repair restores it without overwriting
non-null guest-selected handlers. The exact five-command PTY sequence
now returns all five OKs and both Courier identities, with no fatal
entry or queued input. The firmware-controlled pipelined regression
and existing framing/receive tests passed (49 tests total).

Windows 95 verification after the fix: real More Info succeeded on COM1
(IRQ4, I/O 3F8, INS 8250; reported 115K maximum DTE baud) and showed
identifier UNIMODEM39BAC9E9, exactly one of the USR INF's identifiers.
Without restarting the emulator, the original modem was removed and the
Windows detector rerun: it still selected Standard Modem despite the
installed vendor INF. Choosing Change -> U.S. Robotics Corporation ->
Courier V.Everything EXT installed the proper driver. The detector's
wire trace includes ATZ; the subsequent More Info completed successfully
in that same instance, showed the same identifier and 56K reported max
DTE baud, and received real firmware settings/identity bytes. The earlier
fatal post-reset failure is fixed. Some diagnostic response lines are
still shifted between ATI commands and the reported baud is not a measured
line speed. Automatic named matching, electrical serial PnP and actual
call/data/PPP tests remain to be done.

### Windows dial-up setup and native pager fix (24 December)

The automatic legacy Unimodem detector queries ATI0 through ATI10 and
AT%V. The native ATI10 security report has eight pages, each requiring
one key. Win95 supplies only four q characters before falling back to AT;
this prevents a complete identification checksum. The emulator also
misclassified pager key input as a new command once the callback returned
to ready. The fix routes keys to the native pager regardless of callback
state. Eight q keys now produce all 80 entries and OK; Ctrl-C follows the
firmware's own abort path. No identification payload is fabricated.

A real two-Courier 4.03 firmware/DSP line-link bench negotiated V.34
33,600 bps with LAPM/V.42bis and passed 16 exact bytes in each direction.
The Windows 95 DUN driver subsequently exposed a second initialization
bug: `AT&F1E0Q0V1&D2&C1S0=0` returned OK but the next command stalled.
The resident ROM's selector 0104 reads DTR active-low. Correcting the
port 14 input in both normal and native paths restores the full driver
setup sequence. The focused regression run passed 48 tests. Source
commit 276e0a9. Native DUN calling and PPP are separate from the
standalone modem-pair pass.

### Actual Windows 95 dial-up and IP data (passed)

After restarting the isolated clone with the patched modem workers,
Windows sent its full official-driver initialization, received four OKs,
and issued `ATDT5551234`. A second original 4.03 firmware instance
answered with ATA over the emulated analog line. Both firmware instances
reported CONNECT, with the answerer showing 33600/ARQ/V34/LAPM/V42BIS.
Win95 initiated real async PPP, negotiated LCP, authenticated with PAP,
and completed IPCP with client 100.64.0.2 and server 100.64.0.1.
Four separately originated IPv4 ICMP echo requests from the host-side
PPP endpoint returned from Win95 with exact 71-byte payloads each
(including all values 00–1f), zero FCS errors. The host peer and guest
were isolated from external networks. This proves the guest's TCP/IP
stack, PPP framing, actual firmware/DSP modem path, and serial adapter
can transfer data. It does not prove electrical PnP or automatic model
selection; the named USR driver was selected manually.
Windows displayed its native Connection Established dialog. After a
normal guest shutdown, the PPP peer received LCP termination and closed
LCP and IPCP with zero frame checksum errors; the isolated VM was then
powered off safely. The original VM and disk were untouched.
