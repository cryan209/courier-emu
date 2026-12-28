import os
from pathlib import Path
import subprocess
import sys

import pytest

from courieremulib.tools.hst_pair import Dsp, IDLE, ShiftLink, read_profile, save_profile

ROOT = Path(__file__).resolve().parents[1]
ROMS = ROOT / '.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom'
DSP = ROMS / 'courier-dual-DSP0529-tms320c25-words-be.bin'


def test_c25_reads_command_then_idle_msb_first():
    link = ShiftLink()
    link.command = 0x0201
    bits = [link.read_bit(0) for _ in range(26)]
    assert bits[:13] == [0] * 5 + [0x8000] + [0] * 6 + [0x8000]
    assert bits[13:] == [0x8000] * 13


def test_c25_reply_latches_only_on_last_bit():
    link = ShiftLink()
    # DSP0529 sends tag 17h followed by a seven-bit field. Only its low
    # six bits are used by the controller's version handler at 1760h.
    for index in range(13):
        assert link.reply is None
        link.write_bit((0x5e50 << index) & 0xffff, 0)
    assert link.reply == 0x170a


def test_profile_round_trip_and_invalid_write_preserves_file(tmp_path):
    path = tmp_path / 'hst.nv'
    assert read_profile(path) == b'\xff' * 512
    assert not path.exists()
    data = bytes(range(256)) + bytes(255) + b'\x80'
    save_profile(path, data)
    assert read_profile(path) == data
    for invalid in (data[:-1], data[:-1] + b'\x81'):
        with pytest.raises(ValueError, match='checksum'):
            save_profile(path, invalid)
        assert path.read_bytes() == data
    assert list(tmp_path.iterdir()) == [path]


def test_profile_wrong_size_rejected_before_boot(tmp_path):
    path = tmp_path / 'short.nv'
    path.write_bytes(b'\xff' * 128)
    with pytest.raises(ValueError, match='512-byte'):
        read_profile(path)


def test_wrong_dsp_image_rejected_before_startup():
    with pytest.raises(ValueError, match='DSP0529'):
        Dsp(bytes(131072))


def test_dsp0529_firmware_identity_and_rom_sums():
    pytest.importorskip('modem_emu.cores.c25')
    if not DSP.exists():
        pytest.skip('requires the DSP0529 program ROM')
    data = DSP.read_bytes()
    dsp = Dsp(data)
    for _ in range(8):
        dsp.exchange(IDLE)
    dsp.exchange(0x013f)
    assert dsp.exchange(IDLE) == 0x170a
    for lane, command in enumerate((0x0201, 0x0200)):
        dsp.exchange(command)
        digits = []
        for _ in range(300):
            word = dsp.exchange(IDLE)
            if word >> 8 == 0x18:
                digits.append(word & 15)
                if len(digits) == 4:
                    break
        assert len(digits) == 4
        # DSP0529 1580h sums each byte lane below E000h and adds E000h.
        expected = (sum(data[lane:0x1c000:2]) + 0xe000) & 0xffff
        assert digits == [(expected >> shift) & 15 for shift in (12, 8, 4, 0)]


