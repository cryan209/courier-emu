"""Compare native UART/board clocking with the exact reference models."""
import random
from dataclasses import fields

from courier_emu.timers import Timer, TimerBlock, TIMER_REGISTERS, IMASK
from courier_emu.uart import (
    EbSerial, B0CMP, B0CNT, S0CON,
    S0TBUF, S0STS, S0RBUF, RECEIVE_VECTOR, TRANSMIT_VECTOR,
)


def uart_values(u):
    return tuple(tuple(u.pending) if f.name == "pending" else getattr(u, f.name)
                 for f in fields(EbSerial))


def timer_values(t):
    return [tuple(getattr(x, f.name) for f in fields(Timer)) for x in t.timers], list(t._pending), t.status()


def test_packed_board_matches_mixed_uart_timer_and_interrupt_operations():
    rng = random.Random(0x186)
    u, v = EbSerial(timed_transmit=True), EbSerial(timed_transmit=True)
    t, p = TimerBlock(), TimerBlock()
    p.enable_packed_tick()
    # Start with active continuous timers, including a masked request.
    for block in (t, p):
        block.write(0xff32, 2, 25200, 0)
        block.write(0xff36, 2, 0xe001, 0)
    now = 0
    fused = 0
    for _ in range(100000):
        op = rng.randrange(14)
        if op < 2:
            address = rng.choice((B0CMP, B0CNT, S0CON, S0TBUF, S0TBUF))
            value = rng.randrange(65536)
            assert u.write(address, 2, value) == v.write(address, 2, value)
        elif op == 2:
            address = rng.choice((B0CMP, B0CNT, S0CON, S0STS, S0RBUF))
            assert u.read(address, 2) == v.read(address, 2)
        elif op == 3:
            byte = rng.randrange(256)
            u.deliver(byte)
            v.deliver(byte)
        elif op == 4:
            if u.pending:
                assert u.take_interrupt() == v.take_interrupt()
        elif op == 5:
            address, value = rng.choice([IMASK, *TIMER_REGISTERS]), rng.randrange(65536)
            assert t.write(address, 2, value, now) == p.write(address, 2, value, now)
        elif op == 6:
            address = rng.choice(list(TIMER_REGISTERS))
            assert t.read(address, 2, now) == p.read(address, 2, now)
        elif op == 7:
            assert t.pending_interrupt() == p.pending_interrupt()
            assert t.take_interrupt() == p.take_interrupt()
        elif op == 8:
            # MMIO serial accesses independently advance the UART clock.
            now += rng.randrange(10000)
            cpi = rng.choice((1.0, 5.0, 5.93, 9.96, 20.0))
            u.advance(now, cpi)
            v.advance(now, cpi)
        else:
            now += rng.randrange(2000)
            t.tick(now)
            u.advance(now, t.timebase.cycles_per_instruction)
            result = p.tick_packed_board(v, now)
            assert result in (1, 2)
            if result == 1:
                v.advance(now, p.timebase.cycles_per_instruction)
            else:
                fused += 1
        assert uart_values(u) == uart_values(v)
        assert u.status() == v.status()
        assert timer_values(t) == timer_values(p)
    assert fused > 25_000


def test_packed_uart_two_slots_and_latched_irq_order():
    ref, packed = EbSerial(timed_transmit=True), EbSerial(timed_transmit=True)
    timers = TimerBlock(); timers.enable_packed_tick()
    for uart in (ref, packed):
        uart.write(B0CMP, 2, 0x8015)
        uart.write(S0CON, 2, 0x21)
        uart.advance(100, 5.93)
        uart.write(S0TBUF, 2, 0x11)
        uart.write(S0TBUF, 2, 0xFE)
        uart.deliver(0x42)
    for now in (100, ref._tx_stop-1, ref._tx_stop, ref._tx_end, 100000):
        ref.advance(now, 5.93)
        result = timers.tick_packed_board(packed, now)
        assert result in (1, 2)
        if result == 1:
            packed.advance(now, 5.93)
        assert uart_values(ref) == uart_values(packed)
    assert packed.pending == ref.pending
    assert packed.take_interrupt() == RECEIVE_VECTOR
    assert packed.take_interrupt() == TRANSMIT_VECTOR
    assert not packed.pending
    assert packed.read(S0STS, 2) & 0x20
    assert not packed.read(S0STS, 2) & 0x20


def test_declined_timer_state_does_not_advance_either_clock():
    timers, uart = TimerBlock(), EbSerial()
    timers.enable_packed_tick()
    timers.timers[0] = Timer(0)
    old_t, old_u = timer_values(timers), uart_values(uart)
    assert timers.tick_packed_board(uart, 100) == 0
    assert timer_values(timers) == old_t and uart_values(uart) == old_u


def test_unsupported_due_uart_leaves_uart_state_unchanged_but_ticks_timers_once():
    timers, reference = TimerBlock(), TimerBlock()
    timers.enable_packed_tick()
    uart = EbSerial(timed_transmit=True)
    uart.write(B0CMP, 2, 0x8015)
    uart.write(S0CON, 2, 0x21)
    uart.advance(100, 5.93)
    uart.write(S0TBUF, 2, 0xff)
    now = uart._tx_stop
    uart.baud_compare = 1 << 90  # deliberately ineligible native register state
    old_u = uart_values(uart)
    assert timers.tick_packed_board(uart, now) == 1
    reference.tick(now)
    assert timer_values(timers) == timer_values(reference)
    assert uart_values(uart) == old_u
    uart.advance(now, 5.93)
    assert uart.pending[0] == TRANSMIT_VECTOR


def test_native_due_paths_latch_once_even_across_two_frames():
    timers, uart = TimerBlock(), EbSerial(timed_transmit=True)
    timers.enable_packed_tick()
    uart.write(B0CMP, 2, 0x8015)
    uart.write(S0CON, 2, 0x21)
    uart.advance(100, 5.93)
    uart.write(S0TBUF, 2, 0x55)
    uart.write(S0TBUF, 2, 0xaa)
    uart.deliver(0xfe)
    assert timers.tick_packed_board(uart, uart._tx_stop-1) == 2
    assert list(uart.pending) == [RECEIVE_VECTOR]
    assert timers.tick_packed_board(uart, 100000) == 2
    assert uart._tx_end is None and uart._tx_buffer is None
    assert list(uart.pending) == [RECEIVE_VECTOR, TRANSMIT_VECTOR]
    assert uart.transmit_complete
    assert uart.take_interrupt() == RECEIVE_VECTOR
    assert uart.take_interrupt() == TRANSMIT_VECTOR


def test_native_timebase_conversion_on_25mhz_and_fractional_ticks():
    ref, fused = TimerBlock(), TimerBlock()
    fused.enable_packed_tick()
    uart = EbSerial()
    for block in (ref, fused):
        block.write(0xff32, 2, 0x7e00, 10)
        block.write(0xff36, 2, 0xe001, 12)
    for now in (13, 157, 259, 100001, 29999999, 1 << 41):
        ref.tick(now)
        assert fused.tick_packed_board(uart, now) == 2
        assert timer_values(ref) == timer_values(fused)


def test_missing_board_export_uses_separate_reference_service():
    timers, uart = TimerBlock(), EbSerial()
    timers.enable_packed_tick()
    timers._packed_board_tick = None
    snapshot = timer_values(timers), uart_values(uart)
    assert timers.tick_packed_board(uart, 123) == 0
    assert (timer_values(timers), uart_values(uart)) == snapshot
