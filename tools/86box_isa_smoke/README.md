# Internal Courier smoke test

An 8088 guest finds the card by ISA PnP isolation, talks to the firmware through
it at COM3, moves it to COM4, and does so again after a hard reset. It needs an
86Box 7.0 with the Courier devices, built with `-D AUTOMATION=ON`, and your own
firmware and BIOS ROMs. The modem runs inside 86Box. Use `--serial-board` on
`courier-modem-v7`. On builds with a separate internal modem under Other
peripherals, omit that flag and optionally add `--beside` to install a serial
card with an external Courier as well.

```sh
python tools/86box_isa_smoke/run.py --box /path/to/86Box --roms /path/to/roms \
  --serial-board --objcopy /path/to/llvm-objcopy --headless
```

It takes about a minute. The guest logs to LPT1, a host file, so its evidence
does not pass through the modem; `run.py` explains the record it expects.

`probe.S` must stay 8086 code: an assembler that emits `0F 8x` near conditional
branches breaks it.
