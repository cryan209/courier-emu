# Internal ISA PnP Courier (86Box 6.0)

Superseded by the 86Box 7.0 devices; see [docs/86box-serial.md](../../../docs/86box-serial.md).

Apply the external character adapter first, then copy `courier_isa.c`
into `src/device` and apply `isa-registration.patch` at the 86Box source
root. Build as usual. Use a private socket and no ordinary port on the
same resource as the PnP card. For example:

```
./courier run /path/to/courier-board.rom --board-id 2 --nvram-fixture idsdl403 --with-dsp --serial-socket /tmp/my-courier.sock --summary
```

```
[Ports (COM & LPT)]
courier_isa = 9
serial2_enabled = 0
[CourierEmu (COM) #8]
path = /tmp/my-courier.sock
```

`courier_isa = 9` advertises USR0009; `257` advertises USR0101; zero
(default) disables the card. These are real vendor INF identifiers, not
claims of an exact EEPROM dump. Resource alternatives are reconstructed
from standard COM assignments (02F8h/IRQ3, 03F8h/IRQ4, 03E8h/IRQ4,
02E8h/IRQ3), plus COM3/4 alternate IRQ3/4/5/7 based on the
recovered I-Modem ISA resource table. Slot 8 is solely a host-internal index for the virtual UART,
not a fixed guest COM8 port. If another machine device owns this slot
or ISA is absent the adapter is not installed. 86Box's ISA PnP engine
controls the address and IRQ mapping; guest driver owns I/O activation.

Tested: official 86Box v6.0 built locally on macOS/arm64; Windows 95
OSR2.5 automatically detected `USRobotics Courier INT PnP` then selected
`Courier V.Everything INT PnP (V.90&x2)` from the original 1999
MDMIDSDL.INF. It initially classified the UART as Ports with a stale
COM2 resource conflict; clearing the ghost port activated 02F8h/IRQ3.
The revised compatible modem ID PNPC107 still requires Windows-level
modem-class and DUN verification. A real IBM XT guest has passed the
revised card isolation and COM3-to-COM4 remap, exchanging genuine
AT/ATI3/ATI4/AT with the firmware (four OKs). The vendor INF and firmware
are not distributed here.
