from __future__ import annotations

from collections import Counter, deque
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .nac import NacImage
from . import am79c30
from .am79c30 import Am79C30
from .flash_device import FLASH_BASE, FLASH_SIZE, FlashDevice
from .dte_framing import DEFAULT_DTE_FRAMING, DTE_FRAMINGS
from .imodem_config import (
    NVRAM_BASE, PAGE_SIZE, TERMINAL_SETTINGS, nvram_from_flash,
    page_is_sealed, prepare_dte_nvram,
)
from .bri import BriNetwork
from .timebase import ASIC_DSP_CLOCK_HZ
from . import imodem_trace
from .imodem_panel import PANEL_PORT
from .peripheral_clock import PeripheralClock
from .poll_state import MAX_ASSERTED, PollState, native_monotonic_ns
from .pic import PORTS as PIC_PORTS, InterruptControllers
from .pit import INSTRUCTIONS_PER_SECOND, ProgrammableIntervalTimer
from .xmp import XmpImage
from .dsp import ImodemHostIo, ImodemShared
from .imodem_dsp import PCM_LOOKAHEAD_FRAMES
from .imodem_mailbox import ImodemMailbox
from .line import LINE_FRAME_SAMPLES
from .bearer_line import CPU_INSTRUCTIONS_PER_SAMPLE, HIGHWAY_STALL_SAMPLES
from .sio import (
    EVEN,
    FRAMING_NAMES,
    PC_AT_UART_CLOCK_HZ,
    RX_INSTRUCTIONS_PER_BYTE,
    TERMINAL_PRESENT,
    UART_CLOCK_HIGH_RATES_HZ,
    UART_CLOCK_LOW_RATES_HZ,
    LSR,
    MCR_LOOPBACK,
    MSR,
    SerialChannel,
    framing_of,
    received,
)


# The ISDN Courier's payload is an update image, not a whole flash part, so the
# 386 reset vector is not in it and the harness has to enter at a recovered
# initialiser, the same way the 80186 side enters main211.xmf.
#
# 4030:0000 is that initialiser. It clears 256 KiB of RAM a paragraph at a time,
# relocates 0x41c0 bytes from physical 0x98d50 down to 0x0ce00, and far-jumps to
# 7360:1ec0. The NAC type 03 record instead names 0ce0:0000, the data
# relocation destination (its bytes begin with text), not a verified code
# entry. See docs/imodem-payload-entry-points.md.
ENTRY_SEGMENT = 0x4030
ENTRY_OFFSET = 0x0000

# 16 MiB, so a 386 reaching above the first megabyte does not fault the harness.
ADDRESS_SPACE_SIZE = 0x1000000

# The board's own status and download path. Port 0x1e carries ready bits that
# two separate download loops poll -- bit 2 in one, bits 0 and 1 in the other --
# before streaming words out of 0x40..0x56. What device sits behind that is not
# established, so the harness answers the ready bits and records the stream
# rather than pretending to model the part.
BOARD_STATUS_PORT = 0x1E
BOARD_STATUS_READY = 0x07
DOWNLOAD_PORTS = range(0x40, 0x58)

# The DSP's block handshake. The loader writes 1 and spins until bit 0 reads
# back, then writes 2 and spins until bit 1 does - the DSP acknowledging each
# half. The DSP is not executed here, so the latch answers immediately: this
# models the acknowledgement, and nothing about what the DSP did with the
# block. Reading it back is how the firmware learns the block was taken.
DSP_HANDSHAKE_PORT = 0x18

# Two 16550s. UART A is the one the firmware writes to first, and it is the
# command interface: vector 0x23 -- IRQ3, which the firmware unmasks -- points
# at the serial ISR at 0xb2aa2, whose port variables at 2600:e83a read back
# f8fa / f8fd / f8fe / f8f8, this part's IIR, LSR, MSR and RBR. See
# courier_emu/sio.py for the decode that recovers.
#
# SIO1 has no interrupt line because the firmware never services it. The
# variable block at 2600:e83a runs to e84a and holds all nine registers of one
# part -- f8fa, f8fd, f8fe, f8f8, f8f8, f8f9, f8ff, f8fc, f8fb -- and there is
# no second block. Over a command session SIO1 is touched seven times, all of
# them in the init at 4030:010b that sets its LCR, divisor and IER and reads
# its MSR twice; after that nothing addresses 0xf4f8 again. So SIO1 is
# initialised and left idle by the firmware, and leaving it pollable and
# silent is what the firmware does with it, not a gap in the decode.
#
# The one interrupt-driven path that does exist beyond IRQ3 is IRQ12, whose
# handler at 0xc7c42 masks SIO0's IER through [e844], programmes the 386EX DMA
# registers at 0xf001/0xf00a/0xf00c/0xf010/0xf098, and restores IER -- a
# DMA-fed transmitter for SIO0, gated on [ca42] bit 1. None of those DMA
# registers is touched during a command session, so the AT interface does not
# use it and it is not modelled here.
UART_A_BASE = 0xF8F8
UART_B_BASE = 0xF4F8
UART_A_IRQ = 3
UART_B_IRQ = None

# The board latch the enclosure probe drives, and the sense line it reads back.
#
# The probe sets bits 0x08 and 0x80 here through the signal routines (their id
# low byte indexes a port table at a400:1f97, and 0x082a / 0x802a both land on
# this port), then reads bit 0x40 back from the same port and classifies by how
# the sense follows the drives. Answering 0, as the harness used to, makes it
# abandon at its first test and leave [d2c3] at 0 -- Undefined.
#
# Which drive the sense follows is the enclosure wiring, and it is what selects
# the product: following 0x08 the probe stores 0x22 (External), following 0x80
# it stores 0x28 (Internal). The bits themselves are established -- the ports,
# the drives and the sense are all read off the firmware -- but which physical
# strap a given enclosure uses is not, so it is exposed as a choice rather than
# asserted. Rackmount is not reachable through this probe at all.
BOARD_LATCH_PORT = 0x14
BOARD_LATCH_SENSE = 0x40
BOARD_LATCH_WIRING = {
    "external": 0x08,
    "internal": 0x80,
    "undefined": 0x00,
}

# The DIP switch bank, and the two switches the firmware reads.
#
# Recovered from the firmware's own display: the printer at 0xc7924 emits
# "CURRENT DIPSWITCH SETTINGS" and then one "DIPSWITCH #n   ON/OFF" line per
# switch, reading each through the board-signal helper at a400:1e0a with an id
# out of a two-entry table at 0xc79a3 - `0x4023` and `0x1023`. The low byte is
# the index into the input-port table at a5f97, whose entry 3 is port 0x12;
# the high byte is the mask. So both switches are bits of one port, and only
# two of them are wired to anything the firmware looks at.
#
# The sense is the same inversion the modem-status lines use (see
# courier_emu/sio.py): the signal helper reports a switch present when its bit
# reads 0, and the printer calls that "ON". Port 0x12 answering 0 - which is
# what an unmodelled port did - therefore reads as both switches ON, which is
# the default kept here.
#
# What they do is only partly established. The boot code at 0xa5fb4 tests
# switch 2 and sets [ca3f] bit 7 with [ca38] bit 2 clear when it is ON, and
# the reverse when it is OFF; five sites test that flag. Switch 1 is
# observable from outside: with it OFF the modem stops answering the AT
# interface altogether - ATDT gets no response at all rather than NO CARRIER -
# which is what a Courier's result-code or dumb-mode strap does.
DIPSWITCH_PORT = 0x12
DIPSWITCH_BITS = {1: 0x40, 2: 0x10}

# The board's UART clock select. The rate setter at 0xc7ae7 reads this port,
# clears bit 1 for the four fastest rate codes and sets it for the rest, and
# writes it back -- and that boundary is exactly where the firmware's divisor
# table stops fitting one clock and starts fitting the other. See
# courier_emu/sio.py for the table and the two clocks it recovers.
UART_CLOCK_SELECT_PORT = 0xF836
UART_CLOCK_SELECT_BIT = 0x02

# The internal card's command port, and the line that services it.
#
# When the probe stores Internal the firmware repoints its whole serial
# variable block at 2600:e83a from the 386EX's SIO0 to 0x0082 0x0085 0x0086
# 0x0080 0x0080 0x0081 0x0082 0x0084 0x0083 -- a 16550 register file at base
# 0x80 in standard order -- masks IRQ3 and unmasks IRQ0 and IRQ5. IRQ5 is the
# ISA Plug and Play responder (see docs/imodem-at-interface.md), not the UART.
# IRQ0 is: the handler at 0xb2f1a polls this part's LSR at 0x85 and MSR at
# 0x86, transmits on THRE and dispatches receives through [e834].
#
# So on the internal card the command port is serviced from the timer tick on
# the PC-AT line, not from the UART's own interrupt. The external unit keeps
# SIO0 on IRQ3 and does not have this part at all, which is why it is only
# installed for the enclosure that has it.
# The card needs both lines, and they are two counters. IRQ10 is the board's
# own 100 Hz tick on counter 1, the same line and the same counter as in the
# external enclosure - the handler the firmware installs on each vector is
# identical in the two cases, 0x20 reaching the serial service at 0xb2f1a and
# 0x2a the system tick at 0xa4690 - so a card that gets only IRQ0 has a
# serviced command port and no time base at all, and every delay it takes
# spins forever at 0xa45df.
#
# IRQ0 is counter 0, and the firmware says so itself: when it starts serving
# this port, 0xb3150 reprograms counter 0 from a table at a400:f171 indexed by
# the DTE rate the attention receiver stored. The ten entries are the nearest
# integers to 15, 30, 60, 120, 240, 480, 960, 1920, 2880 and 5760 Hz, against
# 300 through 115200 baud - exactly half the character rate at every one of
# them, which is a part with a receive FIFO being drained twice a character.
# A counter whose period the serial code sets to the serial rate is the serial
# service, so that is the line it carries.
INTERNAL_UART_BASE = 0x80
INTERNAL_UART_IRQ = 0
INTERNAL_TICK_IRQ = 0
INTERNAL_COUNTER_IRQ = {0: (INTERNAL_TICK_IRQ,), 1: (10,)}

