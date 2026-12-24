from __future__ import annotations

from dataclasses import dataclass, field

from typing import Callable

from .timebase import DEFAULT_COURIER, Timebase, board_for_timer0_compare
from typing import Any


# The peripheral control block is relocated into memory at 0x0ff00, which the
# 1998 ROM's own setup table does with `out 0xffa8, 0x10ff`. Both firmwares
# then reach the timers as ordinary memory.
PCB_BASE = 0xFF00

# 80C186EB timer block. This is not the original 80186 layout - that one puts
# timer 0 at PCB offset 0x50 - and the register addresses both firmwares use
# are the EB's:
#
#   T0  count 0xff30  compare A 0xff32  compare B 0xff34  control 0xff36
#   T1  count 0xff38  compare A 0xff3a  compare B 0xff3c  control 0xff3e
#   T2  count 0xff40  compare A 0xff42                    control 0xff46
TIMER_REGISTERS: dict[int, tuple[int, str]] = {
    0xFF30: (0, "count"),
    0xFF32: (0, "compare_a"),
    0xFF34: (0, "compare_b"),
    0xFF36: (0, "control"),
    0xFF38: (1, "count"),
    0xFF3A: (1, "compare_a"),
    0xFF3C: (1, "compare_b"),
    0xFF3E: (1, "control"),
    0xFF40: (2, "count"),
    0xFF42: (2, "compare_a"),
    0xFF46: (2, "control"),
}
TIMER_WINDOW = (min(TIMER_REGISTERS), max(TIMER_REGISTERS) + 1)

# Control word bits.
CONTROL_ENABLE = 0x8000
CONTROL_INHIBIT = 0x4000  # write gate for ENABLE; not itself stored
CONTROL_INTERRUPT = 0x2000
CONTROL_REGISTER_IN_USE = 0x1000
CONTROL_MAX_COUNT = 0x0020
CONTROL_RETRIGGER = 0x0010
CONTROL_PRESCALER = 0x0008
CONTROL_EXTERNAL = 0x0004
CONTROL_ALTERNATE = 0x0002
CONTROL_CONTINUOUS = 0x0001

COUNT_MODULUS = 0x10000
_NATIVE_TIMER_FIELDS = ("control", "compare_a", "compare_b", "count", "origin", "max_counts", "index")
_UART_CLOCK_FIELDS = ("_tx_end", "_tx_stop", "_now", "_cycles_per_instruction",
                      "_tx_buffer", "baud_compare", "transmit_complete")

# Interrupt controller registers, at the same peripheral control block. The
# boot block programs these through I/O space and only then relocates the block
# into memory, so both paths reach the same model.
IMASK = 0xFF08
TIMER_CONTROL = 0xFF12
SOURCE_CONTROL = {
    0xFF12: "timer",
    0xFF14: "dma0",
    0xFF16: "dma1",
    0xFF18: "int0",
    0xFF1A: "int1",
    0xFF1C: "int2",
    0xFF1E: "int3",
}
# IMASK holds the same per-source mask bits the control registers do, in this
# order, so a write to either has to move the other.
IMASK_ORDER = ("timer", "dma0", "dma1", "int0", "int1", "int2", "int3")
CONTROL_MASK_BIT = 0x08

# 80186 interrupt types for the three timers. The timers share one control
# register in the interrupt controller but have separate vectors.
TIMER_VECTORS = (8, 18, 19)

# The 1998 ROM calibrates its system tick from an external interrupt rather
# than from a timer alone. 0x9eb73 starts timer 1 as a stopwatch and unmasks
# INT1; the INT1 handler at 9ea4:0722 reads timer 1's count, sets timer 2's
# compare to one and a half times it, unmasks the timer interrupt, and stops
# both timer 1 and INT1. Timer 2 is the tick from then on.
#
# So timer 1's compare of 54,166 ticks - 10.8 ms - is a timeout, not a period:
# on hardware the INT1 edge always arrives first, and a run with no source for
# it lets timer 1 wrap into a handler that only makes sense in another context.
# What drives INT1 physically is not established here. Because the handler
# measures the interval between the unmask and the edge, that interval is the
# calibration, and the tick that comes out of it is one and a half times it.
# The default below therefore lands the tick at the 10 ms the answer machine's
# ring qualification window independently points to.
INT0_VECTOR = 12
INT1_VECTOR = 13
INT1_CALIBRATION_MS = 7

