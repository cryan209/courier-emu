"""Real 403 firmware must accept Win95's &D2 modem initialization."""
from pathlib import Path

import pytest

from courier_emu.images import load_image
from courier_emu.machine import CourierMachine
from courier_emu.nvram import CourierNvram

ROOT = Path(__file__).resolve().parents[1]


def test_403_win95_dun_init_with_asserted_dtr():
    firmware = ROOT / 'dumps/courier-board-21210-capture-403/courier-board.rom'
    if not firmware.is_file():
        pytest.skip('optional 403 firmware unavailable')
    commands = b'AT\rAT&F1E0Q0V1&D2&C1S0=0\rATS7=60S19=0M1&M4&K1&H1&R2&I0B0X3\rAT\rATI4\r'
    machine = CourierMachine(
        load_image(firmware), with_dsp=True, nvram=CourierNvram.idsl403_fixture(),
        board_id=7, tick_ms=5, dte_framing='8N1',
        serial_input=commands, terminal_dtr=True,
    )
    report = machine.run(60_000_000).to_dict()
    assert report['error'] is None
    assert report['serial_input_remaining'] == 0
    assert report['serial_text'].count('\r\nOK\r\n') == 5
    assert 'PARITY=N  WORDLEN=8' in report['serial_text']
    assert '&D2' in report['serial_text']
