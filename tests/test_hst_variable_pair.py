"""Original HST calls through the native variable-rate codec."""
import os
import re
from pathlib import Path
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]
ROMS = ROOT / '.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom'
SUP = ROMS / 'courier-dual-standard-SUP0305-80188.rom'
DSP = ROMS / 'courier-dual-DSP0529-tms320c25-words-be.bin'
pytestmark = pytest.mark.skipif(not os.getenv('COURIER_HST_VARIABLE_PAIR') or not SUP.exists() or not DSP.exists(), reason='requires native HST variable clock executable and original ROMs')

@pytest.mark.parametrize('settings,rate', [('ATX4&A3','9600'), ('ATX4&A3&N8','14400')])
def test_variable_clock_hst_call_is_stable(tmp_path,settings,rate):
    """On an AC-coupled line both ends stay in HST and carry data."""
    trace = tmp_path / 'native-variable-pair'
    result = subprocess.run([os.environ['COURIER_HST_VARIABLE_PAIR'],SUP,DSP,trace,'--payload-size','1000',
                             '--caller-setup',settings,'--answerer-setup',settings],capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stdout+result.stderr
    assert result.stdout.count(f'CONNECT {rate}/ARQ/HST/HST/V42BIS')==2
    assert result.stdout.count('DSP resets 0 faults 0 wire underruns 0')==2
    assert result.stdout.count('received 1000/1000 byte-exact')==2
    for i in range(2):
        assert (trace/f'board-{i}.rx').read_bytes()==(trace/f'board-{1-i}.tx').read_bytes()
        log=(trace/f'board-{i}.log').read_text()
        assert 'DSP restarted' not in log
        assert 'NO CARRIER' not in log
        # Even a repeated C25 instruction must not accumulate an entire
        # 4200-cycle host word of drift over a call.
        timing = re.search(r'DSP frame clock cumulative, maximum overrun (\d+) cycles', log)
        assert timing and int(timing[1]) < 4200


def test_variable_clock_muted_line_does_not_connect(tmp_path):
    result = subprocess.run([os.environ['COURIER_HST_VARIABLE_PAIR'],SUP,DSP,tmp_path/'muted','--gain','0'],
                            capture_output=True,text=True,timeout=120)
    assert result.returncode==1,result.stdout+result.stderr
    assert result.stdout.count('NO CONNECT')==2
    assert result.stdout.count('DSP resets 0 faults 0 wire underruns 0')==2


def test_variable_clock_line_passing_dc_restarts_the_caller(tmp_path):
    """Control: without the transformer the answerer misses the switch to HST."""
    trace = tmp_path / 'dc'
    result = subprocess.run([os.environ['COURIER_HST_VARIABLE_PAIR'],SUP,DSP,trace,'--highpass-hz','0'],
                            capture_output=True,text=True,timeout=120)
    assert result.returncode==1,result.stdout+result.stderr
    assert 'DSP resets 1' in result.stdout
    log=(trace/'board-0.log').read_text()
    assert 'word 030e cleared by ecfc' in log
    assert 'DSP restarted at PC 0000' in log


def test_variable_clock_40ms_9600_hst_carrier(tmp_path):
    """Reproduce the historical 40 ms DC control with its original clock."""
    trace=tmp_path/'native-variable-40ms'
    result=subprocess.run([os.environ['COURIER_HST_VARIABLE_PAIR'],SUP,DSP,trace,
                           '--legacy-frame-clock','--delay-ms','40','--highpass-hz','0','--tail-steps','40000000'],
                          capture_output=True,text=True,timeout=120)
    # Carrier hold is not the same as a validated DTE payload.
    assert result.returncode==1,result.stdout+result.stderr
    assert result.stdout.count('CONNECT 9600/ARQ/HST/HST/V42BIS')==2
    assert result.stdout.count('DSP resets 0 faults 0 wire underruns 0')==2
    assert 'tx/rx 3000.0/7200.0 Hz' in result.stdout
    assert 'tx/rx 7200.0/3000.0 Hz' in result.stdout
    for i in range(2):
        log=(trace/f'board-{i}.log').read_text()
        assert 'DSP restarted' not in log
        assert 'NO CARRIER' not in log
        timing = re.search(r'DSP frame clock legacy, maximum overrun (\d+) cycles', log)
        assert timing and int(timing[1]) > 4200


@pytest.mark.parametrize('muted', [False, True])
def test_hst_binary_file_exchange(tmp_path, muted):
    """Exercise both online rings, including NUL, high bits and all control bytes."""
    trace = tmp_path / 'binary'
    caller = tmp_path / 'caller.bin'
    answerer = tmp_path / 'answerer.bin'
    caller.write_bytes(bytes(range(256)) * 2)
    answerer.write_bytes(bytes(reversed(range(256))) * 3)
    result = subprocess.run([
        os.environ['COURIER_HST_VARIABLE_PAIR'], SUP, DSP, trace,
        '--delay-ms', '40', '--gain', '0' if muted else '0.5',
        '--hst-check', caller, answerer,
    ], capture_output=True, text=True, timeout=120)
    assert result.returncode == int(muted), result.stdout + result.stderr
    assert result.stdout.count('DSP resets 0 faults 0 wire underruns 0') == 2
    if muted:
        assert result.stdout.count('NO CONNECT') == 2
    else:
        assert result.stdout.count('CONNECT 9600/ARQ/HST/HST/V42BIS') == 2
        assert result.stdout.count('byte-exact') == 2
    for i, peer in enumerate([answerer, caller]):
        assert (trace / f'board-{i}.rx').read_bytes() == (b'' if muted else peer.read_bytes())
        log = (trace / f'board-{i}.log').read_text()
        assert '0 faults' in log
        if not muted:
            assert 'NO CARRIER' not in log
            assert 'codec 60a2 tx 3000.0 rx 7200.0' in log
            assert 'codec 50c2 tx 7200.0 rx 3000.0' in log


def test_hst_14400_flow_control(tmp_path):
    """Full binary traffic must survive channel reversals and IOP backpressure."""
    trace = tmp_path / 'hst14400'
    settings = 'ATX4&A3&N8&H1'
    result = subprocess.run([
        os.environ['COURIER_HST_VARIABLE_PAIR'], SUP, DSP, trace,
        '--require-hst-rate', '14400', '--delay-ms', '20', '--highpass-hz', '100',
        '--caller-setup', settings, '--answerer-setup', settings,
        '--tail-steps', '50000000', '--dte-baud', '4800', '--payload-size', '4096',
    ], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count('CONNECT 14400/ARQ/HST/HST/V42BIS') == 2
    assert result.stdout.count('DSP resets 0 faults 0 wire underruns 0') == 2
    pauses = 0
    for i in range(2):
        tx = (trace / f'board-{i}.tx').read_bytes()
        assert len(tx) == 4096 and len(set(tx)) == 256
        assert (trace / f'board-{1-i}.rx').read_bytes() == tx
        log = (trace / f'board-{i}.log').read_text()
        assert 'NO CARRIER' not in log
        # Only a ring that reaches its high-water mark needs to pause.
        for after_pause in log.split('host command c5')[1:]:
            pauses += 1
            assert 'host command c4' in after_pause
        assert 'codec 60a2 tx 3000.0 rx 7200.0' in log
        assert 'codec 50c2 tx 7200.0 rx 3000.0' in log
    assert pauses > 0


@pytest.mark.parametrize('caller,answerer', [('10', '16'), ('12.5', '12.5'), ('16', '10')])
def test_hst_controller_speeds(tmp_path, caller, answerer):
    """Each firmware measures its own clock, and unequal ends still talk."""
    trace = tmp_path / 'speeds'
    settings = 'ATX4&A3&N8&H1'
    result = subprocess.run([
        os.environ['COURIER_HST_VARIABLE_PAIR'], SUP, DSP, trace,
        '--require-hst-rate', '14400', '--payload-size', '1000',
        '--benchmark', '--tail-steps', '50000000', '--caller-mhz', caller, '--answerer-mhz', answerer,
        '--caller-setup', 'ATI7', '--caller-setup', settings,
        '--answerer-setup', 'ATI7', '--answerer-setup', settings,
    ], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count('byte-exact') == 2
    for i, speed in enumerate([caller, answerer]):
        log = (trace / f'board-{i}.log').read_text()
        assert f'{float(speed):.1f}Mhz' in log


def test_hst_rate_check_rejects_lower_speed(tmp_path):
    result = subprocess.run([
        os.environ['COURIER_HST_VARIABLE_PAIR'], SUP, DSP, tmp_path / 'lower',
        '--require-hst-rate', '14400', '--payload-size', '256',
    ], capture_output=True, text=True, timeout=120)
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.count('CONNECT 9600/ARQ/HST') == 2
    assert result.stdout.count('byte-exact') == 2
    assert result.stderr.count('did not report 14400 bps HST') == 2


@pytest.mark.parametrize('senders', [(0,), (1,), (0, 1)])
def test_hst_benchmark(tmp_path, senders):
    trace = tmp_path / 'throughput'
    inputs = ['-', '-']
    for side in senders:
        path = tmp_path / f'input-{side}'
        path.write_bytes(bytes(range(256))[::1 - 2 * side] * 4)
        inputs[side] = str(path)
    settings = 'ATX4&A3&N8&H1'
    result = subprocess.run([
        os.environ['COURIER_HST_VARIABLE_PAIR'], SUP, DSP, trace,
        '--caller-setup', settings, '--answerer-setup', settings,
        '--require-hst-rate', '14400', '--dte-baud', '19200',
        '--tail-steps', '30000000', '--hst-check', *inputs, '--benchmark',
    ], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    starts, ends = [], []
    for side in (0, 1):
        peer = 1 - side
        expected = Path(inputs[side]).read_bytes() if side in senders else b''
        assert (trace / f'board-{peer}.rx').read_bytes() == expected
        prefix = f'DTE {side}->{peer} '
        if side not in senders:
            assert prefix not in result.stdout
            continue
        line = next(line for line in result.stdout.splitlines() if line.startswith(prefix))
        fields = dict(field.split('=') for field in line[len(prefix):].split())
        starts.append(int(fields['first_tx_step']))
        ends.append(int(fields['last_rx_step']))
        assert f'DTE RX 1024 step {ends[-1]}' in (trace / f'board-{peer}.log').read_text()
        seconds = (ends[-1] - starts[-1]) * 12 / 10_000_000
        assert seconds > 0
        assert float(fields['bps']) == pytest.approx(8192 / seconds, abs=0.005)
    elapsed = (max(ends) - min(starts)) * 12 / 10_000_000
    assert f'aggregate seconds={elapsed:.7f} bps={8192 * len(senders) / elapsed:.2f}' in result.stdout


@pytest.mark.parametrize('sender', [0, 1])
def test_hst_sustained_one_way(tmp_path, sender):
    """A continuously fed high-speed channel must progress without clock slips."""
    import random

    trace = tmp_path / 'sustained'
    src = tmp_path / 'input.bin'
    src.write_bytes(random.Random(14400 + sender).randbytes(32768))
    inputs = ['-', '-']
    inputs[sender] = src
    settings = 'ATX4&A3&N8&H1'
    result = subprocess.run([
        os.environ['COURIER_HST_VARIABLE_PAIR'], SUP, DSP, trace,
        '--benchmark', '--require-hst-rate', '14400', '--dte-baud', '19200',
        '--caller-setup', settings, '--answerer-setup', settings,
        '--tail-steps', '60000000', '--hst-check', *inputs,
    ], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (trace / f'board-{1-sender}.rx').read_bytes() == src.read_bytes()
    assert (trace / f'board-{sender}.rx').read_bytes() == b''
    rate = re.search(r'aggregate seconds=[0-9.]+ bps=([0-9.]+)', result.stdout)
    assert rate and float(rate[1]) > 9500, result.stdout