# Timers are advanced on register access and on this stride, which has to be
# short enough that a max count is never missed: the shortest period either
# firmware programs is timer 1's 54,166 ticks, about 36,500 instructions.
TIMER_POLL_INSTRUCTIONS = 1_024

# The timers count CLKOUT/4, and the harness's instruction rate is that same
# CLKOUT divided by the cycles an instruction takes. Only the ratio of the two
# is used, and in that ratio the crystal cancels: ticks per instruction is the
# cycle count over four, whichever board is running. One pair therefore serves
# the 20.16 MHz 302/403 and the 25.8048 MHz main211 alike.
#
# The figures below are main211's - its 25.8048 MHz crystal, and the 4,348
# instructions per millisecond daa.py derives from the codec's own sample
# count, which is 5.93 cycles an instruction.
#
# They were 5,000,000 against 1,111,000, which is 4.50 ticks per instruction
# where this is 1.48: the timer block ran three times fast against the line.
# That pair paired a 20 MHz part with the 1,111 figure daa.py has since
# retracted as circular, and it survived the correction there.
#
# Timer 0 is the cross-check, because both builds program it for 5.000 ms on
# their own crystal. main211 uses 0x7e00 - 32,256 ticks - and at this ratio
# that is 21,740 instructions, which is 5.000 ms at daa.py's rate. The old
# pair put the same compare at 7,167 instructions, or 1.6 ms.
# Both figures now come from `timebase`, which keeps the crystal and the cycle
# count apart so that one model serves every board. The pair below is the
# 302/403's, because that is the behavioural reference and what a run assumes
# until the firmware identifies itself; `TimerBlock` re-pins to the board whose
# T0CMPA the firmware actually writes.
#
# The paragraph above is why the old pair could be a single one: only the ratio
# reaches the timers, and in that ratio the crystal cancels. What it did not
# cover is everything that takes INSTRUCTIONS_PER_SECOND as an *absolute* rate
# - a frame period, a baud divisor - and those were reading main211's
# 25.8048 MHz figure on a 20.16 MHz board, 28% fast.
TIMER_CLOCK_HZ = DEFAULT_COURIER.timer_clock_hz
INSTRUCTIONS_PER_SECOND = DEFAULT_COURIER.instructions_per_second
# The same figure the paragraph above names, as a constant, because more than
# the timers need it. An 80186 instruction is not a clock cycle, and anything
# that converts between the CPU's instruction count and another part's *clock*
# has to divide by this or it is out by nearly six. The C52 is single-cycle, so
# the two processors' instruction rates differ by this factor even when they
# share a crystal - which is what `bridge.dsp_steps` gets wrong when it scales
# by the clock ratio alone. See docs/hardware-timebase-and-audio-path.md.
CYCLES_PER_INSTRUCTION = DEFAULT_COURIER.cycles_per_instruction

# How the harness drives the board's periodic edge. Both of these describe
# the time base rather than the machine that applies them, and the command
# line needs both to build its parser - reaching them through machine.py
# imported the whole board model to read two numbers.

# The period that makes the countdowns elapse at a plausible rate, and **the
# default since 2026-09-13**. It used to be off by default, on the grounds that
# supplying it changes call timing and the linked pair answers OK where an
# undriven run reports NO CARRIER - which of those is faithful was open.
#
# What settled it is that an undriven run is not a slower run, it is a broken
# one. Both 512 KiB flash captures stall in the same place without a tick: the
# 25 MHz 2806 capture faults at 5,684,093 instructions and the 20.16 MHz 4.03d
# capture stops at 5,689,414, within 0.1% of each other, two boards and two
# generations at the same wall. With the tick both run to a 60,000,000
# instruction limit clean, and the 2806 prints its own ATI7. See
# docs/running-the-25mhz-image.md.
#
# A board whose periodic service never runs is not a state any hardware is in,
# so the faithful default is the one that drives it. Pass `tick_ms=0` (or
# `--tick-ms 0`) to get the old undriven behaviour back for a comparison.
#
# This remains a stand-in: what produces the real edge is not established - see
# the INT0 note below - and modelling that is the actual fix.
SUGGESTED_TICK_MS = 5

