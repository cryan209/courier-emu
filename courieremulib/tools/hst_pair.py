"""Run the SUP0305 controller probe with an external modem-emu C25 core."""
import argparse
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys
import wave
from tempfile import NamedTemporaryFile


DSP0529_SHA256 = 'fbec52575b91142dde70e4f511bc66c9606d922bb07c46e4e171ed5def10dcf4'
IDLE = 0x7f3f
PCM_RATE = 9600


class ShiftLink:
    """13-bit serial interface inferred from DSP0529 E451 and E42D."""

    def __init__(self, preserve_reply_bit6=False):
        self.preserve_reply_bit6 = preserve_reply_bit6
        self.command = IDLE
        self.remaining = 0
        self.shift_in = self.shift_out = self.sent = 0
        self.reply = None

    def read_bit(self, pc):
        if not self.remaining:
            self.shift_in = ((self.command >> 8) & 0x7f) << 6 | (self.command & 0x3f)
            self.command = IDLE
            self.remaining = 13
        self.remaining -= 1
        return ((self.shift_in >> self.remaining) & 1) << 15

    def write_bit(self, value, pc):
        self.shift_out = (self.shift_out << 1) | (value >> 15)
        self.sent += 1
        if self.sent == 13:
            # The DSP sends six status bits followed by seven data bits.
            # Legacy direct probes ignore data bit 6, but the supervisor's
            # tone handler at BA6F explicitly tests it. Never truncate the
            # physical link to the controller.
            mask = 0x7f if self.preserve_reply_bit6 else 0x3f
            self.reply = ((self.shift_out >> 7) << 8) | (self.shift_out & mask)
            self.shift_out = self.sent = 0


def make_core(image, link):
    from modem_emu.cores.c25 import C25

    class DualStandard(C25):
        def wr(self, address, value):
            # Startup clears E000..FFFF then copies the interrupt handlers
            # through data space. The vectors branch to them in program space.
            if 0xe000 <= address <= 0xffff:
                self.pm[address] = value & 0xffff
            super().wr(address, value)

    core = DualStandard(struct.unpack('>65536H', image))
    core.bio = lambda: False
    core.inp[1] = lambda pc: 0xffff
    core.inp[6] = link.read_bit
    core.out[5] = link.write_bit
    return core


class Dsp:
    def __init__(self, image, pcm_input=None, pcm_output=None, preserve_reply_bit6=False):
        if sha256(image).hexdigest() != DSP0529_SHA256:
            raise ValueError('expected DSP0529 interleaved big-endian program words')
        self.link = ShiftLink(preserve_reply_bit6)
        self.core = make_core(image, self.link)
        # Allow reset and the RAM copy to complete before clocking serial IRQs.
        self.core.run(26000)
        self.phase = 0
        self.pcm_frames = 0
        if pcm_input is not None or pcm_output is not None:
            read = self.core.rd

            def codec_read(address):
                # DSP0529 reads DRR once per sample in both the RINT audio
                # path and the XINT-only modem path. Observe the RX access,
                # not the interrupt mask: the latter changes during training.
                if address == 0:
                    if pcm_input is not None:
                        sample = int(pcm_input(self.pcm_frames))
                        self.core.dm[0] = max(-32768, min(32767, sample)) & 0xfffc
                    if pcm_output is not None:
                        word = self.core.dm[1]
                        # DXR is the preceding transmitted sample. Serial
                        # control words are not audio; startup may transient.
                        pcm_output(0 if word & 3 else (word ^ 0x8000) - 0x8000)
                    self.pcm_frames += 1
                return read(address)

            self.core.rd = codec_read

    def exchange(self, word):
        self.link.command = word
        self.link.reply = None
        # Bootstrap alternates serial transmit and INT1. Once the receiver
        # is enabled, alternate transmit and receive. Timing is approximate.
        for _ in range(64):
            mask = self.core.rd(4)
            if not self.core.pending:
                if mask & 16 and self.phase & 1:
                    self.core.irq('RINT')
                elif mask & 32:
                    self.core.irq('XINT')
                elif mask & 2:
                    self.core.irq('INT1')
            self.core.run(600)
            self.phase += 1
            if self.link.reply is not None:
                return self.link.reply
        raise RuntimeError(f'C25 did not transmit a frame at PC {self.core.pc:04x}')


def read_profile(path):
    if path is None or not path.exists():
        return b'\xff' * 512
    data = path.read_bytes()
    if len(data) != 512:
        raise ValueError(f'{path}: expected a 512-byte SUP0305 settings file')
    return data