@pytest.mark.skipif(not os.getenv('COURIER_HST_PROBE'), reason='opt-in coupled firmware run')
def test_sup0305_ati7():
    result = subprocess.run([
        sys.executable, ROOT / 'courieremulib/tools/hst_pair.py', os.environ['COURIER_HST_PROBE'],
        ROMS / 'courier-dual-standard-SUP0305-80188.rom', DSP, '--send', 'ATI7',
    ], capture_output=True, text=True, timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'DSP ID 0a, checksum words c8be 7adf' in result.stdout
    assert 'host data bytes read: 520' in result.stdout
    reply = ' '.join(result.stdout.split('DTE reply:')[-1].split())
    assert 'Supervisor date 03/05/91' in reply
    assert 'DSP date 05/29/91' in reply
    assert reply.endswith('DSP rev 10 OK')


def test_pcm_wav_roundtrip(tmp_path):
    from courieremulib.tools.hst_pair import read_pcm, write_pcm

    samples = [-32768, -4, 0, 4, 32764]
    path = tmp_path / 'codec.wav'
    write_pcm(path, samples)
    assert read_pcm(path) == tuple(samples)


@pytest.mark.parametrize(('command', 'frequency', 'detected'), [
    (0x1100, 2100, 0x0b01),
    (0x463f, 2225, 0x0b11),
])
def test_dsp0529_real_pcm_answer_tone(command, frequency, detected):
    """The receiving ROM sees only sampled audio, not the sender's host tag."""
    import math
    from collections import Counter
    from courieremulib.tools.hst_pair import PCM_RATE

    pytest.importorskip('modem_emu.cores.c25')
    if not DSP.exists():
        pytest.skip('requires the DSP0529 program ROM')
    image = DSP.read_bytes()
    for connected in (False, True):
        tx = []
        consumed = []
        sender = Dsp(image, pcm_input=lambda n: 0, pcm_output=tx.append)

        def wire(n):
            # Fixed 64 sample delay covers the variable startup frame count.
            # No invented samples or host commands reach the detector.
            if n < 64 or not connected:
                sample = 0
            else:
                assert n - 64 < len(tx), 'PCM wire underrun'
                sample = tx[n - 64] // 2
            consumed.append(sample)
            return sample

        receiver = Dsp(image, pcm_input=wire)
        for _ in range(8):
            sender.exchange(IDLE)
            receiver.exchange(IDLE)
        sender.exchange(command)   # original DSP answer tone command
        receiver.exchange(0x1600)  # original DSP tone detector
        replies = Counter()
        for _ in range(240):
            sender.exchange(IDLE)
            replies[receiver.exchange(IDLE)] += 1
        assert len(tx) > 900
        assert len(consumed) == receiver.pcm_frames
        assert replies[detected if connected else 0x0b00] >= 4
        assert replies[0x0b00 if connected else detected] == 0
        if connected:
            assert consumed[64:] == [sample // 2 for sample in tx[:len(consumed) - 64]]
        # Measure real ROM output, away from codec setup words.
        steady = tx[-640:]
        def power(freq):
            return abs(sum(v * complex(math.cos(2 * math.pi * freq * i / PCM_RATE),
                                       math.sin(2 * math.pi * freq * i / PCM_RATE))
                           for i, v in enumerate(steady)))
        assert power(frequency) > 10 * max(power(1800), power(1600), 1)


def test_dsp0529_pcm_clock_with_rint_disabled():
    """DSP modem path reads DRR in XINT; do not lose its samples."""
    pytest.importorskip('modem_emu.cores.c25')
    if not DSP.exists():
        pytest.skip('requires the DSP0529 program ROM')
    tx = []
    dsp = Dsp(DSP.read_bytes(), pcm_input=lambda n: 0, pcm_output=tx.append)
    for _ in range(8):
        dsp.exchange(IDLE)
    dsp.exchange(0x3900)
    for _ in range(30):
        dsp.exchange(IDLE)
    assert dsp.core.rd(4) == 0x20
    start = len(tx)
    for _ in range(25):
        dsp.exchange(IDLE)
    assert len(tx) - start == 100


def test_dsp0529_pcm_dtmf():
    """Host digit commands produce the original DSP's DTMF waveforms."""
    import math
    from courieremulib.tools.hst_pair import PCM_RATE

    pytest.importorskip('modem_emu.cores.c25')
    if not DSP.exists():
        pytest.skip('requires the DSP0529 program ROM')
    image = DSP.read_bytes()
    freqs = [697, 770, 852, 941, 1209, 1336, 1477, 1633]
    for digit, col in [(1, 1209), (2, 1336), (3, 1477)]:
        tx = []
        dsp = Dsp(image, pcm_input=lambda n: 0, pcm_output=tx.append)
        for _ in range(8):
            dsp.exchange(IDLE)
        dsp.exchange(0x1500 | digit)
        for _ in range(240):
            dsp.exchange(IDLE)
        steady = tx[-640:]
        def power(freq):
            return abs(sum(v * (0.5 - 0.5 * math.cos(2 * math.pi * i / 639))
                           * complex(math.cos(2 * math.pi * freq * i / PCM_RATE),
                                     math.sin(2 * math.pi * freq * i / PCM_RATE))
                           for i, v in enumerate(steady)))
        peaks = sorted(freqs, key=power, reverse=True)[:2]
        assert set(peaks) == {697, col}
        assert min(map(power, peaks)) > 10 * max(power(f) for f in freqs if f not in peaks)


def test_c25_reply_preserves_seventh_data_bit_on_controller_wire():
    link = ShiftLink(preserve_reply_bit6=True)
    # 13-bit reply consists of a 6-bit tag plus 7 data bits.
    for i in range(13):
        link.write_bit((0x5e50 << i) & 0xffff, 0)
    assert link.reply == 0x174a


def test_dsp0529_raw_tone_status():
    import math
    from courieremulib.tools.hst_pair import PCM_RATE

    pytest.importorskip('modem_emu.cores.c25')
    if not DSP.exists():
        pytest.skip('requires the DSP0529 program ROM')
    dsp = Dsp(DSP.read_bytes(),
              pcm_input=lambda n: round(3500 * math.sin(2 * math.pi * 2225 * n / PCM_RATE)),
              preserve_reply_bit6=True)
    for _ in range(8):
        dsp.exchange(IDLE)
    dsp.exchange(0x1600)
    replies = [dsp.exchange(IDLE) for _ in range(150)]
    assert replies.count(0x0b51) >= 4
    assert 0x0b11 not in replies


def test_duplex_tone_report_thresholds():
    from courieremulib.tools.hst_duplex import ToneReports

    reports = ToneReports()
    for n in range(29):
        reports.observe(0x0b51, n)
    reports.observe(0x0b11, 29)
    for n in range(30, 72):
        reports.observe(0x3f7f, n)
        reports.observe(0x0b41, n)
    assert reports.first_sample == {30: 59, 42: 71}
    reports.observe(0x0b40, 72)
    for n in range(73, 104):
        reports.observe(0x0b51, n)
    assert reports.longest == 42
    assert reports.first_sample == {30: 59, 42: 71}


@pytest.mark.skipif(not os.getenv('COURIER_HST_NATIVE_DSP'), reason='optional native C25 library')
def test_native_dsp0529_rom_and_pcm():
    """The C++ DSP drives the same original ROM and real PCM detector."""
    import math
    from collections import Counter
    from courieremulib.tools.hst_native import native_dsp_factory
    from courieremulib.tools.hst_pair import PCM_RATE

    if not DSP.exists():
        pytest.skip('requires the DSP0529 program ROM')
    native = native_dsp_factory(os.environ['COURIER_HST_NATIVE_DSP'])
    image = DSP.read_bytes()
    dsp = native(image, preserve_reply_bit6=True)
    for _ in range(8):
        dsp.exchange(IDLE)
    dsp.exchange(0x013f)
    assert dsp.exchange(IDLE) == 0x174a
    for lane, command in enumerate((0x0201, 0x0200)):
        dsp.exchange(command)
        digits = []
        for _ in range(300):
            word = dsp.exchange(IDLE)
            if word >> 8 == 0x18:
                digits.append(word & 15)
                if len(digits) == 4:
                    break
        expected = (sum(image[lane:0x1c000:2]) + 0xe000) & 0xffff
        assert digits == [(expected >> shift) & 15 for shift in (12, 8, 4, 0)]
    dsp.close()
    for command, frequency, detected in [(0x1100, 2100, 0x0b41), (0x463f, 2225, 0x0b51)]:
        for connected in (False, True):
            tx = []
            sender = native(image, pcm_input=lambda n: 0, pcm_output=tx.append,
                            preserve_reply_bit6=True)

            def wire(n):
                if n < 64 or not connected:
                    return 0
                assert n - 64 < len(tx)
                return tx[n - 64] // 2
            receiver = native(image, pcm_input=wire, preserve_reply_bit6=True)
            for _ in range(8):
                sender.exchange(IDLE)
                receiver.exchange(IDLE)
            sender.exchange(command)
            receiver.exchange(0x1600)
            replies = Counter()
            for _ in range(240):
                sender.exchange(IDLE)
                replies[receiver.exchange(IDLE)] += 1
            assert replies[detected if connected else 0x0b40] >= 4
            assert replies[0x0b40 if connected else detected] == 0
            steady = tx[-640:]
            def power(freq):
                return abs(sum(v * complex(math.cos(2 * math.pi * freq * i / PCM_RATE),
                                           math.sin(2 * math.pi * freq * i / PCM_RATE))
                               for i, v in enumerate(steady)))
            assert power(frequency) > 10 * max(power(1800), power(1600), 1)
            sender.close()
            receiver.close()


@pytest.mark.skipif(not os.getenv('COURIER_HST_NATIVE_DSP') or not os.getenv('COURIER_HST_PROBE'),
                    reason='optional native C25 coupled controller regression')
def test_native_sup0305_ati7():
    result = subprocess.run([
        sys.executable, ROOT / 'courieremulib/tools/hst_pair.py', os.environ['COURIER_HST_PROBE'],
        ROMS / 'courier-dual-standard-SUP0305-80188.rom', DSP,
        '--native-dsp', os.environ['COURIER_HST_NATIVE_DSP'], '--send', 'ATI7',
    ], capture_output=True, text=True, timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'DSP ID 0a, checksum words c8be 7adf' in result.stdout
    reply = ' '.join(result.stdout.split('DTE reply:')[-1].split())
    assert 'Supervisor date 03/05/91' in reply
    assert 'DSP date 05/29/91' in reply


@pytest.mark.skipif(not os.getenv('COURIER_HST_NATIVE_DSP') or not os.getenv('COURIER_HST_PROBE'),
                    reason='optional native C25 two-board call')
def test_native_sup0305_v21_connect(tmp_path):
    """Both original firmware images report CONNECT over a real codec wire.

    This qualifies the V.21 path's call establishment and idle nibble
    exchange only; it deliberately makes no HST or payload claim.
    """
    trace = tmp_path / 'duplex'
    result = subprocess.run([
        sys.executable, ROOT / 'courieremulib/tools/hst_duplex.py',
        os.environ['COURIER_HST_PROBE'],
        ROMS / 'courier-dual-standard-SUP0305-80188.rom', DSP, trace,
        '--native-dsp', os.environ['COURIER_HST_NATIVE_DSP'], '--delay', '2048',
        '--tail-steps', '10000000', '--caller-setup', 'ATS27=1',
        '--answerer-setup', 'ATS27=1',
    ], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Original controller CONNECT reports: [True, True]' in result.stdout
    assert 'underrun' not in result.stdout
    for i in range(2):
        log = (trace / f'board-{i}.log').read_text()
        assert '0 faults' in log
        assert 'CONNECT' in log.split('DTE reply:')[-1]
        assert 'idle DTE nibbles' in log
        assert '7f0f =>' in log


def test_v21_uart_sampling():
    from courieremulib.tools.hst_duplex import decode_v21

    def polls(frame):
        return ''.join(bit * 8 for bit in frame)

    assert decode_v21(polls('1' + '0100000011' + '0010000101')) == b'\x81B'
    assert decode_v21(polls('10000000000')) == b''
    assert decode_v21(polls('10111')) == b''


@pytest.mark.skipif(not os.getenv('COURIER_HST_NATIVE_DSP') or not os.getenv('COURIER_HST_PROBE'),
                    reason='optional native C25 two-board data test')
@pytest.mark.parametrize('muted', [False, True])
def test_native_sup0305_v21_payload(tmp_path, muted):
    trace = tmp_path / 'wire'
    messages = ['Calling Courier 123', 'Answering Courier 456']
    result = subprocess.run([
        sys.executable, ROOT / 'courieremulib/tools/hst_duplex.py',
        os.environ['COURIER_HST_PROBE'],
        ROMS / 'courier-dual-standard-SUP0305-80188.rom', DSP, trace,
        '--native-dsp', os.environ['COURIER_HST_NATIVE_DSP'],
        '--gain', '0' if muted else '0.5', '--v21-check', *messages,
    ], capture_output=True, text=True, timeout=120)
    assert result.returncode == int(muted), result.stdout + result.stderr
    assert f'Original controller CONNECT reports: {[not muted] * 2}' in result.stdout
    assert 'underrun' not in result.stdout
    for i in range(2):
        assert '0 faults' in (trace / f'board-{i}.log').read_text()
        expected = b'' if muted else messages[1 - i].encode()
        assert (trace / f'board-{i}.rx').read_bytes() == expected
