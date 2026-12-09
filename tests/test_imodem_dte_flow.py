"""The external I-modem's inverted CTS output must gate host start bits."""
from pathlib import Path

import pytest

from courier_emu.sio import MCR, MCR_RTS, MCR_LOOPBACK, SerialChannel, THR


def channel():
    uart = SerialChannel(0xf8f8, pace=10)
    # Host-driver policy, not a guest UART register or a firmware patch.
    uart.host_flow_control = True
    return uart


def test_cts_stop_finishes_only_the_character_already_on_the_wire():
    uart = channel()
    uart.feed(b'ABCDE')
    uart.advance(0)
    assert bytes(uart.rx) == b'A'
    uart.advance(5)
    uart.write(uart.base + MCR, MCR_RTS)
    uart.advance(10)
    assert bytes(uart.rx) == b'AB'
    uart.advance(100)
    assert bytes(uart.rx) == b'AB'
    assert bytes(uart.staged) == b'CDE'


def test_resume_does_not_bank_stopped_time_as_a_burst():
    uart = channel()
    uart.write(uart.base + MCR, MCR_RTS)
    uart.feed(b'ABC')
    uart.advance(0)
    uart.advance(10000)
    assert not uart.rx
    uart.write(uart.base + MCR, 0)
    uart.advance(10000)
    uart.advance(10009)
    assert not uart.rx
    uart.advance(10010)
    assert bytes(uart.rx) == b'A'
    uart.advance(10020)
    assert bytes(uart.rx) == b'AB'


def test_pausing_host_input_does_not_pause_modem_output():
    uart = channel()
    uart.write(uart.base + MCR, MCR_RTS)
    uart.feed(b'blocked')
    uart.write(uart.base + THR, ord('X'))
    uart.advance(0)
    uart.advance(10)
    assert bytes(uart.tx) == b'X'
    assert not uart.rx


def test_loopback_rts_is_not_an_external_cts_stop():
    uart = channel()
    uart.write(uart.base + MCR, MCR_LOOPBACK | MCR_RTS)
    uart.feed(b'ABC')
    uart.advance(0)
    uart.advance(30)
    assert bytes(uart.rx) == b'ABC'


def test_short_cts_stop_does_not_restart_an_inflight_character():
    uart = channel()
    uart.feed(b'ABC')
    uart.advance(0)
    uart.advance(3)
    uart.write(uart.base + MCR, MCR_RTS)
    uart.advance(5)
    uart.write(uart.base + MCR, 0)
    uart.advance(7)
    uart.advance(10)
    assert bytes(uart.rx) == b'AB'


@pytest.mark.parametrize('poll_during_stop', [False, True])
def test_resume_between_polls_cannot_release_catchup_burst(poll_during_stop):
    uart = channel()
    uart.feed(b'ABCDE')
    uart.advance(0)
    uart.write(uart.base + MCR, MCR_RTS)
    if poll_during_stop:
        uart.advance(5)
    uart.write(uart.base + MCR, 0)
    uart.advance(100)
    assert bytes(uart.rx) == b'AB'
    assert bytes(uart.staged) == b'CDE'
    uart.advance(109)
    assert bytes(uart.rx) == b'AB'
    uart.advance(110)
    assert bytes(uart.rx) == b'ABC'


def test_stopped_poll_gap_cannot_retime_the_inflight_character():
    uart = channel()
    uart.poll_period = 5
    uart.feed(b'ABC')
    uart.advance(0)
    uart.write(uart.base + MCR, MCR_RTS)
    uart.advance(100)
    assert bytes(uart.rx) == b'AB'
    assert bytes(uart.staged) == b'C'
    assert uart.status()['flow_control_stops'] == 1
    assert uart.status()['flow_control_polls'] == 1


def test_repeated_stops_preserve_bytes_and_order():
    uart = channel()
    payload = bytes(range(256))
    uart.feed(payload)
    for now in range(0, 10000):
        if now % 37 == 0:
            uart.write(uart.base + MCR, MCR_RTS)
        if now % 37 == 23:
            uart.write(uart.base + MCR, 0)
        uart.advance(now)
    assert bytes(uart.rx) == payload
    assert not uart.staged
    assert uart.received == len(payload)
    assert not uart.overruns


@pytest.mark.parametrize('native', [False, True])
def test_original_firmware_cts_output_is_inverted_mcr_rts(native):
    from courier_emu import x86_interpreter as x86
    from courier_emu.isdn import IsdnMachine
    from courier_emu.nac import NacImage

    image = Path('Ie030002.nac')
    if not image.exists():
        pytest.skip('original I-modem image unavailable')
    base, flat = IsdnMachine(NacImage.load(image))._flat_image()
    # Logical output 022a selects MCR bit 1. Assert clears it;
    # deassert sets it. Stop before the separate GPIO mirror, not inside
    # substituted code. These are the actual original IN/OUT instructions.
    assert flat[0xa5ef7-base:0xa5f04-base] == bytes.fromhex(
        '3d2a027508b402ecf6d422c4ee')
    assert flat[0xa5f63-base:0xa5f6e-base] == bytes.fromhex(
        '3d2a027506b402ec0ac4ee')
    cpu = x86.Uc(x86.UC_ARCH_X86, x86.UC_MODE_16, profile='386ex')
    cpu.native_enabled = native
    cpu.mem_map(0, 0x200000)
    cpu.mem_write(base, flat)
    cpu.reg_write(x86.UC_X86_REG_DS, 0x2600)
    cpu.reg_write(x86.UC_X86_REG_SS, 0x2600)
    cpu.reg_write(x86.UC_X86_REG_SP, 0x8000)
    cpu.mem_write(0x26000 + 0xd2c3, b'\x08')
    cpu.mem_write(0x26000 + 0xe848, (0xf8f8 + MCR).to_bytes(2, 'little'))
    uart = channel()
    cpu.hook_add(x86.UC_HOOK_INSN, lambda _cpu, port, size, data: uart.read(port),
                 None, 1, 0, x86.UC_X86_INS_IN)
    cpu.hook_add(x86.UC_HOOK_INSN,
                 lambda _cpu, port, size, value, data: uart.write(port, value),
                 None, 1, 0, x86.UC_X86_INS_OUT)
    for start, end, blocked in [(0xa5f2b, 0xa5f70, True),
                                (0xa5ebf, 0xa5f06, False)]:
        cpu.reg_write(x86.UC_X86_REG_CS, 0xa000)
        cpu.reg_write(x86.UC_X86_REG_IP, start - 0xa0000)
        cpu.reg_write(x86.UC_X86_REG_AX, 0x022a)
        cpu.hook_add(x86.UC_HOOK_CODE,
                     lambda uc, address, size, data: uc.emu_stop(),
                     None, end, end)
        cpu.emu_start(start, end, count=100)
        assert cpu.reg_read(x86.UC_X86_REG_IP) == end - 0xa0000
        assert bool(uart.mcr & MCR_RTS) == blocked
        assert uart._host_transmit_blocked() == blocked


def test_raw_uart_client_can_deliberately_ignore_flow_control():
    uart = SerialChannel(0xf8f8, pace=10)
    uart.write(uart.base + MCR, MCR_RTS)
    uart.feed(b'ABC')
    uart.advance(0)
    uart.advance(30)
    assert bytes(uart.rx) == b'ABC'
