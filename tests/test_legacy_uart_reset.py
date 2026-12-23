"""Regression for Windows 95's post-detection ATZ command sequence."""
from pathlib import Path

import pytest

from courier_emu.images import load_image
from courier_emu.machine import CourierMachine

ROOT = Path(__file__).resolve().parents[1]


def test_211_uart_ack_callback_is_restored_after_atz():
    firmware = ROOT / 'main211.xmf'
    if not firmware.is_file():
        pytest.skip('optional 2.1.1 firmware unavailable')
    # Windows 95 sends ATZ after detecting the modem, then probes the new
    # driver with ATE0Q0V1. Queue the successor immediately to exercise
    # type-ahead during guest reset, rather than substituting a host OK.
    machine = CourierMachine(
        load_image(firmware),
        serial_input=b'ATE0Q0V1\rATI3\rATZ\rATE0Q0V1\rATI3\r',
        dte_framing='8N1',
        pc_watch={0x5B5E0: 'fatal_uart'},
    )
    result = machine.run(15_000_000).to_dict()
    assert result['error'] is None
    assert result['status'] == 'main-loop'
    assert result['serial_input_remaining'] == 0
    assert result['pc_watch_counts'].get('fatal_uart', 0) == 0
    assert result['serial_text'].count('USRobotics Courier V.Everything EXT') == 2
    assert result['serial_text'].count('\r\nOK\r\n') == 5
