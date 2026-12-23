#!/usr/bin/env python3
"""Verify PnP isolation, real UART AT traffic, deactivation and I/O remap."""
from __future__ import annotations
import argparse, json, os, pathlib, pty, select, socket, subprocess, tempfile, time, tty

HERE=pathlib.Path(__file__).resolve().parent
ROOT=HERE.parent.parent
EXPECTED=b'AT\rATI3\rATI4\rATI7\r'
OK=b'\r\nOK\r\n'

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--box',required=True,type=pathlib.Path)
    p.add_argument('--roms',required=True,type=pathlib.Path)
    p.add_argument('--firmware',required=True,type=pathlib.Path)
    p.add_argument('--clang',default='clang')
    p.add_argument('--objcopy',default='llvm-objcopy')
    p.add_argument('--timeout',type=float,default=90)
    p.add_argument('--headless',action='store_true')
    a=p.parse_args()
    d=pathlib.Path(tempfile.mkdtemp(prefix='courier-isa-smoke.',dir='/tmp')); print('Evidence:',d,flush=True)
    a.box=a.box.resolve(); a.roms=a.roms.resolve(); a.firmware=a.firmware.resolve()
    for stem in ('boot','probe'):
        subprocess.run([a.clang,'-target','i386-none-elf','-c',str(HERE/f'{stem}.S'),'-o',str(d/f'{stem}.o')],check=True)
        subprocess.run([a.objcopy,'-O','binary','-j','.text',str(d/f'{stem}.o'),str(d/f'{stem}.bin')],check=True)
    boot=(d/'boot.bin').read_bytes(); payload=(d/'probe.bin').read_bytes()
    assert len(boot)<=510 and len(payload)<=1024
    (d/'probe.img').write_bytes((boot.ljust(510,b'\0')+b'\x55\xaa'+payload.ljust(1024,b'\0')).ljust(360*1024,b'\0'))
    gm,gs=pty.openpty(); tty.setraw(gs); os.set_blocking(gm,False)
    guest_log=bytearray()
    cfg=f'''[General]\nvid_renderer = qt_software\n[Machine]\nmachine = ibmxt\nmem_size = 640\n[Video]\ngfxcard = cga\n[Input devices]\nmouse_type = none\n[Ports (COM & LPT)]\nserial1_enabled = 1\nserial1_device = pipe\nserial2_enabled = 0\ncourier_isa = 9\n[Named Pipe (COM) #1]\npath = {os.ttyname(gs)}\n[CourierEmu (COM) #8]\npath = {d/'box.sock'}\n[Floppy and CD-ROM drives]\nfdd_01_type = 525_2dd\nfdd_01_fn = {d/'probe.img'}\nfdd_01_writeprot = 1\nfdd_02_type = none\n'''
    (d/'86box.cfg').write_text(cfg)
    children=[]; sockets=[]; logs=[]; wire=[bytearray(),bytearray()]
    def log(name):
        f=open(d/name,'wb',buffering=0); logs.append(f); return f
    try:
        worker=subprocess.Popen([str(ROOT/'courier'),'run',str(a.firmware),'--serial-socket',str(d/'worker.sock'),'--dte-framing','8N1','--summary','--nvram-fixture','idsdl403','--board-id','2','--dip-preset','default','--tick-ms','5'],cwd=d,env=dict(os.environ,COURIER_EMU_SYNC='0'),stdout=log('courier.json'),stderr=log('courier.stderr'));children.append(worker)
        deadline=time.monotonic()+15
        while not (d/'worker.sock').exists():
            if worker.poll() is not None or time.monotonic()>deadline: raise RuntimeError('worker socket unavailable')
            time.sleep(.1)
        w=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);sockets.append(w);w.connect(str(d/'worker.sock'))
        srv=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);sockets.append(srv);srv.bind(str(d/'box.sock'));srv.listen(1);srv.settimeout(30)
        env=dict(os.environ)
        if a.headless: env['QT_QPA_PLATFORM']='offscreen'
        vm=subprocess.Popen([str(a.box),'-N','-W','-P',str(d),'-O',str(d/'global.cfg'),'-R',str(a.roms),'-V','Courier internal ISA smoke (isolated)','-L',str(d/'86box.log'),str(d/'86box.cfg')],cwd=d,stdout=log('86box-stdout.log'),stderr=subprocess.STDOUT,env=env); children.append(vm)
        box,_=srv.accept(); sockets.append(box)
        fds=(box,w); [s.setblocking(False) for s in fds]; pending=[bytearray(),bytearray()]
        deadline=time.monotonic()+a.timeout
        while time.monotonic()<deadline:
            rr,ww,_=select.select((*fds,gm),[fd for idx,fd in enumerate(fds) if pending[idx]],[],.1)
            for fd in rr:
                if fd==gm:
                    guest_log.extend(os.read(gm,8192)); (d/'guest-log.bin').write_bytes(guest_log)
                    print('Guest evidence:',guest_log.hex(' '),flush=True)
                    continue
                n=fds.index(fd); data=fd.recv(65536)
                if not data: raise RuntimeError('serial disconnected')
                wire[n].extend(data); pending[1-n].extend(data)
            for fd in ww:
                n=fds.index(fd)
                sent=fd.send(pending[n]); del pending[n][:sent]
            # Wire data are tagged byte pairs. Only tag zero is an actual byte.
            guest=bytes(wire[0][i+1] for i in range(0,len(wire[0])-1,2) if wire[0][i]==0)
            modem=bytes(wire[1][i+1] for i in range(0,len(wire[1])-1,2) if wire[1][i]==0)
            if guest==EXPECTED and modem.count(OK)==4 and guest_log.endswith(b'P') and not any(pending):
                assert b'PARITY=N' in modem and b'WORDLEN=8' in modem
                assert b'Courier V.Everything' in modem
                assert b'Internal' in modem and b'External' not in modem
                assert guest_log == b'BI\x56\x72\x00\x09\x01\x00\x00\x00\xf3\xff\x60A\x01\x02\xff\x60M\x03\x04P'
                checksum=0x6a
                for byte in guest_log[2:10]:
                    for bit in range(8):
                        new=(checksum^(checksum>>1)^(byte>>bit))&1
                        checksum=(checksum>>1)|(new<<7)
                assert checksum==guest_log[10]
                assert 'mapped 03E8 IRQ 4' in (d/'86box.log').read_text()
                assert 'mapped 02E8 IRQ 3' in (d/'86box.log').read_text()
                print('PASS: USR0009 isolated at ISA PnP, COM3→COM4, 4 genuine OKs; bytes',len(guest),len(modem)); break
        else: raise TimeoutError(f'guest {guest!r}, modem {modem[-100:]!r}, guest_log {guest_log.hex()}')
    finally:
        for i,x in enumerate(wire): (d/f'wire-{i}.bin').write_bytes(x)
        for proc in children[::-1]:
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(10)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait()
        for sock in sockets: sock.close()
        for f in logs: f.close()
        os.close(gm); os.close(gs)
    report=json.loads((d/'courier.json').read_text())
    assert report['error'] is None
    assert report['console']['received']==len(EXPECTED)
    assert report['console']['dropped']==report['console']['pending']==0

if __name__=='__main__': main()