# How the host has the card's port set up before anything is typed at it.
#
# The firmware does not pick this and is not told it: the attention receiver
# at 0xb2b4b reads the divisor latch and the LCR out of the part when it sees
# the A, looks the divisor up in its own eleven-entry table at 0xb2be4, stores
# the index as the rate and takes the frame from the LCR bits. An attention
# whose divisor is not in that table, or whose LCR says fewer than seven data
# bits, is rejected outright - which is what the firmware's own power-on
# values for this part are, divisor 8 and LCR 0, written at 0xb2a74. So the
# port must be opened from the host side first, and this is what a PC driver
# opens a modem card at: 57600, eight bits, no parity.
#
# Any divisor in the firmware's table works - the card answers at every rate
# from 300 to 115200 - so this is only the rate a driver would pick, not a rate
# the harness has to pick to make the thing work. It did have to, once: with
# the tick running at the 641 Hz the 8254's clock used to be assumed to give,
# the command task re-armed its receiver every 54,000 instructions and cut a
# 9600-baud line in half. At the tick the firmware actually keeps that window
# is six times wider and holds a whole line at any rate.
HOST_DTE_DIVISOR = 2
HOST_DTE_LCR = 0x03

# The Am79C30's interrupt line. Vector 0x2e is slave IRQ14 - the slave's ICW2
# is 0x28 - and it reads back 4030:02f8, a stub that far-calls 71d7:000f. That
# routine reads the DSC's IR at 0x300 and dispatches the line-state, transmit,
# receive and error paths off its bits, so IRQ14 is the part's own line and not
# a guess. See courier_emu/am79c30.py.
DSC_IRQ = 14

# Bringing the S interface up walks the I.430 states in order, because the
# firmware's layer-1 machine at 0x6296f dispatches on the state it is already
# in: handed F7 out of F1 it has no entry for the event and drops it, and the
# stored state never moves. Through F2 and F6 it does, and the state byte at
# ce0:a458 reaches 8 - the firmware's number for F7.
#
# The spacing is a harness choice, not an I.430 timing: it only has to be long
# enough for the interrupt service to read LSR once per state.
S_INTERFACE_WALK = (
    am79c30.F2_SENSING, am79c30.F6_SYNCHRONIZED, am79c30.F7_ACTIVATED,
)
S_INTERFACE_STEP_INSTRUCTIONS = 500_000

# The PS/2-style system control port, written once during init.
SYSTEM_CONTROL_PORT = 0xF092

# The 8254 is polled on this stride. It has to be short enough that no counter
# wrap is missed: the shortest period programmed is counter 0's 1860 input
# ticks, which at the harness ratio is a few thousand instructions.
TIMER_POLL_INSTRUCTIONS = 512

# INT 2d -> 4030:0316 -> [2600:c893] is the mailbox service path. IRQ13 is
# the 386EX's INT6 pin and, with a DSP, each of its timer expiries (PRD 41a4,
# ~2400 Hz - the firmware's ms*256/107 tick) raises it. This instruction
# cadence is only the capture-only endpoint's stand-in, with no DSP to pulse it.
MAILBOX_SERVICE_INSTRUCTIONS = 2048
# The vector table at 40573 installs IRQ11 (INT 2b) at 7360:1f56.
# That ISR advances VRTX time and the ISDN software timers (46bc:0002),
# then acknowledges the board timer through port 0 bit 40h. IRQ10 only
# services the modem tick; it cannot wake the ISDN timeout worker.
# 46bc:0002 subtracts 14h per call. Treat this as a modeled 20 ms period;
# the oscillator/divider of the board timer has not been recovered.
RTOS_SERVICE_INSTRUCTIONS = INSTRUCTIONS_PER_SECOND // 50   # 20 ms
# DSP clock cycles per CPU instruction. This is a board fact now rather than a
# scheduling convenience, and the board carries both halves of it on two
# oscillators (docs/imodem-board-map.md): the ECLIPTEK 40.320M that clocks the
# ASIC - the same part and frequency both analogue boards carry - and the
# ECLIPTEK 50.000M that is the 386EX's own. The DSP runs at the first, 40.32
# MHz, as the analogue boards' C52 does (timebase.ASIC_DSP_CLOCK_HZ, inferred,
# not measured); the 386EX runs at half the second, 25 MHz. The ratio is
#
#   40.32 / 25 = 1.6128 DSP cycles per CPU *cycle*
#
# times the 386's cycles per instruction, which pit.py states once for the
# whole harness: five, putting the CPU at 5M instructions a second. So the
# ratio is 8.064, taken from there rather than written out. It is cycles, not
# DSP instructions: the C51's PCM highway and timers count cycles, and
# stepping instructions ran the B channel's 8 kHz fast by the DSP's CPI.
DSP_CYCLES_PER_CPU_INSTRUCTION = ASIC_DSP_CLOCK_HZ / INSTRUCTIONS_PER_SECOND
# A status read advances the C5x only if this many 386 instructions (about
# 6 us) have passed since it last was; see IsdnMachine._advance_dsp.
DSP_READ_QUANTUM = 32

# Which 8254 counter drives which IRQ line.
#
# Counter 0 to IRQ0 is the PC-AT wiring, but this firmware leaves IRQ0 masked,
# so on this board the periodic tick arrives somewhere else. Sweeping every line
# the firmware does unmask -- master 3 and 6, slave 10 to 14 -- separates them
# cleanly: only IRQ10 lets the tick-delay routine at 0xa45df run to completion
# instead of spinning, and it reaches the most distinct code. IRQ3 stalls
# elsewhere and IRQ6 faults.
#
# Which counter feeds it is now recovered too, and it is counter 1 rather than
# the counter 0 this used to drive. The handler on that line is the one the
# S-register timeouts count down in, and the firmware scales them at 100 ticks
# to the second; counter 1's divisor is the only one of the three that gives
# 100 Hz. See pit.CLOCK_HZ for the derivation.
DEFAULT_COUNTER_IRQ = {1: (10,)}

MAX_SERIAL_BYTES = 64 * 1024
MAX_IO_EVENTS = 256

# The board probe stores its result in 2600:d2c3, and ATI7's formatter at
# c0be0 is what names the bits. It picks a string by testing bit 1, then bit 3,
# then bit 2, falling back to a fourth, and those four offsets -- 0x3d95,
# 0x3d9e, 0x3da7 and 0x3d8a -- point at consecutive strings whose lengths match
# the gaps exactly:
#
#     bit 1 (0x02)  "External"
#     bit 3 (0x08)  "Internal"
#     bit 2 (0x04)  "Rackmount"
#     no bit set    "Undefined "
#
# (and d2c4 bit 0 appends " MODEM"). Every entry in this table used to be one
# position out, so "external" wrote the Internal bit. The probe's own two
# outcomes read correctly against it: it stores 0x28 -- Internal -- when the
# sense line follows one drive, and 0x22 -- External -- when it follows the
# other. 0x22 is not Undefined, as an earlier note here claimed.
#
# This forcing is applied at PRODUCT_TYPE_PROBE_COMPLETE, which is inside the
# part of the probe that is only reached once the board latch at port 0x14
# answers. Until that is modelled the probe abandons, d2c3 stays 0, and this
# whole table is inert -- see docs/imodem-at-interface.md.
PRODUCT_TYPE_ADDRESS = 0x2600 * 16 + 0xD2C3
PRODUCT_TYPE_MODES = {
    "undefined": 0x00,
    "external": 0x02,
    "internal": 0x08,
    "rackmount": 0x04,
}
# The DTE format is a configuration field, not something the firmware works
# out from the AT it is typed. The settings block at 2600:d1d2 is unpacked
# from the packed configuration at 2600:d513 by the shift-and-mask loop at
# 0xaba49, and the eleventh field of it is the whole format: parity and word
# length both. The transmitter at 0xa5047 reads exactly this cell, and the
# product-type cell above, to decide what to put in bit 7 - so reading the
# same two is how the harness knows the framing rather than assuming one, and
# ATI4 reports what they say in words. See courier_emu/sio.py for the values.
PARITY_MODE_ADDRESS = 0x2600 * 16 + 0xD1DC
PRODUCT_MODEM_SUFFIX_ADDRESS = 0x2600 * 16 + 0xD2C4
PRODUCT_MODEM_SUFFIX = 0x01
PRODUCT_TYPE_PROBE_COMPLETE = 0xA4506

# The external enclosure's DTE front-end recognizes the attention sequence
# before the ordinary command-body collector sees any bytes. The firmware
# contains that receiver at a400:f596, but the CPU-only harness has no board
# device to select it when command reception is armed at c7bf1. Select the
# firmware's own receiver at that boundary; it consumes AT, clears the command
# length, and installs the body collector for the rest of the line.
EXTERNAL_COMMAND_RECEIVE_ARMED = 0xC7BF1
SERIAL_RECEIVE_DISPATCH_ADDRESS = 0x2600 * 16 + 0xE834
EXTERNAL_ATTENTION_RECEIVER = 0xF596

# 2600:e358 is the modulation-capability byte the record's [d2c7] feeds, through
# the five (test, set) pairs at a400:04ac -- d2c7 bits 0..4 setting e358 0x04,
# 0x08, 0x40, 0x80 and 0x20.
#
# The harness used to write ALL_OPTIONS here at the probe-complete hook. That
# was dead: the firmware writes e358 again at 0xa4446, after the hook. The
# factory-record capability byte is the effective source; the default 0x1f
# value sets all five optional modulation bits, while the base x2/V.90 bits
# survive the firmware's mask. No direct write to this address is needed.
OPTIONS_ADDRESS = 0x2600 * 16 + 0xE358

