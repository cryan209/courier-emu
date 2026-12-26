#!/usr/bin/env python3
"""A call over SIP between two 86Box machines, one of which is paused in it.

The far end of a real call goes on while a machine is paused, so its modem has
to go on too. The caller's machine is paused for some seconds, during which the
other end keeps sending. Afterwards the call has to be up and the data intact.
With --slow the machine is instead stopped for half of the time, in short turns.
86Box needs to be built with AUTOMATION=ON.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import pathlib
import re
import socket
import struct
import subprocess
import tempfile
import threading
import time

from services import HERE, Modem, dial


def udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as spare:
        spare.bind(("127.0.0.1", 0))
        return spare.getsockname()[1]


def tcp_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as spare:
        return spare.getsockname()[1]


class Adapter:
    """Between the two, and as strict as a telephone adapter: sound goes on every
    20 ms, with silence for what is late, and what is too much is dropped."""

    def __init__(self, near: int, far: int) -> None:
        self.sip = [socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(2)]
        self.rtp = [socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(2)]
        for each in self.sip + self.rtp:
            each.bind(("127.0.0.1", 0))
        self.ports = [each.getsockname()[1] for each in self.sip]
        self.ends = [near, far]
        self.media = [0, 0]
        self.queue: list[list[bytes]] = [[], []]
        self.silent, self.dropped, self.counting = [0, 0], [0, 0], False
        for side in range(2):
            for work in (self.signals, self.listen, self.play):
                threading.Thread(target=work, args=(side,), daemon=True).start()

    @staticmethod
    def receive(each: socket.socket) -> bytes:
        while True:
            with contextlib.suppress(ConnectionResetError):  # Windows, of something sent to a closed port
                return each.recv(65536)

    def signals(self, side: int) -> None:
        while True:
            data = self.receive(self.sip[side])
            head, _, body = data.partition(b"\r\n\r\n")
            if found := re.search(rb"m=audio (\d+)", body):
                self.media[side] = int(found[1])
                body = body.replace(found[0], b"m=audio %d" % self.rtp[1 - side].getsockname()[1])
                head = re.sub(rb"(?im)^(content-length|l)\s*:.*?$", b"Content-Length: %d" % len(body) + b"\r", head + b"\r").rstrip(b"\r")
            self.sip[1 - side].sendto(head + b"\r\n\r\n" + body, ("127.0.0.1", self.ends[1 - side]))

    def listen(self, side: int) -> None:
        while True:
            data = self.receive(self.rtp[side])
            self.queue[side].append(data[12:])

    def play(self, side: int) -> None:
        queue, started, count = self.queue[side], False, 0
        due = time.monotonic()
        while True:
            due += 0.02
            time.sleep(max(0, due - time.monotonic()))
            started = started or len(queue) >= 5
            if not started or not self.media[1 - side]:
                continue
            if len(queue) > 15:
                self.dropped[side] += self.counting * (len(queue) - 5)
                del queue[:-5]
            if not queue:
                self.silent[side] += self.counting
            sound = queue.pop(0) if queue else b"\xff" * 160
            count += 1
            self.rtp[1 - side].sendto(struct.pack("!BBHII", 0x80, 0, count & 0xFFFF, count * 160, side + 1) + sound, ("127.0.0.1", self.media[1 - side]))


class Machine:
    def __init__(self, args: argparse.Namespace, work: pathlib.Path, image: pathlib.Path, own: int, other: int) -> None:
        work.mkdir()
        self.modem = Modem()
        self.work = work
        self.port = tcp_port()  # for commands, on Windows
        self.client = None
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
serial2_device = {self.modem.device}
{self.modem.config}[USRobotics Courier V.Everything #1]
line = 3
sip_server = 127.0.0.1:{other}
sip_port = {own}
[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {image}
fdd_01_writeprot = 1
""")
        with (work / "86box.stdout").open("wb") as out:
            self.box = subprocess.Popen(
                [str(args.box.resolve()), "-N", "-W", "-P", str(work), "-O", str(work / "global.cfg"),
                 "-R", str(args.roms.resolve()), "-L", str(work / "86box.log"),
                 "--automation", f"unix:{work / 'control'}" if os.name == "posix" else f"tcp:{self.port}", "-C", str(work / "86box.cfg")],
                cwd=work, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), stdout=out, stderr=subprocess.STDOUT)
        self.modem.opened(self.box)

    def tell(self, command: str) -> dict:
        if not self.client:
            if os.name == "posix":
                self.client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.client.connect(str(self.work / "control"))
            else:
                self.client = socket.create_connection(("127.0.0.1", self.port))
            self.client.settimeout(20)
            self.answers = self.client.makefile()
            if os.name != "posix":
                self.tell("auth " + (self.work / "automation.token").read_text().strip())
        self.client.sendall(command.encode() + b"\n")
        answer = json.loads(self.answers.readline())
        assert answer["ok"], answer
        return answer


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--box", required=True, type=pathlib.Path)
    parser.add_argument("--roms", required=True, type=pathlib.Path)
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    parser.add_argument("--pause", type=float, default=30)
    parser.add_argument("--after", type=float, default=30, help="seconds for the rest of the data")
    parser.add_argument("--slow", action="store_true")
    parser.add_argument("--no-rts", action="store_true", help="have this end's modem ignore RTS")
    parser.add_argument("--running", action="store_true", help="do not pause it after all")
    args = parser.parse_args()
    work = pathlib.Path(tempfile.mkdtemp(prefix="courier-pause.", dir="/tmp" if os.name == "posix" else None))
    print("evidence:", work, flush=True)
    parts = []
    for source in (HERE.parent / "86box_isa_smoke" / "boot.S", HERE / "bridge.S"):
        stem = work / source.stem
        subprocess.run([args.clang, "-target", "i386-none-elf", "-c", str(source), "-o", f"{stem}.o"], check=True)
        subprocess.run([args.objcopy, "-O", "binary", "-j", ".text", f"{stem}.o", f"{stem}.bin"], check=True)
        parts.append(pathlib.Path(f"{stem}.bin").read_bytes())
    image = work / "guest.img"
    image.write_bytes((parts[0].ljust(510, b"\0") + b"\x55\xaa" + parts[1]).ljust(360 * 1024, b"\0"))
    ports = udp_port(), udp_port()
    adapter = Adapter(*ports)
    far = Machine(args, work / "far", image, ports[1], adapter.ports[1])
    near = Machine(args, work / "near", image, ports[0], adapter.ports[0])
    try:
        answered: list[str] = []

        def answer() -> None:
            answered.append(dial(far.modem, ""))

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        time.sleep(6)  # the other end has to be ready for the call
        rate = dial(near.modem, "5550102", "&R1" if args.no_rts else "")
        thread.join(20)
        assert rate and answered, f"no connection: {rate!r}, {answered}"
        print("connected:", rate, "/", answered[0], flush=True)
        time.sleep(3)
        # Numbered lines, so that a gap shows. The far end sends all the time.
        lines = [f"line {n:05d} of the far end's data\r\n".encode() for n in range(min(400, int(args.pause * 20)))]  # what the guest's buffer holds

        def send() -> None:
            for line in lines:
                far.modem.write(line)
                time.sleep(0.01)

        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        end = time.monotonic() + args.pause
        adapter.counting = True
        if args.slow:
            while time.monotonic() < end:
                for command in ("hold", "release"):
                    near.tell(command)
                    turn = time.monotonic() + 0.2
                    while (left := turn - time.monotonic()) > 0:  # 86Box waits if nobody reads this
                        near.modem.fill(left)
        else:
            if not args.running:
                near.tell("hold")
            while (left := end - time.monotonic()) > 0:
                far.modem.fill(min(left, 0.05))
                near.modem.fill(0.01)
                assert b"NO CARRIER" not in far.modem.buffer, f"the far end lost the call, {left:.0f} s before the end of the pause"
            held = not far.tell("ior 0x3fe 1")["values"][0] & 0x10
            print("the far end's modem", "has its computer wait" if held else "still takes data", flush=True)
            if not args.running:
                near.tell("release")
        want = b"".join(lines)
        print(f"packets late from this end {adapter.silent[0]}, from the far end {adapter.silent[1]}; too many {adapter.dropped}", flush=True)
        stop = time.monotonic() + args.pause + args.after
        while want not in near.modem.buffer and b"NO CARRIER" not in near.modem.buffer and time.monotonic() < stop:
            near.modem.fill(0.5)
        far.modem.fill(0.1)
        got = near.modem.buffer
        (work / "received").write_bytes(got)
        (work / "sent").write_bytes(want)
        assert b"NO CARRIER" not in far.modem.buffer, f"the far end lost the call; {len(got)} of {len(want)} bytes came"
        assert b"NO CARRIER" not in got, f"this end lost the call; {len(got)} of {len(want)} bytes came"
        assert want in got, f"{len(got)} of {len(want)} bytes came, or not intact"
        near.modem.write(b"and back again\r\n")
        far.modem.until(b"and back again\r\n", wait=20)
        print(f"PASS: {len(want)} bytes intact and the call still up")
    except AssertionError as error:
        raise SystemExit(f"FAIL: {error}")
    finally:
        for machine in (near, far):
            machine.box.kill()
            machine.box.wait()


if __name__ == "__main__":
    main()
