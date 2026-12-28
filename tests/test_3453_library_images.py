import hashlib
import sys

import pytest

from courieremulib.tools import flash_3453


@pytest.fixture
def dumps(tmp_path, monkeypatch):
    monkeypatch.setattr(flash_3453, 'DUMPS', tmp_path)
    for path, data in {
        '3453c-test-bootmodem-read-1/bootmodem.bin': b'L' * 0x40000 + b'R' * 0x4000,
        '3453c-dsp-mask-rom-read-1/dsp-mask-rom-0000-0fff.bin': b'D' * 0x2000,
    }.items():
        (tmp_path / path).parent.mkdir()
        (tmp_path / path).write_bytes(data)
    return tmp_path


def test_versioned_images_need_only_c_dumps(dumps, monkeypatch):
    out = dumps / 'out'
    args = ['flash_3453.py', str(out)]
    for version in ('2.3.12', '2.3.31'):
        data = version.encode().ljust(0xb8000, b'M')
        path = dumps / version
        path.write_bytes(data)
        monkeypatch.setitem(flash_3453.C_RELEASES, hashlib.sha256(data).hexdigest(), version)
        args.extend(['--xmf', str(path)])
    monkeypatch.setattr(sys, 'argv', args)
    flash_3453.main()
    for version in ('2.3.12', '2.3.31'):
        image = (out / f'3453c-{version}.flash').read_bytes()
        assert image == (b'L' * 0x40000 + (dumps / version).read_bytes()
                         + b'\xff' * 0x4000 + b'R' * 0x4000)
    assert (out / 'c52.bin').read_bytes() == b'D' * 0x2000


def test_early_b_uses_bc_loader_and_its_own_dsp(dumps, monkeypatch):
    boot = dumps / '3453bc-test-bootmodem-read-1' / 'bootmodem.bin'
    boot.parent.mkdir()
    boot.write_bytes(b'B' * 0x40000 + b'V' * 0x4000)
    path = dumps / 'renamed.xmf'
    data = b'M' * 0xb8000
    path.write_bytes(data)
    monkeypatch.setitem(flash_3453.B_RELEASES, hashlib.sha256(data).hexdigest(), '2.1.1')
    out = dumps / 'out'
    dsp = dumps / 'b.bin'
    dsp.write_bytes(b'B' * 0x4000)
    monkeypatch.setattr(sys, 'argv', ['flash_3453.py', str(out), '--xmf', str(path), '--b-dsp', str(dsp)])
    with pytest.raises(SystemExit):
        flash_3453.main()
    assert not out.exists()
    monkeypatch.setattr(flash_3453, 'B_DSP_SHA256', hashlib.sha256(dsp.read_bytes()).hexdigest())
    flash_3453.main()
    assert (out / '3453b-2.1.1.flash').read_bytes() == (
        b'B' * 0x40000 + data + b'\xff' * 0x4000 + b'V' * 0x4000)
    assert (out / '3453b-dsp.bin').read_bytes() == dsp.read_bytes()
    assert not (out / 'c52.bin').exists()


def test_reject_unknown_release_even_with_right_size_and_filename(dumps, monkeypatch, capsys):
    path = dumps / '2_3_33.XMF'
    path.write_bytes(bytes(0xb8000))
    out = dumps / 'out'
    monkeypatch.setattr(sys, 'argv', ['flash_3453.py', str(out), '--xmf', str(path)])
    with pytest.raises(SystemExit) as error:
        flash_3453.main()
    assert error.value.code == 2
    assert 'not a tested 3453B or 3453C XMF' in capsys.readouterr().err
    assert not out.exists()