# The common command epilogue's result decision.
#
# There used to be a rewrite here: when the recorded disconnect cause was
# Keypress Abort with no call-state flags, the harness substituted a
# DTR-dropped cause so that a plain AT answered OK. It is gone, because it
# was not doing anything and it described the problem wrongly.
#
# What actually happens, swept over AT, ATZ, AT&F, ATE1, ATH, ATQ0, ATV1, ATX0
# and AT&V: **every** command emits result code 3, and code 0 is never emitted
# at all. The recorded cause is 0 -- no disconnect, not Keypress Abort -- so
# that rewrite's condition never matched. The decision at a8067 wants
# [d08b] == 1 (DTR dropped) and [d2a1] & 0x47, and both read 0.
#
# ATI2's "OK" is its own text, not a result code; the NO CARRIER that follows
# it is the result. The earlier reasoning that "index 0 is reachable, so the
# result table is not mis-indexed" rested on reading that OK as a result code,
# and does not hold. See docs/imodem-at-interface.md for where the trail
# currently stops.
RESULT_DECISION = 0xA8067
DISCONNECT_CAUSE_ADDRESS = 0x2600 * 16 + 0xD08B
COMMAND_STATE_ADDRESS = 0x2600 * 16 + 0xD2A1
KEYPRESS_ABORT = 0x17
DTR_DROPPED = 0x01


class _Cells:
    """A short list over a ctypes array, as `_timer_coalesced_wraps` is used."""

    def __init__(self, array) -> None:
        self._array = array

    def __getitem__(self, index):
        return self._array[index]

    def __setitem__(self, index, value) -> None:
        self._array[index] = value

    def __iter__(self):
        return iter(list(self._array))

    def __len__(self) -> int:
        return len(self._array)

    def __eq__(self, other) -> bool:
        return list(self._array) == list(other)


@dataclass
class IsdnRunResult:
    status: str
    instructions: int
    entry: str
    registers: dict[str, int]
    hardware_interrupts: int = 0
    software_interrupts: dict[str, int] = field(default_factory=dict)
    timer_ticks: int = 0
    dte_framing: str = ""
    serial_a: str = ""
    serial_b: str = ""
    serial_internal: str = ""
    download_bytes: int = 0
    io_summary: dict[str, int] = field(default_factory=dict)
    unmodelled_ports: list[str] = field(default_factory=list)
    hot_addresses: list[tuple[int, int]] = field(default_factory=list)
    last_addresses: list[str] = field(default_factory=list)
    pit: dict[str, Any] = field(default_factory=dict)
    pic: dict[str, Any] = field(default_factory=dict)
    dsc: dict[str, Any] = field(default_factory=dict)
    flash: dict[str, Any] = field(default_factory=dict)
    bri: dict[str, Any] | None = None
    firmware_trace: list[str] = field(default_factory=list)
    mailbox: dict[str, Any] = field(default_factory=dict)
    serial: dict[str, Any] = field(default_factory=dict)
    native_clock: dict[str, int] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["hot_addresses"] = [[hex(a), c] for a, c in self.hot_addresses]
        return value