# The other candidate source, and the only one that leaves both of the
# firmware's mutual watchdogs quiet: pace the chain off the DSP frame
# interrupt instead of off a period. The two watchdogs bound the legal ratio
# to between 1/25 and 3 ticks per DSP interrupt, and 1:1 sits inside it. This
# is opt-in because the ratio is a choice within that band rather than a
# measurement, and because it delivers an edge the interrupt controller has
# masked - see "Pacing the chain from the DSP interrupt".
TICK_SOURCES = ("dsp",)


def ticks_for(instructions: int, timebase=DEFAULT_COURIER) -> int:
    """Instructions to timer ticks. Only the ratio is used, and the crystal
    cancels in it, so this answers the same for either 186 board."""
    return int(instructions * timebase.ticks_per_instruction)


@dataclass
class Timer:
    """One 80C186EB timer, counting from the harness's instruction clock."""

    index: int
    control: int = 0
    compare_a: int = 0
    compare_b: int = 0
    count: int = 0
    # Tick at which `count` was last true, so a count written by the firmware
    # stays the origin for everything after it.
    origin: int = 0
    max_counts: int = 0

    @property
    def enabled(self) -> bool:
        return bool(self.control & CONTROL_ENABLE)

    @property
    def continuous(self) -> bool:
        return bool(self.control & CONTROL_CONTINUOUS)

    @property
    def counts_internally(self) -> bool:
        """Whether this timer advances from the modelled clock at all.

        An external-clock timer counts a pin this harness has no source for,
        and a prescaled timer counts timer 2's output. Neither is modelled, so
        both are reported as not counting rather than counted wrongly.
        """
        return not self.control & (CONTROL_EXTERNAL | CONTROL_PRESCALER)

    @property
    def period(self) -> int:
        """Counts between one max count and the next.

        A compare of zero is a full 65,536, which is what the ROM's timer
        self-test relies on: it enables timer 2 with both the count and the
        compare at zero and waits for the wrap.
        """
        compare = self.compare_a or COUNT_MODULUS
        if self.control & CONTROL_ALTERNATE:
            # Alternating mode runs A then B. Modelling the pair as one period
            # keeps the max-count rate right, which is what the firmware waits
            # on; which half is live is reported through RIU only as written.
            compare += self.compare_b or COUNT_MODULUS
        return compare

    def advance(self, tick: int) -> None:
        """Bring the count up to `tick`, latching every max count on the way."""
        control = self.control
        if not control & CONTROL_ENABLE or control & (CONTROL_EXTERNAL | CONTROL_PRESCALER):
            self.origin = tick
            return
        elapsed = tick - self.origin
        if elapsed <= 0:
            return
        period = self.compare_a or COUNT_MODULUS
        if control & CONTROL_ALTERNATE:
            period += self.compare_b or COUNT_MODULUS
        total = self.count + elapsed
        self.origin = tick
        # Almost every 64-instruction service lands before the next max
        # count. Avoid allocating the quotient/remainder tuple in that case.
        if total < period:
            self.count = total
            return
        wraps, self.count = divmod(total, period)
        self.max_counts += wraps
        control |= CONTROL_MAX_COUNT
        if not control & CONTROL_CONTINUOUS:
            # Single shot stops on the first max count, as before.
            control &= ~CONTROL_ENABLE
            self.count = 0
        self.control = control

    def ticks_to_max_count(self) -> int | None:
        """Ticks until the next max count, or None if it will never come."""
        if not self.enabled or not self.counts_internally:
            return None
        return self.period - self.count

    def write(self, name: str, value: int) -> None:
        if name != "control":
            setattr(self, name, value & 0xFFFF)
            return
        # ENABLE only changes when INHIBIT is set in the same write, and INHIBIT
        # is a gate rather than a stored bit. MAX COUNT is a status bit the
        # firmware clears by writing it back as zero.
        control = self.control
        if value & CONTROL_INHIBIT:
            control = (control & ~CONTROL_ENABLE) | (value & CONTROL_ENABLE)
        writable = (
            CONTROL_INTERRUPT
            | CONTROL_REGISTER_IN_USE
            | CONTROL_MAX_COUNT
            | CONTROL_RETRIGGER
            | CONTROL_PRESCALER
            | CONTROL_EXTERNAL
            | CONTROL_ALTERNATE
            | CONTROL_CONTINUOUS
        )
        self.control = (control & ~writable) | (value & writable)

    def status(self) -> dict[str, Any]:
        return {
            "control": f"{self.control:#06x}",
            "enabled": self.enabled,
            "continuous": self.continuous,
            "compare_a": self.compare_a,
            "compare_b": self.compare_b,
            "count": self.count,
            "max_counts": self.max_counts,
        }


