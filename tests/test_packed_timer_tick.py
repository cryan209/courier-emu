"""Packed native timer state aliases ordinary register reads and writes."""
import random
from dataclasses import fields
from courier_emu.timers import TimerBlock, Timer, TIMER_REGISTERS, IMASK, SOURCE_CONTROL
from courier_emu.timebase import DEFAULT_COURIER, board_for_timer0_compare


def values(block):
    return [tuple(getattr(t, f.name) for f in fields(Timer)) for t in block.timers]


def same(reference, packed):
    assert values(reference) == values(packed)
    assert reference._pending == packed._pending
    assert reference.status() == packed.status()


def test_packed_timer_matches_all_register_and_irq_transitions():
    rng = random.Random(0x186EB)
    reference, packed = TimerBlock(), TimerBlock()
    packed.enable_packed_tick()
    calls = 0
    kernel = packed._packed_tick
    def checked(*args):
        nonlocal calls
        assert kernel(*args) is True
        calls += 1
        return True
    packed._packed_tick = checked
    instr = 0
    addresses = list(TIMER_REGISTERS) + [IMASK, *SOURCE_CONTROL]
    for _ in range(100000):
        op = rng.randrange(12)
        if op < 3:
            addr, size, val = rng.choice(addresses), rng.choice((1, 2)), rng.randrange(65536)
            assert reference.write(addr, size, val, instr) == packed.write(addr, size, val, instr)
        elif op < 5:
            addr, size = rng.choice(list(TIMER_REGISTERS)), rng.choice((1, 2))
            assert reference.read(addr, size, instr) == packed.read(addr, size, instr)
        elif op == 5:
            assert reference.pending_interrupt() == packed.pending_interrupt()
            assert reference.take_interrupt() == packed.take_interrupt()
        elif op == 6:
            # Probe the same state used by the scheduler for its next deadline.
            assert [t.ticks_to_max_count() for t in reference.timers] == [
                t.ticks_to_max_count() for t in packed.timers]
        else:
            instr += rng.randrange(100000)
            reference.tick(instr)
            packed.tick(instr)
        same(reference, packed)
    assert calls > 40000


def test_packed_timer_declines_without_mutating_on_overflow_or_replacement():
    reference, packed = TimerBlock(), TimerBlock()
    packed.enable_packed_tick()
    for block in (reference, packed):
        block.timers[0].control = 0xa001
        block.timers[1].control = 0xa001
        block.timers[1].origin = -(1 << 90)
    before = values(packed)
    assert not packed._packed_tick(packed.timers, packed._packed_owners, packed._pending,
                                  packed._packed_storage, 123)
    assert values(packed) == before
    for block in (reference, packed):
        block.tick(123)
        block.timers[1].origin = 123
        block.timers[1].max_counts = 0
        block.tick(234)
    same(reference, packed)
    # A replaced timer must never cause a stale native record to be updated.
    stale = packed.timers[0]
    stale_before = stale.origin
    for block in (reference, packed):
        block.timers[0] = Timer(0, control=0xa001, compare_a=33)
        block.tick(345)
    same(reference, packed)
    assert stale.origin == stale_before


def test_packed_timer_count_visible_immediately_at_boundary_and_mask():
    reference, packed = TimerBlock(), TimerBlock()
    packed.enable_packed_tick()
    for block in (reference, packed):
        block.timebase = DEFAULT_COURIER
        block.timers[0].control = 0xa001
        block.timers[0].compare_a = 16
        block.timers[0].count = 15
        block.tick(1)
    same(reference, packed)
    assert packed.timers[0].max_counts == 1
    assert packed.pending_interrupt() is None  # masked, request retained
    for block in (reference, packed):
        block.write(IMASK, 2, 0, 1)
    assert packed.pending_interrupt() == reference.pending_interrupt() == 8
    assert packed.take_interrupt() == reference.take_interrupt() == 8
    same(reference, packed)

def test_packed_timer_timebase_change_and_overflow_recovery():
    reference, packed = TimerBlock(), TimerBlock()
    packed.enable_packed_tick()
    for block in (reference, packed):
        block.write(0xff32, 2, 0x7e00, 100)
        block.write(0xff36, 2, 0xe001, 111)
        block.tick(10000)
        assert block.timebase == board_for_timer0_compare(0x7e00)
        block.timers[2].origin = -(1 << 100)
        block.tick(12345)
        # The disabled timer resets its origin on this fallback, which
        # restores the native representation for the following tick.
        assert block.timers[2].origin == block._tick(12345)
    same(reference, packed)
    assert packed._packed_tick(packed.timers, packed._packed_owners, packed._pending,
                               packed._packed_storage, packed._tick(14000))
    reference.tick(14000)
    same(reference, packed)
