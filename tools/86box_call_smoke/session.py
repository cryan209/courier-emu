#!/usr/bin/env python3
"""A conversation between two Couriers in two 86Box machines: remote access, dial security, dialling back.

The script is one of courieremulib/tests/sessions, or like them; courier_session.cpp says
what its lines mean. A guest only joins the modem on COM1 to COM2, a terminal of this
program. A is 5550101 and B 5550102 in the script; here they have numbers that no other
test is likely to use, as every machine on this computer is on the same exchange. The hook
is not seen here, so lines that wait for it do nothing.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import random
import subprocess
import tempfile
import time

from services import HERE, Modem


# The option switches by the library's flags; the two that are closed as delivered are the other way round.
SWITCHES = {0x001: "sw_quiet", 0x002: "sw_numeric", 0x004: "sw_noanswer", 0x008: "sw_noecho", 0x010: "sw_quietanswer",
            0x020: "sw_escape", 0x040: "sw_dumb", 0x080: "sw_factory", 0x100: "sw_dtr", 0x200: "sw_carrier"}


def start(args: argparse.Namespace, work: pathlib.Path, modem: Modem, number: str, firmware: str, switches: int, russian: bool) -> subprocess.Popen:
    work.mkdir()
    turned = "".join(f"{name} = 1\n" for flag, name in SWITCHES.items() if (switches ^ 0x041) & flag)
    (work / "86box.cfg").write_text(f"""[General]
vid_renderer = qt_software
[Machine]
machine = ibmxt
mem_size = 64
[Video]
gfxcard = cga
[Ports (COM & LPT)]
serial_board = isa_serial_16550
serial1_enabled = 1
serial1_device = courier
serial2_enabled = 1
serial2_device = {modem.device}
{modem.config}[USRobotics Courier V.Everything #1]
firmware = {firmware}
number = {number}
others = 1
caller_id = {int(russian)}
{turned}[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {work.parent / 'guest.img'}
fdd_01_writeprot = 1
""")
    with (work / "86box.stdout").open("wb") as out:
        box = subprocess.Popen(
            [str(args.box.resolve()), "-N", "-W", "-P", str(work), "-O", str(work / "global.cfg"),
             "-R", str(args.roms.resolve()), "-L", str(work / "86box.log"), "-C", str(work / "86box.cfg")],
            cwd=work, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), stdout=out, stderr=subprocess.STDOUT)
    modem.opened(box)
    return box


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--box", required=True, type=pathlib.Path)
    parser.add_argument("--roms", required=True, type=pathlib.Path)
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    parser.add_argument("--firmware", default="v403", help="A's, and B's after a comma if it has another")
    parser.add_argument("script", type=pathlib.Path)
    args = parser.parse_args()
    work = pathlib.Path(tempfile.mkdtemp(prefix="courier-session.", dir="/tmp" if os.name == "posix" else None))
    print("evidence:", work, flush=True)
    parts = []
    for source in (HERE.parent / "86box_isa_smoke" / "boot.S", HERE / "bridge.S"):
        stem = work / source.stem
        subprocess.run([args.clang, "-target", "i386-none-elf", "-c", str(source), "-o", f"{stem}.o"], check=True)
        subprocess.run([args.objcopy, "-O", "binary", "-j", ".text", f"{stem}.o", f"{stem}.bin"], check=True)
        parts.append(pathlib.Path(f"{stem}.bin").read_bytes())
    (work / "guest.img").write_bytes((parts[0].ljust(510, b"\0") + b"\x55\xaa" + parts[1]).ljust(360 * 1024, b"\0"))

    area = random.randrange(200, 1000)
    numbers = {"5550101": f"{area}0101", "5550102": f"{area}0102"}
    firmware = (args.firmware.split(",") * 2)[:2]
    ends = {"A": Modem(), "B": Modem()}
    script = args.script.read_text().splitlines()
    if any(line[1:4] == "dtr" for line in script):
        raise SystemExit("DTR is the guest's here, and it leaves it on")
    switches = {line[0]: int(line[10:], 16) for line in script if line[1:10] == "switches "}
    boxes = []
    started = time.monotonic()

    def say(*what: object) -> None:
        print(f"{time.monotonic() - started:8.1f} ", *what, flush=True)

    try:
        for (name, modem), number, version in zip(ends.items(), numbers.values(), firmware):
            boxes.append(start(args, work / name, modem, number, version, switches.get(name, 0x041), "russian 1" in script))
        for name, modem in ends.items():  # until the guest and the modem have started
            for _ in range(8):
                modem.write(b"AT\r")
                try:
                    modem.until(b"OK\r\n", wait=5)
                    break
                except AssertionError:
                    pass
            else:
                raise AssertionError(f"{name} does not answer")
        for line in script:
            if not line or line[0] == "#" or line[1:10] == "switches " or line == "russian 1":
                continue
            for old, new in numbers.items():
                line = line.replace(old, new)
            if line[0] == "=":
                time.sleep(float(line[1:]))
                continue
            modem, what, text = ends[line[0]], line[1], line[2:].encode()
            say(line)
            if what == ">":
                modem.write(text + b"\r")
            elif what == ".":
                modem.write(text)
            elif what == "<":
                say(line[0], "said:", modem.until(text, wait=90).decode(errors="replace").split())
            elif what == "!":
                while modem.fill(0):
                    pass
                assert text not in modem.buffer, f"{text!r} in {modem.buffer!r}"
            time.sleep(0.2)
        print(f"PASS in {time.monotonic() - started:.0f} s")
    except AssertionError as error:
        for name, modem in ends.items():
            say(name, "was left with", modem.buffer[-300:])
        raise SystemExit(f"FAIL: {error}")
    finally:
        for box in boxes:
            box.kill()  # it does not act on SIGTERM
            box.wait()


if __name__ == "__main__":
    main()
