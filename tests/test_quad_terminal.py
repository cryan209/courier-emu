from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest

from courier_emu.machine import CourierMachine
from courier_emu.quad_image import QuadImage
from courier_emu.quad_terminal import QuadTerminal


class Memory:
    def __init__(self, state, carrier):
        self.bytes = {0x81f8: state & 255, 0x81f9: state >> 8, 0x8311: carrier}
        self.writes = []

    def mem_read(self, address, count):
        return bytes(self.bytes.get(address + offset, 0) for offset in range(count))

    def mem_write(self, address, value):
        self.writes.append((address, value))
        self.bytes.update({address + offset: byte for offset, byte in enumerate(value)})


def machine(state=0x91a1, carrier=4):
    delivered = []
    return SimpleNamespace(uc=Memory(state, carrier), instructions=50_000_000,
                           _accept_dte_attention=lambda uc: None,
                           serial_rx=deque(b'DATA'), serial=bytearray(), output_latches={},
                           uart=SimpleNamespace(pending=False, receive_available=True, receive_enabled=True,
                                                async_frame_instructions=0,
                                                deliver=delivered.append),
                           delivered=delivered)


@pytest.mark.parametrize('kwargs', [{'interval': 0}, {'interval': -1}, {'online_interval': 0}])
def test_terminal_byte_intervals_must_be_positive(kwargs):
    with pytest.raises(ValueError, match='positive'):
        QuadTerminal(**kwargs)


def test_quad_online_cts_stops_before_dequeue_and_resumes_in_order():
    current = machine()
    terminal = QuadTerminal(online_interval=100)
    current.output_latches[0x92] = 0xff
    for _ in range(3):
        terminal.service(current, True)
        current.instructions += 1000
    assert terminal.cts_pauses == 1 and terminal.cts_blocked
    assert bytes(current.serial_rx) == b'DATA'
    current.output_latches[0x92] = 0xfb
    terminal.service(current, True)
    assert current.delivered == [ord('D')] and not terminal.cts_blocked
    current.instructions = terminal.next_byte
    current.output_latches[0x92] = 4
    terminal.service(current, True)
    assert terminal.cts_pauses == 2 and bytes(current.serial_rx) == b'ATA'
    current.output_latches[0x92] = 0
    terminal.service(current, True)
    assert current.delivered == list(b'DA')
    assert not current.uc.writes


def test_fast_terminal_cannot_outrun_a_full_configured_uart_frame():
    from courier_emu.uart import EbSerial, S0RBUF

    current = machine()
    current.uart = EbSerial(control=0x21, baud_compare=0x8040)
    current.uart.advance(current.instructions, 5.93)
    terminal = QuadTerminal(online_interval=750)
    terminal.service(current, True)
    assert terminal.next_byte == current.instructions + 877
    current.uart.take_interrupt()
    assert current.uart.read(S0RBUF, 2) == ord('D')
    current.instructions += 876
    terminal.service(current, True)
    assert terminal.received == 1
    current.instructions += 1
    terminal.service(current, True)
    assert terminal.received == 2


def test_online_interval_defaults_to_the_existing_general_interval():
    terminal = QuadTerminal(interval=10_000)
    current = machine()
    terminal.service(current, True)
    assert terminal.next_byte == current.instructions + 10_000


def test_online_bytes_use_guest_uart_handler_without_callback_patches():
    terminal = QuadTerminal()
    current = machine()
    terminal.service(current, True)
    assert current.delivered == [ord('D')]
    assert current.uc.writes == []
    assert terminal.opened == 0
    assert terminal.command_start  # Data must not change command-boundary bookkeeping.
    terminal.service(current, True)
    assert current.delivered == [ord('D')]  # Respect the DTE character deadline.
    current.instructions = terminal.next_byte
    terminal.service(current, True)
    assert current.delivered == [ord('D'), ord('A')]


@pytest.mark.parametrize('carrier,interrupts,pending', [(0, True, False),
                                                        (4, False, False),
                                                        (4, True, True)])
def test_online_delivery_requires_carrier_interrupts_and_free_uart(carrier, interrupts, pending):
    current = machine(carrier=carrier)
    current.uart.receive_available = not pending
    QuadTerminal().service(current, interrupts)
    assert not current.delivered
    assert not current.uc.writes


def test_pending_tx_allows_independent_online_rx_but_blocks_command_open():
    from courier_emu.uart import EbSerial, S0TBUF, S0RBUF, RECEIVE_VECTOR, TRANSMIT_VECTOR

    current = machine()
    current.uart = EbSerial(control=0x21)
    current.uart.write(S0TBUF, 1, 0x81)
    QuadTerminal().service(current, True)
    assert current.uart.take_interrupt() == RECEIVE_VECTOR
    assert current.uart.read(S0RBUF, 2) == ord('D')
    assert not current.uc.writes
    current.uc = Memory(0x91e6, 0)
    QuadTerminal().service(current, True)
    assert not current.uc.writes
    assert bytes(current.serial_rx) == b'ATA'
    assert current.uart.take_interrupt() == TRANSMIT_VECTOR


def test_online_pacing_is_configurable_without_speeding_up_command_autobaud():
    terminal = QuadTerminal(interval=100_000, online_interval=10_000)
    current = machine()
    terminal.service(current, True)
    assert terminal.next_byte == current.instructions + 10_000
    current = machine(state=0x91e6, carrier=0)
    current.timers = SimpleNamespace(write=lambda *args: None)
    terminal = QuadTerminal(interval=100_000, online_interval=10_000)
    terminal.service(current, True)
    assert terminal.next_byte == current.instructions + 100_000


