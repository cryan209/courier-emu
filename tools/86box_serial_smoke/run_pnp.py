#!/usr/bin/env python3
"""Boot a real 86Box guest, exercise COM1 DTR/RTS and capture PnP via COM2."""
import argparse
import contextlib
import json
import os
import pty
import select
import tty
from pathlib import Path
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
EXPECTED = b'(\x01$USR0100\\00000000\\MODEM\\PNPC107\\Courier V.Everything EXT0F)'


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--box', type=Path, required=True)
    parser.add_argument('--roms', type=Path, required=True)
    parser.add_argument('--firmware', type=Path, required=True)
    parser.add_argument('--clang', default='clang')
    parser.add_argument('--objcopy', default='llvm-objcopy')
    parser.add_argument('--timeout', type=float, default=120)
    parser.add_argument('--headless', action='store_true', help='request Qt offscreen platform')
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
    socket = d/'modem.sock'
    evidence = d/'guest-output.bin'
    gm, gs = pty.openpty()
    tty.setraw(gs)
    os.set_blocking(gm, False)
    cfg = f'''[Machine]
machine = ibmxt
mem_size = 640
[Video]
gfxcard = cga
[Ports (COM & LPT)]
serial1_enabled = 1
serial1_device = courier
serial2_enabled = 1
serial2_device = pipe
[CourierEmu (COM) #1]
path = {socket}
[Named Pipe (COM) #2]
path = {os.ttyname(gs)}
[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {d/'probe.img'}
fdd_01_writeprot = 1
fdd_02_type = none
'''
    (d/'86box.cfg').write_text(cfg)
    modem = vm = None
    with contextlib.ExitStack() as cleanup:
        cleanup.callback(os.close, gm)
        cleanup.callback(os.close, gs)
        guest_data = bytearray()
        try:
            modem = subprocess.Popen([str(ROOT/'courier'), 'run', str(firmware),
                '--board-id','7','--serial-socket',str(socket),'--summary'],cwd=d,
                stdout=cleanup.enter_context((d/'courier.json').open('wb')),
                stderr=cleanup.enter_context((d/'courier.stderr').open('wb')))
            deadline = time.monotonic()+15
            while not socket.exists() and time.monotonic()<deadline:
                if modem.poll() is not None:
                    raise RuntimeError('modem exited before socket ready')
                time.sleep(.05)
            if not socket.exists():
                raise TimeoutError('modem socket unavailable')
            env = dict(os.environ)
            if args.headless:
                env['QT_QPA_PLATFORM']='offscreen'
            vm = subprocess.Popen([str(box),'-N','-W','-P',str(d),'-O',str(d/'global.cfg'),
                '-R',str(roms),'-V','Courier serial PnP probe','-L',str(d/'86box.log'),str(d/'86box.cfg')],
                cwd=d,env=env,stdout=cleanup.enter_context((d/'86box.stdout').open('wb')),
                stderr=subprocess.STDOUT)
            deadline = time.monotonic()+args.timeout
            while time.monotonic()<deadline:
                if vm.poll() is not None:
                    raise RuntimeError('86Box exited; see 86box.stdout')
                if select.select([gm], [], [], .1)[0]:
                    guest_data.extend(os.read(gm, 8192))
                    evidence.write_bytes(guest_data)
                if EXPECTED in guest_data:
                    break
            else:
                raise TimeoutError('guest did not capture full PnP identifier')
        finally:
            stop(vm)
            stop(modem)
            evidence.write_bytes(guest_data)
    data = evidence.read_bytes()
    assert EXPECTED in data
    assert int(EXPECTED[-3:-1],16) == ((sum(EXPECTED[:-3])+EXPECTED[-1])&255)
    report = json.loads((d/'courier.json').read_text())
    assert report['console']['received'] == 0  # no AT commands or spoofed ID
    print('PASS:',repr(data),flush=True)


if __name__ == '__main__':
    main()
