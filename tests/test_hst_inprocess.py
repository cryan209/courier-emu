"""The native HST pair needs no Python at runtime; these are regression tests."""
import os
from pathlib import Path
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]
ROMS = ROOT / '.artifact-archives/d-modem-firmware/usr/courier-dual-standard-sup0305/rom'
SUP = ROMS / 'courier-dual-standard-SUP0305-80188.rom'
DSP = ROMS / 'courier-dual-DSP0529-tms320c25-words-be.bin'
pytestmark = pytest.mark.skipif(not os.getenv('COURIER_HST_NATIVE_PAIR') or not SUP.exists() or not DSP.exists(), reason='requires the C++ HST pair and original ROMs')

@pytest.mark.parametrize('muted', [False, True])
def test_inprocess_v21_payload(tmp_path, muted):
    messages = ['Calling Courier 123', 'Answering Courier 456']
    trace = tmp_path / 'native-pair'
    result = subprocess.run([os.environ['COURIER_HST_NATIVE_PAIR'], SUP, DSP, trace,
                             '--tail-steps', '24000000', '--gain', '0' if muted else '0.5',
                             '--v21-check', *messages], capture_output=True, text=True, timeout=120)
    assert result.returncode == int(muted), result.stdout + result.stderr
    for i in range(2):
        assert f'side {i} status ' in result.stdout
        assert '0 faults' in (trace / f'board-{i}.log').read_text()
        expected = b'' if muted else messages[1-i].encode()
        assert (trace / f'board-{i}.rx').read_bytes() == expected
    assert result.stdout.count('underrun 0') == 2
    assert result.stdout.count('CONNECT 1') == (0 if muted else 2)