def _packed_field(offset: int):
    """A Python timer field directly aliases its native record."""
    def get(self):
        if offset in self._overflow:
            return self._overflow[offset]
        return self._storage[self._base + offset]

    def set_value(self, value):
        if type(value) is int and -(1 << 63) <= value < (1 << 63):
            self._storage[self._base + offset] = value
            if offset in self._overflow:
                del self._overflow[offset]
                self._storage[self._base + 7] = len(self._overflow)
        else:
            # Unusual diagnostic values retain Python's exact semantics. The
            # native poll refuses this entire record until they are restored.
            self._overflow[offset] = value
            self._storage[self._base + 7] = len(self._overflow)
    return property(get, set_value)


class _PackedTimer(Timer):
    """Same register/clock methods as Timer, with contiguous int64 storage.

    No deferred synchronization: a register read or write and the native
    poll see the same count/origin/IRQ state. Only the exact opt-in model
    uses these records; ordinary Timer objects remain unchanged.
    """
    control = _packed_field(0)
    compare_a = _packed_field(1)
    compare_b = _packed_field(2)
    count = _packed_field(3)
    origin = _packed_field(4)
    max_counts = _packed_field(5)
    index = _packed_field(6)

    def __init__(self, source: Timer, storage, base: int):
        self._storage, self._base, self._overflow = storage, base, {}
        for name in _NATIVE_TIMER_FIELDS:
            setattr(self, name, getattr(source, name))


@dataclass
class InterruptController:
    """Just the mask side of the 80186 interrupt controller.

    Priority, nesting, and the poll registers are not modelled - what the
    firmware needs from this is the gate. The 1998 ROM's boot table writes
    IMASK = 0x0079, which masks the timers, and the external interrupt that
    calibrates its tick is what later clears the timer mask by writing zero to
    the timer control register. Delivering a timer interrupt through a mask the
    firmware has deliberately set lands in a half-installed handler.
    """

    masked: dict[str, bool] = field(
        default_factory=lambda: {name: True for name in IMASK_ORDER}
    )
    writes: int = 0

    def write(self, address: int, value: int) -> bool:
        if address == IMASK:
            self.writes += 1
            for index, name in enumerate(IMASK_ORDER):
                self.masked[name] = bool(value & (1 << index))
            return True
        name = SOURCE_CONTROL.get(address)
        if name is None:
            return False
        self.writes += 1
        self.masked[name] = bool(value & CONTROL_MASK_BIT)
        return True

    def enabled(self, name: str) -> bool:
        return not self.masked.get(name, True)

    def status(self) -> dict[str, Any]:
        return {"writes": self.writes, "masked": dict(self.masked)}


