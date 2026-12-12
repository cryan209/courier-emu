from types import SimpleNamespace

from courier_emu.machine import CourierMachine, DTE_BIT_INSTRUCTIONS
from courier_emu.uart import DteInputTiming, EbSerial


def test_online_terminal_follows_enabled_async_divisor_not_command_timing():
    uart = EbSerial(control=0x21, baud_compare=0x8015)
    machine = CourierMachine.__new__(CourierMachine)
    machine.uart = uart
    machine.timers = SimpleNamespace(timebase=SimpleNamespace(cycles_per_instruction=5.93))
    machine.online_dte_baud = 115200
    machine.online_mode = False
    assert machine._terminal_bit_period() == DTE_BIT_INSTRUCTIONS
    machine.online_mode = True
    assert uart.async_bit_cycles == 176
    assert machine._terminal_bit_period() == 30
    machine.online_dte_baud = 38400
    assert machine._terminal_bit_period() == 89
    machine.online_dte_baud = 115200
    uart.baud_compare = 0x8040
    assert machine._terminal_bit_period() == 88
    uart.baud_compare = 0x0040
    assert machine._terminal_bit_period() == DTE_BIT_INSTRUCTIONS
    uart.baud_compare = 0x8040
    uart.control = 0x20
    assert machine._terminal_bit_period() == DTE_BIT_INSTRUCTIONS


def test_online_delivery_history_is_bounded_and_preserves_first_and_worst_gaps():
    timing = DteInputTiming()
    for index in range(100):
        at = index * 5000 + (10000 if index >= 50 else 0)
        timing.observe(instructions=at, line_frame=index, byte=index, queued=3,
                       wire_started=at - 4608)
    status = timing.status()
    assert status['deliveries'] == 100
    assert len(status['first']) == len(status['recent']) == 16
    assert status['first'][0]['index'] == 0
    assert status['recent'][-1]['index'] == 99
    assert len(status['largest_gaps']) == 8
    assert status['largest_gaps'][0]['index'] == 50
    assert status['largest_gaps'][0]['gap_instructions'] == 15000
    assert status['recent'][-1]['wire_elapsed_instructions'] == 4608