def save_profile(path, data):
    if len(data) != 512 or sum(data[:-1]) & 255 != data[-1]:
        raise ValueError('invalid SUP0305 profile length or checksum; not saving')
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            name.replace(path)
        finally:
            name.unlink(missing_ok=True)


def read_pcm(path):
    with wave.open(str(path), 'rb') as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, PCM_RATE):
            raise ValueError('expected mono 16-bit PCM WAV at 9600 Hz')
        raw = wav.readframes(wav.getnframes())
    return struct.unpack('<%dh' % (len(raw) // 2), raw)


def write_pcm(path, samples):
    with wave.open(str(path), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(PCM_RATE)
        wav.writeframes(struct.pack('<%dh' % len(samples), *samples))


def select_dsp(args):
    if args.native_dsp is None:
        return Dsp
    try:
        from .hst_native import native_dsp_factory
    except ImportError:
        from hst_native import native_dsp_factory
    return native_dsp_factory(args.native_dsp, timer=not args.native_no_timer,
                              clock_serial=getattr(args, 'clock_serial', False))


def run(args):
    initial = read_profile(args.settings)
    saved = None
    rx = read_pcm(args.pcm_in) if args.pcm_in is not None else ()
    tx = []
    source = (lambda n: rx[n] if n < len(rx) else 0) if args.pcm_in is not None else None
    dsp = select_dsp(args)(args.dsp.read_bytes(), pcm_input=source,
              pcm_output=tx.append if args.pcm_out is not None else None,
              preserve_reply_bit6=True)
    cmd = [str(args.probe.resolve()), str(args.rom), str(args.period), '--dsp-link']
    if args.tail_steps is not None:
        cmd.extend(('--tail-steps', str(args.tail_steps)))
    cmd.extend(args.send)
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as cpu:
        for line in cpu.stdout:
            if line == '@profile\n':
                print(initial.hex(), file=cpu.stdin, flush=True)
                continue
            if line.startswith('@saved '):
                saved = bytes.fromhex(line[7:])
                continue
            if not line.startswith('@'):
                print(line, end='')
                continue
            word = int(line[1:], 16)
            reply = dsp.exchange(word)
            if word != IDLE or (reply & 0xff3f) != 0x3f3f:
                print(f'80188 TX {word:04x} RX {reply:04x}', flush=True)
            print(f'{reply:04x}', file=cpu.stdin, flush=True)
        status = cpu.wait()
    if args.pcm_out is not None:
        write_pcm(args.pcm_out, tx)
        print(f'Captured {len(tx)} codec samples at {PCM_RATE} Hz', file=sys.stderr)
    if status == 0 and saved is not None and args.settings is not None:
        save_profile(args.settings, saved)
        print(f'Saved SUP0305 settings to {args.settings}', file=sys.stderr)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('probe', type=Path, help='compiled courier_hst executable')
    parser.add_argument('rom', type=Path, help='SUP0305 supervisor ROM')
    parser.add_argument('dsp', type=Path, help='DSP0529 big-endian image')
    parser.add_argument('--period', type=int, default=4096, help='80188 clocks per INT0')
    parser.add_argument('--send', action='append', default=[], help='AT command (repeatable)')
    parser.add_argument('--settings', type=Path, help='load a 512-byte profile and persist firmware AT&W writes')
    parser.add_argument('--pcm-in', type=Path, help='mono 16-bit 9600 Hz WAV into DSP DRR')
    parser.add_argument('--pcm-out', type=Path, help='capture DSP DXR to mono 16-bit 9600 Hz WAV')
    parser.add_argument('--tail-steps', type=int, help='controller instruction budget after each AT command')
    parser.add_argument('--native-dsp', type=Path, help='locally built courier_hst_dsp shared library')
    parser.add_argument('--native-no-timer', action='store_true', help='diagnostic control with C25 timer disabled')
    args = parser.parse_args()
    if args.native_no_timer and args.native_dsp is None:
        parser.error('--native-no-timer requires --native-dsp')
    if args.tail_steps is not None and not 300000 <= args.tail_steps <= 50000000:
        parser.error('--tail-steps must be between 300000 and 50000000')
    if any(not cmd.startswith('AT') or not cmd.isascii() or not cmd.isprintable()
           or len(cmd) > 42 for cmd in args.send):
        parser.error('--send expects AT followed by up to 40 printable ASCII characters')
    try:
        return run(args)
    except ImportError as exc:
        parser.error(f'{exc}; put the D-Modem/modem-emu checkout on PYTHONPATH')
    except (ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    sys.exit(main())
