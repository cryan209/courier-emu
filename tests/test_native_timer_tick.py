"""Native poll kernel must preserve register values and IRQ queue ordering."""
import random
from courier_emu.timers import TimerBlock, Timer, TIMER_REGISTERS

def test_native_tick_matches_python():
    rng = random.Random(80186)
    old, new = TimerBlock(), TimerBlock()
    new.enable_native_tick()
    kernel = new._native_tick
    native_calls = 0
    def checked(*args):
        nonlocal native_calls
        result = kernel(*args)
        assert result is True
        native_calls += 1
        return result
    new._native_tick = checked
    instr = 0
    for _ in range(100000):
        op = rng.randrange(10)
        if op < 2:
            address = rng.choice(list(TIMER_REGISTERS))
            size = rng.choice((1, 2))
            value = rng.randrange(65536)
            assert old.write(address, size, value, instr) == new.write(address, size, value, instr)
        elif op < 3:
            address = rng.choice(list(TIMER_REGISTERS))
            size = rng.choice((1, 2))
            assert old.read(address, size, instr) == new.read(address, size, instr)
        elif op == 3:
            assert old.take_interrupt() == new.take_interrupt()
        else:
            instr += rng.randrange(100000)
            old.tick(instr)
            new.tick(instr)
        assert [vars(t) for t in old.timers] == [vars(t) for t in new.timers]
        assert old._pending == new._pending
        assert old.status() == new.status()
    assert native_calls > 50_000

def test_native_tick_declines_unusual_timer_list_without_partial_changes():
    old, new = TimerBlock(), TimerBlock()
    new.enable_native_tick()
    for block in (old, new):
        block.timers[0].control = 0xa001
        block.timers[1].origin = -(1<<90)
        block.timers[1].control = 0xa001
    for block in (old, new):
        block.tick(123)
    assert [vars(t) for t in old.timers] == [vars(t) for t in new.timers]
    assert old._pending == new._pending

def test_native_tick_preserves_replaced_timer():
    old, new = TimerBlock(), TimerBlock()
    new.enable_native_tick()
    for block in (old, new):
        block.timers[0] = Timer(0,control=0xa001,compare_a=100)
        block.tick(123)
    assert [vars(t) for t in old.timers] == [vars(t) for t in new.timers]
    assert old._pending == new._pending
