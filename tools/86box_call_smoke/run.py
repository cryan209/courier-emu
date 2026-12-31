#!/usr/bin/env python3
"""A telephone call between two Couriers in one 86Box 7.0 machine.

86Box runs both modems and the exchange between them. The guest dials from COM1
to COM2 and each end sends the other 2000 bytes by default, which have to arrive intact.
With --outside there is one modem, in a call with 86Box's software modem, which
passes the data on to this program over TCP. With --machines the two Couriers are
in two 86Box machines, and the logs of the called one are in the directory "called".
An I-modem answers only with S0=1. Between two of them give --setup '*V2=1' as well as
--called-setup S0=1, or their firmware leaves it to chance whether a V.120 call connects.
The ROM directory needs modem/courier/ as well as the machine's own.
Use --firmware sportster or --called-firmware sportster for the internal Vi,
which also needs modem/sportster/vi33600.bin and a build with Sportster support.
The external Sportsters' names are those of 86Box's settings, as 839_v4_11_3 or
voice_v12_1_0, and need modem/sportster/ and a build that has them.
Use pcmcia for the Courier V.Everything PC Card (courier716_pcmcia.bin).
It needs --at, --port-speed 115200 and an 86Box build with the card.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
DISK = """[Storage controllers]
hdc_1 = ide_isa
[Hard disks]
hdd_01_fn = hd.img
hdd_01_ide_channel = 0:0
hdd_01_parameters = 63, 16, 130, 0, ide"""  # the CMOS file has it, and the BIOS waits for it
DEVICES = (("courier", "USRobotics Courier V.Everything"), ("courier_hst", "USRobotics Courier HST Dual Standard (1991)"),
           ("sportster", "US Robotics Sportster"))
SPORTSTERS = ("839_", "5686_", "56k_", "voice_", "message_")  # the external ones
OUTSIDE = {None: 0, "tone": 1, "busy": 1, "pulse": 2, "incoming": 3}  # as in call.S


def assemble(args: argparse.Namespace, work: pathlib.Path, outside: int, cards: int = 0) -> pathlib.Path:
    parts = []
    (work / "setup.txt").write_text(args.setup)
    (work / "called.txt").write_text(args.called_setup if args.called_setup is not None else args.setup)
    for source in (HERE.parent / "86box_isa_smoke" / "boot.S", HERE / "call.S"):
        stem = work / source.stem
        subprocess.run([args.clang, "-target", "i386-none-elf", f"-Wa,-defsym,OUTSIDE={outside}",
                        f"-Wa,-defsym,COUNT={args.count}", f"-Wa,-defsym,DIVISOR={115200 // args.port_speed}",
                        f"-Wa,-defsym,CARDS={cards}", f"-Wa,-I{work}", "-c", str(source), "-o", f"{stem}.o"], check=True)
        subprocess.run([args.objcopy, "-O", "binary", "-j", ".text", f"{stem}.o", f"{stem}.bin"], check=True)
        parts.append(pathlib.Path(f"{stem}.bin").read_bytes())
    assert len(parts[0]) <= 510 and len(parts[1]) <= 1024
    image = work / "call.img"
    image.write_bytes((parts[0].ljust(510, b"\0") + b"\x55\xaa" + parts[1]).ljust((1440 if args.at else 360) * 1024, b"\0"))
    return image


def modem_config(firmware: tuple[str, str], first: str, second: str, direct: bool) -> tuple[str, str]:
    ports, devices, sockets = [], [], []
    if second and firmware == ("sportster", "sportster"):
        raise ValueError("a machine has room for one Sportster: use --machines")
    for port, (version, lines) in enumerate(zip(firmware, (first, second)), 1):
        enabled = port == 1 or bool(lines)
        ports.append(f"serial{port}_enabled = {int(enabled and version not in ('sportster', 'pcmcia'))}")
        if not enabled:
            continue
        if version == "pcmcia":
            sockets.append(f"socket_{'ab'[port - 1]} = courier_pcmcia")
            devices.append(f"""[USRobotics Courier V.Everything PCMCIA #{port}]
firmware = sdl0716
{lines}""")
        elif version == "sportster":
            devices.append(f"""[Other peripherals]
courier_isa_enabled = 1
[US Robotics Internal Modem]
firmware = sportster_v10
base = {('03f8', '02f8')[port - 1]}
irq = {(4, 3)[port - 1]}
{lines}""")
        else:
            driver, name = DEVICES[2 if version.startswith(SPORTSTERS) else version == "hst"]
            ports.append(f"serial{port}_device = {driver}")
            devices.append(f"""[{name} #{port}]
direct = {int(direct)}
firmware = {'sup0305' if version == 'hst' else version}
{lines}""")
    if sockets:
        devices.extend(("[PCMCIA]\ncontroller = pcic_pd6722", *sockets))
    return "\n".join(ports), "\n".join(devices)


def start(args: argparse.Namespace, work: pathlib.Path, outside: int, first: str, second: str = "") -> subprocess.Popen:
    """A machine with one modem or two, and the lines of their configurations."""
    firmware = (args.firmware, args.called_firmware or args.firmware)
    ports, devices = modem_config(firmware, first, second, args.direct)
    cards = int(firmware[0] == "pcmcia") | (2 if second and firmware[1] == "pcmcia" else 0)
    if args.at or args.settings or args.called_settings or args.flash:
        (work / "nvr").mkdir()
    if args.flash:
        model, _, version = args.firmware.rpartition("v")  # "25_v403" is of courier403_25.bin
        name = f"imodem_imodem{version}" if model == "imodem_" else f"courier{version}{'_' + model[:-1] if model else ''}"
        shutil.copy(args.flash, work / "nvr" / f"courier_com1_{name}.bin")
    for port, (version, settings) in enumerate(zip(firmware, (args.settings, args.called_settings)), 1):
        if not settings or (port == 2 and not second):
            continue
        board = "_imodem" if version.startswith("imodem") else "_v92" if port == 1 and settings.stat().st_size > 512 else ""
        name = "sportster_isa.nvr" if version == "sportster" else f"courier_com{port}{board}.nvr"
        shutil.copy(settings, work / "nvr" / name)
    if args.at:
        shutil.copy(args.at, work / "nvr" / "325ax.nvr")
        with (work / "hd.img").open("wb") as disk:
            disk.truncate(63 * 16 * 130 * 512)
    (work / "86box.cfg").write_text(f"""[General]
sound_muted = 1
vid_renderer = qt_software
[Machine]
{'''machine = 325ax
cpu_family = cx486srx2
cpu_speed = 50000000
cpu_multi = 2
mem_size = 8192''' if args.at else '''machine = ibmxt
mem_size = 64'''}
[Video]
gfxcard = {'vga' if args.at else 'cga'}
[Ports (COM & LPT)]
serial_board = isa_serial_16550
{ports}
lpt1_enabled = 1
lpt1_device = file
[File (LPT) #1]
path = {work / 'guest.log'}
append = 1
flush = 1
{devices}
{DISK if args.at else ''}
[Floppy and CD-ROM drives]
fdd_01_type = {'35_2hd' if args.at else '525_2dd'}
fdd_01_fn = {assemble(args, work, outside, cards)}
fdd_01_writeprot = 1
""")
    # The static Qt of a Windows build has no platform but its own.
    environment = dict(os.environ) if os.name == "nt" else dict(os.environ, QT_QPA_PLATFORM="offscreen")
    with (work / "86box.stdout").open("wb") as out:
        return subprocess.Popen(
            [str(args.box.resolve()), "-N", "-W", "-P", str(work), "-O", str(work / "global.cfg"),
             "-R", str(args.roms.resolve()), "-L", str(work / "86box.log"), "-C", str(work / "86box.cfg")],
            cwd=work, env=environment, stdout=out, stderr=subprocess.STDOUT)


def check_overruns(record: bytes) -> None:
    # Ignore a trailing tag until the guest writes its status byte.
    tags = record[:len(record) & ~1:2]
    if (index := tags.find(b"\x05")) >= 0:
        raise RuntimeError(f"PC Card initialization failed in socket {'AB'[record[2 * index + 1]]}")
    for tag in (3, 4):
        index = tags.find(bytes([tag]))
        if index >= 0:
            raise RuntimeError(f"COM{tag - 2} UART overrun at record {index}, LSR={record[2 * index + 1]:#04x}")


def heard(work: pathlib.Path, port: int) -> bytes:
    log = work / "guest.log"
    record = log.read_bytes() if log.exists() else b""
    check_overruns(record)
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
    parser.add_argument("--standard", choices=("v92", "v90", "x2", "v34"), default="v90")
    parser.add_argument("--firmware", default="v403", help="the modems' version, such as v767 or v92_3453c, hst for the modem of 1991, or sportster for the internal Sportster Vi")
    parser.add_argument("--called-firmware", help="the second modem's, if it has another")
    parser.add_argument("--setup", default="", help="commands for the modems before the call, without AT, such as B1 for HST")
    parser.add_argument("--flash", type=pathlib.Path, help="what COM1's modem has updated its firmware to")
    parser.add_argument("--settings", type=pathlib.Path, help="what the first modem has stored, as 86Box's settings window exports it")
    parser.add_argument("--called-settings", type=pathlib.Path, help="the second modem's exported settings")
    parser.add_argument("--called-setup", help="the second modem's, if it has others")
    parser.add_argument("--connect", default="", help="what CONNECT has to say, such as 16800/ARQ/HST")
    parser.add_argument("--port-speed", type=int, default=9600, help="of the guest's ports; a modem connects no faster")
    parser.add_argument("--at", type=pathlib.Path, help="a faster computer, which fast ports need: the CMOS file of a 325ax with 8 MB, a 1.44 MB drive and a hard disk of 130/16/63")
    parser.add_argument("--timeout", type=float, default=80)
    parser.add_argument("--count", type=int, default=2000, help="bytes per direction (1 to 65535)")
    args = parser.parse_args()
    if not 1 <= args.count <= 65535:
        parser.error("--count must fit the guest's unsigned 16-bit counter (1 to 65535)")
    called_firmware = args.called_firmware or args.firmware
    if args.machines and args.outside:
        parser.error("--machines and --outside are mutually exclusive")
    if not (args.machines or args.outside) and args.firmware == called_firmware == "sportster":
        parser.error("a machine has room for one Sportster: use --machines")
    if args.firmware in ("sportster", "pcmcia") and args.flash:
        parser.error("--flash only supports desktop Courier firmware")
    if args.firmware == "pcmcia" or (not args.outside and called_firmware == "pcmcia"):
        if not args.at or args.port_speed != 115200:
            parser.error("pcmcia needs --at and --port-speed 115200")
        if args.direct or (args.firmware == "pcmcia" and args.settings) or (called_firmware == "pcmcia" and args.called_settings):
            parser.error("pcmcia does not support --direct or exported settings")

    work = pathlib.Path(tempfile.mkdtemp(prefix="courier-call.", dir="/tmp" if os.name == "posix" else None))
    print("evidence:", work, flush=True)
    caller = bytes((n + (n >> 8)) & 0xFF for n in range(args.count))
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
modem_standard = {dict(v34=6, x2=8, v90=9, v92=10)[args.standard]}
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
        expected = (caller, caller)
        called = work / "called"
        called.mkdir()
        # Its one modem is on COM1, but is still the second of the call.
        second = argparse.Namespace(**vars(args))
        second.firmware = called_firmware
        second.setup = args.called_setup if args.called_setup is not None else args.setup
        second.settings = args.called_settings
        second.flash = None
        boxes = [start(second, called, OUTSIDE["incoming"], "number = 5550102\nothers = 1"),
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
        assert all(b"CONNECT " + args.connect.encode() in said[port] for port in ports), f"not connected as {args.connect}"
        assert all(said[port].index(b"CONNECT") < said[port].index(expected[port]) for port in ports), "data came before CONNECT"
    print(f"PASS in {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
