# Internal Courier ISA PnP smoke test (actual guest bus I/O)

Requires an 86Box v6.0 build with the CourierEmu external and internal adapter
patches under `tools/86box_serial_smoke/86box-v6/`, plus user-provided firmware
and BIOS ROMs. No Windows disk or firmware images are distributed here.

```
python tools/86box_isa_smoke/run.py --box /path/to/86Box \
  --roms /path/to/86Box/roms \
  --firmware /path/to/Courier403.ROM --objcopy /path/to/llvm-objcopy --headless
```

The first-stage boot sector reads the two following sectors. The second stage
runs on a real emulated 8088, with explicit short conditional branches and
8086-compatible unconditional jumps. Do not allow i386 assemblers to emit
`0F 8x` near conditional branches; an actual 8088 does not implement them.
The independent legacy COM1 port provides an evidence logger, while the
internal card starts inactive and is discovered by the guest via real
279h/A79h/283h PnP I/O. There are no host-generated modem replies.

Verified 24 December 2026 on the Mac with a stock 403 supervisor ROM:

* Guest reads nine serial isolation bytes `56 72 00 09 01 00 00 00 f3`,
  which identify `USR0009`, serial 1, with a valid ISA PnP checksum.
* COM3 LSR reads `FF` while the PnP card is inactive and `60` after the
  guest assigns 03E8h/IRQ4 and activates it. `AT` and `ATI3` each produce
  a genuine full `OK`, consumed by the guest.
* Guest deactivation releases COM3 (`FF` again); the same logical device
  then activates at COM4 02E8h/IRQ3 (`60`). `ATI4` and `ATI7` both
  return full `OK`; firmware settings report `PARITY=N WORDLEN=8`, and ATI7 reports `Internal` when board strap 2 is used.
* Guest logger record is `42 49 56 72 00 09 01 00 00 00 f3 ff 60 41 01 02
  ff 60 4d 03 04 50`; tagged serial wire carried exactly 18 command bytes
  and 1,632 genuine response bytes, with no UART transport drops or pending
  bytes. The 86Box device configuration log confirms IRQ4 then IRQ3.

The fixture asserts both the independent guest marker sequence and matching
firmware responses; observing host bytes alone is insufficient to pass.
This covers real ISA PnP isolation and UART resource reassignment and
firmware-native internal identification, not Windows INF installation,
real modem training, or a physical Courier EEPROM dump.
The latter remains a modeled compatible resource descriptor.
