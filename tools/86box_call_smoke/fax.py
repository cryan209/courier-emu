#!/usr/bin/env python3
"""A Class 1 fax page from the modem of one 86Box machine to that of another.

The guests only join their modem to COM2, a terminal of this program, which does
what fax software does: the DIS and DCS frames at 300 bit/s, then the page.
Couriers' firmware has faults at 2400 and 4800, see docs/86box-serial.md.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import random
import select
import subprocess
import tempfile
import time

from run import modem_config
from services import HERE, Modem as Terminal

DLE, END = b"\x10", b"\x10\x03"
DIS, DCS = bytes.fromhex("ff138000eef8"), bytes.fromhex("ff138300c6f8")
END_OF_PAGE = b"\x00\x08\x80" * 3  # six end-of-line codes; the Sportster loses the last bits


class Modem(Terminal):
    def write(self, data: bytes) -> None:
        """As fast as COM2 takes it, for the modem not to run out."""
        while data:
            readable, writable, _ = select.select([self.master], [self.master], [])
            if readable:  # 86Box waits if nobody reads what the modem says
                self.fill(0)
            elif writable:
                data = data[os.write(self.master, data[:64]):]


def start(args: argparse.Namespace, work: pathlib.Path, modem: Modem, number: str, firmware: str) -> subprocess.Popen:
    work.mkdir()
    ports, devices = modem_config((firmware, firmware), f"number = {number}\nothers = 1", "", False)
    ports = ports.replace("serial2_enabled = 0", f"serial2_enabled = 1\nserial2_device = {modem.device}")
    (work / "86box.cfg").write_text(f"""[General]