@dataclass
class TimerBlock:
    """The three peripheral timers, addressed as memory at the relocated PCB.

    `answers_reads` is what separates the two firmwares this harness runs. A
    ROM boots from its reset vector and programs the whole control block on the
    way, so its timers can be read back from the model. An XMF is entered at
    the application, past the boot block that sets the block up, and its delays
    are already served by the harness's hand-calibrated helpers - answering its
    reads from the model instead puts its timer interrupt service routine on a
    path it does not return from. Its writes are still tracked, so a run still
    reports what the firmware programmed.
    """

    fast: bool = True
    answers_reads: bool = True
    timers: list[Timer] = field(default_factory=lambda: [Timer(index) for index in range(3)])
    # Ticks granted to satisfy polls immediately, counted for reporting only.
    # The grant itself is applied to the polled timer's own origin, so it does
    # not reach the shared clock - see `read`.
    granted: int = 0
    accelerated: int = 0
    reads: int = 0
    writes: int = 0
    interrupts: int = 0
    controller: InterruptController = field(default_factory=InterruptController)
    #: The board this run believes it is on. It starts at the 302/403 and is
    #: re-pinned when the firmware programs a T0CMPA that identifies another.
    timebase: Timebase = DEFAULT_COURIER
    #: Called with the new board when that happens, so whatever cached a rate
    #: derived from the old one can recompute it.
    on_timebase_change: Callable[[Timebase], None] | None = None
    timebase_pinned: bool = False
    _pending: list[int] = field(default_factory=list)

    def _tick(self, instructions: int) -> int:
        return ticks_for(instructions, self.timebase)

    def _identify_board(self, index: int, name: str, value: int) -> None:
        """Take the crystal from the timer constant the firmware just wrote.

        Both 186 firmwares program timer 0 for 5.000 ms on their own crystal,
        so the compare names the board: 25,200 counts is 5 ms only at
        20.16 MHz and 32,256 only at 25.8048 MHz. The 7.4.16 board checks its
        own value back at 0x4a83b, which is the firmware agreeing that this
        constant is the one that identifies it.

        Only a value that names a board moves anything; anything else leaves
        the assumed board alone rather than guessing from it.
        """
        if index or name != "compare_a" or self.timebase_pinned:
            return
        board = board_for_timer0_compare(value)
        if board is None or board is self.timebase:
            self.timebase_pinned = board is not None
            return
        self.timebase = board
        self.timebase_pinned = True
        if self.on_timebase_change is not None:
            self.on_timebase_change(board)

    def read(
        self, address: int, size: int, instructions: int, *, grant: bool = True
    ) -> int | None:
        """Return the value at a timer register, or None if it is not one.

        `grant` declines the max-count acceleration below. The bit is a
        calibrated delay's completion in most of the firmware, but the DSP
        transfer routines reuse it as their handshake timeout, where granting
        it at the first poll reports a failure that never happened.
        """
        entry = TIMER_REGISTERS.get(address)
        if entry is None:
            return None
        index, name = entry
        timer = self.timers[index]
        self.reads += 1
        timer.advance(self._tick(instructions))
        if (
            name == "control"
            and grant
            and self.fast
            and self.answers_reads
            and not timer.control & CONTROL_MAX_COUNT
        ):
            # Both firmwares busy-wait on MAX COUNT for their calibrated
            # delays. Granting the wait at the first poll is the same
            # acceleration the harness already applies to the delay helpers,
            # and it advances the timer's own count rather than faking the bit,
            # so the count and the max-count total stay consistent.
            #
            # The grant moves only this timer's origin. Advancing a clock the
            # other two share would age them by the whole of every delay
            # anyone waits on, which is how a scratch delay ends up wrapping
            # the timer another part of the firmware is measuring with - the
            # ROM's timer 1 took its first max count 4.8 periods early that
            # way, on a grant collected by polls of timer 0.
            remaining = timer.ticks_to_max_count()
            if remaining is not None:
                timer.origin -= remaining
                self.granted += remaining
                self.accelerated += 1
                timer.advance(self._tick(instructions))
        if not self.answers_reads:
            return None
        value = timer.control if name == "control" else getattr(timer, name)
        return value & 0xFF if size == 1 else value & 0xFFFF

    def write(self, address: int, size: int, value: int, instructions: int) -> bool:
        if self.controller.write(address, value):
            return True
        entry = TIMER_REGISTERS.get(address)
        if entry is None:
            return False
        index, name = entry
        timer = self.timers[index]
        self.writes += 1
        timer.advance(self._tick(instructions))
        if size == 1:
            current = timer.control if name == "control" else getattr(timer, name)
            value = (current & 0xFF00) | (value & 0xFF)
        timer.write(name, value)
        self._identify_board(index, name, timer.compare_a)
        timer.origin = self._tick(instructions)
        return True

    def enable_native_tick(self) -> None:
        """Opt in to the native polling kernel on the exact board timer model."""
        import importlib.util
        from .x86_native import build_library
        spec = importlib.util.spec_from_file_location("_x86_native", build_library())
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if type(self) is TimerBlock:
            self._native_tick = module.tick_timers
            self.tick = self._tick_native

    def enable_packed_tick(self) -> None:
        """Use one native buffer for the three exact board timers."""
        if (type(self) is not TimerBlock or len(self.timers) != 3
                or any(type(t) is not Timer for t in self.timers)):
            return
        from array import array
        import importlib.util
        from .x86_native import build_library
        spec = importlib.util.spec_from_file_location("_x86_native", build_library())
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        kernel = getattr(module, "tick_packed_timers", None)
        if kernel is None:
            self.enable_native_tick()
            return
        storage = array("q", [0] * 24)
        if storage.itemsize != 8:
            self.enable_native_tick()
            return
        owners = tuple(_PackedTimer(t, storage, i * 8)
                       for i, t in enumerate(self.timers))
        self.timers[:] = owners
        self._packed_storage, self._packed_owners = storage, owners
        self._packed_tick = kernel
        self._packed_board_tick = getattr(module, "tick_packed_board", None)
        self.tick = self._tick_packed

    def tick_packed_board(self, uart, instructions: int) -> int:
        """0: timers declined; 1: timers ran; 2: also advanced UART and latched any TX request."""
        kernel = getattr(self, "_packed_board_tick", None)
        if kernel is None:
            return 0
        tb = self.timebase
        if type(tb) is not Timebase:
            return 0
        result = kernel(self.timers, self._packed_owners, self._pending,
                        self._packed_storage, tb.timer_divisor, uart.__dict__,
                        _UART_CLOCK_FIELDS, instructions, tb.cycles_per_instruction)
        if result == 3:
            uart._request(0x15)
            return 2
        return result

    def _tick_packed(self, instructions: int) -> None:
        if not self._packed_tick(self.timers, self._packed_owners, self._pending,
                                 self._packed_storage, self._tick(instructions)):
            TimerBlock.tick(self, instructions)

    def _tick_native(self, instructions: int) -> None:
        tick = self._tick(instructions)
        if not self._native_tick(
                self.timers, self._pending, _NATIVE_TIMER_FIELDS, tick, Timer):
            TimerBlock.tick(self, instructions)

    def tick(self, instructions: int) -> None:
        """Advance every timer and latch an interrupt for each max count."""
        tick = self._tick(instructions)
        for timer in self.timers:
            before = timer.max_counts
            timer.advance(tick)
            if timer.max_counts == before or not timer.control & CONTROL_INTERRUPT:
                continue
            # One request per max count, not one per poll: the request is the
            # edge, and the firmware acknowledges it through the interrupt
            # controller rather than by clearing a level.
            #
            # Each timer latches its own request. Queueing them together, and
            # capping the queue, let the fastest timer crowd the others out:
            # the ROM's timer 2 raised eight requests and was delivered one,
            # because timer 1 filled the queue between them, so the handover
            # its handler performs never happened.
            vector = TIMER_VECTORS[timer.index]
            if vector not in self._pending:
                self._pending.append(vector)

    def pending_interrupt(self) -> int | None:
        if not self.controller.enabled("timer"):
            # A masked source still latches its request in the controller; it
            # is delivery that waits. Dropping it instead would replay a stale
            # tick the moment the firmware unmasks.
            return None
        return self._pending[0] if self._pending else None

    def take_interrupt(self) -> int | None:
        if not self._pending:
            return None
        self.interrupts += 1
        return self._pending.pop(0)

    def status(self) -> dict[str, Any]:
        return {
            "fast": self.fast,
            "modelled": self.answers_reads,
            "interrupts": self.interrupts,
            "reads": self.reads,
            "writes": self.writes,
            "accelerated_waits": self.accelerated,
            "granted_ticks": self.granted,
            "controller": self.controller.status(),
            "timers": [timer.status() for timer in self.timers],
        }


