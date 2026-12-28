"""Two SUP0305/DSP0529 boards connected through a sampled telephone line.

This experimental harness runs the unmodified original ROMs. It only
supplies dial tone and a delayed/attenuated PCM wire. It does not inject
training messages or claim CONNECT when the original controller did not.
"""
import argparse
from collections import Counter
import math
from pathlib import Path
import subprocess
import sys

if __package__:
    from .hst_pair import IDLE, PCM_RATE, read_profile, write_pcm, select_dsp
else:
    from hst_pair import IDLE, PCM_RATE, read_profile, write_pcm, select_dsp


class ToneReports:
    """Observe the BA6Fh input condition without changing either ROM."""
    def __init__(self):
        self.run = self.longest = 0
        self.first_sample = {}

    def observe(self, reply, sample):
        if reply >> 8 != 0x0b:
            return
        if reply & 0x41 != 0x41:
            self.run = 0
            return
        self.run += 1
        self.longest = max(self.longest, self.run)
        if self.run in (30, 42):
            self.first_sample.setdefault(self.run, sample)


def decode_v21(bits):
    """Sample 8N1 at eight polls per bit, starting at each falling edge."""
    result = bytearray()
    pos = 0
    while True:
        start = bits.find('10', pos) + 1
        if not start or start + 76 >= len(bits):
            return bytes(result)
        pos = start
        if bits[start + 4] == '0' and bits[start + 76] == '1':
            result.append(sum(int(bits[start + 12 + 8 * j]) << j for j in range(8)))
            pos = start + 76


