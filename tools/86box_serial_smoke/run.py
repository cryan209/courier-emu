#!/usr/bin/env python3
"""Exercise CourierEmu from a real 86Box guest COM1, not a host AT test."""
import argparse
import contextlib
import errno
import json
import os
from pathlib import Path
import pty
import re
import select
import subprocess
import tempfile
import time
import tty

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
COMMANDS = b"AT\rATI3\rATI4\rATI7\rATS0?\rAT\r"
OK = b"\r\nOK\r\n"


def stop(proc):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--box", type=Path, required=True, help="86Box 6.0 executable")
    parser.add_argument("--roms", type=Path, required=True)
    parser.add_argument("--firmware", type=Path, required=True)
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    parser.add_argument("--timeout", type=float, default=120)
    args = parser.parse_args()
    box, roms, firmware = (p.expanduser().resolve(strict=True) for p in
                           (args.box, args.roms, args.firmware))
    d = Path(tempfile.mkdtemp(prefix="courier-86box-"))
    print("Evidence directory:", d, flush=True)
    subprocess.run([args.clang, "-target", "i386-none-elf", "-c", str(HERE / "probe.S"),
                    "-o", str(d / "probe.o")], check=True)
    subprocess.run([args.objcopy, "-O", "binary", "-j", ".text", str(d / "probe.o"),
                    str(d / "probe.bin")], check=True)
    program = (d / "probe.bin").read_bytes()
    if len(program) > 510:
        raise ValueError("boot probe exceeds the boot sector")
    (d / "probe.img").write_bytes((program.ljust(510, b"\0") + b"\x55\xaa")
                                      .ljust(360 * 1024, b"\0"))
    courier = vm = None
    received = bytearray()
    sent = bytearray()
    with contextlib.ExitStack() as cleanup:
        try:
            report = cleanup.enter_context((d / "courier-report.json").open("wb"))
            stderr = cleanup.enter_context((d / "courier-stderr.log").open("wb"))
            vm_log = cleanup.enter_context((d / "86box-stdout.log").open("wb"))
            courier = subprocess.Popen([str(ROOT / "courier"), "run", str(firmware),
                                        "--serial-pty", "--dte-framing", "8N1", "--summary"],
                                       cwd=d, env=dict(os.environ, COURIER_EMU_SYNC="0"),
                                       stdout=report, stderr=stderr)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                match = re.search(r"serial console on (\S+)", (d / "courier-stderr.log").read_text())
                if match:
                    break
                if courier.poll() is not None:
                    raise RuntimeError("CourierEmu exited before opening its PTY")
                time.sleep(.1)
            else:
                raise TimeoutError("CourierEmu PTY unavailable")
            cf = os.open(match[1], os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            cleanup.callback(os.close, cf)
            tty.setraw(cf)
            gm, gs = pty.openpty()
            cleanup.callback(os.close, gm)
            cleanup.callback(os.close, gs)
            tty.setraw(gs)
            os.set_blocking(gm, False)
            # Named Pipe auto mode recognizes a POSIX character device (6.0).
            cfg = f"""[Machine]
machine = ibmxt
mem_size = 640
[Video]
gfxcard = cga
[Ports (COM & LPT)]
serial1_enabled = 1
serial1_device = pipe
serial2_enabled = 0
[Named Pipe (COM) #1]
path = {os.ttyname(gs)}
[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {d / 'probe.img'}
fdd_01_writeprot = 1
fdd_02_type = none
"""
            (d / "86box.cfg").write_text(cfg)
            vm = subprocess.Popen([str(box), "-N", "-W", "-P", str(d),
                                   "-O", str(d / "global.cfg"), "-R", str(roms),
                                   "-V", "Courier serial smoke test", "-L", str(d / "86box.log"),
                                   str(d / "86box.cfg")], cwd=d,
                                  stdout=vm_log, stderr=subprocess.STDOUT)
            streams = {cf: received, gm: sent}
            pending = {cf: bytearray(), gm: bytearray()}
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                if courier.poll() is not None or vm.poll() is not None:
                    raise RuntimeError("Test process exited early")
                readable, writable, _ = select.select(
                    [cf, gm], [fd for fd in pending if pending[fd]], [], .1)
                for fd in readable:
                    try:
                        data = os.read(fd, 4096)
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            raise RuntimeError("PTY disconnected") from exc
                        raise
                    if data:
                        streams[fd].extend(data)
                        pending[gm if fd == cf else cf].extend(data)
                for fd in writable:
                    try:
                        count = os.write(fd, pending[fd])
                    except BlockingIOError:
                        continue
                    del pending[fd][:count]
                if sent == COMMANDS and received.count(OK) == 6 and not any(pending.values()):
                    break
            else:
                raise TimeoutError("Guest did not finish all six AT exchanges")
        finally:
            stop(vm)
            stop(courier)
            (d / "guest-to-courier.bin").write_bytes(sent)
            (d / "courier-to-guest.bin").write_bytes(received)

    # Each subsequent command requires the guest to have seen a complete OK.
    # These checks reject spurious matches such as the substring in ON HOOK.
    if not all(token in received for token in (
        b"USRobotics Courier", b"PARITY=N", b"WORDLEN=8",
        b"Configuration Profile", b"ATS0?")):
        raise RuntimeError("Missing expected genuine firmware response")
    console = json.loads((d / "courier-report.json").read_text())["console"]
    if (console["received"], console["sent"], console["dropped"], console["pending"]) != (
            len(sent), len(received), 0, 0):
        raise RuntimeError(f"Unexpected Courier byte counters: {console}")
    result = dict(guest_bytes=len(sent), courier_bytes=len(received),
                  complete_ok_lines=received.count(OK), console=console)
    (d / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print("PASS:", json.dumps(result))


if __name__ == "__main__":
    main()