sound_muted = 1
vid_renderer = qt_software
[Machine]
machine = ibmxt
mem_size = 64
[Video]
gfxcard = cga
[Ports (COM & LPT)]
serial_board = isa_serial_16550
{ports}
{modem.config}{devices}
[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {work.parent / 'guest.img'}
fdd_01_writeprot = 1
""")
    environment = dict(os.environ) if os.name == "nt" else dict(os.environ, QT_QPA_PLATFORM="offscreen")
    with (work / "86box.stdout").open("wb") as out:
        box = subprocess.Popen(
            [str(args.box.resolve()), "-N", "-W", "-P", str(work), "-O", str(work / "global.cfg"),
             "-R", str(args.roms.resolve()), "-L", str(work / "86box.log"), "-C", str(work / "86box.cfg")],
            cwd=work, env=environment, stdout=out, stderr=subprocess.STDOUT)
    modem.opened(box)
    return box


def command(modem: Modem, text: str, reply: bytes | None = b"OK\r\n") -> bytes:
    time.sleep(0.1)  # what is typed during a result is lost
    modem.buffer = b""
    modem.write(text.encode() + b"\r")
    return modem.until(reply) if reply else b""


def send(modem: Modem, data: bytes) -> None:
    modem.write(data.replace(DLE, DLE * 2) + END)


def receive(modem: Modem, wait: float) -> bytes:
    """What comes before DLE ETX, with each doubled DLE made one."""
    data, end = b"", time.monotonic() + wait
    while True:
        data += modem.until(DLE, wait=end - time.monotonic())[:-1]
        while not modem.buffer:
            assert modem.fill(end - time.monotonic()), "no end of the data"
        what, modem.buffer = modem.buffer[:1], modem.buffer[1:]
        if what == b"\x03":
            return data
        data += what


def frame(sender: Modem, receiver: Modem, data: bytes) -> None:
    sender.until(b"CONNECT\r\n", wait=40)
    send(sender, data)
    receiver.until(b"CONNECT\r\n", wait=20)
    got = receive(receiver, 10)
    assert got.startswith(data), f"the frame {data.hex()} came as {got.hex()}"
    receiver.until(b"OK\r\n")
    sender.until(b"OK\r\n")


def bits(data: bytes) -> str:
    return "".join(f"{byte:08b}"[::-1] for byte in data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--box", required=True, type=pathlib.Path)
    parser.add_argument("--roms", required=True, type=pathlib.Path)
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    parser.add_argument("--firmware", default="v403,sportster", help="the caller's, and the answerer's after a comma if it has another")
    parser.add_argument("--speed", default="96", help="of the page, as AT+FTM has it")
    parser.add_argument("--count", type=int, default=3091, help="bytes of the page, to 15000")
    args = parser.parse_args()
    work = pathlib.Path(tempfile.mkdtemp(prefix="courier-fax.", dir="/tmp" if os.name == "posix" else None))
    print("evidence:", work, flush=True)
    parts = []
    for source in (HERE.parent / "86box_isa_smoke" / "boot.S", HERE / "bridge.S"):
        stem = work / source.stem
        subprocess.run([args.clang, "-target", "i386-none-elf", "-Wa,-defsym,MODEM_DIVISOR=3",  # 38400
                        "-Wa,-defsym,TERMINAL_DIVISOR=2", "-c", str(source), "-o", f"{stem}.o"], check=True)
        subprocess.run([args.objcopy, "-O", "binary", "-j", ".text", f"{stem}.o", f"{stem}.bin"], check=True)
        parts.append(pathlib.Path(f"{stem}.bin").read_bytes())
    (work / "guest.img").write_bytes((parts[0].ljust(510, b"\0") + b"\x55\xaa" + parts[1]).ljust(360 * 1024, b"\0"))

    area = random.randrange(200, 1000)  # every machine on this computer is on the same exchange
    caller, answerer = Modem(), Modem()
    page = random.Random(1).randbytes(args.count)
    boxes, started = [], time.monotonic()

    def say(what: str) -> None:
        print(f"{time.monotonic() - started:6.1f}  {what}", flush=True)

    try:
        for modem, name, firmware in zip((caller, answerer), ("caller", "answerer"), (args.firmware.split(",") * 2)[:2]):
            boxes.append(start(args, work / name, modem, f"{area}010{len(boxes) + 1}", firmware))
        for modem in (caller, answerer):  # until the guest and the modem have started
            for _ in range(8):
                modem.write(b"AT\r")
                try:
                    modem.until(b"OK\r\n", wait=5)
                    break
                except AssertionError:
                    pass
            else:
                raise AssertionError("a modem does not answer")
            command(modem, "AT+FCLASS=1")
            command(modem, "AT&H1&R2&I0")  # Class 1 turns on XON/XOFF, which would take the 13 out of a frame
        say("both modems are ready")
        command(caller, f"ATDT{area}0102", None)
        answerer.until(b"RING", wait=30)
        command(answerer, "ATA", None)
        frame(answerer, caller, DIS)
        say("the caller has the DIS")
        command(answerer, "AT+FRH=3", None)
        command(caller, "AT+FTH=3", None)
        frame(caller, answerer, DCS)
        say("the answerer has the DCS")
        command(answerer, f"AT+FRM={args.speed}", None)
        command(caller, f"AT+FTM={args.speed}", None)
        caller.until(b"CONNECT\r\n")
        send(caller, page + END_OF_PAGE)
        answerer.until(b"CONNECT\r\n")
        say("the page is sent")
        got = receive(answerer, args.count / 250 + 15)
        (work / "received.bin").write_bytes(got)
        # The line has no bytes, so the page can start at any bit.
        assert bits(page + END_OF_PAGE[:6]) in bits(got), f"the page is wrong: {len(got)} bytes came"
        print(f"PASS {args.firmware} at {args.speed}: {args.count} bytes, in {time.monotonic() - started:.0f} s")
    except AssertionError as error:
        raise SystemExit(f"FAIL {args.firmware} at {args.speed}: {error}; caller {caller.buffer[-80:]!r}, answerer {answerer.buffer[-80:]!r}")
    finally:
        for box in boxes:
            box.kill()  # it does not act on SIGTERM
            box.wait()


if __name__ == "__main__":
    main()
