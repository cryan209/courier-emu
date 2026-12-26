#!/usr/bin/env python3
"""Drive the internal Courier from a guest in 86Box 7.0, across a hard reset.

Without --firmware 86Box runs the modem itself, and needs its ROMs.

The guest isolates the ISA PnP card, runs AT commands on it at COM3, moves it
to COM4 and runs more. With CourierEmu 86Box is started before the modem, and is hard reset
once the first pass is done, so the run also covers a modem that is late and a
computer that is reset under it. 86Box needs to be built with AUTOMATION=ON.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import socket
import subprocess
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
BESIDE = """serial_board = isa_serial_16550
serial1_enabled = 1
serial1_device = courier
serial2_enabled = 1"""
COMMANDS = b"AT\rATI3\rATI4\rATI7\r"
# B, I and the serial identifier; COM3 undecoded, then a UART; A and two OKs;
# COM3 released, COM4 a UART; M and two OKs; P.
PASS = b"BI" + bytes.fromhex("5672000901000000f3") + b"\xff\x60A\x01\x02\xff\x60M\x03\x04P"


def isolation_checksum(identifier: bytes) -> int:
    value = 0x6A
    for byte in identifier:
        for bit in range(8):
            value = value >> 1 | ((value ^ value >> 1 ^ byte >> bit) & 1) << 7
    return value


def assemble(args: argparse.Namespace, work: pathlib.Path) -> pathlib.Path:
    parts = []
    for stem in ("boot", "probe"):
        subprocess.run([args.clang, "-target", "i386-none-elf", "-c",
                        str(HERE / f"{stem}.S"), "-o", str(work / f"{stem}.o")], check=True)
        subprocess.run([args.objcopy, "-O", "binary", "-j", ".text",
                        str(work / f"{stem}.o"), str(work / f"{stem}.bin")], check=True)
        parts.append((work / f"{stem}.bin").read_bytes())
    assert len(parts[0]) <= 510 and len(parts[1]) <= 1024
    image = work / "probe.img"
    image.write_bytes((parts[0].ljust(510, b"\0") + b"\x55\xaa" + parts[1]).ljust(360 * 1024, b"\0"))
    return image


def automation(path: pathlib.Path, command: str) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(20)
        client.connect(str(path))
        client.sendall(command.encode() + b"\n")
        return json.loads(client.makefile().readline())


def wait_for(what: str, ready, processes, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        for name, process in processes.items():
            if process.poll() is not None:
                raise RuntimeError(f"{name} exited waiting for {what}")
        if time.monotonic() > deadline:
            raise TimeoutError(what)
        time.sleep(0.1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--box", required=True, type=pathlib.Path)
    parser.add_argument("--roms", required=True, type=pathlib.Path)
    parser.add_argument("--firmware", type=pathlib.Path)
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    parser.add_argument("--timeout", type=float, default=60, help="seconds for each pass")
    parser.add_argument("--beside", action="store_true", help="with a serial card and an external Courier as well")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--hold", type=float, default=0, help="seconds to stay up afterwards")
    args = parser.parse_args()

    work = pathlib.Path(tempfile.mkdtemp(prefix="courier-isa.", dir="/tmp"))
    print("evidence:", work, flush=True)
    image = assemble(args, work)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    guest_log = work / "guest.log"
    (work / "86box.cfg").write_text(f"""[General]
vid_renderer = qt_software
[Machine]
machine = ibmxt
mem_size = 64
[Video]
gfxcard = cga
[Input devices]
mouse_type = none
[Ports (COM & LPT)]
{BESIDE if args.beside else ''}
lpt1_enabled = 1
lpt1_device = file
[File (LPT) #1]
path = {guest_log}
append = 1
flush = 1
[Other peripherals]
courier_isa_enabled = 1
[USRobotics Courier V.Everything Internal]
model = 0009
pnp_id = 0009
link = {int(args.firmware is not None)}
port = {port}
[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {image}
fdd_01_writeprot = 1
fdd_02_type = none
""")
    environment = dict(os.environ)
    if args.headless:
        environment["QT_QPA_PLATFORM"] = "offscreen"
    processes: dict[str, subprocess.Popen] = {}

    def logged() -> bytes:
        return guest_log.read_bytes() if guest_log.exists() else b""

    try:
        with (work / "86box.stdout").open("wb") as out:
            processes["86Box"] = subprocess.Popen(
                [str(args.box.resolve()), "-N", "-W", "-P", str(work), "-O", str(work / "global.cfg"),
                 "-R", str(args.roms.resolve()), "-L", str(work / "86box.log"),
                 "--automation", f"unix:{work / 'control'}", "-C", str(work / "86box.cfg")],
                cwd=work, env=environment, stdout=out, stderr=subprocess.STDOUT)
        # The guest has found the card and is talking to nobody yet.
        wait_for("the guest to activate the card", lambda: b"A" in logged(), processes, args.timeout)
        if args.firmware:
            with (work / "courier.json").open("wb") as out, (work / "courier.stderr").open("wb") as err:
                processes["modem"] = subprocess.Popen(
                    [str(ROOT / "courier"), "run", str(args.firmware.resolve()), "--serial-socket",
                     f"127.0.0.1:{port}", "--dte-framing", "8N1", "--summary", "--nvram-fixture", "idsdl403",
                     "--board-id", "2", "--dip-preset", "default", "--tick-ms", "5"],
                    cwd=work, env=dict(os.environ, COURIER_EMU_SYNC="0"), stdout=out, stderr=err)

        def finished(start: int) -> bool:
            record = logged()[start:]
            return record.endswith(b"P") or record[-2:-1] == b"F"

        start = 0
        for attempt in ("first start", "after a hard reset"):
            if attempt != "first start":
                start = len(logged())
                assert automation(work / "control", "reset hard")["ok"]
            wait_for(attempt, lambda: finished(start), processes, args.timeout)
            record = logged()[start:]
            print(f"guest, {attempt}:", record.hex(" "), flush=True)
            assert record == PASS, PASS.hex(" ")
        time.sleep(args.hold)
    finally:
        for process in reversed(processes.values()):
            process.terminate()
            try:
                process.wait(15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    assert isolation_checksum(PASS[2:10]) == PASS[10]
    if args.firmware:
        report = json.loads((work / "courier.json").read_text())
        console = report["console"]
        print({key: console[key] for key in ("connections", "received", "sent", "dropped", "lamps", "baud")})
        assert report["error"] is None and console["dropped"] == 0
        assert console["connections"] == 2
    print("PASS")


if __name__ == "__main__":
    main()
