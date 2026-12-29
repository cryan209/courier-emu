"""Native original-ROM HST payload and negative-control tests."""
import os
from pathlib import Path
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]
ROMS = ROOT / '.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom'
SUP = ROMS / 'courier-dual-standard-SUP0305-80188.rom'
DSP = ROMS / 'courier-dual-DSP0529-tms320c25-words-be.bin'
pytestmark = pytest.mark.skipif(not os.getenv('COURIER_HST_VARIABLE_PAIR') or not SUP.exists() or not DSP.exists(), reason='requires native HST variable clock executable and original ROMs')


@pytest.mark.parametrize('size,gain', [(256, '0.5'), (2048, '0.5'), (256, '0')])
def test_hst_native_payload(tmp_path, size, gain):
    trace=tmp_path/'payload'
    result=subprocess.run([os.environ['COURIER_HST_VARIABLE_PAIR'],SUP,DSP,trace,
                           '--legacy-frame-clock','--delay-ms','40','--highpass-hz','0','--tail-steps','50000000' if size>256 else '24000000',
                           '--gain',gain,'--payload-size',str(size)],capture_output=True,text=True,timeout=120)
    assert result.returncode==int(gain=='0'),result.stdout+result.stderr
    assert result.stdout.count('faults 0 wire underruns 0')==2
    assert result.stdout.count('DSP resets 0')==2
    for i in range(2):
        tx=(trace/f'board-{i}.tx').read_bytes()
        rx=(trace/f'board-{1-i}.rx').read_bytes()
        assert len(tx)==size
        assert len(set(tx[:256]))==256
        assert rx==(b'' if gain=='0' else tx)
    if gain!='0':
        assert result.stdout.count('CONNECT 9600/ARQ/HST/HST/V42BIS')==2
        assert result.stdout.count('byte-exact')==2
    else:
        assert result.stdout.count('NO CONNECT')==2


@pytest.mark.parametrize('settings,rate', [('ATX4&A3','9600'), ('ATX4&A3&N8','14400')])
def test_hst_ac_coupled_20ms_payload(tmp_path, settings, rate):
    """A transformer-coupled telephone path must not hold a DC voltage."""
    trace=tmp_path/'ac-coupled'
    result=subprocess.run([os.environ['COURIER_HST_VARIABLE_PAIR'],SUP,DSP,trace,
                           '--delay-ms','20','--highpass-hz','100','--tail-steps','30000000',
                           '--payload-size','256','--caller-setup',settings,'--answerer-setup',settings],
                          capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stdout+result.stderr
    assert result.stdout.count(f'CONNECT {rate}/ARQ/HST/HST/V42BIS')==2
    assert result.stdout.count('DSP resets 0 faults 0 wire underruns 0')==2
    for i in range(2):
        assert (trace/f'board-{i}.tx').read_bytes()==(trace/f'board-{1-i}.rx').read_bytes()
