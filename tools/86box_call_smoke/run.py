#!/usr/bin/env python3
"""A telephone call between two Couriers in one 86Box 7.0 machine.

86Box runs both modems and the exchange between them. The guest dials from COM1
to COM2 and each end sends the other 2000 bytes, which have to arrive intact.
With --outside there is one modem, in a call with 86Box's software modem, which
passes the data on to this program over TCP. With --machines the two Couriers are
in two 86Box machines, and the logs of the called one are in the directory "called".
The ROM directory needs modem/courier/ as well as the machine's own.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import socket
import subprocess
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
COUNT = 2000
OUTSIDE = {None: 0, "tone": 1, "busy": 1, "pulse": 2, "incoming": 3}  # as in call.S


def assemble(args: argparse.Namespace, work: pathlib.Path, outside: int) -> pathlib.Path:
    parts = []
    for source in (HERE.parent / "86box_isa_smoke" / "boot.S", HERE / "call.S"):
        stem = work / source.stem
        subprocess.run([args.clang, "-target", "i386-none-elf", f"-Wa,-defsym,OUTSIDE={outside}", "-c", str(source), "-o", f"{stem}.o"], check=True)
        subprocess.run([args.objcopy, "-O", "binary", "-j", ".text", f"{stem}.o", f"{stem}.bin"], check=True)
        parts.append(pathlib.Path(f"{stem}.bin").read_bytes())
    assert len(parts[0]) <= 510 and len(parts[1]) <= 1024
    image = work / "call.img"
    image.write_bytes((parts[0].ljust(510, b"\0") + b"\x55\xaa" + parts[1]).ljust(360 * 1024, b"\0"))
    return image


def start(args: argparse.Namespace, work: pathlib.Path, outside: int, first: str, second: str = "") -> subprocess.Popen:
    """A machine with one Courier or two, and the lines of their configurations."""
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
{"serial2_enabled = 1" if second else ""}
{"serial2_device = courier" if second else ""}
lpt1_enabled = 1
lpt1_device = file
[File (LPT) #1]
path = {work / 'guest.log'}
append = 1
flush = 1
[USRobotics Courier V.Everything #1]
direct = {int(args.direct)}
firmware = {args.firmware}
{first}
[USRobotics Courier V.Everything #2]
direct = {int(args.direct)}
firmware = {args.firmware}
{second}
[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {assemble(args, work, outside)}
fdd_01_writeprot = 1
""")
    with (work / "86box.stdout").open("wb") as out:
        return subprocess.Popen(
            [str(args.box.resolve()), "-N", "-W", "-P", str(work), "-O", str(work / "global.cfg"),
             "-R", str(args.roms.resolve()), "-L", str(work / "86box.log"), "-C", str(work / "86box.cfg")],
            cwd=work, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), stdout=out, stderr=subprocess.STDOUT)


def heard(work: pathlib.Path, port: int) -> bytes:
    log = work / "guest.log"
    record = log.read_bytes() if log.exists() else b""
    return bytes(b for p, b in zip(record[::2], record[1::2]) if p == port)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--box", required=True, type=pathlib.Path)
    parser.add_argument("--roms", required=True, type=pathlib.Path)
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    parser.add_argument("--outside", choices=[name for name in OUTSIDE if name])
    parser.add_argument("--machines", action="store_true", help="call from one machine to another")
    parser.add_argument("--direct", action="store_true", help="stop the modems once they have connected")
    parser.add_argument("--standard", choices=("v90", "x2", "v34"), default="v90")
    parser.add_argument("--firmware", default="v403", help="the modems' version, such as v767")
    parser.add_argument("--timeout", type=float, default=80)
    args = parser.parse_args()

    work = pathlib.Path(tempfile.mkdtemp(prefix="courier-call.", dir="/tmp"))
    print("evidence:", work, flush=True)
    caller = bytes((n + (n >> 8)) & 0xFF for n in range(COUNT))
    expected = (bytes(value ^ 0xFF for value in caller), caller)  # what COM1 and COM2 receive
    said = [b"", b""]
    ports = (0,) if args.outside else (0, 1)
    options = ""
    if args.outside:
        listener = socket.create_server(("127.0.0.1", 0))
        number = listener.getsockname()[1]
        if args.outside == "incoming":  # the free port is for 86Box
            listener.close()
        elif args.outside != "busy":
            (work / "phonebook.txt").write_text(f"5550102 127.0.0.1:{number}\n")
        options = f"""line = 2
modem_standard = {dict(v34=6, x2=8, v90=9)[args.standard]}
phonebook_file = {work / 'phonebook.txt'}
listen_port = {number if args.outside == 'incoming' else 0}
"""

        def far_end() -> None:
            if args.outside == "incoming":
                while b"OK" not in said[0]:  # a command would end the call
                    time.sleep(0.5)
                peer = socket.create_connection(("127.0.0.1", number))
            else:
                peer = listener.accept()[0]
            peer.sendall(expected[0])
            while data := peer.recv(4096):
                said[1] += data

        if args.outside != "busy":
            threading.Thread(target=far_end, daemon=True).start()
    if args.machines:
        assert not args.outside
        expected = (caller, caller)
        called = work / "called"
        called.mkdir()
        boxes = [start(args, called, OUTSIDE["incoming"], "number = 5550102\nothers = 1"),
                 start(args, work, OUTSIDE["tone"], "number = 5550101\nothers = 1")]
    else:
        boxes = [start(args, work, OUTSIDE[args.outside], options, "" if args.outside else "number = 5550102")]
    started = time.monotonic()
    try:
        while time.monotonic() - started < args.timeout and all(box.poll() is None for box in boxes):
            time.sleep(0.5)
            for port in ports:
                said[port] = heard(called, 0) if args.machines and port else heard(work, port)
            if (b"BUSY" in said[0]) if args.outside == "busy" else all(want in got for want, got in zip(expected, said)):
                break
    finally:
        for box in boxes:
            box.kill()  # it does not act on SIGTERM
            box.wait()
    for port in ports:
        got = said[port]
        text = got.split(b"CONNECT")
        print(f"COM{port + 1}:", (text[0] + b"CONNECT" + text[1].split(b"\r")[0] if len(text) > 1 else got[:200]).split())
    if args.outside == "busy":
        assert b"BUSY" in said[0], "the line was not busy"
    else:
        assert all(want in got for want, got in zip(expected, said)), "the data did not arrive intact"
        assert all(said[port].index(b"CONNECT") < said[port].index(expected[port]) for port in ports), "data came before CONNECT"
    print(f"PASS in {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