def run(args):
    args.trace_dir.mkdir(parents=True, exist_ok=False)
    image = args.dsp.read_bytes()
    tx = [[], []]
    wire = [Counter(), Counter()]
    tones = [ToneReports(), ToneReports()]
    dialtone = True

    def sample(side, n):
        if side == 0 and dialtone:
            return round(2400 * (math.sin(2 * math.pi * 350 * n / PCM_RATE)
                                 + math.sin(2 * math.pi * 440 * n / PCM_RATE)))
        if n < args.delay:
            return 0
        if n - args.delay >= len(tx[1 - side]):
            # This must remain visible: a sequence-dependent clock mismatch
            # is not an ordinary zero on the telephone line.
            wire[side]['underrun'] += 1
            return 0
        wire[side]['samples'] += 1
        return round(tx[1 - side][n - args.delay] * args.gain)

    dsp_type = select_dsp(args)
    dsp = [dsp_type(image, pcm_input=lambda n, i=i: sample(i, n),
               pcm_output=tx[i].append, preserve_reply_bit6=True) for i in range(2)]
    cpus, logs = [], []
    profiles = [read_profile(args.caller_settings), read_profile(args.answerer_settings)]
    active = [True, True]
    results = [None, None]
    connected = [False, False]
    received = [b'', b'']

    def step(i):
        nonlocal dialtone
        cpu = cpus[i]
        for line in cpu.stdout:
            if line == '@profile\n':
                print(profiles[i].hex(), file=cpu.stdin, flush=True)
                continue
            if not line.startswith('@') or line.startswith('@saved'):
                logs[i].write(line)
                logs[i].flush()
                if line.startswith('IOP RX bits: '):
                    received[i] = decode_v21(line.split(': ', 1)[1].strip())
                if line.strip() == 'CONNECT' or line.startswith('CONNECT '):
                    connected[i] = True
                continue
            word = int(line[1:], 16)
            # The original dialing sequence sends 0D3F after its digits.
            # Remove the local exchange dialtone; the only RX thereafter
            # is the remote board's captured PCM.
            if i == 0 and word == 0x0d3f:
                dialtone = False
            reply = dsp[i].exchange(word)
            tones[i].observe(reply, len(tx[i]))
            if word != IDLE or (reply & 0xff3f) != 0x3f3f:
                print(f'{i} at {len(tx[i]) / PCM_RATE:.4f}: {word:04x} => {reply:04x}',
                      file=logs[i], flush=True)
            print(f'{reply:04x}', file=cpu.stdin, flush=True)
            return True
        return False

    try:
        for i, commands in enumerate((args.caller_setup + ['ATDT' + args.number],
                                      args.answerer_setup + ['ATA'])):
            cmd = [str(args.probe.resolve()), str(args.rom), str(args.period),
                   '--dsp-link', '--tail-steps', str(args.tail_steps)]
            if args.v21_check:
                cmd.extend(['--v21-send', args.v21_check[i]])
            cmd.extend(commands)
            cpus.append(subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, text=True))
            logs.append((args.trace_dir / f'board-{i}.log').open('w'))
        frame = 0
        while any(active):
            for i in range(2):
                if active[i]:
                    active[i] = step(i)
            if frame % 1000 == 0:
                print('frame', frame, 'samples', list(map(len, tx)),
                      'wire', wire, 'dialtone', dialtone, flush=True)
            frame += 1
    finally:
        for i, cpu in enumerate(cpus):
            if cpu.poll() is None:
                # EOF has already been observed for normal completion.
                # On exception terminate only this harness's own children.
                if active[i]:
                    cpu.terminate()
            results[i] = cpu.wait()
            if cpu.stdin:
                cpu.stdin.close()
            if cpu.stdout:
                cpu.stdout.close()
            print('side', i, 'status', results[i], 'samples', len(tx[i]),
                  'wire', wire[i], flush=True)
            print('side', i, 'longest qualifying 0B run', tones[i].longest,
                  'first threshold samples', tones[i].first_sample, flush=True)
            write_pcm(args.trace_dir / f'board-{i}.wav', tx[i])
        for log in logs:
            log.close()
    if dialtone:
        print('Caller did not reach the post-dial phase.', file=sys.stderr)
    if any(w['underrun'] for w in wire):
        print('PCM continuity failed; do not qualify the connection.', file=sys.stderr)
    print('Original controller CONNECT reports:', connected, flush=True)
    if args.v21_check:
        for i, data in enumerate(received):
            (args.trace_dir / f'board-{i}.rx').write_bytes(data)
            print(f'Board {i} received {data!r}')
        if received != [message.encode('ascii') for message in reversed(args.v21_check)]:
            print('V.21 payload mismatch', file=sys.stderr)
            return 1
    return int(dialtone or not all(connected) or any(results) or any(w['underrun'] for w in wire))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('probe', type=Path)
    parser.add_argument('rom', type=Path)
    parser.add_argument('dsp', type=Path)
    parser.add_argument('trace_dir', type=Path)
    parser.add_argument('--number', default='123')
    parser.add_argument('--period', type=int, default=4096)
    parser.add_argument('--tail-steps', type=int)
    parser.add_argument('--delay', type=int)
    parser.add_argument('--gain', type=float, default=0.5)
    parser.add_argument('--caller-settings', type=Path)
    parser.add_argument('--answerer-settings', type=Path)
    parser.add_argument('--caller-setup', action='append', default=[])
    parser.add_argument('--answerer-setup', action='append', default=[])
    parser.add_argument('--native-dsp', type=Path, help='locally built courier_hst_dsp shared library')
    parser.add_argument('--native-no-timer', action='store_true', help='diagnostic control with C25 timer disabled')
    parser.add_argument('--clock-serial', action='store_true',
                        help='clock the native codec on transmit edges at fixed DSP cycle intervals')
    parser.add_argument('--v21-check', nargs=2, metavar=('CALLER', 'ANSWERER'),
                        help='send two ASCII messages and verify the opposite IOP receives each exactly')
    args = parser.parse_args()
    if args.tail_steps is None:
        args.tail_steps = 14000000 if args.v21_check else 4700000
    if args.delay is None:
        args.delay = 2048 if args.v21_check else 512
    if args.v21_check:
        if any(not s or not s.isascii() for s in args.v21_check):
            parser.error('expected two nonempty ASCII messages')
        args.clock_serial = True
        args.caller_setup.append('ATS27=1')
        args.answerer_setup.append('ATS27=1')
    if args.clock_serial and (not args.native_dsp or args.native_no_timer):
        parser.error('serial clock requires --native-dsp with timer enabled')
    if args.native_no_timer and args.native_dsp is None:
        parser.error('--native-no-timer requires --native-dsp')
    if not args.number.isascii() or not args.number.isdigit() or len(args.number) > 37:
        parser.error('number must contain 1-37 digits')
    if not 300000 <= args.tail_steps <= 50000000 or args.period < 12:
        parser.error('invalid controller timing budget')
    if args.delay < 16 or not 0 <= args.gain <= 1:
        parser.error('delay must be at least 16 samples, gain within 0..1')
    for cmd in args.caller_setup + args.answerer_setup:
        if not cmd.startswith('AT') or not cmd.isascii() or not cmd.isprintable() or len(cmd) > 42:
            parser.error('setup must be an AT command up to 42 characters')
    try:
        return run(args)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    sys.exit(main())