def test_online_delivery_waits_for_firmware_to_enable_receiver():
    current = machine()
    current.uart.receive_enabled = False
    QuadTerminal().service(current, True)
    assert not current.delivered
    assert len(current.serial_rx) == 4


@pytest.mark.parametrize('state,carrier', [(0x91a1, 4), (0x91e6, 0)])
def test_unread_byte_blocks_delivery_even_after_interrupt_dispatch(state, carrier):
    from courier_emu.uart import EbSerial, S0RBUF

    terminal = QuadTerminal()
    current = machine(state=state, carrier=carrier)
    current.timers = SimpleNamespace(write=lambda *args: None)
    current.uart = EbSerial(control=0x21)
    current.uart.deliver(0x80)
    current.uart.pending.clear()  # ISR entered, but has not read the buffer.
    queued = bytes(current.serial_rx)
    terminal.service(current, True)
    assert bytes(current.serial_rx) == queued
    assert terminal.received == terminal.opened == 0
    assert not current.uc.writes
    assert current.uart.overruns == 0
    assert current.uart.read(S0RBUF, 2) == 0x80

    terminal.service(current, True)
    assert terminal.received == 1
    assert current.uart.read(S0RBUF, 2) == queued[0]
    assert current.uart.overruns == 0


def test_online_stream_preserves_all_octets_under_slow_firmware_reads():
    from courier_emu.uart import EbSerial, S0RBUF

    terminal = QuadTerminal(interval=1)
    current = machine()
    current.uart = EbSerial(control=0x21)
    payload = bytes(range(256)) * 4
    current.serial_rx = deque(payload)
    received = bytearray()
    while current.serial_rx:
        terminal.service(current, True)
        current.uart.pending.clear()
        current.instructions += 100_000
        terminal.service(current, True)  # Deliberately late buffer read.
        received.append(current.uart.read(S0RBUF, 2))
    assert received == payload
    assert terminal.received == len(payload)
    assert current.uart.overruns == 0
    assert terminal.opened == 0
    assert not current.uc.writes


@pytest.mark.parametrize('framing,expected', [(None, 3), ('stored', 3), ('8N1', 0),
                                              ('7M1', 1), ('7O1', 2), ('7E1', 3)])
def test_quad_attention_sets_only_active_framing(framing, expected):
    current = machine(state=0x91e6, carrier=0)
    current.timers = SimpleNamespace(write=lambda *args: None)
    current.uc.bytes.update({0xa88a: 3, 0x8633: 3})
    current.quad_terminal = QuadTerminal()
    current._dte_framing_override = framing
    CourierMachine._select_dte_framing(current, b'')
    current._accept_dte_attention = lambda uc: CourierMachine._accept_dte_attention(current, uc)
    current.quad_terminal.service(current, True)
    assert current.uc.bytes[0xa88a] == expected
    assert current.uc.bytes[0x8633] == 3
    assert current._dte_attention_seen
    assert any(a == 0xa88a for a, _ in current.uc.writes) == (framing not in (None, 'stored'))


@pytest.mark.parametrize('framing,settings,ok', [
    ('stored', b'PARITY=E  WORDLEN=7', '8d0acf4b8d0a'),
    ('8N1', b'PARITY=N  WORDLEN=8', '0d0a4f4b0d0a'),
])
def test_quad_firmware_reports_framing_and_transmits_raw_result(framing, settings, ok):
    capture = Path(__file__).resolve().parents[1] / 'artifacts/quad-identify-20260910'
    flash, ram = capture / 'flash.bin', capture / 'ram.bin'
    if not flash.is_file() or not ram.is_file():
        pytest.skip('optional Quad image capture unavailable')
    image = QuadImage.modem(flash.read_bytes(), ram.read_bytes())
    guest = CourierMachine(image, quad_terminal=True, tick_ms=5, dte_framing=framing,
                           serial_input=b'ATQ0V1\rATI4\r')
    if framing == '8N1':
        guest.quad_terminal.attention_baud = 115200
    assert guest.run(8_000_000).error is None
    raw = guest.serial[guest.quad_terminal.output_start:]
    assert raw.startswith(bytes.fromhex(ok))
    text = bytes(b & 127 for b in raw)
    assert settings in text
    assert (b'BAUD=115200' if framing == '8N1' else b'BAUD=9600 ') in text


@pytest.mark.parametrize('baud,index', [(None, 6), (38400, 8), (57600, 9), (115200, 10)])
def test_quad_baud_detection_only_at_command_opening(baud, index):
    terminal = QuadTerminal(attention_baud=baud)
    current = machine(state=0x91e6, carrier=0)
    current.timers = SimpleNamespace(write=lambda *args: None)
    current.uc.bytes[0xa889] = 6
    current.uart.baud_compare = 0x8015
    terminal.service(current, True)
    assert current.uc.bytes[0xa889] == index
    assert current.uart.baud_compare == 0x8015
    # Guest changes speed in data mode. Never undo its choice.
    current.uc.bytes.update({0x81f8: 0xa1, 0x8311: 4, 0xa889: 8})
    current.uart.baud_compare = 0x8040
    current.instructions = terminal.next_byte
    current.uc.writes.clear()
    terminal.service(current, True)
    assert current.delivered == list(b'DA')
    assert not current.uc.writes
    assert current.uart.baud_compare == 0x8040


def test_command_autobaud_adapter_still_opens_at_attention_boundary():
    terminal = QuadTerminal()
    current = machine(state=0x91e6, carrier=0)
    current.timers = SimpleNamespace(write=lambda *args: None)
    current.output_latches[0x92] = 4  # Data flow gating must not block AT.
    terminal.service(current, True)
    assert terminal.opened == 1
    assert current.delivered == [ord('D')]
    assert (0x81f4, (0xf85d).to_bytes(2, 'little')) in current.uc.writes