@dataclass
class EbInterruptController(InterruptController):
    """80C186EB masks (Intel 270830-003, figures 8-4 and 8-8).

    The legacy controller above uses the DMA-equipped 80186 IMASK positions.
    Keep that behavior for existing board profiles; the Quad, all XMF
    supervisors, and captured 3453 profiles select this map.
    """

    masked: dict[str, bool] = field(default_factory=lambda: {
        name: True for name in ('timer', 'serial', 'int4', 'int0', 'int1', 'int2', 'int3')
    })
    mask_bits = {'timer': 0, 'serial': 2, 'int4': 3, 'int0': 4,
                 'int1': 5, 'int2': 6, 'int3': 7}
    control_sources = {0xff12: 'timer', 0xff14: 'serial', 0xff16: 'int4',
                       0xff18: 'int0', 0xff1a: 'int1', 0xff1c: 'int2', 0xff1e: 'int3'}

    def write(self, address: int, value: int) -> bool:
        if address == IMASK:
            self.writes += 1
            for name, bit in self.mask_bits.items():
                self.masked[name] = bool(value & (1 << bit))
            return True
        name = self.control_sources.get(address)
        if name is None:
            return False
        self.writes += 1
        self.masked[name] = bool(value & CONTROL_MASK_BIT)
        return True
