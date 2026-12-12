"""DTE defaults are active firmware configuration, not seven-bit text masking."""
from pathlib import Path
import json
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from courier_emu.dte_framing import locate_dte_framing
from courier_emu.images import load_image
from courier_emu.machine import CourierMachine

ROOT = Path(__file__).resolve().parents[1]


def firmware(name):
    path = ROOT / name
    if not path.is_file():
        pytest.skip(f'optional firmware {name} unavailable')
    return load_image(path)


@pytest.mark.parametrize('name,address', [
    ('main211.xmf', 0x936), ('main2205.XMF', 0x958), ('2_3_33.XMF', 0x95a),
    ('IDSDL302.ROM', 0x5e6),
    ('dumps/courier-board-21210-capture-403/courier-board.rom', 0x4de),
])
def test_locates_active_not_stored_profile_format(name, address):
    assert locate_dte_framing(firmware(name).data) == address


def test_rejects_unknown_and_ambiguous_layouts():
    data = firmware('main211.xmf').data
    assert locate_dte_framing(b'unknown firmware') is None
    assert locate_dte_framing(data + data) is None
    # ATI5's stored WORDLEN reader alone must never be used as an active field.
    assert locate_dte_framing(bytes.fromhex('b007f606240a077502fec0')) is None


@pytest.mark.parametrize('framing,parity,width', [('8N1', 'N', 8), ('7M1', 'M', 7),
                                               ('7O1', 'O', 7), ('7E1', 'E', 7),
                                               ('stored', 'E', 7)])
def test_firmware_ati4_reports_selected_dte_format(framing, parity, width):
    machine = CourierMachine(firmware('main211.xmf'), serial_input=b'ATI4\r', dte_framing=framing)
    result = machine.run(4_000_000)
    assert result.error is None
    assert f'PARITY={parity}  WORDLEN={width}' in result.serial_text
    assert result.serial_text.endswith('OK\r\n')
    assert machine._dte_attention_seen


def test_no_attention_does_not_reconfigure_profile():
    machine = CourierMachine(firmware('main211.xmf'), serial_input=b'I4\r', dte_framing='8N1')
    machine.run(4_000_000)
    assert not machine._dte_attention_seen
    assert bytes(machine.uc.mem_read(machine._dte_framing_address, 1)) == b'\x03'


@pytest.mark.parametrize('online', [False, True])
def test_8n1_console_preserves_every_byte_including_bit_seven(online):
    # Isolated DTE capture control, not evidence of a connected datapump.
    machine = CourierMachine(firmware('main211.xmf'), serial_input=b'ATI4\r', dte_framing='8N1')
    machine.run(4_000_000)
    console = MagicMock()
    machine.console = console
    machine.online_mode = online
    for value in range(256):
        machine._capture_serial(value)
    assert bytes(call.args[0] for call in console.write.call_args_list) == bytes(range(256))


@pytest.mark.parametrize('flags', [[], ['--console'], ['--serial-pty']])
def test_cli_all_run_modes_use_the_worker_default(flags):
    from courier_emu.cli import _worker_command, build_parser
    firmware('main211.xmf')
    args = build_parser().parse_args(['run', str(ROOT / 'main211.xmf'), *flags])
    assert '--dte-framing' not in _worker_command(args)


@pytest.mark.parametrize('args,parity,width', [
    ([], 'N', 8), (['--dte-framing', 'stored'], 'E', 7),
])
def test_batch_launcher_reports_actual_dte_format(args, parity, width):
    firmware('main211.xmf')
    run = subprocess.run(
        [sys.executable, '-m', 'courier_emu', 'run', 'main211.xmf',
         '--at', 'ATI4', '--instructions', '4000000', '--summary', *args],
        capture_output=True, text=True, check=True, cwd=ROOT,
    )
    report = json.loads(run.stdout)
    assert report['error'] is None
    assert f'PARITY={parity}  WORDLEN={width}' in report['serial_text']


def test_binary_after_connect_preserves_octets_and_chunk_order():
    from courier_emu.cli import _worker_command, build_parser
    firmware('main211.xmf')
    payload = bytes(range(256)).hex()
    args = build_parser().parse_args(['run', str(ROOT / 'main211.xmf'),
                                     '--send-after-connect', 'a',
                                     '--send-after-connect-hex', payload,
                                     '--send-after-connect', 'b'])
    command = _worker_command(args)
    assert [command[i + 1] for i, flag in enumerate(command)
            if flag == '--serial-after-connect-hex'] == ['61', payload, '62']


def test_stored_selection_does_not_write_firmware_setting():
    machine = CourierMachine(firmware('main211.xmf'), dte_framing='stored')
    uc = MagicMock()
    machine._accept_dte_attention(uc)
    uc.mem_write.assert_not_called()
