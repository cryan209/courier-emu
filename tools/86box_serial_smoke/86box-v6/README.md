# Signal-aware external serial cable (86Box 6.0)

Apply `git apply --unidiff-zero char-registration.patch` from an official 86Box v6.0 source
checkout and copy `char_courier.c` into its `src/char` directory. Build
86Box normally on macOS/Linux, then start CourierEmu first:

```
./courier run IDSDL302.ROM --board-id 7 --serial-socket /tmp/courier-test.sock --summary
```

Use a caller-owned directory and unused socket name. The listening socket
accepts exactly one connection, then the worker runs and the path is removed.
Restart the worker before a new 86Box process. This avoids connecting to a
stale peer. In the 86Box config select:

```
[Ports (COM & LPT)]
serial1_enabled = 1
serial1_device = courier
[CourierEmu (COM) #1]
path = /tmp/courier-test.sock
```

The C adapter uses the existing serial device `read`, `write`, `control`,
`status`, and `port_config` hooks. The local stream consists of fixed two-byte
records: tag 0 is a data byte (all 256 possible values); tag 1 is physical
DTE control bits towards the modem (DTR=1, RTS=2, break=0x40) or DCE
status in the opposite direction (CTS=0x10, DSR=0x20, RI=0x40, DCD=0x80).
Tags 2–4 are guest data bits, parity and stop bits, and 5–8 are the four
little-endian baud bytes. Unlike 86Box's named pipe, it does not force DCD,
DSR and CTS to asserted and it does not discard changes in UART control.

The complete 302 ROM requires board strap 7 or 13 (capability 0x22)
for native serial PnP. Default board strap 2 chooses capability 0x29,
which leaves the firmware's 0x82afa PnP gate disabled. This is a modeled
board strap selected from the actual firmware's 16-byte capability table,
not an arbitrary patch to the guest identifier. The control path drives
DTR input and EB UART CTS input (from DTE RTS). Firmware-generated output
is returned unchanged as 7-bit PnP symbols or ordinary AT/data bytes.

Limitations: the byte transport does not model break waveform or every
unsupported framing combination, and DSR is mapped provisionally from the
firmware's companion handshake latch. RI comes from the modeled line-ring
source. Correct physical timing and automatic Windows 95 INF matching must
still be verified with a real guest; a native PnP event alone is not that
verification. The internal ISA PnP device is a separate hardware model.

## Verified guest PnP probe

Build an official v6.0 tree with the registration patch and run the actual
8088 boot-sector fixture (uses Qt offscreen without a desktop window):

```
python tools/86box_serial_smoke/run_pnp.py --box /path/to/86Box \
  --roms /path/to/86Box/roms --firmware IDSDL302.ROM \
  --objcopy /path/to/llvm-objcopy --headless
```

The guest programs COM1 to 1200/7N1 and uses its actual UART MCR to toggle
DTR and RTS. It sweeps BIOS timer delays because the guest and modem have
independent emulated clocks. It captures the native ID on COM1 and copies
it to a completely separate COM2 logger. On the Mac test, three BIOS ticks
(about 165 ms) between raising DTR and RTS reached the ROM's event path.
All 61 bytes matched the native identifier, including the closing checksum;
its decoded vendor/product is `USR0100` and compatible class `PNPC107`.
The modem's receive-byte count was zero: there were no AT commands or
host-generated identity replies. This verifies the actual 86Box UART signal
transport and guest-readable PnP exchange, not Windows INF auto-installation.
