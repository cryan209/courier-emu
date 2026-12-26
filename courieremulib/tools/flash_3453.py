#!/usr/bin/env python3
"""Put the 3453 boards' flash images together from their dumps.   flash_3453.py OUT_DIR

Makes 3453c.flash, 3453bc.flash and c52.bin, the signal processor's ROM. The
settings are left blank, so the library puts in a new modem's.
"""
import pathlib
import sys

DUMPS = pathlib.Path(__file__).resolve().parents[2] / "dumps"
out = pathlib.Path(sys.argv[1])


def dump(pattern: str) -> bytes:
    found = sorted(DUMPS.glob(pattern))
    if not found:
        sys.exit(f"no {DUMPS / pattern}")
    return found[-1].read_bytes()


for board in "3453c", "3453bc":
    # The loader, the settings, and the boot block that holds the reset vector.
    boot = dump(f"{board}-*bootmodem-read-*/bootmodem.bin")
    image = boot[:0x40000] + dump(f"{board}-*firmware-read-*/firmware.bin") + b"\xff" * 0x4000 + boot[0x40000:]
    if len(image) != 0x100000:
        sys.exit(f"{board}: {len(image):#x} bytes are not the whole flash")
    (out / f"{board}.flash").write_bytes(image)
(out / "c52.bin").write_bytes(dump("3453c-dsp-mask-rom-read-*/dsp-mask-rom-0000-0fff.bin"))
