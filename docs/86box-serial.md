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

## Signal-aware external plug-and-play and internal ISA card

The previous named-pipe test was data-only. The local Unix-domain
`--serial-socket` transport now carries DTR, RTS, baud/framing and actual
modem status, along with tagged data bytes. The original 302 ROM, board
strap 7 (capability 0x22), emits the native 61-byte serial PnP response
`(\x01$USR0100\\00000000\\MODEM\\PNPC107\\Courier V.Everything EXT0F)` when
DTR/RTS are sequenced by a real 86Box guest UART at 1200 7N1. The checksum
matches 0x0F, with no AT command received. This proves electrical PnP
through the virtual serial link, not yet Windows automatic INF matching.

For the internal card use the separate ISA resource model in
`tools/86box_serial_smoke/86box-v6/`. The original 3Com MDMIDSDL.INF
specifies both *USR0009 and *USR0101 for Courier V.Everything INT PnP
(V.90&x2), with *PNP0500 as a possible duplicate. We reconstruct the
standard COM resource alternatives around the original internal board's
TL16PNP550A 16550 interface; this is NOT a byte-for-byte EEPROM dump.
The 86Box native PnP bus enumerates an initially inactive logical card,
assigns address and IRQ, and maps its dedicated slot-8 16550 without
replacing an existing mainboard serial port. The original CourierEmu
firmware handles data and AT responses through the new signal bridge.

Windows 95 OSR2.5 on an isolated 16-MiB clone displayed New Hardware Found
“USRobotics Courier INT PnP”, then chose the original driver from the
copied, unmodified 1999 vendor INF and displayed “Courier V.Everything
INT PnP (V.90&x2)”, without a manual model selection. Windows requested
reboot to finish installing the device. This is actual ISA enumeration
and automatic INF matching distinct from serial PnP. Driver operation,
resource activation, dialing and data transfer of the internal adapter
are separate acceptance tests. The original w95low VM was unchanged.

The initial `PNP0500` compatible descriptor (an INF PosDup value, not
an established modem compatible ID) left Windows classifying the card
under Ports. The clone also retained a nonexistent legacy COM2/IRQ3,
which caused Code 12. Removing that stale device and selecting the
conflict-free resources produced real LDN activation at 02F8h/IRQ3,
and the yellow warning disappeared. `MODE COM2` nevertheless reported
illegal device name, so a native DUN call is not yet proven for the
internal card. The revised descriptor uses PNPC107 from the analog
Courier serial PnP identifier, with alternate IRQ5/7 resource choices
from the original I-Modem internal PnP table. Build passed. Retest
Windows INF matching/class activation and then dial-up on a fresh clone.

A separate genuine 8088 boot-sector probe on the revised 86Box build
passed the card's real ISA isolation, COM3/IRQ4 activation, AT/ATI3,
deactivation and COM4/IRQ3 remap, ATI4/AT. All four native OK replies
were consumed by the guest (16 command bytes, 1053 reply bytes), with
8N1 confirmed. Independent COM1 logging proved the inactive UART read
0xFF, active UART LSR 0x60, then 0xFF on the released old port. Hence ISO
PnP resource switching and actual CourierEmu command path are verified,
not merely the Windows hardware enumeration label. The Windows clone
was shut down normally and no source firmware was redistributed.

### Actual internal supervisor variant

A controlled sweep of the same 403 supervisor ROM, same unmodified captured
`idsdl403` settings fixture and 8N1 shows board IDs 2, 9 and 12 report ATI0
`5607` and ATI7 `Internal`; board ID 7 reports `5607A` and `External`.
No settings bytes were changed. The known capability table is respectively
29h, 28h, 28h and 22h; the firmware's external serial PnP gate also needs
bit 02h, which the internal codes lack. This is exactly the separation we
want: the ISA controller does PnP on the host bus, the internal supervisor
handles the AT interface and modem. Code 2 is an internally consistent
modeled choice, not a measured 2805 strap population.

The actual 2805 has **two 93C66 parts**, not one. Its separate TL16PNP550A
resource EEPROM stores the prescaler in word 0 (bits 15:14, divide by
12/6/3/1 for 00/01/10/11) and the ISA PnP resource data from word 1 onward
(TI SLLS190B, Tables 9/10). The measured 22.1184 MHz UART oscillator and
standard 16550 baud base imply the divide-by-12 setting; the exact word
and card resource contents have not been read. The supervisor EEPROM
stores calibration, settings and serial/country data. The 403 fixture is
from the known external board, not the 2805; use the internal strap to
select the actual firmware branch, not an invented internal EEPROM.
A physical resource EEPROM dump would establish the exact card/LDN IDs,
IRQ and I/O descriptors and prescaler, and should be kept separate from
any captured supervisor settings EEPROM.

The revised 8088 ISA integration regression now uses board strap 2 and
issues ATI7 after remapping the active UART: 18 real request bytes, 1632
firmware response bytes, four consumed OKs, native Internal class, 8N1,
zero transport drops or pending bytes. A standalone analog firmware pair
with caller strap 2 and answerer strap 7 also negotiated V.34 33600/LAPM
and passed 16 exact bytes each way. These are genuine firmware tests;
Windows automatic modem-class installation remains separate.
