#!/usr/bin/env python3
"""Boot a guest in 86Box 7.0, exercise COM1 DTR/RTS and capture PnP via COM2.

COM2 is read over 86Box's automation socket: build it with AUTOMATION=ON.
"""
import argparse
import contextlib
import json
import os
import socket
from pathlib import Path
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
EXPECTED = (b'(\x01$USR0100\\00000000\\MODEM\\PNPC107\\Courier V.Everything EXT0F)',
            b'(\x01$USR0054\\00000000\\MODEM\\USR0100\\Courier V.Everything EXT09)')


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def guest_output(control):
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(10)
            client.connect(str(control))
            client.sendall(b'serial read 2\n')
            reply = json.loads(client.makefile().readline())
    except (FileNotFoundError, ConnectionRefusedError):
        return b''  # not up yet
    return bytes.fromhex(reply.get('data', ''))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--box', type=Path, required=True)
    parser.add_argument('--roms', type=Path, required=True)
    parser.add_argument('--firmware', type=Path, required=True)
    parser.add_argument('--clang', default='clang')
    parser.add_argument('--objcopy', default='llvm-objcopy')
    parser.add_argument('--timeout', type=float, default=120)
    parser.add_argument('--headless', action='store_true', help='request Qt offscreen platform')
    parser.add_argument('--hold', type=float, default=0, help='seconds to stay up afterwards')
    args = parser.parse_args()
    box, roms, firmware = (p.expanduser().resolve(strict=True) for p in
                           (args.box, args.roms, args.firmware))
    d = Path(tempfile.mkdtemp(prefix='courier-pnp-', dir='/tmp'))
    print('Evidence directory:', d, flush=True)
    subprocess.run([args.clang, '-target', 'i386-none-elf', '-c', str(HERE/'pnp_probe.S'),
                    '-o', str(d/'probe.o')], check=True)
    subprocess.run([args.objcopy, '-O', 'binary', '-j', '.text', str(d/'probe.o'),
                    str(d/'probe.bin')], check=True)
    program = (d/'probe.bin').read_bytes()
    if len(program) > 510:
        raise ValueError('boot probe exceeds boot sector')
    (d/'probe.img').write_bytes((program.ljust(510,b'\0')+b'\x55\xaa').ljust(360*1024,b'\0'))
    with socket.socket() as spare:
        spare.bind(('127.0.0.1', 0))
        port = spare.getsockname()[1]
    evidence = d/'guest-output.bin'
    cfg = f'''[Machine]
machine = ibmxt
mem_size = 640
[Video]
gfxcard = cga
[Ports (COM & LPT)]
serial1_enabled = 1
serial1_device = courier
serial2_enabled = 1
serial2_device = automation
[USRobotics Courier V.Everything #1]
link = 1
port = {port}
[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {d/'probe.img'}
fdd_01_writeprot = 1
fdd_02_type = none
'''
    (d/'86box.cfg').write_text(cfg)
    modem = vm = None
    with contextlib.ExitStack() as cleanup:
        guest_data = bytearray()
        try:
            modem = subprocess.Popen([str(ROOT/'courier'), 'run', str(firmware),
                '--board-id','7','--serial-socket',f'127.0.0.1:{port}','--summary'],cwd=d,
                stdout=cleanup.enter_context((d/'courier.json').open('wb')),
                stderr=cleanup.enter_context((d/'courier.stderr').open('wb')))
            env = dict(os.environ)
            if args.headless:
                env['QT_QPA_PLATFORM']='offscreen'
            vm = subprocess.Popen([str(box),'-N','-W','-P',str(d),'-O',str(d/'global.cfg'),
                '-R',str(roms),'-V','Courier serial PnP probe','-L',str(d/'86box.log'),
                '--automation',f"unix:{d/'control'}",'-C',str(d/'86box.cfg')],
                cwd=d,env=env,stdout=cleanup.enter_context((d/'86box.stdout').open('wb')),
                stderr=subprocess.STDOUT)
            deadline = time.monotonic()+args.timeout
            while time.monotonic()<deadline:
                if vm.poll() is not None:
                    raise RuntimeError('86Box exited; see 86box.stdout')
                time.sleep(.2)
                guest_data[:] = guest_output(d/'control')
                if any(identifier in guest_data for identifier in EXPECTED):
                    break
            else:
                raise TimeoutError('guest did not capture full PnP identifier')
            time.sleep(args.hold)
        finally:
            stop(vm)
            stop(modem)
            evidence.write_bytes(guest_data)
    data = evidence.read_bytes()
    identifier = next(value for value in EXPECTED if value in data)
    assert int(identifier[-3:-1], 16) == ((sum(identifier[:-3]) + identifier[-1]) & 255)
    report = json.loads((d/'courier.json').read_text())
    assert report['console']['connections'] > 0 and report['console']['control_changes'] > 0
    assert report['console']['received'] == 0  # no AT commands or spoofed ID
    print('PASS:',repr(data),flush=True)


if __name__ == '__main__':
    main()