class IsdnMachine:
    """A 386 real-mode harness for the ISDN Courier, with its PC-AT peripherals."""

    timer_poll_instructions = TIMER_POLL_INSTRUCTIONS
    allow_native_poll_elision = True

    def __init__(
        self,
        image: NacImage | XmpImage,
        *,
        entry_segment: int = ENTRY_SEGMENT,
        entry_offset: int = ENTRY_OFFSET,
        board_status: int = BOARD_STATUS_READY,
        port_values: dict[int, int] | None = None,
        counter_irq: dict[int, int] | None = None,
        max_io_events: int = MAX_IO_EVENTS,
        profile: bool = False,
        mailbox_service: bool = True,
        rtos_service: bool = True,
        mailbox: ImodemMailbox | None = None,
        with_dsp: bool = False,
        serial_signals: int = TERMINAL_PRESENT,
        serial_pace: int | None = None,
        serial_irq: int | None = UART_A_IRQ,
        serial_pump: "Callable[[IsdnMachine], None] | None" = None,
        panel_output: "Callable[[int, IsdnMachine], None] | None" = None,
        line_activate: int | None = None,
        flash_overlay: tuple[int, bytes] | None = None,
        flash_nvram: bytes | None = None,
        dte_framing: str = DEFAULT_DTE_FRAMING,
        bri: BriNetwork | None = None,
        dipswitches: dict[int, bool] | None = None,
        offhook_at: int | None = None,
        product_type: str = "external",
        product_modem: bool = False,
        cpu_engine: str = "interpreter",
        code_observer: "Callable[[int], None] | None" = None,
    ) -> None:
        if cpu_engine not in ("unicorn", "interpreter"):
            raise ValueError(f"unknown x86 engine {cpu_engine!r}")
        self.cpu_engine = cpu_engine
        self._code_observer = code_observer
        self.image = image
        self.entry_segment = entry_segment
        self.entry_offset = entry_offset
        self.board_status = board_status
        self.port_values = dict(port_values or {})
        self.counter_irq = {
            index: (lines,) if isinstance(lines, int) else tuple(lines)
            for index, lines in (
                DEFAULT_COUNTER_IRQ if counter_irq is None else counter_irq
            ).items()
        }
        self.max_io_events = max_io_events
        # Counting every executed address costs about a third of the run: it
        # is a dict update per instruction, inside a callback the emulator
        # already crosses into Python for. Worth it for a probe, pure overhead
        # for a terminal session that only wants the serial stream.
        self.profile = profile
        self.mailbox_service = mailbox_service
        self.rtos_service = rtos_service
        if with_dsp and mailbox is not None:
            raise ValueError('with_dsp and an explicit mailbox are mutually exclusive')
        if with_dsp:
            from .imodem_dsp import ImodemDsp
            mailbox = ImodemDsp()
        self.with_dsp = with_dsp
        self.mailbox = mailbox if mailbox is not None else ImodemMailbox()
        # Where the C5x has been run to lives with the rest of the endpoint's
        # shared state, so the native port model can advance it too.
        shared = getattr(self.mailbox, "_sh", None)
        self._ledger = shared if shared is not None else ImodemShared()
        self._native_io = None
        self._elision = False
        self._run_end = 1 << 62
        self._elision_enabled = 0
        self._asserted: list[int] = []
        self._why = Counter()

        # Content to lay over the flash window before the firmware runs, as
        # (physical address, bytes). The payload is an update image and stops
        # at 0xf8000, so the part's top sectors read erased - and one of them
        # is the configuration store. See docs/imodem-config-sector.md.
        self.flash_overlay = flash_overlay
        # The part's own non-volatile store, laid over the same window before
        # the overlay so an explicit --flash-overlay still wins. This is what
        # makes settings survive a run: the firmware writes the configuration
        # sector with AT&W, and the store carries those sectors back in.
        self.flash_nvram = flash_nvram
        if dte_framing not in DTE_FRAMINGS:
            raise ValueError("Invalid DTE framing")
        self._dte_framing_override = dte_framing
        if product_type not in BOARD_LATCH_WIRING:
            raise ValueError(
                "product type must be one of "
                f"{sorted(BOARD_LATCH_WIRING)}; rackmount is not reachable "
                "through the board probe"
            )
        if product_type not in PRODUCT_TYPE_MODES:
            raise ValueError(
                f"product type must be one of {sorted(PRODUCT_TYPE_MODES)}"
            )
        self.product_type = product_type
        self.product_modem = product_modem
        # A network peer terminates the S bus itself, so the machine's own
        # scripted walk stands down when there is one: two things driving the
        # line would race, and the line is the NT's to drive.
        if bri is not None and bri.activate_at is not None:
            line_activate = None
        self.line_activate = line_activate
        # The far end of the S interface, if a run asked for one. The modem's
        # own side is the Am79C30A and the firmware; this is the NT and the
        # switch it talks to, and it reaches the board only through the
        # chip's receive and transmit buffers. See courier_emu/bri.py.
        self.bri = bri
        # When the handset on the analogue port is lifted, if a run asks.
        # The firmware reports it through LSR's hook bits and its own trace
        # log prints STAT_OFFHOOK; see courier_emu/am79c30.py.
        self.offhook_at = offhook_at
        self._offhook_done = False
        # Which DIP switches are ON, defaulting to all of them - the state an
        # unmodelled port 0x12 already produced, so a run that says nothing
        # behaves as it did before this was modelled.
        self.dipswitches = {
            switch: True for switch in DIPSWITCH_BITS
        }
        for switch, state in (dipswitches or {}).items():
            if switch not in DIPSWITCH_BITS:
                raise ValueError(
                    f"the firmware reads switches {sorted(DIPSWITCH_BITS)}, "
                    f"not {switch}"
                )
            self.dipswitches[switch] = bool(state)
        self._line_walk = list(S_INTERFACE_WALK) if line_activate is not None else []

        self.pit = ProgrammableIntervalTimer()
        self._peripheral_clock = PeripheralClock(INSTRUCTIONS_PER_SECOND)
        self.pic = InterruptControllers()
        # The interrupt controllers' registers, the 8254's wrap bookkeeping and
        # the counters the poll keeps are shared with the native port model.
        self._ps = PollState()
        self.pic.bind(self._ps)
        self.pit.bind(self._ps)
        self._next_rtos_service = RTOS_SERVICE_INSTRUCTIONS
        self._next_mailbox_service = MAILBOX_SERVICE_INSTRUCTIONS
        self.dsc = Am79C30()
        if with_dsp:
            self.mailbox.dsc = self.dsc
        self.flash = FlashDevice()
        self.dsp_handshake = 0
        self.board_latch = 0
        # The init at 4030:010b writes 0x00 here in the same breath as it sets
        # both SIOs to divisor 2, so the board starts on the clock that serves
        # the fast rates -- and divisor 2 on 3.6864 MHz is 115200 exactly.
        self.uart_clock_select = 0

        self.instructions = 0
        self.software_interrupts: Counter[int] = Counter()
        self.io_counts: Counter[tuple[str, int]] = Counter()
        self.channels: dict[int, SerialChannel] = {
            UART_A_BASE: SerialChannel(
                UART_A_BASE, irq=serial_irq, signals=serial_signals,
                max_bytes=MAX_SERIAL_BYTES, pace=serial_pace,
                input_clock_hz=UART_CLOCK_HIGH_RATES_HZ,
            ),
            UART_B_BASE: SerialChannel(
                UART_B_BASE, irq=UART_B_IRQ, signals=serial_signals,
                max_bytes=MAX_SERIAL_BYTES, pace=serial_pace,
                input_clock_hz=UART_CLOCK_HIGH_RATES_HZ,
            ),
        }
        # Which channel the AT interface lives on for this enclosure. The
        # external unit and the probe-failed fallback both use SIO0; only the
        # internal card moves it.
        self.command_base = (
            INTERNAL_UART_BASE if product_type == "internal" else UART_A_BASE
        )
        if product_type == "internal":
            self.channels[INTERNAL_UART_BASE] = SerialChannel(
                INTERNAL_UART_BASE, irq=INTERNAL_UART_IRQ,
                signals=serial_signals, max_bytes=MAX_SERIAL_BYTES,
                pace=serial_pace, input_clock_hz=PC_AT_UART_CLOCK_HZ,
            )
            if counter_irq is None:
                # The tick is what services this part, so it has to reach the
                # line that handler sits on - as well as the one the board's
                # own tick sits on.
                self.counter_irq = dict(INTERNAL_COUNTER_IRQ)
        self._dte_opened = False
        self.serial_pump = serial_pump
        self.panel_output = panel_output
        self.machine: Any = None
        self.download = bytearray()
        self.pc_counts: Counter[int] = Counter()
        self.recent: deque[int] = deque(maxlen=32)
        self.error: str | None = None
        self._stop_reason: str | None = None
        self._next_poll = self.timer_poll_instructions

    # Counters the poll keeps, in the state it shares with the native port model.
    @property
    def timer_ticks(self) -> int:
        return self._ps.timer_ticks

    @timer_ticks.setter
    def timer_ticks(self, value: int) -> None:
        self._ps.timer_ticks = value

    @property
    def hardware_interrupts(self) -> int:
        return self._ps.hardware_interrupts

    @hardware_interrupts.setter
    def hardware_interrupts(self, value: int) -> None:
        self._ps.hardware_interrupts = value

    @property
    def _next_rtos_service(self) -> int:
        return self._ps.next_rtos

    @_next_rtos_service.setter
    def _next_rtos_service(self, value: int) -> None:
        self._ps.next_rtos = value

    @property
    def _next_mailbox_service(self) -> int:
        return self._ps.next_mailbox

    @_next_mailbox_service.setter
    def _next_mailbox_service(self, value: int) -> None:
        self._ps.next_mailbox = value

    @property
    def _timer_coalesced_wraps(self):
        return _Cells(self._ps.coalesced)

    # -- image -------------------------------------------------------------

    def _flat_image(self) -> tuple[int, bytes]:
        if isinstance(self.image, NacImage):
            return self.image.flatten()
        return self.image.load_base, self.image.payload

    # -- I/O ---------------------------------------------------------------

    def _uart_of(self, port: int) -> int | None:
        for base, channel in self.channels.items():
            if channel.handles(port):
                return base
        return None

    @property
    def serial(self) -> dict[int, bytearray]:
        """The transmitted stream per channel, by base address."""
        return {base: channel.tx for base, channel in self.channels.items()}

    # -- host side ---------------------------------------------------------

    def send_serial(self, data: bytes | bytearray | str,
                    base: int | None = None) -> int:
        """Queue bytes on a channel as if a terminal had typed them."""
        channel = self.channels[base or self.command_base]
        if channel.base == INTERNAL_UART_BASE and not self._dte_opened:
            # A host opens the port before it types at it. Doing it here
            # rather than at reset is the order that matters: the firmware
            # writes its own defaults over this part during startup.
            self._dte_opened = True
            channel.host_open(HOST_DTE_DIVISOR, HOST_DTE_LCR)
        return channel.feed(data)

    def dte_framing(self) -> int:
        """The framing the firmware is transmitting in, as it decides it.

        Both cells are read live: the configuration is unpacked during startup
        and the product-type cell is written by the board probe, so a reader
        that latched either at reset would be reading the wrong link for the
        first few million instructions.
        """
        if self.machine is None:
            return (EVEN if self._dte_framing_override == "stored"
                    else DTE_FRAMINGS.index(self._dte_framing_override))
        # Through mem_read, not the interpreter's own buffer: both CPU
        # engines answer this, and only one of them has a buffer to index.
        setting = self.machine.mem_read(PARITY_MODE_ADDRESS, 1)[0]
        product = self.machine.mem_read(PRODUCT_TYPE_ADDRESS, 1)[0]
        return framing_of(
            setting,
            internal=bool(product & PRODUCT_TYPE_MODES["internal"]),
        )

    def take_serial(self, base: int | None = None) -> bytes:
        """Take what the firmware has transmitted since the last call."""
        return self.channels[base or self.command_base].take_output()

    def stop(self, reason: str) -> None:
        """End the run early -- what a console does when the user detaches."""
        self._stop_reason = reason
        if self.machine is not None:
            self.machine.emu_stop()

    def read_port(self, port: int) -> int:
        stream_port = port in getattr(self.mailbox, "STREAM_PORTS", ())
        dsp_port = (
            port in (0x18, 0x1a, 0x1c, 0x1e)
            or port in self.mailbox.LANES or 0x40 <= port < 0x58 or stream_port
            or self.dsc.handles(port)
        )
        if self.with_dsp and dsp_port:
            self._advance_dsp(DSP_READ_QUANTUM)
        self.io_counts[("in", port)] += 1
        # What the poll depends on: a read that changes nothing it looks at
        # (the PIT and PIC read-backs, the UART status registers) leaves
        # `poll_dirty` alone, everything else sets it.
        if self.pit.handles(port):
            return self.pit.read(port, self._peripheral_instructions())
        if self.pic.handles(port):
            return self.pic.read(port)
        base = self._uart_of(port)
        if base is not None and not self.dsc.handles(port):
            channel = self.channels[base]
            offset = port - base
            if not (offset == LSR or (offset == MSR and not channel.deltas
                                      and not channel.mcr & MCR_LOOPBACK)):
                self._serial_poll_changed()
            return channel.read(port)
        self._ledger.poll_dirty = 1
        if self.dsc.handles(port):
            return self.dsc.read(port)
        if self.with_dsp and (port in (0x18, 0x1a, 0x1c, 0x1e, *self.mailbox.LANES)
                              or 0x40 <= port < 0x58 or stream_port):
            return self.mailbox.read(port)
        if port == DSP_HANDSHAKE_PORT:
            return self.dsp_handshake
        if port == BOARD_STATUS_PORT:
            return self.board_status
        if port == UART_CLOCK_SELECT_PORT:
            return self.uart_clock_select
        if port == BOARD_LATCH_PORT:
            drive = BOARD_LATCH_WIRING[self.product_type]
            if drive and self.board_latch & drive:
                return self.board_latch | BOARD_LATCH_SENSE
            return self.board_latch & ~BOARD_LATCH_SENSE
        if port in self.mailbox.PORTS:
            return self.port_values.get(port, self.mailbox.read(port))
        if port == DIPSWITCH_PORT and port not in self.port_values:
            # A switch that is ON reads 0, the same inversion the modem-status
            # lines carry.
            return sum(mask for switch, mask in DIPSWITCH_BITS.items()
                       if not self.dipswitches[switch])
        return self.port_values.get(port, 0)

    def write_port(self, port: int, value: int) -> None:
        if port == PANEL_PORT and self.panel_output is not None:
            self.panel_output(value & 0xFF, self)
        # The 40h..5eh lanes only stage a download word in the host-side
        # bridge. The C5x cannot observe it until a later 18h/1eh strobe, so
        # advancing before every staged byte adds thousands of scheduler
        # crossings without changing device-visible timing.
        if self.with_dsp and (
            port in (0x18, 0x1a, 0x1c, 0x1e) or self.dsc.handles(port)
        ):
            self._advance_dsp()
            if getattr(self, "_pcm_batch", False) and self.dsc.handles(port):
                # A write to the DSC may change its routing: finish every
                # frame the C5x has already run under the old one, and take
                # back the receive frames fed ahead for it.
                self.mailbox.flush_pcm()
                self.mailbox.cancel_lookahead()
        self.io_counts[("out", port)] += 1
        base = self._uart_of(port)
        if base is not None and not self.dsc.handles(port):
            self.channels[base].write(port, value)
            self._serial_poll_changed()
            return
        self._ledger.poll_dirty = 1
        if self.with_dsp and (port in (0x18, 0x1a, 0x1c, 0x1e) or 0x40 <= port <= 0x5e):
            self.mailbox.write(port, value)
            if port not in DOWNLOAD_PORTS:
                return
        if self.pit.handles(port):
            self.pit.write(port, value, self._peripheral_instructions())
            return
        if self.pic.handles(port):
            self.pic.write(port, value)
            return
        if self.dsc.handles(port):
            self.dsc.write(port, value)
            return
        if port == DSP_HANDSHAKE_PORT:
            self.dsp_handshake = value & 0xFF
            return
        if port == BOARD_LATCH_PORT:
            self.board_latch = value & 0xFF
            return
        if port == UART_CLOCK_SELECT_PORT:
            self.uart_clock_select = value & 0xFF
            # Only SIO0's clock is traced to this bit: the rate setter writes
            # it as part of loading SIO0's divisor, and SIO1's divisor is never
            # set again after the init that left this register at 0x00. So
            # SIO1 keeps the fast-rate clock it was initialised on -- 115200 at
            # its divisor of 2 -- and whether the bit would have moved it too
            # is not separable from what the firmware does.
            self.channels[UART_A_BASE].input_clock_hz = (
                UART_CLOCK_LOW_RATES_HZ if value & UART_CLOCK_SELECT_BIT
                else UART_CLOCK_HIGH_RATES_HZ
            )
            return
        if port in self.mailbox.PORTS:
            self.mailbox.write(port, value)
            return
        if port in DOWNLOAD_PORTS:
            if len(self.download) < MAX_SERIAL_BYTES:
                self.download.append(value & 0xFF)
            return
        base = self._uart_of(port)
        if base is not None:
            self.channels[base].write(port, value)

    def _serial_poll_changed(self) -> None:
        # UART side effects need fresh serial/PIC service, not a socket poll.
        # Never clear dirtiness from an unrelated device. Older native builds
        # retain the original full-service fallback.
        if (getattr(getattr(self, '_native_io', None), 'uart_resume_available', False)
                and self._ledger.elide_on and self._ps.live_ns):
            self._ps.serial_until = max(1, self.instructions)
        else:
            self._ledger.poll_dirty = 1

    # -- timing ------------------------------------------------------------

    def _paced_bearer(self) -> bool:
        bri = self.bri
        peer = bri.media_peer if bri is not None else None
        return bool(peer is not None and getattr(peer, 'realtime_clock', False)
                    and bri.call_state == 'active')

    def _live_bearer(self) -> bool:
        """An external wall-clock bearer (SIP), not a coupled virtual peer.

        A virtual pair can pace the whole machine while deriving DSP and PIT
        progress from executed CPU time. Do not give those peripherals separate
        wall targets which can overtake the CPU or one another on a slow host.
        """
        peer = self.bri.media_peer if self.bri is not None else None
        return self._paced_bearer() and not getattr(peer, 'instruction_clocked', False)

    def _pace_live_cpu(self) -> None:
        """Keep fallback CPU turns on the same clock as native live polls.

        A slow host may leave instruction time behind wall time. Do not bank
        an unlimited supervisor sprint: it bunches DSP TOUT service between
        PIT edges and can trip the firmware's IRQ watchdog. This only rebases
        the CPU pacing anchor; it never discards DSP cycles or media samples.
        """
        state = self._ps
        if not state.live_cpu_ns or self.instructions < state.live_cpu_count:
            if (self._paced_bearer()
                    and getattr(self.bri.media_peer, 'instruction_clocked', False)):
                state.live_cpu_ns = native_monotonic_ns()
                state.live_cpu_count = self.instructions
            return
        due = state.live_cpu_ns + (
            (self.instructions - state.live_cpu_count) * 1_000_000_000
            // INSTRUCTIONS_PER_SECOND)
        now = native_monotonic_ns()
        if now > due + 1_000_000:
            state.live_cpu_ns = now
            state.live_cpu_count = self.instructions
        elif due > now + 50_000:
            time.sleep(min(due - now, 1_000_000) / 1_000_000_000)

    def _peripheral_instructions(self) -> int:
        realtime = self.with_dsp and self._live_bearer()
        return self._peripheral_clock.read(self.instructions, realtime)

    @property
    def _dsp_instructions(self) -> int:
        return self._ledger.dsp_instructions

    @_dsp_instructions.setter
    def _dsp_instructions(self, value: int) -> None:
        self._ledger.dsp_instructions = value

    def _advance_dsp(self, quantum: int = 0, *, supervisor_turn: bool = False) -> None:
        """Bring the C5x up to the 386's instruction count.

        With a `quantum`, a pass that would advance it by fewer instructions
        is left for the next one: the C5x is an independent processor, so a
        status read seeing it a few microseconds behind is what asynchronous
        hardware looks like, and the skipped time stays owed.
        """
        if not self.with_dsp:
            return
        if self._ledger.needs_service:
            self.mailbox.service_pending()
        realtime = self._live_bearer()
        native_io = self._native_io
        # In a live call the native port model runs the C5x up to the wall
        # clock and settles frames from the receive data fed ahead, as it does
        # offline - the per-frame Python round trip cost the 386 most of its
        # time. Without it, pace_realtime steps frame by frame instead.
        native_realtime = bool(realtime and native_io is not None and native_io.live
                               and native_io.wallclock
                               and getattr(self.mailbox, "_nb", None) is not None
                               and getattr(self.bri.media_peer, "feeds_ahead", False))
        if hasattr(self.mailbox, 'pcm_frame_service'):
            peer = self.bri.media_peer if self.bri is not None else None
            frame_synchronous = getattr(peer, "requires_frame_service", False)
            service = (self._service_pcm_frame
                       if frame_synchronous or (realtime and not native_realtime) else None)
            if self.mailbox.pcm_frame_service != service:
                self.mailbox.pcm_frame_service = service
        if (not realtime
                and getattr(self.mailbox, "_realtime_origin", None) is not None):
            # The call is over: drop the wall-clock origin, or the next one
            # would start by catching up the whole gap between them.
            self.mailbox.pace_realtime(False)
        if native_realtime:
            native_io.set_wall_target(self.mailbox.realtime_target())
        if native_io is not None and native_io.live and (native_realtime or not realtime):
            # The native model advances the C5x exactly as below, and does the
            # service that follows when it can; it hands back when the harness
            # has a reply to take or frames only Python can settle.
            result = native_io.advance_serve(
                self.instructions, quantum, supervisor_turn=supervisor_turn)
            if result == 2:
                self.mailbox.service_pending()
            elif result == 3:
                self.mailbox.resume_service()
            return
        elapsed = self.instructions - self._dsp_instructions
        if elapsed < quantum:
            return
        self._dsp_instructions = self.instructions
        mailbox = self.mailbox
        pace = getattr(mailbox, "pace_realtime", None)
        if pace is not None:
            if realtime or getattr(mailbox, "_realtime_origin", None) is not None:
                pace(realtime, max_wall_seconds=0.001)
                if realtime:
                    return
        if elapsed:
            mailbox.step_cycles(elapsed * DSP_CYCLES_PER_CPU_INSTRUCTION)

    def _service_pcm_frame(self) -> None:
        # A DSP catch-up pass can span multiple DS0 frames. Exchange each
        # one's media before the next MUX RX clock. Synchronous packet peers
        # need this offline too: the next block can arrive at this boundary.
        if self.bri is not None:
            self.bri._service_media(self.dsc)

    def poll_timers(self, resume: int = 0) -> None:
        """Advance the 8254 and hand any counter wraps to the 8259s.

        `resume` finishes a poll the native engine began (see
        `_native_poll`): the DSP advance has run, and what it left for the
        harness is done here before the rest.
        """
        if resume == 5:
            # Native DSP/bearer work is complete; only a UART deadline woke
            # Python. Do not re-poll sockets or re-run the DSP for each byte.
            pass
        elif resume:
            self.mailbox.service_pending() if resume == 2 else self.mailbox.resume_service()
        else:
            batching = getattr(self, "_pcm_batch", False)
            if batching:
                bri = self.bri
                mailbox = self.mailbox
                channels = (
                    (bri.media_channel,)
                    if bri is not None and bri.call_state == "active"
                    and bri.media_channel in (1, 2) else ())
                if channels != mailbox.lookahead_channels:
                    mailbox.lookahead_channels = channels
                    # Published at once: the native model may exchange frames
                    # before anything else in this poll would publish it.
                    if getattr(mailbox, "_nb", None) is not None:
                        mailbox._publish_mode()
            if batching and self._ledger.tx_pending:
                # The bearer is about to read what the modem has sent: every frame
                # the C5x has finished must have been exchanged by now, as it was
                # when each was exchanged the moment it finished.
                self.mailbox.flush_pcm()
            if self.bri is not None:
                # Deliver newly arrived B octets before advancing the independent
                # DSP serial clock in this scheduler pass.
                self.bri.service(self.dsc, self.instructions)
                self._live_io_due_ns = native_monotonic_ns() + 1_000_000
            if batching and len(self.mailbox._ahead) * 2 <= PCM_LOOKAHEAD_FRAMES:
                self.mailbox.prefeed()
            self._advance_dsp(supervisor_turn=True)
        peripheral_instructions = self._peripheral_instructions()
        if self.rtos_service and peripheral_instructions >= self._next_rtos_service:
            self._next_rtos_service = peripheral_instructions + RTOS_SERVICE_INSTRUCTIONS
            self.pic.raise_irq(11)
        if self.serial_pump is not None:
            self.serial_pump(self)
        for channel in self.channels.values():
            channel.advance(self.instructions)
        for channel in self.channels.values():
            if channel.irq is not None and channel.interrupting():
                self.pic.raise_irq(channel.irq)
        self._advance_line()
        if (self.offhook_at is not None and not self._offhook_done
                and self.instructions >= self.offhook_at):
            self._offhook_done = True
            self.dsc.set_hook(False)
        if self.dsc.interrupting():
            self.pic.raise_irq(DSC_IRQ)
        if self.mailbox_service and self.with_dsp:
            # IRQ13 is the 386EX's INT6 pin (INTCFG 0x0d), and the DSP's timer
            # output reaches it through the ASIC: one edge per TOUT pulse.
            # A DSP held in reset, with no core yet, pulses nothing.
            core = getattr(self.mailbox, "core", None)
            if core is not None:
                expiries = core.timer_expiries()
                if expiries > self._ps.tout_seen:
                    self.pic.raise_irq(13)
                self._ps.tout_seen = expiries
        elif self.mailbox_service and peripheral_instructions >= self._next_mailbox_service:
            # No DSP is modelled, so nothing pulses the pin: the capture-only
            # endpoint keeps a cadence of its own to drain the command ring.
            self._next_mailbox_service = peripheral_instructions + MAILBOX_SERVICE_INSTRUCTIONS
            self.pic.raise_irq(13)
        ticks = None
        for counter in self.pit.counters:
            if ticks is None:
                ticks = self.pit.ticks(peripheral_instructions)
            # Not yet due: nothing to report, and nothing to forget either.
            if ticks < counter.next_due:
                continue
            wraps = counter.take_wraps(ticks)
            if not wraps:
                continue
            self.timer_ticks += wraps
            for line in self.counter_irq.get(counter.index, ()):
                controller = self.pic.slave if line >= 8 else self.pic.master
                pending = bool(controller.irr & (1 << (line % 8)))
                self._timer_coalesced_wraps[counter.index] += wraps - (not pending)
                self.pic.raise_irq(line)

    def _update_elision(self) -> None:
        """Say whether the native engine may run the next polls, and until when.

        Once a poll has run, the engine can run the following ones itself (the
        DSP, the PCM exchange, the interrupt controllers, the timers and the
        interrupt that results; see ImodemHostIo::poll) as long as everything
        else in `poll_timers` would find nothing to do: a call is up on the
        bearer line, the serial lines have no event due, nobody has touched a device
        (`poll_dirty`), and no timer of the harness's own falls due. This
        works out what the engine needs to know and the first instruction count
        at which that stops holding.
        """
        led = self._ledger
        led.elide_on = 0
        self._ps.live_ns = 0
        if not self._paced_bearer():
            self._ps.live_cpu_ns = 0
        why = self._why
        bri, mailbox, dsc = self.bri, self.mailbox, self.dsc
        native_io = self._native_io
        if (bri is None or native_io is None or not native_io.live
                or getattr(mailbox, "_nb", None) is None
                or mailbox.pcm_frame_service is not None or mailbox.error is not None
                or mailbox.core is None):
            why["machine"] += 1
            return
        peer = bri.media_peer
        active = bri.call_state == "active"
        realtime = bool(self._live_bearer()
                        and os.environ.get("COURIER_LIVE_POLL_ELISION", "0") == "1")
        if (peer is None or (realtime and (
                bri.media_channel != 1
                or getattr(getattr(peer, "session", None), "state", None) != "connected"))
                or (not realtime and (not hasattr(peer, "_octets_seen")
                    or (active and not peer.answered)
                    or peer.cleared or peer._instructions_seen is None
                    or getattr(peer, "realtime_clock", False)))):
            why["peer"] += 1
            return
        # In a call the channel carrying it is fed ahead; with none up, nothing
        # is, and the native model settles each idle frame as it finishes.
        if mailbox.lookahead_channels != ((bri.media_channel,) if active else ()):
            why["channels"] += 1
            return
        until = bri.quiet_until(dsc)
        if until is None:
            why["bri"] += 1
            return
        if self._line_walk or self.dsc.sent:
            why["dsc"] += 1
            return
        command = self.channels[self.command_base]
        serial_resume = realtime and getattr(native_io, 'uart_resume_available', False)
        if command.output_pending and not serial_resume:
            why["output"] += 1
            return
        serial_deadlines = [self.instructions] if command.output_pending else []
        for channel in self.channels.values():
            if serial_resume:
                due = channel.quiet_until()
                if due is not None:
                    serial_deadlines.append(due)
                    continue
            elif (not channel.staged and channel.tx_shift is None
                  and channel.tx_holding is None):
                continue
            why["serial"] += 1
            return
        clock = self._peripheral_clock
        if clock.origin_time is not None and not realtime:
            why["clock"] += 1
            return
        # Sources that stay asserted are raised again by every poll.
        asserted = [channel.irq for channel in self.channels.values()
                    if channel.irq is not None and channel.interrupting()]
        if dsc.interrupting():
            asserted.append(DSC_IRQ)
        if len(asserted) > MAX_ASSERTED:
            why["asserted"] += 1
            return
        # The last polls of a run are Python's, so what the engine defers
        # (the B channel's bookkeeping) is settled when the run ends.
        deadlines = [until, self._run_end - 2 * self.timer_poll_instructions]
        if self.offhook_at is not None and not self._offhook_done:
            deadlines.append(self.offhook_at)
        if self.serial_pump is not None:
            due = self.serial_pump.next_due(self)
            if due is not None:
                if serial_resume and command.output_pending and due <= self.instructions:
                    serial_deadlines.append(due)
                else:
                    deadlines.append(due)
        if realtime:
            # Socket/signalling work resumes within 1 ms regardless of guest
            # speed. The instruction bound is an additional conservative gate.
            deadlines.append(self.instructions + 65536)
        else:
            deadlines.append(peer._instructions_seen
                             + (HIGHWAY_STALL_SAMPLES - peer._stalled_samples)
                             * CPU_INSTRUCTIONS_PER_SAMPLE)
        mailbox._publish_mode()
        state = self._ps
        state.serial_until = (max(1, min(serial_deadlines, default=1 << 62))
                              if serial_resume else 0)
        # The peripheral clock advances one for one with the instruction count
        # while the run is offline: it reads (instructions - origin).
        state.clock_origin = clock.instructions - clock.value
        state.rtos_on = bool(self.rtos_service)
        state.mailbox_on = bool(self.mailbox_service)
        state.asserted_count = len(asserted)
        for index, line in enumerate(asserted):
            state.asserted[index] = line
        if realtime:
            # Publish coherent wall-clock anchors. Native polls extrapolate
            # both PIT/RTOS and DSP clocks, never guest instruction time.
            stamp = native_monotonic_ns()
            peripheral = self._peripheral_instructions()
            target = mailbox.realtime_target()
            if not state.live_cpu_ns:
                state.live_cpu_ns = stamp
                state.live_cpu_count = self.instructions
            state.live_ns = stamp
            # UART-only resumes must not slide socket service indefinitely.
            state.live_until_ns = min(stamp + 1_000_000,
                                      getattr(self, '_live_io_due_ns', stamp))
            state.live_peripheral = peripheral
            state.live_dsp = target
            led.clock_seen = bri._media_tx_cursor[1]
            led.clock_pending = 0
        else:
            led.clock_seen = peer._octets_seen
            led.clock_pending = len(peer._pending)
        led.elide_until = max(0, min(deadlines))
        led.poll_dirty = 0
        led.elide_on = 1
        self._elision_enabled += 1

    def _advance_line(self) -> None:
        """Walk the S interface up, one state per step, once the run reaches it."""
        if not self._line_walk:
            return
        due = self.line_activate + S_INTERFACE_STEP_INSTRUCTIONS * (
            len(S_INTERFACE_WALK) - len(self._line_walk)
        )
        if self.instructions >= due:
            self.dsc.set_liu_state(self._line_walk.pop(0))

    # -- execution ---------------------------------------------------------

    def _factory_terminal_settings(self) -> bytes:
        """Ask a disposable, erased boot to pack its own factory settings."""
        from .isdn_console import scripted_pump

        factory = IsdnMachine(
            self.image, cpu_engine=self.cpu_engine, dte_framing="stored",
            serial_pump=scripted_pump(["AT&W"]),
        )
        result = factory.run(10_000_000)
        page = nvram_from_flash(factory.flash.contents)[:PAGE_SIZE]
        if result.error or not page_is_sealed(page):
            raise ValueError("Cannot initialise this I-Modem's factory profile; "
                             "use --dte-framing stored or provide a saved profile")
        return page[TERMINAL_SETTINGS]

    def run(self, instructions: int) -> IsdnRunResult:
        if self.cpu_engine == "interpreter":
            from . import x86_interpreter as _backend

            UC_ARCH_X86 = _backend.UC_ARCH_X86
            UC_HOOK_CODE = _backend.UC_HOOK_CODE
            UC_HOOK_INSN = _backend.UC_HOOK_INSN
            UC_HOOK_INTR = _backend.UC_HOOK_INTR
            UC_HOOK_MEM_INVALID = _backend.UC_HOOK_MEM_INVALID
            UC_HOOK_MEM_WRITE = _backend.UC_HOOK_MEM_WRITE
            UC_MODE_16 = _backend.UC_MODE_16
            UcError = _backend.UcError
            Uc = lambda arch, mode: _backend.Uc(arch, mode, profile="386ex")
            UC_X86_INS_IN = _backend.UC_X86_INS_IN
            UC_X86_INS_OUT = _backend.UC_X86_INS_OUT
            UC_X86_REG_AX = _backend.UC_X86_REG_AX
            UC_X86_REG_BX = _backend.UC_X86_REG_BX
            UC_X86_REG_CS = _backend.UC_X86_REG_CS
            UC_X86_REG_CX = _backend.UC_X86_REG_CX
            UC_X86_REG_DI = _backend.UC_X86_REG_DI
            UC_X86_REG_DS = _backend.UC_X86_REG_DS
            UC_X86_REG_DX = _backend.UC_X86_REG_DX
            UC_X86_REG_ES = _backend.UC_X86_REG_ES
            UC_X86_REG_FLAGS = _backend.UC_X86_REG_FLAGS
            UC_X86_REG_IP = _backend.UC_X86_REG_IP
            UC_X86_REG_SI = _backend.UC_X86_REG_SI
            UC_X86_REG_SP = _backend.UC_X86_REG_SP
            UC_X86_REG_SS = _backend.UC_X86_REG_SS
        try:
            if self.cpu_engine == "interpreter":
                raise ImportError
            from unicorn import (
                UC_ARCH_X86,
                UC_HOOK_CODE,
                UC_HOOK_INSN,
                UC_HOOK_INTR,
                UC_HOOK_MEM_INVALID,
                UC_HOOK_MEM_WRITE,
                UC_MODE_16,
                Uc,
                UcError,
            )
            from unicorn.x86_const import (
                UC_X86_INS_IN,
                UC_X86_INS_OUT,
                UC_X86_REG_AX,
                UC_X86_REG_BX,
                UC_X86_REG_CS,
                UC_X86_REG_CX,
                UC_X86_REG_DI,
                UC_X86_REG_DS,
                UC_X86_REG_DX,
                UC_X86_REG_ES,
                UC_X86_REG_FLAGS,
                UC_X86_REG_IP,
                UC_X86_REG_SI,
                UC_X86_REG_SP,
                UC_X86_REG_SS,
            )
        except ImportError as exc:  # pragma: no cover - exercised by the CLI
            if self.cpu_engine != "interpreter":
                raise RuntimeError(
                    "executing the ISDN image needs Unicorn; install with "
                    "`pip install '.[execute]'`"
                ) from exc

        base, flat = self._flat_image()
        uc = Uc(UC_ARCH_X86, UC_MODE_16)
        self.uc = uc
        # Kept so a caller can read memory back after a run; nothing else uses it.
        self.machine = uc
        uc.mem_map(0, ADDRESS_SPACE_SIZE)
        uc.mem_write(base, flat)

        self.flash.load(
            flat[FLASH_BASE - base : FLASH_BASE - base + FLASH_SIZE]
            if base <= FLASH_BASE
            else b""
        )
        overlays: list[tuple[int, bytes]] = []
        if self.flash_nvram is not None:
            overlays.append((NVRAM_BASE, self.flash_nvram))
        if self.flash_overlay is not None:
            overlays.append(self.flash_overlay)
        for where, data in overlays:
            uc.mem_write(where, data)
            offset = where - FLASH_BASE
            if 0 <= offset < FLASH_SIZE:
                self.flash.contents[offset:offset + len(data)] = data

        if self._dte_framing_override != "stored":
            # Apply the terminal setting after both overlays. Seed a blank
            # store in memory, even when persistence is disabled. Existing
            # profiles keep their other fields and get fresh page checksums.
            nvram = prepare_dte_nvram(
                nvram_from_flash(self.flash.contents),
                DTE_FRAMINGS.index(self._dte_framing_override),
                self._factory_terminal_settings,
            )
            uc.mem_write(NVRAM_BASE, nvram)
            offset = NVRAM_BASE - FLASH_BASE
            self.flash.contents[offset:offset + len(nvram)] = nvram

        flash_dirty = [False]
        applying_flash = [False]

        def on_flash_write(_uc: Any, _access: int, address: int, size: int,
                           value: int, _data: Any) -> None:
            """A flash decodes command writes; it does not store them.

            The hook runs before the write lands, so what the window should
            read back is queued and applied on the next instruction boundary,
            where the CPU's own write cannot overwrite it again.
            """
            if applying_flash[0] or not self.flash.contains(address):
                return
            self.flash.on_write(address, size, value)
            flash_dirty[0] = True
            if self.cpu_engine == "interpreter":
                uc._after_instruction = apply_flash

        def apply_flash() -> None:
            flash_dirty[0] = False
            applying_flash[0] = True
            try:
                for address, payload in self.flash.take_patches():
                    uc.mem_write(address, payload)
            finally:
                applying_flash[0] = False

        def push_far(vector: int) -> bool:
            """Take a real-mode interrupt through the vector table."""
            native = getattr(uc, "_native", None)
            if native is not None:
                return native.inject_interrupt(uc, vector)
            cs = uc.reg_read(UC_X86_REG_CS)
            ip = uc.reg_read(UC_X86_REG_IP)
            ss = uc.reg_read(UC_X86_REG_SS)
            sp = uc.reg_read(UC_X86_REG_SP)
            flags = uc.reg_read(UC_X86_REG_FLAGS) & 0xFFFF
            entry = bytes(uc.mem_read(vector * 4, 4))
            offset = int.from_bytes(entry[:2], "little")
            segment = int.from_bytes(entry[2:], "little")
            if segment == 0 and offset == 0:
                return False
            for value in (flags, cs, ip):
                sp = (sp - 2) & 0xFFFF
                uc.mem_write(ss * 16 + sp, value.to_bytes(2, "little"))
            uc.reg_write(UC_X86_REG_SP, sp)
            # Real-mode hardware interrupt entry clears IF and TF.
            uc.reg_write(UC_X86_REG_FLAGS, flags & ~0x0300)
            uc.reg_write(UC_X86_REG_CS, segment)
            uc.reg_write(UC_X86_REG_IP, offset)
            return True

        profile = self.profile

        def patch_at(address: int) -> None:
            """Apply the two firmware patches that key off a single address."""
            if address == PRODUCT_TYPE_PROBE_COMPLETE:
                # [d2c3] is the probe's own verdict now that the latch answers
                # it -- 0x22 External or 0x28 Internal -- so it is left alone.
                # Overwriting it here used to drop the probe's bit 5 as well,
                # which is what put the machine back on the wrong branch.
                suffix = uc.mem_read(PRODUCT_MODEM_SUFFIX_ADDRESS, 1)[0]
                suffix = (
                    suffix | PRODUCT_MODEM_SUFFIX
                    if self.product_modem
                    else suffix & ~PRODUCT_MODEM_SUFFIX
                )
                uc.mem_write(PRODUCT_MODEM_SUFFIX_ADDRESS, bytes((suffix,)))
            else:
                uc.mem_write(
                    SERIAL_RECEIVE_DISPATCH_ADDRESS,
                    EXTERNAL_ATTENTION_RECEIVER.to_bytes(2, "little"),
                )

        # Everything below this line runs once per guest instruction, so the
        # addresses the patches above wait for are collected into one set
        # membership test, and the objects the body touches are bound here
        # rather than looked up on self each time.
        patch_points = frozenset(
            {PRODUCT_TYPE_PROBE_COMPLETE}
            | ({EXTERNAL_COMMAND_RECEIVE_ARMED} if self.product_type == "external" else set())
        )
        observer = self._code_observer
        recent_append = self.recent.append
        pc_counts = self.pc_counts

        def deliver_pending_irq() -> bool:
            vector = self.pic.pending_vector()
            if vector is None or not push_far(vector):
                return False
            self.hardware_interrupts += 1
            return True

        def retry_pending_irq() -> bool:
            self.instructions = instruction_base + uc.retired
            return deliver_pending_irq()

        def check_polled_irq() -> None:
            if (uc.reg_read(UC_X86_REG_FLAGS) & 0x0200
                    and not (self.cpu_engine == "interpreter" and uc.interrupt_shadow_active)):
                deliver_pending_irq()
            elif (self.cpu_engine == "interpreter" and self.pic.would_deliver(())):
                uc.retry_interrupt_at_instruction_boundary(retry_pending_irq)

        def on_code(_uc: Any, address: int, _size: int, _data: Any) -> None:
            instructions = self.instructions + 1
            self.instructions = instructions
            if observer is not None:
                observer(address)
            if flash_dirty[0]:
                apply_flash()
            if address in patch_points:
                patch_at(address)
            if profile:
                pc_counts[address] += 1
            recent_append(address)
            if instructions < self._next_poll:
                return
            self._next_poll = instructions + self.timer_poll_instructions
            self.poll_timers()
            check_polled_irq()

        def sync_instruction() -> None:
            if self.cpu_engine == "interpreter":
                self.instructions = instruction_base + uc.retired + 1

        def on_in(_uc: Any, port: int, size: int, _data: Any) -> int:
            sync_instruction()
            return self.read_port(port) & ((1 << (8 * size)) - 1)

        def on_out(_uc: Any, port: int, _size: int, value: int, _data: Any) -> None:
            sync_instruction()
            self.write_port(port, value)

        def on_interrupt(_uc: Any, number: int, _data: Any) -> None:
            self._ledger.poll_dirty = 1
            # Unicorn retires the `int n` before this hook runs, so IP already
            # points at the next instruction and the opcode is two bytes back.
            cs = uc.reg_read(UC_X86_REG_CS)
            ip = uc.reg_read(UC_X86_REG_IP)
            opcode = bytes(uc.mem_read(cs * 16 + ip - 2, 2)) if ip >= 2 else b""
            software = len(opcode) == 2 and opcode[0] == 0xCD and opcode[1] == number
            if not software:
                self._stop_reason = f"cpu exception {number:#x} at {cs:04x}:{ip:04x}"
                uc.emu_stop()
                return
            self.software_interrupts[number] += 1
            if not push_far(number):
                self._stop_reason = f"int {number:#x} has a null vector"
                uc.emu_stop()

        def on_bad_mem(
            _uc: Any, access: int, address: int, size: int, _value: int, _data: Any
        ) -> bool:
            self._stop_reason = (
                f"unmapped memory access={access} address={address:#x} size={size}"
            )
            return False

        instruction_base = self.instructions
        self._run_end = instruction_base + instructions
        if self.cpu_engine == "interpreter" and not profile and observer is None:
            def apply_native_outputs(events: memoryview, count: int) -> None:
                for offset in range(0, count * 4, 4):
                    port = events[offset] | events[offset + 1] << 8
                    value = events[offset + 2]
                    self.io_counts[("out", port)] += 1
                    if port != BOARD_LATCH_PORT and not 0x40 <= port < 0x60:
                        self._ledger.poll_dirty = 1
                    if port == BOARD_LATCH_PORT:
                        self.board_latch = value & 0xFF
                    elif self.pic.handles(port):
                        self.pic.write(port, value)
                    elif self.with_dsp:
                        self.mailbox.lanes[port] = value
                        if port in self.mailbox.LANES:
                            self.mailbox.tx[self.mailbox.LANES.index(port)] = value
                        elif len(self.download) < MAX_SERIAL_BYTES:
                            self.download.append(value)

            native_output_ports = [0xF020, 0xF021, 0xF0A0, 0xF0A1]
            if self.with_dsp:
                native_output_ports.extend(range(DOWNLOAD_PORTS.start, 0x60, 2))
            # The board latch drives lamps and is read back only through
            # this model, so its writes replay in order before the next
            # handled port access.
            uc.native_out_batch_add(
                native_output_ports, apply_native_outputs,
                byte_ports=(BOARD_LATCH_PORT,),
                neutral_ports=(BOARD_LATCH_PORT, *range(DOWNLOAD_PORTS.start, 0x60, 2)))
            # Software INTs enter through the vector table exactly as
            # push_far does for a hardware interrupt (clearing IF and TF);
            # the native engine takes them and counts them per vector.
            uc.native_int_mode = bytearray(b"\x03" * 256)
            if (
                self.with_dsp
                and hasattr(self.mailbox, "service_pending")
                and uc.native_enabled
                and os.environ.get("COURIER_NATIVE_IO", "1") != "0"
            ):
                native_io = self._native_io = ImodemHostIo(
                    self._ledger,
                    cycles_per_instruction=DSP_CYCLES_PER_CPU_INSTRUCTION,
                    read_quantum=DSP_READ_QUANTUM)
                lane_ports = range(0x40, 0x58, 2)
                host_ports = bytearray(65536)
                for port in (0x18, 0x1A, 0x1C, 0x1E, *lane_ports):
                    host_ports[port] |= 3
                # The interrupt controllers' ports are served from the shared
                # state, with no Python on either side of an access.
                native_io.set_poll_state(self._ps)
                self._ps.rtos_interval = RTOS_SERVICE_INSTRUCTIONS
                self._ps.mailbox_interval = MAILBOX_SERVICE_INSTRUCTIONS
                self._ps.tout_on = 1
                for index in range(3):
                    lines = list(self.counter_irq.get(index, ()))[:4]
                    for entry in range(4):
                        self._ps.counter_irq[4 * index + entry] = (
                            lines[entry] if entry < len(lines) else -1)
                for port in PIC_PORTS:
                    host_ports[port] |= 3
                cache_serial_status = (
                    native_io.serial_status_available
                    and os.environ.get("COURIER_LIVE_POLL_ELISION", "0") == "1")
                serial_ports = [port for channel in self.channels.values()
                                for port in range(channel.base, channel.base + 8)]
                if cache_serial_status:
                    for port in serial_ports:
                        host_ports[port] |= 3

                def refresh_native_io() -> None:
                    mailbox = self.mailbox
                    core = mailbox.core
                    live = (
                        core is not None and not mailbox.reset_status
                        and not mailbox._loader_started
                        and mailbox.error is None
                    )
                    self._ledger.rx_present = mailbox.rx is not None
                    # During a live call the ports are still served natively -
                    # through Python the 386 cannot keep up with the data
                    # lanes, and livelocks in the IRQ13 handler draining them -
                    # but the C5x is left to pace_realtime's wall clock.
                    native_io.configure(core.handle if live else None, live,
                                        wallclock=self._live_bearer())
                    if cache_serial_status:
                        enabled = live and self._live_bearer()
                        for index, channel in enumerate(self.channels.values()):
                            native_io.set_serial_status(
                                index, channel.base, channel.read(channel.base + LSR),
                                channel.stable_modem_status(), enabled=enabled)

                if os.environ.get("COURIER_NATIVE_BEARER", "1") != "0":
                    self.mailbox.attach_native_bearer()
                self.mailbox.enable_pcm_batch()
                self._pcm_batch = self.mailbox.pcm_batch
                self._refresh_native_io = refresh_native_io
                uc.native_host_io = (
                    native_io.function, native_io.context, host_ports)
                uc.native_host_base = instruction_base
                uc.native_after_io = refresh_native_io
                # Mailbox changes and UART fallback accesses must republish
                # the native view. Pure cached status reads need no callback.
                after = bytearray(65536)
                for port in (0x18, 0x1A, 0x1C, 0x1E, 0x58, 0x5A, 0x5C, 0x5E,
                             *range(0x40, 0x58)):
                    after[port] = 1
                if cache_serial_status:
                    for port in serial_ports:
                        after[port] = 1
                uc.native_after_io_ports = after
                refresh_native_io()

            def service(_uc: Any, retired: int, _data: Any, resume: int = 0) -> None:
                self.instructions = instruction_base + retired
                self._pace_live_cpu()
                self._next_poll = self.instructions + self.timer_poll_instructions
                self.poll_timers(resume)
                if self._native_io is not None:
                    self._refresh_native_io()
                check_polled_irq()
                if self._elision:
                    self._update_elision()

            def service_resume(_uc: Any, retired: int, code: int) -> None:
                service(_uc, retired, None, code)

            def patch_hook(_uc: Any, address: int, _size: int, _data: Any) -> None:
                self._ledger.poll_dirty = 1
                sync_instruction()
                patch_at(address)

            uc.instruction_clock_add(self.timer_poll_instructions, service)
            if (self.allow_native_poll_elision and self._native_io is not None
                    and getattr(self.mailbox, "_nb", None) is not None
                    and os.environ.get("COURIER_POLL_ELISION", "1") != "0"
                    and (self.serial_pump is None
                         or hasattr(self.serial_pump, "next_due"))):
                self._native_io.set_bearer(self.mailbox._nb)
                self._ledger.clock_frame = LINE_FRAME_SAMPLES
                for channel in self.channels.values():
                    channel.poll_period = self.timer_poll_instructions
                uc.native_poll = (self._native_io.poll_function, self._native_io.context)
                uc.native_poll_resume = service_resume
                self._elision = True
            for address in patch_points:
                uc.hook_add(UC_HOOK_CODE, patch_hook, None, address, address)
        else:
            uc.hook_add(UC_HOOK_CODE, on_code)
        uc.hook_add(
            UC_HOOK_MEM_WRITE,
            on_flash_write,
            begin=FLASH_BASE,
            end=FLASH_BASE + FLASH_SIZE - 1,
        )
        uc.hook_add(UC_HOOK_INSN, on_in, None, 1, 0, UC_X86_INS_IN)
        uc.hook_add(UC_HOOK_INSN, on_out, None, 1, 0, UC_X86_INS_OUT)
        uc.hook_add(UC_HOOK_INTR, on_interrupt)
        uc.hook_add(UC_HOOK_MEM_INVALID, on_bad_mem)

        uc.reg_write(UC_X86_REG_CS, self.entry_segment)
        uc.reg_write(UC_X86_REG_IP, self.entry_offset)
        start = self.entry_segment * 16 + self.entry_offset

        status = "instruction-limit"
        try:
            uc.emu_start(start, ADDRESS_SPACE_SIZE, count=instructions)
        except UcError as exc:
            self.error = str(exc)
            status = "error"
        if self.cpu_engine == "interpreter":
            self.instructions = instruction_base + uc.retired
            native = getattr(uc, "_native", None)
            if native is not None:
                self.software_interrupts.update(native.take_interrupt_counts())
        if self._stop_reason is not None:
            status = self._stop_reason
        if self._elision and os.environ.get("COURIER_ELISION_DEBUG"):
            import sys
            print(f"elision: native polls {self._ledger.polls_native}, resumed "
                  f"{self._ledger.polls_resumed}, enabled {self._elision_enabled} {dict(self._why)} native-why {list(self._ledger.poll_why)}",
                  file=sys.stderr)

        registers = {
            name: uc.reg_read(reg)
            for name, reg in (
                ("ax", UC_X86_REG_AX),
                ("bx", UC_X86_REG_BX),
                ("cx", UC_X86_REG_CX),
                ("dx", UC_X86_REG_DX),
                ("si", UC_X86_REG_SI),
                ("di", UC_X86_REG_DI),
                ("sp", UC_X86_REG_SP),
                ("cs", UC_X86_REG_CS),
                ("ip", UC_X86_REG_IP),
                ("ds", UC_X86_REG_DS),
                ("es", UC_X86_REG_ES),
                ("ss", UC_X86_REG_SS),
            )
        }
        return self._result(status, registers)

    def _flush_native_io(self) -> None:
        """Fold the accesses the native port model served into the tallies."""
        native_io = self._native_io
        if native_io is None or not native_io.context:
            return
        reads, writes = native_io.take_counts()
        for port, count in native_io.take_serial_counts().items():
            self.io_counts[("in", port)] += count
        for port in range(256):
            if reads[port]:
                self.io_counts[("in", port)] += reads[port]
            if writes[port]:
                self.io_counts[("out", port)] += writes[port]
        # The interrupt controllers' four ports are tallied in the shared state.
        for index, port in enumerate(PIC_PORTS):
            if self._ps.pic_in[index]:
                self.io_counts[("in", port)] += self._ps.pic_in[index]
                self._ps.pic_in[index] = 0
            if self._ps.pic_out[index]:
                self.io_counts[("out", port)] += self._ps.pic_out[index]
                self._ps.pic_out[index] = 0

    def _result(self, status: str, registers: dict[str, int]) -> IsdnRunResult:
        # Polls the engine ran itself read the peripheral clock too.
        clock = self._peripheral_clock
        if self._ps.last_poll > clock.instructions and clock.origin_time is None:
            clock.read(self._ps.last_poll, False)
        if getattr(self, "_pcm_batch", False):
            self.mailbox.flush_pcm()
        self._flush_native_io()
        known = set()
        if self.with_dsp:
            known.add(0x1a)
        for port in (BOARD_STATUS_PORT, SYSTEM_CONTROL_PORT):
            known.add(port)
        unmodelled = sorted(
            {
                port
                for (_, port) in self.io_counts
                if not self.pit.handles(port)
                and not self.pic.handles(port)
                and port not in known
                and port not in DOWNLOAD_PORTS
                and not self.dsc.handles(port)
                and port != DSP_HANDSHAKE_PORT
                and port not in self.mailbox.PORTS
                and self._uart_of(port) is None
            }
        )
        framing = self.dte_framing()
        return IsdnRunResult(
            status=status,
            instructions=self.instructions,
            entry=f"{self.entry_segment:04x}:{self.entry_offset:04x}",
            registers=registers,
            hardware_interrupts=self.hardware_interrupts,
            software_interrupts={
                f"{number:#04x}": count
                for number, count in sorted(self.software_interrupts.items())
            },
            timer_ticks=self.timer_ticks,
            # As the terminal on the port reads it. `tx` is the wire, and on
            # every framing but the eight-bit one the wire carries a parity
            # bit above the data that the receiver drops.
            dte_framing=FRAMING_NAMES[framing],
            serial_a=received(self.channels[UART_A_BASE].tx, framing).decode("ascii", "replace"),
            serial_b=received(self.channels[UART_B_BASE].tx, framing).decode("ascii", "replace"),
            # The internal card moves the AT interface to its own part, so
            # without this the one port an internal run talks on is the one
            # port the report does not show.
            serial_internal=(
                received(self.channels[INTERNAL_UART_BASE].tx, framing).decode("ascii", "replace")
                if INTERNAL_UART_BASE in self.channels else ""
            ),
            serial={
                name: self.channels[base].status()
                for name, base in (("a", UART_A_BASE), ("b", UART_B_BASE),
                                   ("internal", INTERNAL_UART_BASE))
                if base in self.channels
            },
            download_bytes=min(MAX_SERIAL_BYTES,
                               len(self.download) + self._ledger.lane_writes),
            io_summary={
                f"{direction} {port:#06x}": count
                for (direction, port), count in self.io_counts.most_common(16)
            },
            unmodelled_ports=[f"{port:#06x}" for port in unmodelled],
            hot_addresses=self.pc_counts.most_common(8),
            last_addresses=[f"{address:#07x}" for address in self.recent],
            pit={
                **self.pit.status(self._peripheral_instructions()),
                "time_seconds": self._peripheral_clock.value / INSTRUCTIONS_PER_SECOND,
                "cpu_time_seconds": self.instructions / INSTRUCTIONS_PER_SECOND,
                "coalesced_timer_edges": list(self._timer_coalesced_wraps),
            },
            pic=self.pic.status(),
            dsc=self.dsc.status(),
            flash=self.flash.status_report(),
            bri=None if self.bri is None else self.bri.status(),
            # The stack's own log, in the words its authors wrote. Two memory
            # reads, so it costs a run nothing to carry it always.
            firmware_trace=imodem_trace.read(self),
            mailbox=self.mailbox.status(),
            native_clock=self._native_io.clock_stats() if self._native_io is not None else {},
            error=self.error,
        )
