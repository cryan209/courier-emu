from __future__ import annotations

from array import array
import ctypes
from collections import Counter, deque
import math
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .xmf import FLASH_PHYSICAL_BASE, XmfImage
from .bridge import (
    C51_ROM_LOADER_LOOP, DSP_RUNTIME_PORTS, HOST_STATUS_CELL, HOST_WORD_CELL, LANE_BANKS,
    LANE_DSP_FIRST,
    LANE_DSP_STATUS, LANE_FIRST_PORT, LANE_RX_ACK_PORT, LINE_RATE, LINE_SERVICE_MAX_SKIP,
    LINE_SERVICE_MIN_SAMPLES, CourierDspBridge,
)
from .codec import CodecBringUp
from .console import SerialConsole, SignalConsole
from .daa import INSTRUCTIONS_PER_MS, CourierDaa, RingSource
from .flash import FLASH_SIZE, SERVICE_ERASE, SERVICE_WRITE, ParameterFlash
from .exchange import LineExchange
from .line import (
    CALL_ANSWERED, CALL_STATE_NAMES, LINE_FRAME_INSTRUCTIONS, LINE_FRAME_SAMPLES,
    LINE_WINDOW_FRAMES, LineLink,
)
from .nvram import BIT_CHIP_SELECT, BIT_CLOCK, BIT_DATA, BIT_READY, CourierNvram
from .quad_usart import QuadUsart
from .quad_board import QuadBoard
from .quad_c50 import QuadC50Endpoint
from .quad_terminal import QuadTerminal
from .timers import EbInterruptController
from .panel import (
    DEFAULT_BOARD_ID,
    DEFAULT_DIP_CLOSED,
    PANEL_PORTS,
    RING_DETECT_BIT,
    RING_DETECT_PORT,
    STRAP_SENSE_BIT,
    CourierPanel,
)
from .parameters import SECTOR_BASE, SECTOR_SIZE
from .sip import SipSession
from .timers import (
    INSTRUCTIONS_PER_SECOND, INT0_VECTOR, INT1_VECTOR,
    SUGGESTED_TICK_MS, TICK_SOURCES,
    TIMER_POLL_INSTRUCTIONS, TimerBlock,
)
from .uart import (
    DteInputTiming, DteTransmitLine, EbSerial, S0STS, S0TBUF, TRANSMIT_READY,
)
from .rom_serial import locate_rom_serial
from .rom import CourierRom
from .dte_framing import DEFAULT_DTE_FRAMING, DTE_FRAMINGS, locate_dte_framing
from .x86_clock import NativeX86Clock
from .machine_map import courier_machine_map
from .timebase import Timebase

try:  # only needed to size a basic block; there is a slower path without it
    import capstone as _capstone
except ImportError:  # pragma: no cover - exercised by the fallback hook
    _capstone = None


NVRAM_INPUT_BITS = BIT_DATA | BIT_READY
MAX_SERIAL_BYTES = 64 * 1024
MAX_SERIAL_TRACE_EVENTS = 256
TIMER_IRQ_INSTRUCTION_PERIOD = 4_096
_MAILBOX_IRET_PCS = frozenset((0x6ADF1, 0x6ADF8, 0x677F1, 0x677F8, 0x6EEFA))


def _uart_bus_reversed_23(flags: int, uart_kind: int) -> bool:
    """The guest skips both reversal loops when flags bit zero is clear."""
    return bool(flags & 1) and uart_kind == 7
# The C52's reset line, in the relocated peripheral control block. Driving it
# low holds the coprocessor in reset; the ROM pulses it at 8e40c/8e418. Other
# P1 latch bits are exercised heavily during self-test and must not reset it.
# `0xff56` is the 186's P1LTCH, and its bits are CPU pins. From the part's
# pinout: pin 58 is `P1.1`, pin 56 is `P1.3` (docs/asic-pinout.md's table).
# The board puts DSP `RS` (pin 127) on CPU pin 58 and DSP `NMI` (pin 42) on
# CPU pin 56, so bit 1 is reset and bit 3 is the non-maskable interrupt.
#
# The downloader at 8e429 pulses bit 3 while *holding bit 1 high*:
#
#     or  ax, 2        ; P1.1 high - reset released
#     and cx, 0xfff7   ; P1.3 low
#     mov [bx], ax
#     mov [bx], cx     ; NMI asserted
#     or  ax, 8 ...    ; NMI released
#
# That is an NMI kick into the mask ROM's bootstrap loader, not a reset. This
# used to be read as bit 3 = reset, so every download tore the DSP's state
# down - IMR, vectors, the serial port, the codec FIFO and the transmit array
# - two or three times a call.
ROM_DSP_RESET_BIT = 0x0002
PAYLOAD_DSP_RESET_BIT = 0x0002
DSP_NMI_BIT = 0x0008
# How often the board's periodic service runs. Everything it does is an edge
# the hardware samples rather than something the 80186 produces, so a period
# models it better than a test after every instruction - a real 80186 does not
# take an interrupt the moment IF goes high either. 64 instructions is about
# 15 us at 20.16 MHz, and it divides the periods that hang off it.
SERVICE_INSTRUCTIONS = 64
# The native ROM clock yields at the peripheral timer's polling granularity.
# The ROM's receive state machine and the DSP/CPU mailbox both need this
# resolution; widening it after off-hook changes the DTMF stream. Payload runs
# retain the 64-instruction Python service interval because their synthetic
# UART bit edge is finer again.
# Frame-source profiles choose their own IRQ recognition interval below;
# selecting XF on one machine must not retime every board in the process.
NATIVE_ROM_SERVICE_INSTRUCTIONS = TIMER_POLL_INSTRUCTIONS

# The processor state carried across a turn-taking yield. Segment registers and
# flags matter as much as the general set: the machine is resumed mid-routine.
_RESUME_REGISTER_NAMES = (
    "AX", "BX", "CX", "DX", "SI", "DI", "BP", "SP",
    "CS", "DS", "ES", "SS", "FLAGS",
)
# How long to wait before offering the next typed byte again while the
# command parser is busy with the line before it.
COMMAND_BUSY_COOLDOWN = 256
# The boot block's flash driver is reached here, with an ASCII service
# letter in BL. An update payload does not carry the handler.
# The E setting, which the `no-echo` option switch leaves clear at 0x63e93.
ECHO_SETTING = 0x092D
# A command that has stopped making progress is waiting on its DTE - the
# help pager's "Strike a key when ready" spins on two addresses. Recent
# execution this narrow means only a keystroke will move it.
SPIN_UNIQUE_ADDRESSES = 4
# `test byte ptr [0x1cee], 0x20`: the keystroke flag the receive path sets
# at 0x662d7. Every screen that pauses spins on one of these, so they are
# recovered from the image rather than listed - main211 has nine.
KEY_WAIT_TEST = bytes.fromhex("f606ee1c20")
# The pause between the chunks a terminal sends after CONNECT: longer than
# the default S12 escape guard (50 fiftieths, one second) on both sides.
AFTER_CONNECT_GUARD_MS = 1500
# The firmware's time base. Vector 0x0f - INT3 on the 80186 - enters at
# 5b5e:0b1a, which is a chain of countdowns the rest of the supervisor
# arms and waits on: [0x15b], [0x174], [0x738], [0x742], [0x84f] and
# [0x32d] among them. Nothing on the CPU side produces that edge, so
# without it every firmware timeout waits forever - ATI11 arms 20 ticks
# at 0x62d68 and spins at 0x62d6d because they never elapse.
# The board ROM needs a second edge beside the tick. Both of its tick handlers
# install on vector 0x3c - 0x80a70's countdown chain and 0x80ad9, which is what
# increments the tick cell at [0x12a] - so TICK_VECTOR is its time base as it
# always was. INT1 is a separate source: the serial state machine at 0x9eb73
# installs INT1 handlers at vector 0x34 and unmasks INT1 at 0x9eb79 and
# 0x9ebc4, on either side of arming timer 1. Without that edge the machine
# stays in the one state that vectors timer 1 at the wrapper at 0x9f19d, whose
# near call into the body at 0x9eb73 meets that body's far return and leaves
# for uninitialised RAM at 0x3591.

# The board's frame edge is the coprocessor's, far faster than the tick, and it
# is now measured rather than stood in for. `artifacts/coop-int0-02` counted
# 15,868 INT0 in 6.61 s on the live 403 board - 2,401 Hz - by chaining the
# firmware's own mailbox handler and counting the ring's wraps. The edge does
# free-run there, as the harness always assumed; what the harness had wrong was
# the rate, and by more than a factor of six the *slow* way: 11,110 instructions
# is 391 Hz at this time base.
#
# Derived from INSTRUCTIONS_PER_SECOND rather than written out, so the two stay
# consistent if the calibration moves - and note that ratio is crystal-free, so
# one figure serves both boards even though only the 20.16 MHz one was measured.
# The rate is the board's own, measured: `artifacts/coop-int0-02` counted 15,868
# INT0 in 6.61 s on the live 403 unit by chaining the firmware's own mailbox
# handler and counting the ring's wraps.
#
# The harness could not run at it until the DSP/CPU instruction ratio was fixed
# (bridge.DSP_CYCLES_PER_X86). While that ratio was six times too small the C52
# could not fill the intervals the supervisor was timing, so the supervisor's
# dial ran 4.46x slower than the audio it produced, and this constant had to
# absorb the difference - it stood at 391, then 536, both of them that one error
# wearing a rate's clothing. With the ratio right, the measured rate produces a
# digit period of 146.3 ms against the board's 140.05, and a tone and gap that
# match each other as the board's do.
FRAME_HZ = 2_401
FRAME_INSTRUCTIONS = INSTRUCTIONS_PER_SECOND // FRAME_HZ
# The terminal's bit period. The ROM measures the start bit to find the rate,
# so this is the DTE's own timing and not a figure the firmware is handed.
DTE_BAUD = 9_600
# Bytes of terminal input the modelled DTE port takes ahead of the wire. The
# rest stays in the pty, so a program writing to it is held to the line rate.
CONSOLE_INPUT_FIFO = 16
DTE_BIT_INSTRUCTIONS = INSTRUCTIONS_PER_SECOND // DTE_BAUD
# How long a character sits on the wire before the receiver takes it. One
# whole 8N1 frame, which is what the wire actually holds.
START_BIT_INSTRUCTIONS = DTE_BIT_INSTRUCTIONS * DteTransmitLine.FRAME_BITS
RX_BIT_INSTRUCTIONS = 150
# When the harness's terminal raises its handshake. Long enough after reset
# that the ROM's callback chain has already sampled the line unasserted.
# How far past the later of a ROM's DSP reset and download entries those
# routines run. Both and their handshake waits sit inside the resulting span;
# e3aa..e67b in the captured board image, whose block ends at e597.
ROM_DOWNLOADER_SPAN = 0x200
DTE_READY_INSTRUCTIONS = 30_000_000
# And when it starts sending. The chain wants the handshake asserted, then a
# quiet spell, then a character: [0x321] counts thirty of its own polls down
# to zero before it will take one, and [0x322] gives up after fifty. At the
# frame rate above that window is roughly four to six and a half million
# instructions after the handshake, so the first character lands inside it.
DTE_TYPING_INSTRUCTIONS = DTE_READY_INSTRUCTIONS + 5_000_000
PC_WATCH_SAMPLES = 64
# Only the most recent writes are kept. A whole call's command ring needs more
# than this, so COURIER_MEM_WATCH_EVENTS raises it for a diagnostic run.
MEM_WATCH_EVENTS = int(os.environ.get("COURIER_MEM_WATCH_EVENTS", "96"))

# The watched-port log. Bigger than the mem watch: a data lane the
# supervisor read-modify-writes produces two entries per byte moved.
IO_WATCH_EVENTS = 8192
# The ROM builds' port 0 control latch. 0x08 is the second serial port's
# receive-pending input, tested at 0x81d45 with the byte itself read from
# port 0x0a.
#
# Bit 0x40 is pulsed by 0x81703 - raised and dropped in the next instruction
# pair, with interrupts masked around it. Most likely the ASIC's watchdog
# kick, though that is inference from the cadence rather than a measurement:
#
#   - it starts at instruction 22,527, immediately after reset, and is still
#     going at the last moment of a 44 s run: 224 pulses at a flat 151 Hz for
#     the first 1.48 s, then steady service with a worst case of 536 ms. A
#     service that never stops and whose interval is bounded is a watchdog;
#     a status poll would wander and a lamp driver would go quiet when idle.
#   - interrupts are masked around a two-instruction pulse, so the pulse
#     width matters - an edge into a retriggerable monostable.
#   - the ASIC is what resets the CPU, through R1 from ASIC pin 52 into
#     RESIN, and the ADM707's watchdog is unused with pin 6 not connected
#     (docs/board-parts.md). So the ASIC is the only part with the means.
#   - the board resets a halted monitor after about 1.5 s
#     (courier_emu/probe_transport.py), and board-parts.md retired the
#     ADM707 explanation for that bound, leaving it unattributed. 536 ms
#     against ~1.5 s is the margin you would design for.
#   - the one thing that suppresses the pulse is [0x5a2] bit 7, set by a
#     single site - an AT parser matching '!' at 0xa629d. "Stop kicking" is
#     how you reset a modem from the command line.
#
# To settle it: type AT! on the board and see whether it resets about 1.5 s
# later, or put a scope on ASIC pin 52.
#
# It is NOT the speaker, which is what this was called here, and that is
# retired:
# docs/board-verified-403.md drove this bit directly on the board, slowly
# enough to hear individual clicks, on hook and off, and it produces no sound.
# Neither does bit 0x04. The speaker is not a CPU port at all; the audio path
# is on the DSP side, and the physical circuit is still unidentified.
#
# The line relay is not this either - it is port 0x10 bit 0, attributed by
# driving single bits on a physical unit and watching the front of the modem
# (docs/dsp-rom-probe.md). Nor could it be: on a leased-line run this bit is
# pulsed 223 times at a steady 6.63 ms, which is 151 Hz, and no relay switches
# at that rate.
PORT0_STROBE = 0x40
PORT0_RX_PENDING = 0x08
# The four bits 0x81703 carries across its read-modify-write are inputs, not
# latch storage: answering them from the latch instead of their strapped level
# costs ATI7 its Terbo, VFC and V34+ options, so the firmware reads capability
# from them. They stay at the undriven high level the open bus used to give.
PORT0_INPUTS = 0x33
PORT0_OUTPUTS = 0xC4


# Every literal address `on_hot_code` tests, and nothing else. One set lookup
# replaces the chain of comparisons that used to run on every instruction, and
# `_HOT_HOOK_RANGES` narrows the hook to them.
#
# The set has to stay exactly the addresses that block tests. A block keyed on
# anything else - the *previous* instruction, say - cannot live behind it and
# belongs in `on_code`; putting one here silently disables it, which is what
# happened to the serial ISR-exit block between 8a6067e and its repair.
_HOT_ADDRESSES = frozenset({
    0x57FF9,
    0x5867C,
    0x5868C,
    0x59435, 0x5944D,
    0x59CD9,
    0x59D02,
    0x59D28,
    0x5BA29,
    0x5BA49,
    0x5C0C4,
    0x5C0D4,
    0x5C0E3,
    0x5C0F3,
    0x5C772,
    0x5CE19,
    0x5CE4E,
    0x5CE66,
    0x5CE6A,
    0x5D5B0,
    0x5D6E5,
    0x5D6FB,
    0x5D70E,
    0x5D724,
    0x5D734,
    0x5D74A,
    0x5DB9D,
    0x5DBE7,
    0x62360,
    0x6355F,
    0x654EE,
    0x65560,
    0x6593F,
    0x6594D,
    0x65958,
    0x6595B,
    0x65D42,
    0x65F03,
    0x66638,
    0x666E0,
    0x66720,
    0x6675B,
    0x66788,
    0x667B0,
    0x667BA,
    0x668C2,
    0x69F16,
    0x6A035,
    0x6A062,
    0x6A08A,
    0x6A0CF,
    0x6AD6E,
    0x6F8D1,
    0x6F903,
    0x70F70,
    0x70F83,
    0x70F8D,
    0x822E0,
    0x82342,
    0x8235B,
    0x828A6,
})


# `_HOT_ADDRESSES` as Unicorn hook ranges, so the code hook is registered over
# these rather than the whole address space and QEMU emits no callback for an
# instruction outside them. Addresses within 64 bytes of each other share a
# range: that is tight enough that the ranges still cover only 0.6% of the
# instructions a run executes, and few enough registrations that the
# per-translation check stays cheap. Both halves of that trade get worse if
# this gap grows - at 1 KiB the ranges take 28% of the run.
_HOT_RANGE_GAP = 64


def _hot_hook_ranges(addresses: frozenset[int], gap: int) -> tuple[tuple[int, int], ...]:
    ordered = sorted(addresses)
    ranges = [[ordered[0], ordered[0]]]
    for address in ordered[1:]:
        if address - ranges[-1][1] <= gap:
            ranges[-1][1] = address
        else:
            ranges.append([address, address])
    return tuple((low, high) for low, high in ranges)


_HOT_HOOK_RANGES = _hot_hook_ranges(_HOT_ADDRESSES, _HOT_RANGE_GAP)

def attention_body(command: bytes) -> bytes | None:
    """Return the body accepted by the Courier DTE attention detector."""
    if len(command) >= 2 and command[:2] in (b"AT", b"at"):
        return command[2:]
    return None


@dataclass
class IoEvent:
    direction: str
    port: int
    size: int
    value: int
    pc: int


@dataclass
class MmioEvent:
    direction: str
    address: int
    size: int
    value: int
    pc: int


@dataclass
class RunResult:
    status: str
    instructions: int
    registers: dict[str, int]
    milestones: list[str] = field(default_factory=list)
    io_events: list[IoEvent] = field(default_factory=list)
    mmio_events: list[MmioEvent] = field(default_factory=list)
    dsp_queue_writes: list[MmioEvent] = field(default_factory=list)
    dsp_queue_write_counts: dict[str, int] = field(default_factory=dict)
    io_event_count: int = 0
    mmio_event_count: int = 0
    io_summary: dict[str, int] = field(default_factory=dict)
    output_latches: dict[str, int] = field(default_factory=dict)
    # Rising edges of port 0 bit 0x40 on the ROM builds: one per speaker click.
    # Rising edges on port 0 bit 0x40. Not the speaker - see PORT0_STROBE.
    port0_strobes: int = 0
    mmio_summary: dict[str, int] = field(default_factory=dict)
    hot_addresses: list[tuple[int, int]] = field(default_factory=list)
    pc_watch: list[dict[str, Any]] = field(default_factory=list)
    peek: dict[str, str] = field(default_factory=dict)
    rom_link_errors: dict[str, Any] = field(default_factory=dict)
    mem_watch: list[dict[str, Any]] = field(default_factory=list)
    # Every access to the watched I/O ports, with the pc that made it.
    # `io_events` keeps only the first 128, which on any real run is boot
    # traffic, so a port that only moves during a call cannot be seen in it.
    io_watch: list[dict[str, Any]] = field(default_factory=list)
    pc_watch_counts: dict[str, int] = field(default_factory=dict)
    last_addresses: list[int] = field(default_factory=list)
    serial_text: str = ""
    serial_hex: str = ""
    data_rx_bytes: int = 0
    data_tx_bytes: int = 0
    online_mode: bool = False
    serial_truncated: bool = False
    serial_bytes_total: int = 0
    serial_input_remaining: int = 0
    serial_uart: dict[str, Any] | None = None
    dte_input_timing: dict[str, Any] | None = None
    serial_interrupts: int = 0
    timer_interrupts: int = 0
    ticks: int = 0
    serial_trace: list[str] = field(default_factory=list)
    console: dict[str, int | bool] | None = None
    accelerated_delays: int = 0
    error: str | None = None
    dsp_bridge: dict[str, Any] | None = None
    supervisor_call_cells: dict[str, int] = field(default_factory=dict)
    panel: dict[str, Any] | None = None
    nvram: dict[str, Any] | None = None
    flash: dict[str, Any] | None = None
    ring: dict[str, int] | None = None
    timers: dict[str, Any] | None = None
    #: The board this run decided it was on, and what it derived from that.
    timebase: dict[str, Any] | None = None
    interrupt_vectors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["hot_addresses"] = [list(item) for item in self.hot_addresses]
        value["pc_watch"] = list(self.pc_watch)
        value["peek"] = dict(self.peek)
        value["mem_watch"] = list(self.mem_watch)
        value["pc_watch_counts"] = dict(self.pc_watch_counts)
        return value



# The serial callback table, located in the image rather than transcribed.
#
# The supervisor keeps three near vectors side by side - the RX callback, the
# TX callback, and the command-state callback - and both installs them with
# `mov word [addr], imm16` and enters them with `call word ptr [addr]`. So the
# table is three consecutive words that are each an indirect-call target and
# each the destination of many different immediate stores.
#
# That predicate alone leaves three candidates in an XMF (the serial table and
# two neighbouring dispatch tables), which their call counts separate: the
# serial table's base is entered about five times against the others' twelve
# or thirteen. Taking the least-entered candidate picks 02a8 in every XMF
# supervisor - 2.1.1, 2.2.05, 2.3.33 and 3453B alike, where 02a8 is already
# known - and 026a in IDSDL302.ROM, whose table is nowhere near 02a8.
#
# This exists because the traces used to read 02a8 for every image, so a ROM
# whose callbacks were installed and working reported `final callbacks=0000`.
SERIAL_CALLBACK_STORE = re.compile(rb"\xc7\x06(..)(..)", re.S)
SERIAL_CALLBACK_CALL = re.compile(rb"\xff\x16(..)", re.S)
SERIAL_CALLBACK_SEARCH = range(0x100, 0x2000, 2)
SERIAL_CALLBACK_STORES = 10


def serial_callback_table(data: bytes) -> int | None:
    """Return the base of the image's three-word serial callback table."""
    calls: Counter[int] = Counter()
    stores: dict[int, set[int]] = {}
    for match in SERIAL_CALLBACK_CALL.finditer(data):
        calls[int.from_bytes(match.group(1), "little")] += 1
    for match in SERIAL_CALLBACK_STORE.finditer(data):
        target = int.from_bytes(match.group(1), "little")
        stores.setdefault(target, set()).add(
            int.from_bytes(match.group(2), "little")
        )
    slots = (0, 2, 4)
    candidates = [
        base
        for base in SERIAL_CALLBACK_SEARCH
        if all(calls.get(base + slot) for slot in slots)
        and all(len(stores.get(base + slot, ())) >= SERIAL_CALLBACK_STORES
                for slot in slots)
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda base: calls[base])

class CourierMachine:
    """A 1 MiB 80186 execution harness with observable board I/O."""

    def __init__(
        self,
        image: XmfImage,
        *,
        port_values: dict[int, int] | None = None,
        runtime_port_values: dict[int, int] | None = None,
        quad_usart: QuadUsart | None = None,
        quad_board: QuadBoard | None = None,
        quad_c50: QuadC50Endpoint | None = None,
        quad_line_kind: int | None = None,
        quad_terminal: bool = False,
        uart_ports: set[int] | None = None,
        max_io_events: int = 128,
        fast_delays: bool = True,
        track_executed: bool = False,
        with_dsp: bool = False,
        dsp_rx_samples: list[int] | None = None,
        dsp_tx_pcm: str | None = None,
        serial_input: bytes = b"",
        serial_input_on_ring: bool = False,
        terminal_dtr: bool | None = None,
        dte_framing: str | None = None,
        online_dte_baud: int | None = None,
        serial_input_after_connect: list[bytes] | None = None,
        serial_input_after_connect_delay_ms: int = 0,
        serial_input_schedule: list[tuple[int, bytes]] | None = None,
        daa: CourierDaa | None = None,
        ring: RingSource | None = None,
        codec: CodecBringUp | None = None,
        exchange: LineExchange | None = None,
        int1_after_ms: int | None = None,
        sip: SipSession | None = None,
        line: LineLink | None = None,
        nvram: CourierNvram | None = None,
        board_id: int | None | str = "auto",
        dip_closed: frozenset[str] | None = None,
        code_observer: Any = None,
        parameter_sector: bytes | None = None,
        parameter_flash: ParameterFlash | None = None,
        tick_ms: int | None = SUGGESTED_TICK_MS,
        frame_hz: int | None = None,
        frame_codec_samples: int = 0,
        frame_source: str | None = None,
        interrupt_poll_instructions: int | None = None,
        frame_irq_poll_instructions: int = SERVICE_INSTRUCTIONS,
        tick_source: str | None = None,
        console: SerialConsole | None = None,
        force_online: bool = False,
        dsp_batch: int = 256,
        pc_watch: dict[int, str] | None = None,
        peek: dict[int, str] | None = None,
        dsp_trace_range: tuple[int, int] | None = None,
        dsp_peek: dict[int, str] | None = None,
        dsp_write_watch: int | None = None,
        dsp_acquisition_assist: bool = False,
        mem_watch: tuple[int, int] | None = None,
        trace_rom_link_errors: bool = False,
        trace_rom_lapm: bool = False,
        io_watch: tuple[int, ...] = (),
        cpu_engine: str = "interpreter",
    ) -> None:
        if cpu_engine not in ("unicorn", "interpreter"):
            raise ValueError(f"unknown x86 engine {cpu_engine!r}")
        self.cpu_engine = cpu_engine
        self.image = image
        if dte_framing is not None and dte_framing not in DTE_FRAMINGS:
            raise ValueError("Invalid DTE framing")
        self._dte_framing_override = dte_framing
        self.quad_terminal = QuadTerminal() if quad_terminal else None
        if self.quad_terminal is not None:
            self.quad_terminal.validate(image)
        self._select_dte_framing(image.data)
        self.hardware_map = courier_machine_map(image)
        self.nvram = nvram
        self.ring = ring
        self.int1_after_ms = int1_after_ms
        self.int1_delivered = False
        # Measured from the unmask, not from reset: the handler reads the
        # stopwatch the firmware starts just before it unmasks INT1, so this
        # interval is what it calibrates the tick from.
        self._int1_armed_at: int | None = None
        self.parameter_sector = parameter_sector
        self.parameter_flash = parameter_flash
        self._service_resume = False
        self.tick_ms = tick_ms
        # ROM-backed Courier DSP firmware supplies the frame-service edges on
        # XF. A fixed ~2400 Hz source under-services x2's 3200 Hz cadence and
        # exhausts the six receive lanes (x2 Draft 0.33 clause 22 handoff).
        # Keep periodic/fixed overrides for reproducing the old board model.
        if frame_hz is not None and frame_hz <= 0:
            raise ValueError('frame_hz must be positive')
        if not isinstance(frame_codec_samples, int) or frame_codec_samples < 0:
            raise ValueError('frame_codec_samples must be a nonnegative integer')
        self._frame_hz = frame_hz
        self._frame_codec_samples = frame_codec_samples
        self._frame_codec_active = False
        if frame_source not in (None, 'periodic', 'dsp-xf'):
            raise ValueError('frame_source must be periodic or dsp-xf')
        default_xf = with_dsp and isinstance(image, CourierRom)
        self._use_dsp_xf_int0 = (frame_source == 'dsp-xf' if frame_source is not None else
                               os.environ.get('COURIER_ROM_XF_INT0',
                                              '1' if default_xf else '0') == '1')
        if (interrupt_poll_instructions is not None
                and (not isinstance(interrupt_poll_instructions, int) or interrupt_poll_instructions <= 0)):
            raise ValueError('interrupt_poll_instructions must be a positive integer')
        self._interrupt_poll_instructions = (interrupt_poll_instructions
            if interrupt_poll_instructions is not None else
            SERVICE_INSTRUCTIONS if self._use_dsp_xf_int0 and frame_hz is None
            else TIMER_POLL_INSTRUCTIONS)
        if (not isinstance(frame_irq_poll_instructions, int) or frame_irq_poll_instructions <= 0):
            raise ValueError('frame_irq_poll_instructions must be a positive integer')
        self._frame_irq_poll_instructions = frame_irq_poll_instructions
        self._frame_xf_core = None
        self._frame_xf_generation = 0
        self._frame_xf_seen = self._frame_xf_sample = 0
        self._frame_xf_delivered = self._frame_xf_coalesced = 0
        self.frame_instructions = (max(1.0, INSTRUCTIONS_PER_SECOND / frame_hz)
                                   if frame_hz else FRAME_INSTRUCTIONS)
        self._frame_fallback = self.frame_instructions
        if tick_source is not None and tick_source not in TICK_SOURCES:
            choices = ", ".join(TICK_SOURCES)
            raise ValueError(f"invalid tick source {tick_source!r}; choose {choices}")
        self.tick_source = tick_source
        self.ticks = 0
        self._last_tick = 0
        self._tick_owed = False
        from .firmware3453 import profile_for
        self._profile3453 = profile_for(image)
        if board_id == "auto":
            # External 3453 model: codes 7 and 13 have the same capability
            # byte (0x22). This chooses a modeled strap, not a measured PCB ID.
            board_id = 7 if self._profile3453 else DEFAULT_BOARD_ID
        self.panel = CourierPanel(
            board_id=board_id,
            dip_closed=DEFAULT_DIP_CLOSED if dip_closed is None else dip_closed,
        )
        self.port_values = dict(port_values or {})
        self.runtime_port_values = dict(runtime_port_values or {})
        # The Quad NAC's chassis link. Absent for every other image, so an
        # unset value leaves those ports exactly as they were.
        if quad_board is not None and quad_usart is not None and quad_board.usart is not quad_usart:
            raise ValueError("quad_board and quad_usart must share the same device")
        self.quad_board = quad_board
        self.quad_c50 = quad_c50
        if quad_line_kind is not None:
            if (quad_line_kind not in (0, 1, 2)
                    or getattr(image, "quad_role", None) != "modem"):
                raise ValueError("Quad line kind requires a modem image and value 0, 1 or 2")
        self.quad_line_kind = quad_line_kind
        self.quad_usart = quad_board.usart if quad_board is not None else quad_usart
        self._quad_profile = self.quad_usart is not None or getattr(image, "quad_profile", False)
        self.output_latches: dict[int, int] = {}
        self._lane_io: Any = None
        self._lane_out_ports: frozenset[int] = frozenset()
        # The ROM builds' port 0 control latch, and the speaker hanging off
        # bit 0x40 of it. Powers up clear; the firmware read-modify-writes it.
        self.port0_latch = 0
        self.port0_strobes = 0
        self.uart_ports = set(uart_ports or set())
        # Physical 80186 addresses to record register state at. `hot_addresses`
        # is a top-20 profile and cannot answer "was this branch taken, and
        # with what in AX" - the queue drain at 8f521 demonstrably runs and
        # never appears in it. This does, for addresses named up front.
        self.pc_watch = dict(pc_watch or {})
        # Byte cells to report at the end of a run. The board's own ATGLK2
        # reads the same addresses off hardware, so the two can be compared
        # directly instead of inferred from behaviour.
        self.peek = dict(peek or {})
        self.dsp_trace_range = dsp_trace_range
        # An 80186 memory-write window. The ring the mailbox drain reads from
        # is at 0290..02ce, which the dsp_queue_write hook only clips the tail
        # of, and nothing else records who fills it.
        self.mem_watch = mem_watch
        self.trace_rom_link_errors = trace_rom_link_errors or trace_rom_lapm
        self.trace_rom_lapm = trace_rom_lapm
        self._rom_link_errors = None
        self.mem_watch_events: list[dict[str, Any]] = []
        #: I/O ports to log every access to, with the pc.
        self.io_watch = tuple(io_watch)
        self.io_watch_events: list[dict[str, Any]] = []
        self.pc_watch_events: list[dict[str, Any]] = []
        self.pc_watch_counts: Counter[str] = Counter()
        self.max_io_events = max_io_events
        self.fast_delays = fast_delays
        self.io_events: list[IoEvent] = []
        self.mmio_events: list[MmioEvent] = []
        self.dsp_queue_writes: list[MmioEvent] = []
        self.dsp_queue_write_counts: Counter[str] = Counter()
        self.io_counts: Counter[tuple[str, int, int]] = Counter()
        self.mmio_counts: Counter[tuple[str, int, int]] = Counter()
        self.serial = bytearray()
        self.serial_output = None  # Optional caller-owned binary stream; never capped.
        self.serial_bytes_total = 0
        self._serial_tail = bytearray()
        self.serial_truncated = False
        self.data_rx_bytes = 0
        self.data_tx_bytes = 0
        self.online_mode = False
        self.force_online = force_online
        # A DTE does not type ATA into a line that is not ringing. Holding the
        # commands back until the ring detector reads high models the host
        # answering an offered call, which is the only order in which an
        # answering modem ever sees one.
        self._serial_input_on_ring = bool(serial_input_on_ring)
        self._serial_input_pending: deque[int] = deque(
            serial_input if self._serial_input_on_ring else b"")
        self.serial_rx: deque[int] = deque(
            b"" if self._serial_input_on_ring else serial_input)
        # A terminal that types later than boot, command by command: each
        # chunk waits for its instruction count, so a session is repeatable.
        self._serial_input_schedule: deque[tuple[int, bytes]] = deque(
            sorted(serial_input_schedule or []))
        # Data a terminal sends once the call is up. Typed any earlier it
        # would abort the dial, so it waits for the CONNECT line to end.
        # The first goes at once by default, or after an explicit external
        # terminal delay; each later chunk follows a pause
        # longer than the S12 escape guard, so a chunk of "+++" escapes to
        # command mode and the next is a command. (Typing has been idle since
        # the dial, which is the guard ahead of a leading "+++".)
        if serial_input_after_connect_delay_ms < 0:
            raise ValueError('terminal send delay must be non-negative')
        self._serial_input_after_connect_delay = (
            serial_input_after_connect_delay_ms * INSTRUCTIONS_PER_MS)
        self._serial_input_after_connect: list[bytes] = [
            chunk for chunk in serial_input_after_connect or [] if chunk]
        self._alternate_line = bytearray()
        self._rom_command_line = bytearray()
        self.console = console
        self.stop_requested = False
        self._resume_state: dict[str, Any] | None = None
        self.serial_interrupts = 0
        self.timer_interrupts = 0
        self.serial_trace: list[str] = []
        # An optional per-instruction address sink. Diffing the addresses two
        # runs reach is how a command's own handler is separated from the idle
        # loop that dominates any profile.
        self._code_observer = code_observer
        self._completion_dispatch_trace_count = 0
        self._originate_connect_published = False
        self._serial_started = False
        self._serial_irq_requested = False
        self._serial_in_handler = False
        self._serial_irq_mode: str | None = None
        self._serial_tx_pump = False
        # The transmit callback word at 0x02aa, cached. The pump below
        # tests it on every instruction it is armed for, and reading it
        # through the emulator cost a guest memory read per instruction -
        # around a quarter of all of them on a payload run. None means
        # unknown; a guest write to the word puts it back.
        self._serial_tx_callback: int | None = None
        self._serial_empty_probes = 0
        self._serial_cooldown = 0
        self._timer_irq_requested = False
        self._timer_in_handler = False
        self._timer_cooldown = TIMER_IRQ_INSTRUCTION_PERIOD
        self._daa_originate_event_posted = False
        # Both firmwares reach the peripheral timers as memory, because the
        # relocation register maps the control block to 0x0ff00.
        # A ROM enters at the reset vector and dispatches its own software
        # interrupts; an update payload is entered directly at the application.
        supervisor_offset = getattr(image, "supervisor_offset", None)
        if hasattr(image, 'firmware_mode') and self._profile3453 is None:
            raise ValueError('no verified 3453 execution profile for this supervisor')
        self._actual_hot_addresses = ({self._profile3453.address(pc) for pc in _HOT_ADDRESSES}
                                      if self._profile3453 else _HOT_ADDRESSES)
        self._pc_canonical = ({actual: canonical for canonical, actual in self._profile3453.pc.items()}
                              if self._profile3453 else {})
        self.flash_bus = None
        if self._profile3453:
            from .flash_bus3453 import FlashBus3453
            if hasattr(image, 'firmware_mode'):
                flash_data = image.data
            else:
                contents = bytearray(b'\xff' * 0x100000)
                contents[0x40000:0xF8000] = image.data
                flash_data = bytes(contents)
            registers = {}
            if getattr(image, 'power_on', False):
                registers[0xFFA4] = 0x8000
            elif getattr(image, 'firmware_mode', None) == 'bootmodem':
                registers.update({0xFFA2: 0x100A, 0xFFA4: 0x1000})
            manufacturer, device = ((0x20, 0x22EC) if self._profile3453.name.startswith('bc-')
                                    else (0xC2, 0x22D6))
            self.flash_bus = FlashBus3453(flash_data, manufacturer, device, registers)
        self._firmware_mode_switches: list[dict[str, Any]] = []
        self._power_on_loader_active = getattr(image, 'power_on', False)
        self._power_on_state = ({'reset_vector_executed': False,
                                 'normal_crc_valid': None, 'boot_select_normal': None,
                                 'selected_mode': None, 'loader_exit_instruction': None}
                                if self._power_on_loader_active else None)
        self._3453_line_pending = False
        self._3453_parser_started = False
        self.emulate_interrupts = (
            getattr(image, "emulates_interrupts", False)
            or supervisor_offset == 0x1B600
        )
        # A ROM's countdown chain hangs off TICK_VECTOR, and its own boot table
        # masks that source, so nothing the modelled timers produce ever reaches
        # it: the run parks in the delay at 0x8000:0a52 forever and never prints.
        # Supplying the edge is opt-in through --tick-ms, for the same reason the
        # payload stand-in is - it stands in for a board source that is not
        # recovered, so a default run is left exactly as it was.
        self._quad_modem_tick = getattr(image, "quad_role", None) == "modem"
        self._rom_tick = (supervisor_offset is None and self.emulate_interrupts
                          and not self._quad_profile)
        self._dsp_reset_bit = (
            ROM_DSP_RESET_BIT if self._rom_tick else PAYLOAD_DSP_RESET_BIT
        )
        # The ROM reaches the settings EEPROM over port pins rather than
        # through board latch 0, so it needs its own front end onto the same
        # 93C66 model. This holds the data pin the driver at 0x1401 last drove.
        self._dsp_nmi_low = False
        self._eeprom_data_in = False
        self.timers = TimerBlock(
            fast=fast_delays, answers_reads=self.emulate_interrupts,
            on_timebase_change=self._adopt_timebase,
        )
        if os.environ.get("COURIER_NATIVE_PACKED_TIMERS") == "1":
            self.timers.enable_packed_tick()
        elif os.environ.get("COURIER_NATIVE_TIMER_TICK") == "1":
            self.timers.enable_native_tick()
        self.timebase = self.timers.timebase
        if self._frame_hz is not None:
            self.frame_instructions = max(1.0, self.timebase.cpu_clock_hz /
                self.timebase.cycles_per_instruction / self._frame_hz)
            self._frame_fallback = self.frame_instructions
        if self._quad_profile or isinstance(image, XmfImage) or self._profile3453:
            # All XMF supervisors target the 80C186EB, not just 2.3.x.
            # IMASK bit 6 masks INT2; INT3 is bit 7. Using the legacy DMA
            # layout misread main211's enabled board tick as masked, so its
            # stream callbacks and diagnostic timeouts never advanced.
            self.timers.controller = EbInterruptController()
        self._int0_in_service = False
        self._interrupt_stack: list[int] = []
        self._timer_interrupt_pending: int | None = None
        self._external_interrupt_pending: int | None = None
        # A ROM reaches its DTE through the integrated serial unit in the
        # control block rather than the payload's hand-modelled ports.
        self.uart = EbSerial(timed_transmit=True) if supervisor_offset is None else None
        # The ROM's serial engine runs off INT1 while the tick runs off INT3,
        # so the two cannot share one pending slot.
        self._int1_pending: int | None = None
        # INT0 is the board's frame edge. The live board vectors it at
        # 8f43:0000, the head of the service that reads the coprocessor ports
        # at 0x58..0x5e and then drives the countdown callback at [0x31f] -
        # the chain that eventually posts the startup banner's event. Nothing
        # on the CPU side produces that edge, so a ROM run has to stand in for
        # it the way it already stands in for the tick.
        self._int0_pending: int | None = None
        self._last_frame = 0
        self._rx_started_at = 0
        self._rx_edge_at = 0
        self._rom_rx_bit = 0
        #: The terminal's wire. Sampled by address, never by PC.
        self.dte_line = DteTransmitLine(DTE_BIT_INSTRUCTIONS)
        if online_dte_baud is not None and not 1 <= online_dte_baud <= 115_200:
            raise ValueError('online DTE baud must be 1..115200')
        self.online_dte_baud = online_dte_baud
        self._dte_input_timing = DteInputTiming()
        self._rom_dte_opened = False
        self._online_attention_armed = False
        self._previous_address: int | None = None
        # The C52 comes out of board reset held, the same as the part does.
        self._dsp_in_reset = True
        # The service's own clocks, counted down by the instructions elapsed
        # rather than tested against a multiple: the instruction count now
        # advances a basic block at a time and steps over any given multiple.
        self._next_service = SERVICE_INSTRUCTIONS
        self._last_service = 0
        self._console_owed = 0
        self._timer_poll_owed = self._interrupt_poll_instructions
        # The per-address execution histogram behind `hot_addresses`. It is
        # a diagnostic, and counting it costs a dict update on every emulated
        # instruction, so it is off unless asked for.
        self.track_executed = track_executed
        self.executed: Counter[int] = Counter()
        self.last_addresses: deque[int] = deque(maxlen=64)
        self.instructions = 0
        self.interrupt: int | None = None
        #: A trap the CPU took itself - invalid opcode, escape opcode - as
        #: against an `int n` the firmware executed.
        self.cpu_fault: int | None = None
        self.cpu_faults: Counter[int] = Counter()
        self.accelerated_delays = 0
        self.milestones: list[str] = []
        if with_dsp and not hasattr(image, "dsp_program_segments"):
            raise ValueError(
                "the DSP bridge needs an image that carries a C52 payload"
            )
        self.dsp_bridge = (
            CourierDspBridge(
                image,
                rx_samples=dsp_rx_samples,
                daa=daa,
                sip=sip,
                line=line,
                codec=codec,
                ring=ring,
                exchange=exchange,
                batch=dsp_batch,
                dsp_trace_range=dsp_trace_range,
                dsp_peek=dsp_peek,
                dsp_write_watch=dsp_write_watch,
                trace_rom_link_errors=trace_rom_link_errors,
                rx_acquisition_assist=dsp_acquisition_assist,
                # Option switch 5. On a leased pair this is what makes one
                # end the answerer, so the line model reads it from the same
                # strap the firmware does.
                auto_answer="no-auto-answer" not in self.panel.dip_closed,
            )
            if with_dsp
            else None
        )
        self.dsp_tx_pcm = dsp_tx_pcm
        # The physical span of a ROM's DSP reset and download routines, from
        # the call site that names both rather than from a constant. Inside it,
        # timer 2's max-count bit is a handshake timeout rather than a delay's
        # completion, so the model must not grant it - see the read hook.
        download = getattr(image, "dsp_download", None)
        self._rom_transfer_span = (
            (
                image.base + min(download.reset, download.downloader),
                image.base + max(download.reset, download.downloader)
                + ROM_DOWNLOADER_SPAN,
            )
            if download is not None
            else None
        )
        if self._profile3453 and self.emulate_interrupts:
            self._rom_transfer_span = (
                self._profile3453.address(0x66638) - 0x100,
                self._profile3453.address(0x667B0) + 0x180,
            )
        # Every address constant below belongs to the update payload's map.
        # A full board ROM loads at its own base and runs a different
        # supervisor, so those constants land on unrelated code: left enabled
        # they fabricate serial bytes and milestones, and the callback
        # stand-in overwrites the ROM's own copied low-memory table.
        self._payload_hooks = supervisor_offset is not None
        self._milestone_addresses = {} if not self._payload_hooks else {
            0x5B9F0: "supervisor-entry",
            0x69D05: "dsp-transfer",
            0x7E133: "startup-crc",
            0x65512: "main-loop",
        }
        # Located in this image, not assumed: an image whose table is
        # elsewhere used to report its callbacks as zero.
        self._serial_callbacks = (
            self._profile3453.ram.get(0x2A8, 0x2A8) if self._profile3453
            else serial_callback_table(getattr(image, "data", b"")) or 0x02A8
        )
        self._rom_serial = (
            locate_rom_serial(image.data, self._serial_callbacks)
            if self.uart is not None else None
        )
        self.terminal_dtr = (bool(console.control & 1)
                             if isinstance(console, SignalConsole) else terminal_dtr)
        if isinstance(console, SignalConsole) and self.uart is not None:
            self.uart.terminal_rts = bool(console.control & 2)
            self.uart.clear_to_send = self.uart.terminal_rts
        self._terminal_connected = (bool(serial_input or serial_input_after_connect
                                         or serial_input_schedule)
                                    or console is not None)
        self._alternate_supervisor = supervisor_offset == 0x1B600
        self._supervisor_23 = supervisor_offset == 0x17BB0 or self._profile3453 is not None
        # main2205 keeps the same supervisor ABI but relocates several
        # dispatcher routines.  These are the corresponding entry points
        # recovered from its own call-table and transfer code.
        if supervisor_offset == 0x1B600:
            self._milestone_addresses.update({
                0x5BA10: "supervisor-entry",
                0x69FBA: "dsp-transfer",
                0x69FD8: "dsp-transfer",
                0x656A5: "main-loop",
                0x656AD: "main-loop",
            })
        elif supervisor_offset == 0x17BB0:
            self._milestone_addresses.update({
                0x61CE2: "main-loop",
                0x61D0C: "main-loop",
            })
        if self._profile3453:
            self._milestone_addresses = {
                self._profile3453.address(pc): 'main-loop'
                for pc in (0x61CE2, 0x61D0C)
            }

    def _dte_asserted(self) -> bool:
        """Whether the harness's terminal has raised its handshake yet.

        The ROM will not take a character until its callback chain has seen
        this line unasserted and then asserted, so a terminal that is already
        present at reset is one the chain never notices. The wait is measured
        from reset rather than recovered from the board.
        """
        return (
            self.instructions >= DTE_READY_INSTRUCTIONS
            and (bool(self.serial_rx) or self.uart is not None and self.uart.received > 0)
        )

    def _int0_vector_installed(self, uc: Any) -> bool:
        """Whether the firmware has put a handler behind the frame edge.

        Delivering INT0 before the firmware has vectored it would enter
        whatever the boot table left at type 0x0c, so the stand-in waits for
        the firmware to claim it.
        """
        if not (self._rom_tick or self._supervisor_23):
            return False
        if self._supervisor_23 and not self.timers.controller.enabled("int0"):
            return False
        vector = bytes(uc.mem_read(INT0_VECTOR * 4, 4))
        return any(vector)

    def _select_dte_framing(self, image_data: bytes) -> None:
        override = self._dte_framing_override
        if self.quad_terminal is not None:
            # Only the validated QF byte adapter substitutes for pin autobaud.
            # Preserve historical parity unless the caller requests a format.
            address = self.quad_terminal.FRAMING_ADDRESS
            override = override or "stored"
        else:
            address = locate_dte_framing(image_data)
        if address is None and override not in (None, "stored"):
            raise ValueError("Cannot identify this firmware's active DTE framing; use stored framing")
        self._dte_framing_address = address
        self.dte_framing = override or (DEFAULT_DTE_FRAMING if address is not None else "stored")
        self._dte_attention_seen = False

    def _accept_dte_attention(self, uc: Any) -> None:
        """Complete format discovery at the byte-oriented attention adapter.

        The adapter already hands the AT body to firmware instead of modeling
        raw-pin autobaud. Publish the terminal's format at that same boundary,
        after boot/profile loading, without changing factory defaults or using
        another board's EEPROM. Stored framing never writes the setting.
        """
        if self._dte_framing_address is None:
            return
        if self.dte_framing != "stored":
            uc.mem_write(self._dte_framing_address, bytes((DTE_FRAMINGS.index(self.dte_framing),)))
        self._dte_attention_seen = True

    def _dte_data_mask(self, fallback: int) -> int:
        if self._dte_attention_seen and self._dte_framing_address is not None:
            framing = bytes(self.uc.mem_read(self._dte_framing_address, 1))[0]
            return 0x7F if framing & 7 else 0xFF
        return fallback

    def _serial_transmit_quiet_until(self, instructions: int) -> int | None:
        """Only an online ROM UART can elide work between TX event deadlines."""
        if (self.console is not None or self._rom_serial is None
                or not self._rom_dte_opened or not self.online_mode or self.uart is None):
            return None
        return self.uart.transmit_quiet_until(instructions)

    def _serial_receive_quiet_until(self, instructions: int) -> int | None:
        """Next event requiring service while an online byte is on the wire.

        Keep unmasked start edges, UART requests, byte completion and command/
        autobaud cooperative. A masked INT1 edge stays latched, not discarded.
        Data-bit edges require no service: the FF5A read hook synchronizes to
        the access instruction and computes DteTransmitLine.level directly.
        Do not use this deadline with a cached receive-pin implementation.
        """
        uart = self.uart
        line = self.dte_line
        if (self.console is not None or self._rom_serial is None
                or not self._rom_dte_opened or not self.online_mode
                or not self.serial_rx or uart is None or not uart.holding
                or uart.pending or not line.busy
                or (line._edge and self.timers.controller.enabled("int1"))):
            return None
        bit = line.bit_index(instructions)
        if not 0 <= bit < line.FRAME_BITS:
            return None
        deadline = line.started + line.FRAME_BITS * line.bit_instructions
        if uart.transmit_busy:
            transmit_until = self._serial_transmit_quiet_until(instructions)
            if transmit_until is None:
                return None
            deadline = min(deadline, transmit_until)
        return deadline

    def _capture_serial(self, value: int) -> None:
        value &= 0xFF
        self.serial_bytes_total = getattr(self, 'serial_bytes_total', 0) + 1
        sink = getattr(self, 'serial_output', None)
        if sink is not None:
            sink.write(bytes((value,)))
        # Protocol state must keep advancing after the diagnostic report fills.
        if not hasattr(self, '_serial_tail'):
            self._serial_tail = bytearray(self.serial[-12:])
        self._serial_tail.append(value)
        del self._serial_tail[:-12]
        if len(self.serial) < MAX_SERIAL_BYTES:
            self.serial.append(value)
        else:
            self.serial_truncated = True
        # CONNECT is the DTE boundary: subsequent bytes are payload, not AT
        # commands. The firmware still owns the transition unless forced.
        #
        # Compare the seven data bits. With an erased settings EEPROM the
        # firmware falls back to 7E1, so the result code arrives as
        # `c3 cf 4e 4e c5 c3 d4` - CONNECT with an even-parity bit in the
        # eighth - and matching raw bytes missed it on every character whose
        # parity happened to be odd. The run stayed in command mode for ever
        # after its own CONNECT. An 8N1 profile (the 403's own EEPROM) has
        # bit 7 clear in every result code, so the mask costs it nothing.
        #
        # Only the result code counts: CONNECT, in capitals, at the start of a
        # line. ATI6 prints "No Connection", which a case-blind search took for
        # one, and the console then passed the parity bit through on
        # everything after it.
        recent = bytes(byte & 0x7F for byte in self._serial_tail[-8:])
        if (not self.online_mode and recent[1:] == b"CONNECT"
                and recent[:1] in (b"\r", b"\n")):
            self.online_mode = True
            self.serial_trace.append("entered-data-mode")
            observer = getattr(self, '_rom_link_errors', None)
            if observer is not None:
                observer.arm_bank_trace()
        # And NO CARRIER is the way back: the firmware has dropped the call and
        # its command parser owns the port again. The whole line, CR included,
        # so payload that merely mentions it does not end the session early.
        tail = bytes(byte & 0x7F for byte in self._serial_tail[-12:])
        if self.online_mode and tail == b"\nNO CARRIER\r":
            self.online_mode = False
            self.serial_trace.append("left-data-mode")
        if (self.online_mode and self._serial_input_after_connect
                and value & 0x7F == 0x0A):
            guard = AFTER_CONNECT_GUARD_MS * INSTRUCTIONS_PER_MS
            self._serial_input_schedule = deque(sorted([
                *self._serial_input_schedule,
                *((self.instructions + self._serial_input_after_connect_delay + guard * index, chunk)
                  for index, chunk in enumerate(self._serial_input_after_connect))]))
            self._serial_input_after_connect.clear()
            self.serial_trace.append("connect: scheduled held data")
        if self.console is not None:
            self.console.write(value & self._dte_data_mask(0xFF if self.online_mode else 0x7F))

    def _terminal_bit_period(self) -> int:
        """Pace online bytes no faster than either the external DTE or the EB UART."""
        uart = self.uart
        if (self.online_dte_baud and self.online_mode and uart is not None
                and uart.baud_compare & 0x8000 and uart.control & 7 == 1):
            return math.ceil(max(INSTRUCTIONS_PER_SECOND / self.online_dte_baud,
                                 uart.async_bit_cycles / self.timers.timebase.cycles_per_instruction))
        return DTE_BIT_INSTRUCTIONS

    def _dte_transmit_permitted(self) -> bool:
        """Let an in-flight character finish; CTS gates the next start bit.

        The measured ROM board's CS output is latch 0x14 bit 1, active low
        (see panel.py). The integrated UART's CTS input is the opposite
        direction: it is driven by our RTS, not the modem's permission for
        the host to send. Looking only at receive_available protects the
        UART holding register, not the firmware's data buffer during retrain.
        """
        if (not self.online_mode or self._rom_serial is None
                or self.dte_line.busy):
            return True
        return not (self.output_latches.get(0x14, 0) & 0x02)

    def _retime_frame_cadence(self, instructions: int, period: float) -> None:
        """Change frequency without restarting the phase or rounding each tick.

        This is a periodic frame clock, not a replay queue of DSP XF pulses.
        Outstanding requests retain the existing one-pending/coalescing policy.
        """
        if period != self.frame_instructions:
            phase = (instructions - self._last_frame) / self.frame_instructions
            self._last_frame = instructions - phase * period
            self.frame_instructions = period

    def _adaptive_frame_cadence(self) -> bool:
        bridge = self.dsp_bridge
        return bool(getattr(self, '_frame_codec_samples', 0) and self._frame_hz is None
                    and not self._use_dsp_xf_int0 and self._rom_tick and bridge
                    and getattr(bridge, 'boot_rom_enabled', False))

    def _refresh_frame_cadence(self, instructions: int) -> None:
        if not self._adaptive_frame_cadence():
            return
        bridge = self.dsp_bridge
        core = bridge.core
        period = self._frame_fallback
        self._frame_codec_active = False
        if core is not None:
            codec = core.codec_state()
            if (codec['rate_programmed'] and codec['free_run']
                    and codec['line_frame_irq'] >= 0 and codec['frame_period'] > 0
                    and bridge.dsp_cycles_per_x86 > 0):
                period = max(1.0, self._frame_codec_samples * codec['frame_period']
                             / bridge.dsp_cycles_per_x86)
                self._frame_codec_active = True
        self._retime_frame_cadence(instructions, period)

    def _xf_frame_source(self) -> bool:
        bridge = self.dsp_bridge
        return bool(self._use_dsp_xf_int0 and self._frame_hz is None and self._rom_tick
                    and bridge and getattr(bridge, 'boot_rom_enabled', False))

    def _frame_irq_due(self, instructions: int, frame_snapshot=None) -> bool:
        bridge = self.dsp_bridge
        core = bridge.core if bridge else None
        if self._xf_frame_source() and core is not None and hasattr(core, 'xf_falling_edges'):
            if frame_snapshot is not None and frame_snapshot[0] is core:
                count, generation = frame_snapshot[1], frame_snapshot[2]
                if getattr(self, "_verify_lane_xf_snapshot", False):
                    if core.xf_frame_state() != (count, generation):
                        raise AssertionError("DSP frame snapshot changed before IRQ poll")
                    self._verified_lane_xf_checks += 1
            elif hasattr(core, 'xf_frame_state'):
                count, generation = core.xf_frame_state()
            else:
                count = core.xf_falling_edges()
                generation = core.reset_generation() if hasattr(core, 'reset_generation') else 0
            if (self._frame_xf_core is not core or count < self._frame_xf_seen
                    or generation != getattr(self, '_frame_xf_generation', 0)):
                self._frame_xf_core, self._frame_xf_seen = core, 0
            self._frame_xf_generation = generation
            self._frame_xf_sample = count
            return count > self._frame_xf_seen
        self._frame_xf_core = None
        self._refresh_frame_cadence(instructions)
        return instructions - self._last_frame >= self.frame_instructions

    def _consume_frame_irq(self, instructions: int) -> None:
        if self._frame_xf_core is not None:
            # The controller retains one request, not a queue of old edges.
            self._frame_xf_coalesced += max(0, self._frame_xf_sample - self._frame_xf_seen - 1)
            self._frame_xf_seen = self._frame_xf_sample
            self._frame_xf_delivered += 1
            self._last_frame = instructions
        else:
            self._last_frame += self.frame_instructions
            if instructions - self._last_frame >= self.frame_instructions:
                self._last_frame = instructions - self.frame_instructions

    def _track_external_interrupt(self, vector: int) -> None:
        """All sources of a controller IRQ share its EOI/in-service state."""
        if self._rom_link_errors is not None:
            self._rom_link_errors.record_irq(6, vector)
        self._interrupt_stack.append(vector)
        if vector == INT0_VECTOR:
            self._int0_in_service = True

    def _complete_external_interrupt(self, value: int) -> None:
        if not self._interrupt_stack:
            return
        if value & 0x8000:
            completed = self._interrupt_stack.pop()
        else:
            completed = value & 0x1f
            if completed in self._interrupt_stack:
                self._interrupt_stack.remove(completed)
        if self._rom_link_errors is not None:
            self._rom_link_errors.record_irq(7, completed, value)
        if completed == INT0_VECTOR:
            self._int0_in_service = False

    @property
    def _dtr_asserted(self) -> bool:
        """Externally driven DTR pin; None follows ordinary terminal presence."""
        return self._terminal_attached if self.terminal_dtr is None else self.terminal_dtr

    @property
    def _terminal_attached(self) -> bool:
        """Whether the firmware should come up expecting terminal input.

        The board's UART callbacks are installed once, as the supervisor
        reaches its main loop. Queued input is known by then; a console's
        first byte may still be minutes away, so an attached console counts
        as input in its own right. Draining a command queue does not detach
        that terminal or lower DTR while its result is being generated.
        """
        self._terminal_connected |= bool(self.serial_rx) or self.console is not None
        return self._terminal_connected

    def _clocked_3453_runtime(self) -> bool:
        """Preserve service time during calls and on-hook runtime recovery."""
        board = getattr(self.dsp_bridge, "board3453", None)
        daa = getattr(self.dsp_bridge, "daa", None)
        return bool(self._profile3453 and self.tick_source == "dsp"
                    and board is not None and board.finished
                    and daa is not None
                    and (daa.off_hook or self._serial_started))

    def _needs_code_hook(self) -> bool:
        """Whether anything in this run reads per-instruction state.

        The hook that maintains it costs a Python call on every emulated
        instruction, which is most of a run's time, so it is registered only
        when something will read what it records:

        `executed` and `pc_watch` are diagnostics, off unless asked for.
        `last_addresses` is the window the keystroke-spin test looks at, and
        that test is only reached with a byte waiting for the DTE. And
        `_previous_address` is read by the payload harness's ISR-exit blocks,
        which need the instruction that ran immediately before - the serial
        one while input is being delivered, the timer one only when the DSP
        paces the tick.  A complete ROM uses its modelled EB UART and interrupt
        controller instead; neither of those paths reads `_previous_address`.
        Keeping the hook merely because a ROM has queued AT input or a
        DSP-paced line costs one Python callback per guest instruction for no
        observable effect.
        """
        return bool(
            self.pc_watch
            or self._code_observer is not None
            or self.track_executed
            or (
                self._payload_hooks
                and (bool(self.serial_rx) or self.console is not None or self.tick_source == "dsp")
            )
        )

    def request_stop(self) -> None:
        """Ask the run to finish at the next instruction boundary."""
        self.stop_requested = True

    def _key_wait_tests(self) -> frozenset[int]:
        """Physical addresses of the firmware's keystroke-flag tests."""
        addresses = []
        pattern = KEY_WAIT_TEST
        if self._profile3453:
            flags = self._profile3453.ram.get(0x1D26, 0x1D26)
            pattern = b'\xf6\x06' + flags.to_bytes(2, 'little') + b'\x20'
        index = self.image.data.find(pattern)
        while index >= 0:
            addresses.append(self.image.load_base + index)
            index = self.image.data.find(pattern, index + 1)
        return frozenset(addresses)

    def _trace_serial(self, event: str) -> None:
        if len(self.serial_trace) < MAX_SERIAL_TRACE_EVENTS:
            self.serial_trace.append(event)

    def _peek_values(self) -> dict[str, str]:
        """Read the watched byte cells out of the machine's memory.

        The board's own ATGLK2 reads the same addresses off hardware, so a
        run and the hardware can be compared cell by cell rather than
        inferred from behaviour.
        """
        values: dict[str, str] = {}
        for address, name in self.peek.items():
            try:
                values[name] = f"{bytes(self.uc.mem_read(address, 1))[0]:02x}"
            except Exception:
                values[name] = "??"
        return values

    def snapshot(self) -> dict[str, Any]:
        """CPU state at a yield, for handing this machine's turn back later.

        Memory is deliberately not included: in the chassis harness the channel
        memory is the shared surface and its owner moves it between machines.
        """
        if self.cpu_engine == "interpreter":
            from . import x86_interpreter as _x86
        else:
            from unicorn import x86_const as _x86
        registers = {name: self.uc.reg_read(getattr(_x86, f"UC_X86_REG_{name}"))
                     for name in _RESUME_REGISTER_NAMES}
        return {"registers": registers, "instructions": self.instructions,
                "pc": self.uc.reg_read(_x86.UC_X86_REG_CS) * 16
                      + self.uc.reg_read(_x86.UC_X86_REG_IP)}

    def resume_from(self, state: dict[str, Any]) -> None:
        """Continue from a snapshot on the next run() instead of from reset."""
        self._resume_state = state

    def _adopt_timebase(self, timebase: Timebase) -> None:
        """Re-pin every rate derived from the CPU clock to the board the
        firmware has just identified itself as.

        Only the absolute rates move. The timer block's own ratio is
        crystal-free (see `timebase.Timebase.ticks_per_instruction`), so its
        counting is unaffected - which is why this went unnoticed while the
        20.16 MHz board was being run on main211's 25.8048 MHz figure.
        """
        self.timebase = timebase
        self._frame_fallback = (max(1.0, timebase.cpu_clock_hz /
            timebase.cycles_per_instruction / self._frame_hz) if self._frame_hz is not None
            else timebase.instructions_per_second // FRAME_HZ)
        if self.dsp_bridge is not None:
            self.dsp_bridge.set_timebase(timebase)
        if self._adaptive_frame_cadence():
            self._refresh_frame_cadence(self.instructions)
        elif self._frame_hz is not None:
            self._retime_frame_cadence(self.instructions, self._frame_fallback)
        else:
            self.frame_instructions = self._frame_fallback

    def run(self, instruction_limit: int = 250_000) -> RunResult:
        if self.cpu_engine == "interpreter":
            from . import x86_interpreter as _backend

            UC_ARCH_X86 = _backend.UC_ARCH_X86
            UC_HOOK_BLOCK = _backend.UC_HOOK_BLOCK
            UC_HOOK_CODE = _backend.UC_HOOK_CODE
            UC_HOOK_INSN = _backend.UC_HOOK_INSN
            UC_HOOK_INTR = _backend.UC_HOOK_INTR
            UC_HOOK_MEM_READ = _backend.UC_HOOK_MEM_READ
            UC_HOOK_MEM_WRITE = _backend.UC_HOOK_MEM_WRITE
            UC_MODE_16 = _backend.UC_MODE_16
            UcError = _backend.UcError
            Uc = lambda arch, mode: _backend.Uc(arch, mode, profile="186eb")
            UC_X86_INS_IN = _backend.UC_X86_INS_IN
            UC_X86_INS_OUT = _backend.UC_X86_INS_OUT
            UC_X86_REG_AX = _backend.UC_X86_REG_AX
            UC_X86_REG_BP = _backend.UC_X86_REG_BP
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
            self._x86_const = _backend
        else:
            self._x86_const = None
        try:
            if self.cpu_engine == "interpreter":
                raise ImportError
            from unicorn import (
                UC_ARCH_X86,
                UC_HOOK_BLOCK,
                UC_HOOK_CODE,
                UC_HOOK_INSN,
                UC_HOOK_INTR,
                UC_HOOK_MEM_READ,
                UC_HOOK_MEM_WRITE,
                UC_MODE_16,
                Uc,
                UcError,
            )
            from unicorn.x86_const import (
                UC_X86_INS_IN,
                UC_X86_INS_OUT,
                UC_X86_REG_AX,
                UC_X86_REG_BP,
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
        except ImportError as exc:
            if self.cpu_engine == "interpreter":
                exc = None
            else:
                raise RuntimeError(
                    "execution needs Unicorn: install with `python -m pip install '.[execute]'`"
                ) from exc
        if self.cpu_engine == "unicorn":
            from unicorn import x86_const as _native_x86
            self._x86_const = _native_x86

        uc = Uc(UC_ARCH_X86, UC_MODE_16)
        # Diagnostics that need to read emulated RAM (a console script sampling
        # a firmware variable, for example) have no other handle on the engine.
        self.uc = uc
        uc.mem_map(0, self.hardware_map.address_space_size)
        memory = (self.image.memory_image() if hasattr(self.image, 'memory_image')
                  else self.image.data)
        uc.mem_write(self.image.load_base, memory)
        for address, payload in getattr(self.image, "initial_memory", ()):
            uc.mem_write(address, payload)
        if self.quad_board is not None:
            self.quad_board.attach(uc)
        if self.parameter_sector is not None:
            # The parameter flash is a separate device from the XMF payload;
            # 0x7e07c searches four sectors from 0xf8000 upward.
            uc.mem_write(SECTOR_BASE, self.parameter_sector[:SECTOR_SIZE])
        if self.parameter_flash is not None:
            # A whole part rather than one sector, so the firmware's own
            # writer can rotate between them. Its erased state is 0xff, which
            # is also what its blank check at 0x7e0e3 looks for.
            uc.mem_write(SECTOR_BASE, bytes(self.parameter_flash.data))

        uc.reg_write(UC_X86_REG_CS, self.image.entry_segment)
        uc.reg_write(UC_X86_REG_IP, self.image.entry_offset)
        uc.reg_write(UC_X86_REG_DS, 0)
        uc.reg_write(UC_X86_REG_ES, 0)
        uc.reg_write(UC_X86_REG_SS, 0)
        uc.reg_write(UC_X86_REG_SP, 0xFFFE)

        def ram(address: int) -> int:
            return (self._profile3453.ram.get(address, address)
                    if self._profile3453 else address)

        def update_flash_mapping(address, size, value):
            if self.flash_bus is not None and self.flash_bus.write_register(address, size, value):
                for start, payload in self.flash_bus.array_views():
                    uc.mem_write(start, payload)

        def on_flash_read(_uc, _access, address, size, _value, _data):
            payload = self.flash_bus.read(address, size)
            if payload is not None and bytes(_uc.mem_read(address, size)) != payload:
                _uc.mem_write(address, payload)

        def on_flash_write(_uc, _access, address, size, value, _data):
            self.flash_bus.write(address, size, value)

        if self.flash_bus is not None:
            for start, payload in self.flash_bus.array_views():
                uc.mem_write(start, payload)
            uc.hook_add(UC_HOOK_MEM_READ, on_flash_read, None, 0x10000, 0xFFFFF)
            uc.hook_add(UC_HOOK_MEM_WRITE, on_flash_write, None, 0x10000, 0xFFFFF)

        def current_pc() -> int:
            return ((uc.reg_read(UC_X86_REG_CS) << 4) + uc.reg_read(UC_X86_REG_IP)) & 0xFFFFF

        def reverse_byte(value: int) -> int:
            value = ((value & 0x55) << 1) | ((value >> 1) & 0x55)
            value = ((value & 0x33) << 2) | ((value >> 2) & 0x33)
            return ((value << 4) | (value >> 4)) & 0xFF

        def serial_wire_value(value: int) -> int:
            # Some Courier board revisions wire the UART data bus backwards.
            # The firmware records that variant in bit zero at 0000:067e and
            # reverses every byte in its ISR. The 2.x ISR instead gates both
            # reversal loops on 06A2 bit zero and skips the second for kind 7.
            # Model the wire, exposing ordinary terminal byte order to callers.
            if self._supervisor_23:
                reversed_bus = _uart_bus_reversed_23(
                    bytes(uc.mem_read(ram(0x6A2), 1))[0],
                    bytes(uc.mem_read(ram(0x965), 1))[0])
            else:
                reversed_bus = bool(bytes(uc.mem_read(0x67E, 1))[0] & 1)
            return reverse_byte(value) if reversed_bus else value

        def inject_serial_interrupt() -> bool:
            vector = bytes(uc.mem_read(0x0E * 4, 4))
            offset = int.from_bytes(vector[:2], "little")
            segment = int.from_bytes(vector[2:], "little")
            if not (offset or segment):
                return False
            flags = uc.reg_read(UC_X86_REG_FLAGS)
            if not flags & 0x0200:
                return False
            ss = uc.reg_read(UC_X86_REG_SS)
            sp = uc.reg_read(UC_X86_REG_SP)
            return_cs = uc.reg_read(UC_X86_REG_CS)
            return_ip = uc.reg_read(UC_X86_REG_IP)

            def push(value: int) -> None:
                nonlocal sp
                sp = (sp - 2) & 0xFFFF
                address = ((ss << 4) + sp) & 0xFFFFF
                uc.mem_write(address, (value & 0xFFFF).to_bytes(2, "little"))

            # 80186 interrupt entry pushes FLAGS, CS, then IP; IRET pops the
            # inverse order. The interrupt controller's EOI remains handled by
            # the firmware at ff02.
            push(flags)
            push(return_cs)
            push(return_ip)
            uc.reg_write(UC_X86_REG_SP, sp)
            uc.reg_write(UC_X86_REG_FLAGS, flags & ~0x0300)
            uc.reg_write(UC_X86_REG_CS, segment)
            uc.reg_write(UC_X86_REG_IP, offset)
            # This ISR EOIs INT2 just like a controller-delivered request.
            # Otherwise its EOI pops an interrupted INT0 and admits a second
            # data ISR while the original CPU bit framer is still running.
            self._track_external_interrupt(0x0E)
            self._serial_irq_mode = "rx" if self.serial_rx else "tx"
            self._serial_in_handler = True
            self._serial_irq_requested = False
            self.serial_interrupts += 1
            self.serial_trace.append(
                f"inject {self._serial_irq_mode} {segment:04x}:{offset:04x} "
                f"return={return_cs:04x}:{return_ip:04x}"
            )
            return True

        def inject_timer_interrupt() -> bool:
            if self._int0_in_service:
                return False
            vector = bytes(uc.mem_read(0x0C * 4, 4))
            offset = int.from_bytes(vector[:2], "little")
            segment = int.from_bytes(vector[2:], "little")
            if not (offset or segment):
                return False
            flags = uc.reg_read(UC_X86_REG_FLAGS)
            if not flags & 0x0200:
                return False
            ss = uc.reg_read(UC_X86_REG_SS)
            sp = uc.reg_read(UC_X86_REG_SP)
            return_cs = uc.reg_read(UC_X86_REG_CS)
            return_ip = uc.reg_read(UC_X86_REG_IP)

            # Match 80186 hardware interrupt entry: FLAGS, CS, then IP.
            for value in (flags, return_cs, return_ip):
                sp = (sp - 2) & 0xFFFF
                stack_address = ((ss << 4) + sp) & 0xFFFFF
                uc.mem_write(stack_address, (value & 0xFFFF).to_bytes(2, "little"))
            uc.reg_write(UC_X86_REG_SP, sp)
            uc.reg_write(UC_X86_REG_FLAGS, flags & ~0x0300)
            uc.reg_write(UC_X86_REG_CS, segment)
            uc.reg_write(UC_X86_REG_IP, offset)
            self._track_external_interrupt(INT0_VECTOR)
            self._timer_irq_requested = False
            self._timer_in_handler = True
            self.timer_interrupts += 1
            return True

        def command_line_pending(_uc: Any) -> bool:
            """Whether the supervisor is still working through a command line.

            The command state machine publishes its state as the callback
            pointer at 0x02ac: a8d9 accepts a line a character at a time, and
            the terminator advances it to a910, which parses the line and
            emits the result. a910 accepts no new line - the firmware's own
            type-ahead flag at 0x1cf2 is what carries one across, and that is
            set by the DTE front-end this harness stands in for.

            Delivering the next line's bytes into that window is what loses
            them: the end-of-command path at a8b1 resets the state, so the
            line is assembled into a buffer nothing goes on to parse. Holding
            them until the state is ready again is what a terminal does, and
            it is the same path the first line of a session already takes.
            """
            if self.online_mode:
                # A dial/leased-line command remains pending until hangup,
                # but the selected online RX callback owns DTE data now.
                return False
            if self._profile3453:
                return self._3453_line_pending
            return int.from_bytes(_uc.mem_read(0x2AC, 2), "little") == 0xA910

        def serial_frontend_missing(_uc: Any) -> bool:
            """Whether a required UART callback has a board-less default.

            RX's null or empty callback, and the legacy ISR's null
            acknowledge callback, indicate incomplete board initialization.
            Other installed callbacks are firmware-owned states and must
            not be overwritten by the stand-in.
            """
            if not self._terminal_attached:
                return False
            callback = int.from_bytes(_uc.mem_read(ram(0x2A8), 2), "little")
            # Capturing the CONNECT UART write precedes its wire completion
            # and the guest's subsequent data-callback selection. Do not let
            # the held DTE payload hit its still-selected abort-on-key callback.
            # Wait for the original driver; never replace its chosen callback.
            # The 2.1.1 UART ISR first calls the separate acknowledge
            # vector at [02AE] (5B5E:1FD1), before consulting [02A8].
            # ATZ can leave RX/TX installed while clearing this vector;
            # injecting then enters the guest's fatal 5B5E:0000 handler
            # (return address 1FD5). Treat that as a torn-down front end
            # until the original main loop reinstalls the board callback.
            legacy_ack_missing = (
                self._payload_hooks and not self._alternate_supervisor
                and not self._supervisor_23 and not self._profile3453
                and bytes(_uc.mem_read(0x2AE, 2)) == b"\x00\x00"
            )
            return callback in (0x0000, 0x1FCE) or legacy_ack_missing or bool(
                self.online_mode and self._profile3453
                and callback == self._profile3453.abort_rx_callback)

        def echo_command_byte(_uc: Any, value: int) -> None:
            """Echo a typed character, as the modem does in command mode.

            The echo setting lives at [0x092d]: `ATE1` sets it, `ATE0`
            clears it, and closing the `no-echo` option switch leaves it
            clear at 0x63e93, which is the switch position that suppresses
            offline command echo on the board. The echo itself belongs to
            the DTE front-end this harness stands in for, so it is emitted
            here, from the firmware's own setting.

            Only a session with a terminal on the other end has anywhere to
            echo to. Queued `--at` input is not typed by anyone, and echoing
            it would put the commands into the captured transcript of runs
            that never had a terminal.
            """
            if self.console is None or self.online_mode:
                return
            if not bytes(_uc.mem_read(ECHO_SETTING, 1))[0]:
                return
            self._capture_serial(value)

        key_wait_tests = self._key_wait_tests()
        attention_line_pending = [False]

        def waiting_for_keystroke(_uc: Any) -> bool:
            """Whether a running command has stopped for a key from the DTE.

            Transmitting spins just as narrowly as the pager does, so the
            wait has to be identified by what it is testing, not by the fact
            that it repeats: recent execution confined to one of the
            keystroke-flag tests, with the flag itself clear, which is the
            state the pager leaves after clearing it at 0x73810.
            """
            recent = self.last_addresses
            if len(recent) < recent.maxlen:
                return False
            addresses = set(recent)
            if len(addresses) > SPIN_UNIQUE_ADDRESSES:
                return False
            if not addresses & key_wait_tests:
                return False
            flag_address = ram(0x1D26) if self._profile3453 else 0x1CEE
            return not bytes(_uc.mem_read(flag_address, 1))[0] & 0x20

        def discard_line_without_attention(_uc: Any) -> None:
            """Drop a completed line the attention detector never armed on.

            The terminator advances the command state to a910 whatever was
            typed, because the state machine is downstream of the detector.
            On the board, a line that never began with the attention
            sequence is not handed over at all, so the modem answers
            nothing - typing `I3` alone is not `ATI3`. Putting the state
            back to command-line-ready leaves the parser uncalled and no
            result code emitted, which is what the DTE would see.

            `A/` and `A>` are the detector's own two-character forms and
            keep whatever handling they already have.
            """
            if not self._terminal_attached:
                return
            length_address = 0x1D1C if self._alternate_supervisor else 0x1CF4
            buffer_address = 0x1D1D if self._alternate_supervisor else 0x1CF5
            length = bytes(_uc.mem_read(length_address, 1))[0]
            line = bytes(_uc.mem_read(buffer_address, length)) if length else b""
            if attention_body(line) is not None or line[:2] in (
                b"A/",
                b"a/",
                b"A>",
                b"a>",
            ):
                return
            ready_callback = 0x90D8 if self._alternate_supervisor else 0xA8D9
            _uc.mem_write(0x2AC, ready_callback.to_bytes(2, "little"))
            _uc.mem_write(length_address, b"\x00")
            self._trace_serial(f"discard {line!r}: no attention prefix")

        def begin_command_line(_uc: Any) -> None:
            """Arm the line collector for a line, as the main-loop hook does.

            The collect flag at 0x1cee bit 0x40 is what makes the receive
            path append to the command buffer at 0x1cf5. The end-of-command
            path clears the whole byte, and the board layer that would set it
            again for the next line is the one being stood in for here, so
            without this a second line is received but never assembled.

            It is also what tells the receive path which of its two jobs to
            do. At 0x662d0 the ISR tests this bit: armed, it appends the
            character to the command buffer; clear, it takes 0x662d7 instead
            and sets bit 0x20, the flag a running command waits on for a
            keystroke. So arm it only for a line the modem is ready to
            collect, and leave a keystroke to reach the command that asked
            for it.
            """
            flag_address = ram(0x1D26) if self._profile3453 else 0x1CEE
            flags = bytes(_uc.mem_read(flag_address, 1))[0]
            if flags & 0x40:
                return
            _uc.mem_write(flag_address, bytes((flags | 0x40,)))
            length_address = (ram(0x1D2C) if self._profile3453
                              else 0x1D1C if self._alternate_supervisor else 0x1CF4)
            _uc.mem_write(length_address, b"\x00")
            self._trace_serial("collect 1cee|=40")

        def on_hot_code(_uc: Any, address: int, _size: int, _data: Any) -> None:
            """The blocks that only ever fire at one of `_HOT_ADDRESSES`.

            Registered over `_HOT_HOOK_RANGES` rather than the whole address
            space, so Unicorn emits no callback at all for the 99.4% of
            executed instructions that land outside them. The ranges are a
            superset of the addresses, so the membership test still decides.
            """
            # Hook ranges include gaps (and whole-flash runs include all
            # profiles). Reject physical PCs before canonical translation:
            # a moved canonical PC can otherwise match unrelated live code.
            # BC 5868C is the timer ISR's CLD, not C's delay LOOP; changing CX
            # there corrupts the register saved by the following PUSHA.
            if address not in self._actual_hot_addresses:
                return
            address = self._pc_canonical.get(address, address)
            hot = address in _HOT_ADDRESSES
            if not hot:
                return
            if address == 0x65F03:
                attention_line_pending[0] = False
            if (address == 0x65560 and attention_line_pending[0]
                    and self._terminal_attached and not self.online_mode and not self._alternate_supervisor
                    and not self._supervisor_23 and not self._profile3453
                    and int.from_bytes(_uc.mem_read(0x2AC, 2), 'little') == 0xA252
                    and not bytes(_uc.mem_read(0x1CEE, 1))[0] & 0x40):
                # A252 is the on-hook event dispatcher, not a line parser.
                # The board DTE attention detector normally hands a completed
                # AT line back to A910. After a command the guest can return
                # to A252 while our UART stand-in has already collected the
                # next line; without that hand-off it echoes but never parses.
                length = bytes(_uc.mem_read(0x1CF4, 1))[0]
                line = bytes(_uc.mem_read(0x1CF5, min(length, 0x3C)))
                if attention_body(line) is not None:
                    _uc.mem_write(0x2AC, (0xA910).to_bytes(2, 'little'))
                    self._trace_serial('attention: completed line -> a910')
            if hot and (
                address == 0x65560
                and self.dsp_bridge is not None
                and self.dsp_bridge.connected_event_queued
                and self._completion_dispatch_trace_count < 8
            ):
                self._completion_dispatch_trace_count += 1
                self._trace_serial(
                    f"completion-dispatch op="
                    f"{self.dsp_bridge.daa.operation if self.dsp_bridge.daa else 'none'} "
                    f"cs={_uc.reg_read(UC_X86_REG_CS):04x} "
                    f"callback={int.from_bytes(_uc.mem_read(0x02ac, 2), 'little'):04x} "
                    f"0158={int.from_bytes(_uc.mem_read(0x0158, 2), 'little'):04x} "
                    f"1cf1={bytes(_uc.mem_read(0x1cf1, 1))[0]:02x}"
                )
            if hot and (
                address == 0x667BA
                and self.dsp_bridge is not None
                and self.dsp_bridge.connected_event_queued
                and self.dsp_bridge.daa is not None
                and self.dsp_bridge.daa.operation == "dialing"
            ):
                # 667ba is the common result-code emitter. The originate
                # state callback reaches it with selector 0/OK; once the ASIC
                # completion edge is present, the caller needs selector 1.
                _uc.reg_write(UC_X86_REG_AX, 1)
                self._trace_serial("originate result-selector=1")
            if hot and (
                address == 0x654EE
                and self.dsp_bridge is not None
                and self.dsp_bridge.connected_event_queued
                and int.from_bytes(_uc.mem_read(0x02AC, 2), 'little') == 0xA35F
            ):
                self._trace_serial(
                    f"completion-callback op="
                    f"{self.dsp_bridge.daa.operation if self.dsp_bridge.daa else 'none'} "
                    f"0158={int.from_bytes(_uc.mem_read(0x0158, 2), 'little'):04x} "
                    f"1cf1={bytes(_uc.mem_read(0x1cf1, 1))[0]:02x}"
                )
            if hot and (
                address == 0x668C2
                and self.dsp_bridge is not None
                and self.dsp_bridge.connected_event_queued
            ):
                self._trace_serial(
                    f"result-select si={_uc.reg_read(UC_X86_REG_SI)} "
                    f"op={self.dsp_bridge.daa.operation if self.dsp_bridge.daa else 'none'} "
                    f"ax={_uc.reg_read(UC_X86_REG_AX):04x} "
                    f"0158={int.from_bytes(_uc.mem_read(0x0158, 2), 'little'):04x}"
                )
            if hot and (
                address == 0x668C2
                and self.dsp_bridge is not None
                and self.dsp_bridge.daa is not None
                and self.dsp_bridge.daa.operation == "answer"
                and _uc.reg_read(UC_X86_REG_SI) == 3
            ):
                # 668be calls the answer result producer, then 668c2 indexes
                # the firmware result table.  The producer returns selector
                # 3 (NO CARRIER) before the ASIC call-up edge reaches it;
                # selector 1 is the adjacent CONNECT entry in that table.
                _uc.reg_write(UC_X86_REG_SI, 1)
            if hot and self._payload_hooks and address in (
                0x6F8D1, 0x6F903, 0x6593F, 0x6594D, 0x65958,
                0x6595B, 0x70F70, 0x70F83, 0x70F8D,
            ):
                if self.dsp_bridge is not None and address == 0x6593F:
                    if self.dsp_bridge.connected_event_queued:
                        _uc.mem_write(0x027B, (0x0002).to_bytes(2, "little"))
                    self.dsp_bridge.set_completion_probe(True)
                    latch = bytes(_uc.mem_read(0x0913, 1))[0]
                    _uc.mem_write(0x0913, bytes((latch | 0x01,)))
                elif self.dsp_bridge is not None and address == 0x65958:
                    self.dsp_bridge.set_completion_probe(False)
                if (
                    address == 0x6595B
                    and self.dsp_bridge is not None
                    and self.dsp_bridge.connected_event_queued
                ):
                    _uc.mem_write(0x027C, (0x0006).to_bytes(2, "little"))
                if len(self.serial_trace) < 2048:
                    cells = bytes(_uc.mem_read(0x027B, 2)).hex()
                    self.serial_trace.append(
                        f"call-gate {address:05x} cells={cells} "
                        f"flags={_uc.reg_read(UC_X86_REG_FLAGS) & 0xffff:04x} "
                        f"ff46={int.from_bytes(_uc.mem_read(0xff46, 2), 'little'):04x} "
                        f"ff56={int.from_bytes(_uc.mem_read(0xff56, 2), 'little'):04x}"
                    )
            if hot and (
                address == 0x65560
                and self.dsp_bridge is not None
                and self.dsp_bridge.connected_event_queued
                and not self._daa_originate_event_posted
            ):
                # 70f40's firmware-owned completion service is explicitly
                # gated by S14/[094e].  A dedicated line has no DTE edge to
                # set that latch; the ASIC's connected publication is the
                # corresponding board-side edge.
                _uc.mem_write(0x094E, b"\x01")
                if (
                    bytes(_uc.mem_read(0x0681, 1))[0] != 0
                    and int.from_bytes(_uc.mem_read(0x0158, 2), "little") == 0
                ):
                    status = bytes(_uc.mem_read(0x09E4, 1))[0] & 0x0F
                    cs = _uc.reg_read(UC_X86_REG_CS)
                    table = ((cs << 4) + 0x2DA1) & 0xFFFFF
                    value = int.from_bytes(
                        _uc.mem_read(table + status * 2, 2), "little"
                    )
                    _uc.mem_write(0x0158, value.to_bytes(2, "little"))
                    self._trace_serial(f"daa status-table 0158={value:04x}")
                if (
                    int.from_bytes(_uc.mem_read(0x0158, 2), "little") == 0
                ):
                    # Nothing further in this hook applies without a result
                    # word. The harness clock and the board service no longer
                    # live here, so this leaves only the rest of the hot
                    # blocks unrun, which is what it always meant to do.
                    return
                # The originate callback normally leaves the carrier state at
                # 1 after consuming the ASIC completion word. A connected
                # datapump must take the same state-2/result path used by the
                # answer callback; publish that state at the callback boundary
                # rather than rewriting 0158 (which is a service result word).
                if (
                    self.dsp_bridge.daa is not None
                    and self.dsp_bridge.daa.operation == "dialing"
                ):
                    # The supervisor's diagnostic path derives its rate bucket
                    # from C52 data 0304. Publish that DSP-owned handoff before
                    # entering the originating result callback; otherwise the
                    # firmware can only produce bare CONNECT.
                    if hasattr(self.dsp_bridge.core, "data"):
                        rate_word = self.dsp_bridge.core.data(0x0304)
                        _uc.mem_write(0x0304, rate_word.to_bytes(2, "little"))
                        rate_bucket = 6 - ((rate_word >> 10) & 7)
                        _uc.mem_write(0x0B26, bytes((rate_bucket & 0xFF,)))
                    _uc.mem_write(0x0681, b"\x02")
                    _uc.mem_write(0x0683, b"\x02")
                    _uc.mem_write(0x09E4, b"\x0e")
                    self._trace_serial("originate state=2 result=e")
                    if not self._originate_connect_published:
                        self.online_mode = True
                        # This is a diagnostic completion, not a negotiated
                        # modem result. Never invent a rate here; CONNECT
                        # remains plain until the datapump reports one.
                        for byte in b"\r\nCONNECT\r\n":
                            self._capture_serial(byte)
                        self._originate_connect_published = True
                        self._trace_serial("originate CONNECT")
                # The auxiliary event table at 65832 maps event 3 to 658a7,
                # which installs the A35F rate/completion callback in 02AC.
                # Publish that callback before the main loop executes CALL
                # [02AC]; writing 1CF1 here would select the unrelated main
                # event table at 65c09.
                _uc.mem_write(0x02AC, (0xA35F).to_bytes(2, "little"))
                self._daa_originate_event_posted = True
                self._trace_serial("daa callback 02ac=a35f")
            if hot and (self._supervisor_23 and address == 0x62360):
                if self._3453_line_pending:
                    self._3453_parser_started = True
                length = bytes(_uc.mem_read(ram(0x1D2C), 1))[0]
                payload = bytes(_uc.mem_read(ram(0x1D2D), min(length, 0x3C)))
                body = attention_body(payload)
                if body is not None:
                    self._accept_dte_attention(_uc)
                    _uc.mem_write(ram(0x1D2D), body + b"\x00\x00")
                    _uc.mem_write(ram(0x1D2C), bytes((len(body),)))
                    if self.dsp_bridge is not None:
                        self.dsp_bridge.arm_dial_tones(body)
            if hot and (
                address == 0x6AD6E
                and self.dsp_bridge is not None
            ):
                callback = int.from_bytes(_uc.mem_read(0x2DA, 2), "little")
                pending = self.dsp_bridge.pending_runtime_message()
                if pending is not None:
                    header, data = pending
                    self._trace_serial(
                        f"dsp-rx {header:04x}:{data:04x} callback={callback:04x}"
                    )
            if hot and (self._serial_started and address in (0x65F03, 0x65D42)):
                # The physical DTE front-end recognizes the attention prefix
                # before handing a command body to this banked parser. Our
                # direct UART ISR path bypasses that small state machine, so
                # reproduce its observable contract here: the parser receives
                # the bytes after an all-upper or all-lower "AT" prefix.
                length_address = 0x1D1C if self._alternate_supervisor else 0x1CF4
                buffer_address = 0x1D1D if self._alternate_supervisor else 0x1CF5
                length = bytes(_uc.mem_read(length_address, 1))[0]
                command = bytes(_uc.mem_read(buffer_address, length))
                body = attention_body(command)
                if body is not None:
                    self._accept_dte_attention(_uc)
                    _uc.mem_write(buffer_address, body + b"\x00\x00")
                    _uc.mem_write(length_address, bytes((len(body),)))
                    self._trace_serial(f"attention body={body!r}")
                    if self.dsp_bridge is not None:
                        self.dsp_bridge.arm_dial_tones(body)
            # 5b5e:184b transmits AL through the 80186 integrated UART. Both of
            # its wait edges (5b5e:1874 and 5b5e:1884) branch back to the
            # routine's own entry, so a byte passes 0x5ce2b once per spin but
            # is only accepted at 0x5ce66, just before the parity transform and
            # the write to the transmit register. Capture there so each byte is
            # recorded exactly once. The 2.x supervisors instead use the
            # actual S0TBUF store below, including their online foreground kick.
            if hot and (self._serial_started and not self._supervisor_23
                        and address in (0x5CE66, 0x5CE6A, 0x5944D)):
                raw = _uc.reg_read(UC_X86_REG_AX) & 0xFF
                # The transform at 5b5e:1913 recomputes bit 7 as an even-parity
                # bit whenever [0x26c6] is zero, then applies the [0x0936]
                # framing. In those framings bit 7 carries no data, so report
                # the seven bits a receiving DTE would keep.
                parity_cell = ram(0x2712) if self._supervisor_23 else 0x26C6
                parity_framing = bytes(_uc.mem_read(parity_cell, 1))[0] == 0
                terminal_value = raw & self._dte_data_mask(0x7F if parity_framing else 0xFF)
                self._capture_serial(terminal_value)
                self._trace_serial(f"fifo {terminal_value:02x} pc={current_pc():05x}")
            if hot and (
                self._payload_hooks
                and address == 0x5D5B0
                and len(self.serial_trace) < 64
            ):
                self.serial_trace.append("entered-uart-isr")
            # The fatal-error blinker uses a calibrated self-looping LOOP.
            if hot and (self.fast_delays and address == 0x5C772):
                _uc.reg_write(UC_X86_REG_CX, 1)
                self.accelerated_delays += 1
            # The 80186 peripheral block has just been relocated to ff00. The
            # startup waits for timer/status bit 0x20, which a CPU-only core
            # cannot produce.
            if hot and self.fast_delays and address in (
                0x5BA29, 0x5BA49, 0x69F16,
                0x6A035, 0x6A062, 0x6A08A, 0x6A0CF,
                0x57FF9,
            ):
                value = int.from_bytes(_uc.mem_read(0xFF46, 2), "little")
                _uc.mem_write(0xFF46, (value | 0x20).to_bytes(2, "little"))
                self.accelerated_delays += 1
            # The 2.3 supervisor reuses bit 0x20 as a transfer-failure
            # indication: its download loop aborts when the bit is set. The
            # startup wait above needs the bit asserted once, but the
            # subsequent status polls need the peripheral's ready state.
            if hot and self.fast_delays and self._supervisor_23 and address in (
                0x66638, 0x666E0, 0x66720, 0x6675B, 0x66788, 0x667B0,
            ):
                value = int.from_bytes(_uc.mem_read(0xFF46, 2), "little")
                _uc.mem_write(0xFF46, (value & ~0x20).to_bytes(2, "little"))
            # Firmware delay helpers either burn CX or wait for the timer ISR
            # to advance the tick at 0000:0152. Advance both without inventing
            # asynchronous interrupts in the CPU-only harness.
            if (hot and self.fast_delays
                    and address in (0x5C0F3, 0x5C0D4, 0x5868C)
                    and not self._clocked_3453_runtime()):
                _uc.reg_write(UC_X86_REG_CX, 1)
                self.accelerated_delays += 1
            if hot and (self.fast_delays and address in (0x5C0E3, 0x5C0C4, 0x5867C)):
                if not self._clocked_3453_runtime():
                    ah = (_uc.reg_read(UC_X86_REG_AX) >> 8) & 0xFF
                    _uc.mem_write(0x152, bytes((ah,)))
                    self.accelerated_delays += 1
                # During 3453 runtime, this wait also gives the guest's
                # outbound ring time to drain. Skipping it fills 02DC/02DE;
                # 67D5F then silently drops configuration and originate
                # commands (including 0017:5040). Let the board IRQ advance
                # 0152 instead of manufacturing completion of this wait.
            if (hot and self.fast_delays and self._supervisor_23
                    and address in (0x59CD9, 0x59D02, 0x59D28)
                    and not self._clocked_3453_runtime()):
                # These poll outbound queue empty with a timer deadline, not
                # merely a delay. Forcing 014E to CL takes the timeout exit
                # before 02DC catches 02DE, dropping the next setup burst.
                cx = _uc.reg_read(UC_X86_REG_CX)
                _uc.mem_write(0x14E, bytes((cx & 0xFF,)))
                self.accelerated_delays += 1
            if hot and self.fast_delays and address in (
                0x5D6E5, 0x5D70E, 0x5D734, 0x5D6FB, 0x5D724, 0x5D74A
            ):
                cl = _uc.reg_read(UC_X86_REG_CX) & 0xFF
                _uc.mem_write(0x14E, bytes((cl,)))
                self.accelerated_delays += 1
            # Command-mode initialization also waits directly on the 10 ms
            # timer countdown at 0000:0289 instead of using the delay helper.
            # With the countdown chain paced, the poller that feeds [0x649] is
            # running and the bridge answers it, so both the count and the
            # wait it runs inside are the firmware's own. Writing either one
            # here would only hide whether that path works.
            if hot and (
                self.fast_delays
                and self.tick_source is None
                and address in (0x5DB9D, 0x5DBE7)
            ):
                daa = self.dsp_bridge.daa if self.dsp_bridge is not None else None
                if address == 0x5DBE7 and daa is not None and daa.detector_present:
                    if daa.detector_qualified:
                        # 0x0649 is the recovered five-hit line detector
                        # counter, consumed by the supervisor's originate loop
                        # and by the answer path that reaches the same wait.
                        _uc.mem_write(0x649, b"\x05")
                        self._trace_serial(
                            f"daa {daa.operation}-qualified 0649=05"
                        )
                        if daa.operation != "answer":
                            self.dsp_bridge.begin_dialing()
                else:
                    _uc.mem_write(0x289, b"\x00\x00")
                self.accelerated_delays += 1
            # After dial-tone qualification the dialer waits on the S6-style
            # pre-dial countdown at 0000:08d6, normally decremented by the
            # board timer ISR.
            if hot and (self.fast_delays and self.tick_source is None and address == 0x828A6):
                _uc.mem_write(0x8D6, b"\x00\x00")
                self.accelerated_delays += 1
            # Successful completion of the originating dialer returns through
            # 0x828ae.  On hardware the board-side line event posts dispatcher
            # event 3 at 0x1cf1, whose target at 0x65c61 enters the supervisor's
            # online/originate path.  The CPU-only timer model has no producer
            # for that event, leaving ATD parked in command mode after the
            # digits.  Reproduce the recovered event edge once per seizure.
            # Inter-digit cadence uses the timer word at 0000:0161.
            if hot and (
                self.fast_delays
                and self.tick_source is None
                and address in (0x6355F, 0x822E0, 0x82342, 0x8235B)
            ):
                # With the chain paced these are the dialer's own tone and
                # interdigit timers. Zeroing them makes the dialer outrun the
                # supervisor's 24-word send ring, which then drops every digit
                # after the first.
                _uc.mem_write(0x161, b"\x00\x00")
                self.accelerated_delays += 1
            # The same initialization waits for an 80186 peripheral-ready
            # indication in the relocated interrupt-control block.
            # The integrated UART's transmit-holding register never drains in a
            # CPU-only core, so the ready poll at 5b5e:186e finds status bit
            # 0x08 clear and spins on the transmit routine forever. This is a
            # missing device rather than a calibrated delay, so the modeled DTE
            # reports itself ready regardless of --real-delays.
            if hot and (address == 0x5CE4E):
                value = int.from_bytes(_uc.mem_read(0xFF66, 2), "little")
                if not value & 0x08:
                    _uc.mem_write(0xFF66, (value | 0x08).to_bytes(2, "little"))
            if hot and (self.fast_delays and address == 0x5CE19):
                value = int.from_bytes(_uc.mem_read(0xFF66, 2), "little")
                _uc.mem_write(0xFF66, (value | 0x08).to_bytes(2, "little"))
                self.accelerated_delays += 1

        mmio_batched: list[bool] = [False]
        mmio_batch_ok = (
            self.cpu_engine == "interpreter" and self.quad_board is None
            and self.quad_c50 is None and self.quad_usart is None
            and self.flash_bus is None)

        # Set while replaying a write whose end of interrupt the worker's
        # native poll has already applied to the in-service stack.
        eoi_applied: list[bool] = [False]

        def replay_mmio_writes(events: memoryview, count: int) -> None:
            # What the engine retired without leaving: replayed in order, ahead
            # of anything else that looks at the state they change.
            for offset in range(0, count * 8, 8):
                eoi_applied[0] = bool(events[offset + 7])
                on_mmio_write(
                    uc, 0, int.from_bytes(events[offset:offset + 4], "little"),
                    events[offset + 6],
                    events[offset + 4] | events[offset + 5] << 8, None)
            eoi_applied[0] = False

        fixed_refresh: list[Callable[[], None] | None] = [None]
        # Set by each service Python runs: the worker's native poll may be
        # armed when the engine next starts a batch.
        worker_arm: list[bool] = [False]

        def service_chunk(_uc: Any, elapsed: int) -> None:
            service_chunk_body(_uc, elapsed)
            if fixed_refresh[0] is not None:
                # Whatever the service changed is now what the native port
                # model has to answer the board's input latches from.
                fixed_refresh[0]()

        inline_frame_irq = (
            os.environ.get("COURIER_INLINE_FRAME_IRQ") == "1"
            and os.environ.get("COURIER_NATIVE_BOARD_IRQ") == "1"
            and self.cpu_engine == "interpreter"
            and self._rom_tick and not self._quad_profile
            and not self._supervisor_23)
        in_full_clock_callback = [False]
        deferred_frame_irq = [False]
        self._inline_frame_irqs = self._inline_frame_fallbacks = 0

        def frame_irq_alone(_uc: Any) -> bool:
            # No competing source or outstanding action the outer loop would
            # have processed first. This is tested after the suffix too.
            return bool(
                _uc.running and self.online_mode and not self.stop_requested
                and self._int0_pending == INT0_VECTOR and not self._int0_in_service
                and self._external_interrupt_pending is None
                and self._int1_pending is None and self._timer_interrupt_pending is None
                and (self.uart is None or not self.uart.pending)
                and not self._serial_irq_requested and not self._timer_irq_requested
                and not self._service_resume and self.cpu_fault is None and self.interrupt is None
                and not self._serial_started and not self._tick_owed
                and self._rom_link_errors is None
                and _uc._native is not None and not _uc.halted
                and _uc._after_instruction is None and _uc._irq_retry is None
                and not _uc.interrupt_shadow_active and not _uc.redirect_is_free
                and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200)

        def finish_deferred_frame(_uc: Any) -> None:
            if not deferred_frame_irq[0]:
                return
            deferred_frame_irq[0] = False
            if frame_irq_alone(_uc):
                target = _uc._native.dispatch_board_irq(_uc, INT0_VECTOR, require_redirect=True)
                if target is not None:
                    self._track_external_interrupt(INT0_VECTOR)
                    self._int0_pending = None
                    _uc.board_irq_reentry = True
                    if count_native_board_irq:
                        self._native_board_irqs += 1
                    self._inline_frame_irqs += 1
                    return
            self._inline_frame_fallbacks += 1
            _uc.emu_stop()

        def service_after_tick(_uc: Any, elapsed: int, interrupts_on: bool, frame_snapshot=None, uart_advanced=False) -> None:
            """Every interrupt source the board raises on a service, once the timers have run."""
            if self.uart is not None and not uart_advanced:
                self.uart.advance(self.instructions, self.timers.timebase.cycles_per_instruction)
            # The ROM arms INT1 and starts timer 1 as a stopwatch, then
            # reads that stopwatch in the handler to derive a bit period.
            # Only one thing on the board can be measured that way: the
            # start bit. Drive INT1 from the wire's mark-to-space edge, so
            # the interval the firmware measures is the interval a
            # character actually took to arrive.
            if (
                self.timers.controller.enabled("int1")
                and self._external_interrupt_pending is None
                and interrupts_on
                and self.dte_line.take_edge()
            ):
                self._external_interrupt_pending = INT1_VECTOR
                self.int1_delivered = True
                _uc.emu_stop()
            if (
                not self.int1_delivered
                and self.int1_after_ms is not None
                and self.timers.controller.enabled("int1")
                and self._int1_armed_at is None
            ):
                self._int1_armed_at = self.instructions
            if (
                not self.int1_delivered
                and self._int1_armed_at is not None
                and self.instructions - self._int1_armed_at
                >= self.int1_after_ms * INSTRUCTIONS_PER_MS
                and interrupts_on
                and self.timers.controller.enabled("int1")
                and self._external_interrupt_pending is None
            ):
                self._external_interrupt_pending = INT1_VECTOR
                self.int1_delivered = True
                _uc.emu_stop()
            elif (
                self._timer_interrupt_pending is None
                and self.timers.pending_interrupt() is not None
                and interrupts_on
            ):
                self._timer_interrupt_pending = self.timers.take_interrupt()
                _uc.emu_stop()
            if (self.online_mode and self.uart is not None and self.dte_line.busy
                    and self.dte_line.complete(self.instructions)):
                reason = ('receive-busy' if not self.uart.receive_available else
                          'receiver-disabled' if not self.uart.receive_enabled else None)
                if reason:
                    self._dte_input_timing.blocked(
                        reason, instructions=self.instructions,
                        line_frame=(self.dsp_bridge.line.frames
                                    if self.dsp_bridge and self.dsp_bridge.line else None),
                        pending=self.uart.pending, wire_started=self._rx_started_at)
            if (
                self.uart is not None
                # RX and TX have independent request latches. Keep the
                # existing DTE backpressure on RX capacity only, rather than
                # letting terminal output block input behind a TX request.
                and self.uart.receive_available
                and self._dte_transmit_permitted()
                and self.quad_terminal is None
                # The ROM deliberately disables the integrated receiver
                # while its timer/INT1 autobaud front end watches the raw
                # pin. A physical DTE can still put a character on that
                # pin; payload runs continue to require the UART enable.
                and (self.uart.receive_enabled or self._rom_tick)
                and self.serial_rx
                # The receive shifter runs while the CPU has IF cleared.
                # Keep the command-mode attention adapter's existing guard;
                # online data only latches an RX request until IF is set.
                and (interrupts_on or self.online_mode)
                and self.instructions >= DTE_TYPING_INSTRUCTIONS
                and (
                    not self._rom_dte_opened
                    or self.uart.holding
                    # Past CONNECT the command parser is not in the path at
                    # all: the firmware has installed its data-mode
                    # receiver in the same cell (4502 on this ROM), which
                    # this test read as "still busy" and never typed
                    # another character into a connected session.
                    or self.online_mode
                    # Let the parser finish its command/result before
                    # starting the next queued byte. Its busy RX handler
                    # deliberately discards input during this interval.
                    or int.from_bytes(_uc.mem_read(self._serial_callbacks + 4, 2), "little")
                    in (self._rom_serial.command_idle, self._rom_serial.command_collecting)
                )
                and (
                    not self._rom_tick
                    # The ROM must have a receive callback installed
                    # before a character means anything to it. Requiring
                    # one specific pointer value here was reading a
                    # constant out of the IDSDL302 reference build: the
                    # captured 7.4.16 board holds zero in this cell for
                    # the whole run, so no ROM but that one could ever
                    # take input. What the callback has to be is present.
                    or self._rom_dte_opened
                    or int.from_bytes(_uc.mem_read(self._serial_callbacks, 2), "little") != 0
                )
            ):
                if self._rom_serial is not None and not self._rom_dte_opened:
                    # CPU-only DTE adapter: enter the ROM's byte-oriented
                    # attention detector after boot. This substitutes for
                    # raw-pin autobaud, not for AT parsing or UART output.
                    layout = self._rom_serial
                    _uc.mem_write(layout.mode, b"\x02")
                    _uc.mem_write(layout.callbacks, layout.attention.to_bytes(2, "little"))
                    _uc.mem_write(layout.callbacks + 4, layout.command_idle.to_bytes(2, "little"))
                    flags = _uc.mem_read(layout.output_flags, 1)[0]
                    _uc.mem_write(layout.output_flags, bytes((flags & ~1,)))
                    self._rom_dte_opened = True
                    self._trace_serial("rom-dte: firmware attention adapter")
                elif self._rom_dte_opened and not self.uart.holding:
                    layout = self._rom_serial
                    command = int.from_bytes(_uc.mem_read(layout.callbacks + 4, 2), "little")
                    if command != layout.online_idle:
                        self._online_attention_armed = False
                    if command == layout.command_idle or (
                            command == layout.online_idle
                            and not self._online_attention_armed):
                        # Firmware has finished the previous command and
                        # requested attention/autobaud again - or "+++" has
                        # left the call in its online command state, which
                        # waits for autobaud the same way. Retain its
                        # command state; route the next byte through its
                        # A/T detector instead of the raw-pin sampler.
                        # The online state ignores the A and stays put while
                        # "AT" installs the line collector, so there it is
                        # done once per line, until the CR is delivered.
                        _uc.mem_write(layout.callbacks, layout.attention.to_bytes(2, "little"))
                        self._online_attention_armed = command == layout.online_idle
                # Put the character on the wire before handing it over.
                # The ROM's callback chain watches the raw line for the
                # idle-then-start transition, so a byte that appeared in
                # the buffer with the line never having gone low is one
                # the chain cannot see.
                if not self.dte_line.busy:
                    # Put the character on the wire and let it run at the
                    # terminal's rate. `holding` is no longer a window the
                    # harness opens and closes; it reports what the line is
                    # doing, so the paths that ask whether a character is
                    # arriving still get an answer.
                    if self.online_dte_baud:
                        self.dte_line.bit_instructions = self._terminal_bit_period()
                    self.dte_line.begin(self.serial_rx[0], self.instructions)
                    self.uart.holding = True
                    self._rx_started_at = self.instructions
                    self._rx_edge_at = self.instructions + RX_BIT_INSTRUCTIONS
                    self._rom_rx_bit = 0
                elif self.dte_line.complete(self.instructions):
                    self.dte_line.idle()
                    self.uart.holding = False
                    if self._rom_dte_opened:
                        # Temporary autobaud handlers reuse type 0x14.
                        # The byte-oriented adapter delivers through this
                        # image's integrated-UART ISR. Only in command
                        # mode: in a call the firmware swaps type 0x14
                        # itself - the 403's tick chain installs the
                        # receiver that counts "+++" (0x81829) once S12 has
                        # elapsed, and any other character puts back the one
                        # that does not (0x8189d). Overwriting it made the
                        # escape data. The command cell, not CONNECT having
                        # been seen, says which: after "+++" it is idle again.
                        layout = self._rom_serial
                        command = int.from_bytes(
                            _uc.mem_read(layout.callbacks + 4, 2), "little")
                        if command in (layout.command_idle, layout.command_collecting,
                                       layout.online_idle):
                            vector = self._rom_serial.receive_isr.to_bytes(2, "little")
                            _uc.mem_write(0x0050, vector + b"\x00\x80")
                        self.uart.control = 0x21
                    byte = self.serial_rx.popleft()
                    self._trace_serial(
                        f"rom-rx {byte:02x} callbacks="
                        + bytes(_uc.mem_read(self._serial_callbacks, 6)).hex()
                    )
                    # Read the line the terminal typed alongside the
                    # firmware, which parses it for itself. Nothing is
                    # intercepted; the line model needs the text only to
                    # know whether this end was told to answer or to call.
                    if byte in (10, 13):
                        self._online_attention_armed = False
                        typed = attention_body(bytes(self._rom_command_line))
                        self._rom_command_line.clear()
                        if typed is not None:
                            self._accept_dte_attention(_uc)
                            if self.dsp_bridge is not None:
                                self.dsp_bridge.note_dte_command(typed)
                    else:
                        self._rom_command_line.append(byte)
                    self.uart.deliver(byte)
                    if self.online_mode:
                        self._dte_input_timing.observe(
                            instructions=self.instructions,
                            line_frame=(self.dsp_bridge.line.frames
                                        if self.dsp_bridge and self.dsp_bridge.line else None),
                            byte=byte, queued=len(self.serial_rx),
                            wire_started=self._rx_started_at)
                    if interrupts_on:
                        _uc.emu_stop()
            if self.quad_usart is not None:
                # The DUART drives Quad INT0 (type 0x0c). Its ISR starts
                # with STI, so IF alone cannot prevent recursive entry:
                # retain in-service until the firmware's PCB EOI write.
                self.quad_usart.advance()
                if (interrupts_on and self.quad_usart.irq_pending
                        and self.timers.controller.enabled("int0")
                        and not self._int0_in_service
                        and self._int0_pending is None):
                    self._int0_pending = INT0_VECTOR
            # The modem's C50 timer pulses XF (8467..847f). Route those
            # edges to its INT0, separately from the controller's DUART.
            # Retain in-service through EOI: the modem ISR also uses STI.
            if (self.quad_c50 is not None and self.quad_c50.irq_pending
                    and interrupts_on and self.timers.controller.enabled("int0")
                    and not self._int0_in_service and self._int0_pending is None):
                self._int0_pending = INT0_VECTOR
                self.quad_c50.irq_pending = False
            # The frame ISR at 93a34 opens with STI too, so the 80186's
            # in-service bit is what stops the next edge re-entering it
            # before its EOI; without it each frame nested 0x1a bytes deeper
            # until the stack reached the vector table. The edge that
            # arrives meanwhile is kept by `_last_frame` and fires once.
            if (
                not self._quad_profile
                and self._int0_pending is None
                and not self._int0_in_service
                and interrupts_on
                and self._frame_irq_due(self.instructions, frame_snapshot)
                and self._int0_vector_installed(_uc)
            ):
                # Advance the phase by exactly one period, the way the
                # bridge's own counters do, instead of restarting it here.
                # Resetting it to `now` absorbed every polling delay
                # permanently: the check only runs at the service loop's
                # granularity, so each edge landed a little late and the
                # next was measured from the late one. It cost 4.8% - 510.5
                # Hz delivered against 536 nominal - and it cost it
                # unevenly, because the granularity depends on what the CPU
                # is running, which is how a constant offset appeared
                # between two countdowns that should have matched.
                #
                # A debt of more than one period is dropped rather than
                # burst, which is what the hardware does: the controller
                # latches one pending edge, and `_int0_pending` is that one
                # slot. Interrupts being off for a while loses edges on the
                # board too; it does not bank them.
                self._consume_frame_irq(self.instructions)
                self._int0_pending = INT0_VECTOR
            if interrupts_on and (
                self._int0_pending is not None
                or self.uart is not None and self.uart.pending
                or self._external_interrupt_pending is not None
                or self._int1_pending is not None
                or self._timer_interrupt_pending is not None
            ):
                # A source is queued but the run loop only dispatches when
                # emulation stops, and every branch that stops it is gated
                # on nothing being queued. One source left over from an
                # iteration that dispatched a different one therefore
                # wedged the run: no stop, so no dispatch, so no further
                # stop. Stop again while anything is outstanding. The
                # dispatch clears IF, so a handler still runs to its IRET
                # before the next source is delivered.
                if (inline_frame_irq and in_full_clock_callback[0]
                        and frame_irq_alone(_uc)):
                    deferred_frame_irq[0] = True
                else:
                    _uc.emu_stop()

        def service_tail_suffix(_uc: Any, elapsed: int) -> None:
            """The board tick and the DSP-paced tick."""
            if (
                self._serial_started
                and self.tick_ms
                and not self.emulate_interrupts
                and not self._serial_in_handler
                and not self._timer_in_handler
                and self._external_interrupt_pending is None
                and self.instructions - self._last_tick
                >= self.tick_ms * INSTRUCTIONS_PER_MS
                and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200
                # Honour the board source's mask using the selected
                # controller layout. In the EB layout INT3 is IMASK bit 7;
                # confusing it with legacy bit 6 suppresses main211's tick.
                and self.timers.controller.enabled("int3")
            ):
                # The board's periodic edge, which the supervisor's countdown
                # chain hangs off. A ROM run reaches its own time base from
                # the reset vector, so this stands in only for a payload run.
                self._last_tick = self.instructions
                self._external_interrupt_pending = self.hardware_map.tick_vector
                self.ticks += 1
                _uc.emu_stop()
            if (
                (self._rom_tick or self._quad_modem_tick)
                and self.tick_ms
                and (not self._quad_modem_tick or self.timers.controller.enabled("int3"))
                and not self._serial_in_handler
                and not self._timer_in_handler
                and self._external_interrupt_pending is None
                and self._timer_interrupt_pending is None
                and self.instructions - self._last_tick
                >= self.tick_ms * INSTRUCTIONS_PER_MS
                and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200
            ):
                # The tick keeps the vector the ROM's own handlers install.
                # INT1 rides alongside it whenever the firmware has that
                # source unmasked - it is gated on the mask rather than
                # bypassing it, unlike the tick.
                self._last_tick = self.instructions
                self._external_interrupt_pending = self.hardware_map.tick_vector
                if (
                    self._rom_tick
                    and self._int1_pending is None
                    and self.timers.controller.enabled("int1")
                ):
                    self._int1_pending = INT1_VECTOR

                self.ticks += 1
                _uc.emu_stop()
            if (
                self._tick_owed
                and not self._serial_in_handler
                and not self._timer_in_handler
                and self._external_interrupt_pending is None
                and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200
            ):
                # The DSP-paced source deliberately does not consult the
                # int3 mask: what it models is a board that generates this
                # edge from the same source as the DSP frame rather than from
                # the 80186 pin the firmware masked.
                self._tick_owed = False
                self._last_tick = self.instructions
                self._external_interrupt_pending = self.hardware_map.tick_vector
                self.ticks += 1
                _uc.emu_stop()

        def service_tail(_uc: Any, elapsed: int, frame_snapshot=None) -> None:
            """Everything a service does once the DSP has been clocked."""
            if self._serial_started and not self._serial_in_handler:
                if self._serial_cooldown:
                    self._serial_cooldown = max(0, self._serial_cooldown - elapsed)
                elif self.serial_rx:
                    if _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200:
                        executing = command_line_pending(_uc)
                        key_wait = waiting_for_keystroke(_uc)
                        if serial_frontend_missing(_uc):
                            # A reset tears the callback table down and
                            # rebuilds it on the way back to the main loop.
                            # A byte delivered in that window enters the ISR
                            # at 5d5b0, which dispatches through the nulled
                            # RX callback into the fatal entry at 5b5e:0000
                            # and blinks an error 0x0b for the rest of the
                            # session. Wait for the front-end instead.
                            self._serial_cooldown = COMMAND_BUSY_COOLDOWN
                        elif executing and not key_wait:
                            # A command is running and still getting on with
                            # it, so this is type-ahead: hold it for the
                            # command-line-ready state, the only one that
                            # collects a line.
                            self._serial_cooldown = COMMAND_BUSY_COOLDOWN
                        else:
                            # Either the modem is ready for a line, or a
                            # command has stopped on a keystroke it is
                            # waiting for - `AT$` and the other help pages
                            # end each screen that way.
                            if key_wait and not self.online_mode:
                                # The legacy command callback can return to
                                # its ready state while the report is still
                                # at a firmware pager. Leave the receiver in
                                # the pager's keystroke path in that case.
                                flag_address = ram(0x1D26) if self._profile3453 else 0x1CEE
                                flags = bytes(_uc.mem_read(flag_address, 1))[0]
                                if flags & 0x40:
                                    _uc.mem_write(flag_address, bytes((flags & ~0x40,)))
                            elif not executing and not self.online_mode:
                                begin_command_line(_uc)
                            self._serial_irq_requested = True
                            _uc.emu_stop()
                elif self._serial_tx_pump:
                    tx_callback = self._serial_tx_callback
                    if tx_callback is None:
                        tx_callback = int.from_bytes(
                            _uc.mem_read(ram(0x2AA), 2), "little"
                        )
                        self._serial_tx_callback = tx_callback
                    if tx_callback not in (0, 0x1FCE):
                        if _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200:
                            self._serial_irq_requested = True
                            _uc.emu_stop()
            if (
                self._serial_started
                and not self._serial_in_handler
                and not self._timer_in_handler
                and not self._int0_in_service
                and not self._serial_irq_requested
                and (self.dsp_bridge is None or self.dsp_bridge.active)
            ):
                dsp_interrupt_pending = (
                    self.dsp_bridge is not None
                    and self.dsp_bridge.pending_runtime_message() is not None
                )
                if self._timer_cooldown and not dsp_interrupt_pending:
                    self._timer_cooldown = max(0, self._timer_cooldown - elapsed)
                elif _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200:
                    self._timer_irq_requested = True
                    _uc.emu_stop()
            if (
                self.uart is not None
                and self.uart.holding
                and self._int1_pending is None
                and self.instructions >= self._rx_edge_at
                and self.timers.controller.enabled("int1")
                and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200
            ):
                self._rx_edge_at = self.instructions + RX_BIT_INSTRUCTIONS
                self._int1_pending = INT1_VECTOR
                _uc.emu_stop()
            if (
                self._supervisor_23
                and self.dsp_bridge is not None
                and self.dsp_bridge.active
                and not self._int0_in_service
                and self._int0_pending is None
                and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200
                and self.instructions - self._last_frame >= self.frame_instructions
                and self._int0_vector_installed(_uc)
            ):
                self._last_frame = self.instructions
                self._int0_pending = INT0_VECTOR
                _uc.emu_stop()
            if self.emulate_interrupts:
                self._timer_poll_owed -= elapsed
            if self.emulate_interrupts and self._timer_poll_owed <= 0:
                self._timer_poll_owed += self._interrupt_poll_instructions
                board_tick = (self.timers.tick_packed_board(self.uart, self.instructions)
                              if fused_board_tick and type(self.uart) is EbSerial else 0)
                if count_fused_board and board_tick:
                    self._fused_board_polls += 1
                    self._fused_board_uart_polls += board_tick == 2
                if not board_tick:
                    self.timers.tick(self.instructions)
                interrupts_on = bool(_uc.reg_read(UC_X86_REG_FLAGS) & 0x0200)
                service_after_tick(_uc, elapsed, interrupts_on, frame_snapshot, board_tick == 2)
            elif (self.emulate_interrupts and self.quad_terminal is not None
                  and self.online_mode and self.uart is not None
                  and (self.uart.transmit_busy or self.uart.pending)):
                # Online QF serial requests are asynchronous to the timer poll.
                # Sample the UART on board services without advancing timers or
                # DSP interrupts early. The outer loop still arbitrates IRQs.
                self.uart.advance(self.instructions, self.timers.timebase.cycles_per_instruction)
                if self.uart.pending and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200:
                    _uc.emu_stop()
            elif self.emulate_interrupts and self._xf_frame_source():
                # XF is an asynchronous device edge, not an 80186 timer tick.
                # Latch it at the board service boundary while preserving the
                # normal timer/UART polling period and outer IRQ arbitration.
                if (not self._int0_in_service and self._int0_pending is None
                        and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200
                        and self._frame_irq_due(self.instructions, frame_snapshot)
                        and self._int0_vector_installed(_uc)):
                    self._consume_frame_irq(self.instructions)
                    self._int0_pending = INT0_VECTOR
                    _uc.emu_stop()
            service_tail_suffix(_uc, elapsed)

        def service_chunk_body(_uc: Any, elapsed: int) -> None:
            """The board's periodic service, `elapsed` instructions on.

            Everything here used to run inside the per-instruction code
            hook. None of it is per-instruction work: the DSP clock is
            frame-paced, the console poll has its own period, and the
            interrupt sources are all edges the board samples rather than
            things the 80186 does. Servicing them every
            SERVICE_INSTRUCTIONS models the sampling the hardware actually
            does more honestly than testing them after every instruction,
            and it is what lets the code hook go away.
            """
            if (not mmio_batched[0] and mmio_batch_ok
                    and len(self.mmio_events) >= self.max_io_events):
                # The first accesses are kept verbatim; after that the
                # interrupt controller's end-of-interrupt write needs nothing
                # but a replay.
                mmio_batched[0] = True
                _uc.native_mmio_batch = ((0xFF02, 0xFF03),)
                _uc.native_mmio_callback = replay_mmio_writes
            if self.quad_c50 is not None:
                self.quad_c50.service(elapsed)
            if self.quad_terminal is not None:
                self.quad_terminal.service(
                    self, bool(_uc.reg_read(UC_X86_REG_FLAGS) & 0x0200))
            if self.console is not None:
                self._console_owed -= elapsed
                if self._console_owed <= 0:
                    self._console_owed += self.console.poll_instructions
                    # Take only what a small input FIFO has room for. Reading
                    # everything the pty offered let `sz` hand 84 KB to the
                    # modem in two seconds and then time out waiting for an
                    # acknowledgement the 9600-baud line was still minutes
                    # from delivering.
                    typed = self.console.poll(
                        CONSOLE_INPUT_FIFO - len(self.serial_rx))
                    if isinstance(self.console, SignalConsole):
                        # Separate DTE electrical levels from its byte stream.
                        # RTS drives the EB UART's CTS *input*, never the
                        # modem's own output to the terminal.
                        self.terminal_dtr = bool(self.console.control & 1)
                        if self.uart is not None:
                            self.uart.terminal_rts = bool(self.console.control & 2)
                            self.uart.clear_to_send = self.uart.terminal_rts
                        framing = bytes(self.console.configuration[:3])
                        if framing in (b'\x08\x00\x01', b'\x07\x03\x01',
                                       b'\x07\x01\x01', b'\x07\x05\x01'):
                            self.dte_framing = {b'\x08\x00\x01': '8N1',
                                                b'\x07\x03\x01': '7E1',
                                                b'\x07\x01\x01': '7O1',
                                                b'\x07\x05\x01': '7M1'}[framing]
                        if 0 < self.console.baud <= 115200:
                            self.online_dte_baud = self.console.baud
                        if fixed_refresh[0] is not None:
                            fixed_refresh[0]()
                        latch = self.panel.latches.get(0x14)
                        status = 0
                        if latch is not None:
                            # Measured active-low CD and CS lamp/output bits.
                            status |= 0x80 if not latch & 0x01 else 0
                            status |= 0x10 if not latch & 0x02 else 0
                            # DSR is inferred from the companion handshake
                            # latch: the 2.1.1 5dda0 routine clears it in
                            # idle (&S0 ready) and pairs it with active-low MR.
                            status |= 0x20 if not latch & 0x08 else 0
                        bridge = self.dsp_bridge
                        ring = ((self.ring is not None and self.ring.present(self.instructions))
                                or (bridge is not None and bridge.line is not None
                                    and bridge.line.peer_ringing)
                                or (bridge is not None and bridge.exchange is not None
                                    and bridge.exchange.ringing))
                        if ring:
                            status |= 0x40
                        self.console.show_status(status)
                    if typed:
                        self.serial_rx.extend(typed)
                        # Input that lands mid-cooldown would otherwise wait
                        # out a transmit-side pause of up to 4096
                        # instructions.
                        self._serial_cooldown = min(self._serial_cooldown, 64)
                    if self.console.closed:
                        self.stop_requested = True
                    self.console.show_lamps(self.panel.format_leds())
            while (self._serial_input_schedule
                   and self.instructions >= self._serial_input_schedule[0][0]):
                _, typed = self._serial_input_schedule.popleft()
                self.serial_rx.extend(typed)
                self._serial_cooldown = min(self._serial_cooldown, 64)
                self.serial_trace.append(f"typed at {self.instructions}")
            if self.stop_requested:
                _uc.emu_stop()
            frame_snapshot = None
            if self.dsp_bridge is not None and not self.stop_requested:
                self.dsp_bridge.clock_x86(elapsed)
                if self._lane_io is not None:
                    # The snapshot is valid only through this service. A DTE
                    # byte can enter the firmware command/line model after
                    # the clock, so never reuse it on such a path, nor on a
                    # Quad/legacy path. IRQ/timer/UART checks themselves do
                    # not step/reset the DSP.
                    if (fused_lane_xf and self.online_mode and not self.serial_rx
                            and not self.dte_line.busy and not self._serial_started
                            and not self._supervisor_23 and not self._quad_profile
                            and self.quad_c50 is None and self.quad_usart is None
                            and self.quad_terminal is None and self._xf_frame_source()
                            and self._int0_pending is None and not self._int0_in_service):
                        frame_snapshot = self._refresh_native_lanes(True)
                    else:
                        self._refresh_native_lanes()
            service_tail(_uc, elapsed, frame_snapshot)

        fused_board_tick = (os.environ.get("COURIER_NATIVE_PACKED_UART") == "1"
                            and type(self.timers) is TimerBlock
                            and getattr(self.timers, "_packed_board_tick", None) is not None)
        count_fused_board = fused_board_tick and os.environ.get("COURIER_COUNT_PACKED_UART") == "1"
        self._fused_board_polls = self._fused_board_uart_polls = 0
        fused_lane_xf = os.environ.get("COURIER_NATIVE_LANE_XF_SNAPSHOT") == "1"
        self._verify_lane_xf_snapshot = os.environ.get("COURIER_VERIFY_LANE_XF_SNAPSHOT") == "1"
        self._verified_lane_xf_checks = 0

        fast_service_on = (
            self.cpu_engine == "interpreter"
            and os.environ.get("COURIER_FAST_SERVICE", "1") != "0")

        def fast_service(_uc: Any, elapsed: int) -> bool:
            """`service_chunk` for the service in which nothing needs doing.

            Almost every one is: the DSP is clocked and the sources of
            interrupts have nothing to say, or the only thing they say is the
            DSP's frame edge, which is delivered here rather than by leaving
            the engine for the run loop and entering it again. Every
            test is the one the full service makes, in its order; this returns
            False, having changed nothing, when any of the first ones fails,
            and hands what is left of the service to the code it was taken
            from when a later one does.
            """
            if (
                not fast_service_static()
                or (self._serial_input_schedule
                    and self.instructions >= self._serial_input_schedule[0][0])
                or not self.dsp_bridge.clock_x86_fast(elapsed)
            ):
                return False
            fast_service_rest(_uc, elapsed)
            return True

        def fast_service_static() -> bool:
            """fast_service's tests of state only Python changes."""
            uart = self.uart
            return not (
                self.dsp_bridge is None or self.stop_requested or self.console is not None
                or self.quad_c50 is not None or self.quad_terminal is not None
                or self._serial_started or self._supervisor_23 or self._tick_owed
                or not self.emulate_interrupts
                or (uart is not None and ((uart.transmit_busy
                    and self._serial_transmit_quiet_until(self.instructions) is None)
                    or (uart.holding and self._serial_receive_quiet_until(
                        self.instructions) is None)))
                or (not mmio_batched[0] and mmio_batch_ok
                    and len(self.mmio_events) >= self.max_io_events)
            )

        def fast_service_rest(_uc: Any, elapsed: int) -> None:
            """fast_service once the DSP has been clocked."""
            uart = self.uart
            if self._lane_io is not None:
                self._refresh_native_lanes()
            # service_tail, with its tests made first.
            self._timer_poll_owed -= elapsed
            timer_poll = self._timer_poll_owed <= 0
            if timer_poll:
                self._timer_poll_owed += self._interrupt_poll_instructions
                instructions = self.instructions
                self.timers.tick(instructions)
                interrupts_on = bool(_uc.reg_read(UC_X86_REG_FLAGS) & 0x0200)
                tick_due = (
                    (self._rom_tick or self._quad_modem_tick) and self.tick_ms
                    and instructions - self._last_tick >= self.tick_ms * INSTRUCTIONS_PER_MS)
                if (
                    (self.dte_line._edge and self.timers.controller.enabled("int1"))
                    or tick_due
                    or self.int1_after_ms is not None
                    or (self.serial_rx and self._serial_receive_quiet_until(
                        self.instructions) is None)
                    or (uart is not None and uart.pending)
                    or self._external_interrupt_pending is not None
                    or self._int1_pending is not None
                    or self._timer_interrupt_pending is not None
                    or self.quad_usart is not None or self._quad_profile
                    or self._service_resume or self.cpu_fault is not None
                    or self.interrupt is not None
                    or (self.timers._pending and self.timers.pending_interrupt() is not None)
                ):
                    service_after_tick(_uc, elapsed, interrupts_on)
                    service_tail_suffix(_uc, elapsed)
                elif (
                    self._int0_pending is None and not self._int0_in_service
                    and interrupts_on
                    and self._frame_irq_due(instructions)
                    and self._int0_vector_installed(_uc)
                ):
                    # The DSP's frame edge, and nothing else: take it now.
                    self._consume_frame_irq(instructions)
                    self._int0_in_service = True
                    dispatch_interrupt(INT0_VECTOR, software=False)
                    _uc.redirect_is_free = True
                elif self._int0_pending is not None and interrupts_on:
                    service_after_tick(_uc, elapsed, interrupts_on)
                    service_tail_suffix(_uc, elapsed)
            elif (
                (self._rom_tick or self._quad_modem_tick) and self.tick_ms
                and self.instructions - self._last_tick >= self.tick_ms * INSTRUCTIONS_PER_MS
            ):
                service_tail_suffix(_uc, elapsed)
            if (not timer_poll and self._xf_frame_source()
                    and self._int0_pending is None and not self._int0_in_service
                    and _uc.reg_read(UC_X86_REG_FLAGS) & 0x0200
                    and self._frame_irq_due(self.instructions)
                    and self._int0_vector_installed(_uc)):
                self._consume_frame_irq(self.instructions)
                if timer_poll_static():
                    dispatch_interrupt(INT0_VECTOR, software=False)
                    _uc.redirect_is_free = True
                else:
                    self._int0_pending = INT0_VECTOR
                    _uc.emu_stop()
            if fixed_refresh[0] is not None:
                fixed_refresh[0]()

        def timer_poll_static() -> bool:
            """fast_service's timer-poll tests of state only Python changes,
            all coming out the way that leaves only the frame edge to take."""
            uart = self.uart
            return not (
                (self.dte_line._edge and self.timers.controller.enabled("int1"))
                or self.int1_after_ms is not None
                or (self.serial_rx and self._serial_receive_quiet_until(
                    self.instructions) is None)
                or (uart is not None and uart.pending)
                or self._external_interrupt_pending is not None
                or self._int1_pending is not None
                or self._timer_interrupt_pending is not None
                or self.quad_usart is not None or self._quad_profile
                or self._service_resume or self.cpu_fault is not None
                or self.interrupt is not None
                or (self.timers._pending and self.timers.pending_interrupt() is not None)
                or self._int0_pending is not None
            )

        def on_milestone_code(_uc: Any, address: int, _size: int, _data: Any) -> None:
            """Boot-stage edges and the board's completed-line handoff."""
            if self._profile3453 and address == self._profile3453.address(0x61D0C):
                if self._3453_parser_started:
                    self._3453_line_pending = False
                    self._3453_parser_started = False
                elif self._3453_line_pending and not self.online_mode:
                    # The board's attention receiver posts a completed line
                    # to this callback; raw UART injection bypasses it.
                    _uc.mem_write(ram(0x2AC), self._profile3453.command_callback.to_bytes(2, 'little'))
            milestone = self._milestone_addresses.get(address)
            if milestone is not None and milestone not in self.milestones:
                self.milestones.append(milestone)
                if milestone == "main-loop":
                    self.port_values.update(self.runtime_port_values)
                    if (
                        self.force_online
                        and self.dsp_bridge is not None
                        and not self.online_mode
                    ):
                        self.dsp_bridge.force_connected_event()
                        self.online_mode = True
                        # The firmware result path is precisely what is being
                        # bypassed here, so provide the DTE-visible boundary
                        # explicitly rather than making --force-online silent.
                        for byte in b"\r\nCONNECT\r\n":
                            self._capture_serial(byte)
                        self.serial_trace.append("forced-data-mode")
            if fixed_refresh[0] is not None:
                fixed_refresh[0]()
            if milestone == "main-loop" and (
                not self._serial_started or serial_frontend_missing(_uc)
            ):
                # The selected UART board normally installs these near-call
                # vectors. With all unknown board-ID inputs reading high, the
                # firmware reaches its dispatcher without selecting a UART
                # variant, leaving null vectors that jump to the fatal entry.
                # Install the standard command-mode RX, empty-TX, and no-op
                # acknowledge callbacks only when board discovery left them
                # unset.
                #
                # A reset - ATZ, or a profile reload - rebuilds this table
                # from the same board-less defaults, so the stand-in has to
                # go back in every time the firmware returns to its main loop
                # without it. Installing it once left the DTE deaf for the
                # rest of the session after the first ATZ.
                serial_callbacks = (
                    ((0x2A8, 0xAE9B), (0x2AA, 0x1FB2), (0x2AE, 0xA420))
                    if self._alternate_supervisor
                    else (
                        ((0x2A8, 0xAEED), (0x2AA, 0x18F5), (0x2AE, 0x9138))
                        if self._supervisor_23
                        else ((0x2A8, 0xACDF), (0x2AA, 0x1FCE), (0x2AE, 0x2088))
                    )
                )
                for pointer, fallback in serial_callbacks:
                    if pointer == 0x2AE and self._profile3453:
                        fallback = self._profile3453.empty_callback
                    if bytes(_uc.mem_read(ram(pointer), 2)) == b"\x00\x00":
                        _uc.mem_write(ram(pointer), fallback.to_bytes(2, "little"))
                        if pointer == 0x2AA:
                            self._serial_tx_callback = fallback
                        self.serial_trace.append(f"callback {pointer:03x}={fallback:04x}")
                if self._terminal_attached:
                    if self._alternate_supervisor:
                        # 2.2.05 moved the command collector one byte block:
                        # its RX callback tests [0x1d16].6 and compares the
                        # terminator against [0x0903].
                        _uc.mem_write(0x0903, b"\x0d")
                        collector_state = bytes(_uc.mem_read(0x1D16, 1))[0]
                        _uc.mem_write(0x1D16, bytes((collector_state | 0x40,)))
                    if self._supervisor_23:
                        # 2.3's RX callback compares the received byte with
                        # this firmware-owned command terminator before it
                        # dispatches the line parser. The board setup normally
                        # supplies CR; the XMF lacks that EEPROM/peripheral
                        # initialization path.
                        _uc.mem_write(ram(0x0905), b"\x0d")
                        command_state = bytes(_uc.mem_read(ram(0x1D26), 1))[0]
                        _uc.mem_write(ram(0x1D26), bytes((command_state | 0x40,)))
                    flag_address = ram(0x1D26) if self._profile3453 else 0x1CEE
                    command_flags = bytes(_uc.mem_read(flag_address, 1))[0] | 0x40
                    _uc.mem_write(flag_address, bytes((command_flags,)))
                    # The 2.3 image enters its parser through the resident
                    # command entry at A7B0; older supervisors use A8D9.
                    ready_callback = (
                        0xA420 if self._alternate_supervisor
                        else 0xA7B0 if self._supervisor_23
                        else 0xA8D9
                    )
                    if self._profile3453:
                        ready_callback = self._profile3453.command_callback
                    _uc.mem_write(ram(0x2AC), ready_callback.to_bytes(2, "little"))
                    self.serial_trace.append(f"callback 2ac={ready_callback:04x}")
                self._serial_started = self._payload_hooks
                self._serial_tx_pump = not self.serial_rx
                self._serial_empty_probes = 0
                self._serial_cooldown = 512

        def on_code(_uc: Any, address: int, _size: int, _data: Any) -> None:
            """Per-instruction work, registered only when something needs it.

            The diagnostics are opt-in, and the address ring and the
            previous-address record are only read by paths that a run
            without serial input or a DSP-paced tick never takes. See
            `_needs_code_hook`.
            """
            # These two are keyed on the instruction that ran *before* this
            # one, so they have to see every instruction. An ISR's iret lands
            # on its return target, which is an ordinary address nowhere near
            # _HOT_ADDRESSES - so they cannot live in on_hot_code, whose
            # ranged registration and `if not hot: return` only ever let a hot
            # address through. They did live there between 8a6067e and this
            # commit, which left the DTE deaf: the serial ISR never finished,
            # so no command was ever parsed.
            physical_address = address
            address = self._pc_canonical.get(address, address)
            if self._serial_in_handler and (
                address in (0x5D613, 0x5D650, 0x5D656)
                or (self._supervisor_23 and address in (0x59BF2, 0x59C35))
                or self._previous_address in (
                    0x5D608, 0x5D613, 0x5D640, 0x5D650, 0x5D656,
                )
                or (
                    self._supervisor_23
                    and self._previous_address in (0x59BEB, 0x59BF2, 0x59C2F, 0x59C35)
                )
            ):
                previous = (self._profile3453.address(self._previous_address)
                            if self._profile3453 else self._previous_address)
                self.serial_trace.append(f"iret {previous:05x}")
                callbacks = bytes(_uc.mem_read(self._serial_callbacks, 6))
                rx_callback = int.from_bytes(callbacks[:2], "little")
                tx_callback = int.from_bytes(callbacks[2:4], "little")
                command_callback = int.from_bytes(callbacks[4:6], "little")
                command_state = (bytes(_uc.mem_read(ram(0x1D26), 7)) if self._profile3453
                                 else bytes(_uc.mem_read(0x1CEE, 7)))
                self.serial_trace.append(
                    f"state rxcb={rx_callback:04x} txcb={tx_callback:04x} "
                    f"cmdcb={command_callback:04x} "
                    f"flags={command_state[0]:02x} len={command_state[6]:02x}"
                )
                if command_callback == 0xA910:
                    discard_line_without_attention(_uc)
                self._serial_in_handler = False
                self._serial_irq_mode = None
                self._serial_cooldown = 128 if self.serial_rx else 512
            if self._timer_in_handler and self._previous_address in _MAILBOX_IRET_PCS:
                # 6EEFA is the 3453 post-carrier mailbox ISR's IRET, selected
                # by the guest's tag-28 handler (BC physical 6ED9A).
                # 677F1 is the 2.3.x mailbox ISR's IRET. Keeping this latch
                # set after it returns suppresses the separate board tick.
                self._timer_in_handler = False
                self._timer_cooldown = TIMER_IRQ_INSTRUCTION_PERIOD
                if self.tick_source == "dsp":
                    # One tick per DSP frame, taken after that handler's own
                    # iret so the two never nest.
                    self._tick_owed = True
            self._previous_address = address
            address = physical_address
            if self._code_observer is not None:
                self._code_observer(address)
            if self.pc_watch and address in self.pc_watch:
                name = self.pc_watch[address]
                self.pc_watch_counts[name] += 1
                # Every hit is counted; only the first few of each carry the
                # registers, which is what keeps a hot address from filling
                # the report with its own repetition.
                if self.pc_watch_counts[name] <= PC_WATCH_SAMPLES:
                    ax = _uc.reg_read(UC_X86_REG_AX)
                    si = _uc.reg_read(UC_X86_REG_SI)
                    ds = _uc.reg_read(UC_X86_REG_DS)
                    record = {
                        "name": name,
                        "pc": f"{address:05x}",
                        "instructions": self.instructions,
                        "ax": f"{ax:04x}",
                        "al": f"{ax & 0xFF:02x}",
                        "bx": f"{_uc.reg_read(UC_X86_REG_BX):04x}",
                        "cx": f"{_uc.reg_read(UC_X86_REG_CX):04x}",
                        "dx": f"{_uc.reg_read(UC_X86_REG_DX):04x}",
                        "si": f"{si:04x}",
                        "flags": f"{_uc.reg_read(UC_X86_REG_FLAGS):04x}",
                        "cs": f"{_uc.reg_read(UC_X86_REG_CS):04x}",
                    }
                    # At a routine's entry the top of stack is its return
                    # address, which is what names the caller. Both a near
                    # offset and the segment above it are recorded; which of
                    # the two applies depends on how the routine was called.
                    try:
                        stack = (_uc.reg_read(UC_X86_REG_SS) << 4) + _uc.reg_read(UC_X86_REG_SP)
                        raw = bytes(_uc.mem_read(stack, 4))
                        record["ret_off"] = f"{int.from_bytes(raw[0:2], 'little'):04x}"
                        record["ret_seg"] = f"{int.from_bytes(raw[2:4], 'little'):04x}"
                    except Exception:
                        pass
                    # A string the routine is about to parse is the argument
                    # that decides the dispatch, so capture a little of it.
                    try:
                        text = bytes(_uc.mem_read((ds << 4) + si, 12))
                        record["at_si"] = text.decode("latin-1")
                    except Exception:
                        pass
                    self.pc_watch_events.append(record)
            if self.track_executed:
                self.executed[address] += 1
            self.last_addresses.append(address)


        def on_in(_uc: Any, port: int, size: int, _data: Any) -> int:
            sync_device_time()
            if self.quad_c50 is not None:
                answered = self.quad_c50.read(port, size)
                if answered is not None:
                    self._record_io("in", port, size, answered, current_pc())
                    return answered
            if self.quad_board is not None:
                answered = self.port_values.get(port)
                if answered is None:
                    answered = self.quad_board.read(port, size)
                if answered is not None:
                    self._record_io("in", port, size, answered, current_pc())
                    return answered
            if self.quad_usart is not None:
                answered = self.quad_usart.read(port, size)
                if answered is not None:
                    self._record_io("in", port, size, answered, current_pc())
                    return answered
            mask = (1 << (size * 8)) - 1
            if self._serial_started and port == 0 and size == 1:
                value = self.output_latches.get(0, 0) & ~0x08
                if self._serial_irq_mode == "rx" and self.serial_rx:
                    value |= 0x08
                if len(self.serial_trace) < 64:
                    self.serial_trace.append(
                        f"status {value:02x} mode={self._serial_irq_mode} pc={current_pc():05x}"
                    )
            elif (
                self._serial_started
                and port == 0x0A
                and size == 1
                and self._serial_irq_mode == "rx"
                and self.serial_rx
            ):
                terminal_value = self.serial_rx.popleft()
                if self.online_mode:
                    self.data_rx_bytes += 1
                    if len(self.serial_trace) < MAX_SERIAL_TRACE_EVENTS:
                        self.serial_trace.append(f"data-rx {terminal_value:02x}")
                value = serial_wire_value(terminal_value)
                if not self.online_mode and (self._alternate_supervisor or self._supervisor_23):
                    if terminal_value in (10, 13):
                        if self._profile3453:
                            self._3453_line_pending = True
                        line = bytes(self._alternate_line)
                        if self._alternate_supervisor:
                            # The 2.2.05 supervisor retains the legacy
                            # command parser's buffer even though its flash
                            # boundary moved.  Keep both observed aliases in
                            # sync until the callback table selects the
                            # parser; the firmware still owns parsing/results.
                            bounded = line[:0x3C]
                            parsed = attention_body(bounded)
                            if parsed is not None:
                                bounded = parsed
                            _uc.mem_write(0x1CF5, bounded + b"\x00\x00")
                            _uc.mem_write(0x1CF4, bytes((len(bounded),)))
                            _uc.mem_write(0x1D1D, bounded + b"\x00\x00")
                            _uc.mem_write(0x1D1C, bytes((len(bounded),)))
                            # The attention detector marks the completed
                            # line for the relocated command parser here.
                            _uc.mem_write(0x1D1A, b"\x01")
                            _uc.mem_write(0x2AC, (0xAAB2).to_bytes(2, "little"))
                        if self._supervisor_23:
                            _uc.mem_write(ram(0x1D2D), line[:0x3C] + b"\x00\x00")
                            _uc.mem_write(ram(0x1D2C), bytes((min(len(line), 0x3C),)))
                            # The 2.3 RX callback gates its terminator path
                            # on bit 6 of the command-state byte. The normal
                            # board front-end sets this while handing a line
                            # to the supervisor; the XMF path has no such
                            # front-end, so preserve the firmware contract
                            # explicitly before the callback runs.
                            state = bytes(_uc.mem_read(ram(0x1D26), 1))[0]
                            _uc.mem_write(ram(0x1D26), bytes((state | 0x40,)))
                        body = attention_body(line)
                        if body is not None:
                            self._accept_dte_attention(_uc)
                            if self.dsp_bridge is not None:
                                self.dsp_bridge.arm_dial_tones(body)
                            self._trace_serial(f"alternate attention body={body!r}")
                        self._alternate_line.clear()
                    else:
                        self._alternate_line.append(terminal_value)
                if (self._terminal_attached and not self.online_mode
                        and not self._alternate_supervisor and not self._supervisor_23
                        and not self._profile3453 and terminal_value in (10, 13)):
                    length = bytes(_uc.mem_read(0x1CF4, 1))[0]
                    line = bytes(_uc.mem_read(0x1CF5, min(length, 0x3C)))
                    # Remember an actual new DTE line, not a previous command
                    # body that happens to start with the letters AT.
                    attention_line_pending[0] = attention_body(line) is not None
                terminator = bytes(_uc.mem_read(0x8E3, 1))[0]
                self.serial_trace.append(
                    f"rx terminal={terminal_value:02x} wire={value:02x} "
                    f"terminator={terminator:02x} pc={current_pc():05x}"
                )
                echo_command_byte(_uc, terminal_value)
                if not self.serial_rx:
                    self._serial_tx_pump = True
            elif self.uart is not None and port == 0 and size == 1:
                # Port 0 is a read/write control latch on the ROM builds, and
                # the firmware treats it as one: 0x81703 does `in al,0 / and
                # al,33 / or al,40 / out 0,al`, keeping four bits of what it
                # read. Answering the open-bus 0xff forced 0x01, 0x02, 0x10
                # and 0x20 set on every such cycle, and left bit 0x08 - the
                # second serial port's receive-pending flag, tested at
                # 0x81d45 - reading as "a byte is waiting" forever.
                #
                # So: the output bits read back from the latch, the four
                # capability inputs keep the undriven high level, and 0x08
                # stays clear while nothing is attached to that port - the
                # byte it guards is read with `in al,0x0a` at 0x81d4f.
                value = (
                    PORT0_INPUTS
                    | (self.port0_latch & PORT0_OUTPUTS)
                ) & ~PORT0_RX_PENDING
            else:
                bridged = self.dsp_bridge.read(port, size) if self.dsp_bridge is not None else None
                value = self.port_values.get(port, bridged if bridged is not None else mask)
                if port in (0x10, 0x12, 0x14) and size == 1:
                    # A closed option switch pulls its latch input bit low.
                    value &= ~self.panel.dip_input(port, rom=self._rom_serial is not None)
                if port == 0x12 and size == 1:
                    # The ROM's latch table maps input selector 3 to port
                    # 0x12. Bit 6 is the active-low DTE DTR input: asserted
                    # DTR pulls it low, which opens the normal
                    # receive path instead of installing the discard callback.
                    if self._dtr_asserted:
                        value &= ~0x40
                    else:
                        value |= 0x40
                if self.panel.board_id is not None and port == 0x14 and size == 1:
                    # The identification scan at 0x5bfc6 reads its sense line
                    # here while holding one drive line low.
                    if self.panel.strap_sense():
                        value |= STRAP_SENSE_BIT
                    else:
                        value &= ~STRAP_SENSE_BIT
                if port == 0x14 and size == 1:
                    # The 2.x DTR monitor queries selector 0104 (port 14,
                    # bit 0) at BC 5AC98: set means DTR deasserted. Its kind<6
                    # path additionally checks the same active-low EB P1.6.
                    # The 302/403 resident ROM also reads selector 0104
                    # as active-low: its DTR state machine enters the
                    # suspended dispatcher (403 93DE) when the input is
                    # high and &D2 is selected. Keep the older XMF polarity.
                    active_low_dtr = self._supervisor_23 or self._rom_serial is not None
                    high = not self._dtr_asserted if active_low_dtr else self._dtr_asserted
                    if high:
                        value |= 0x01
                    else:
                        value &= ~0x01
                if port == RING_DETECT_PORT and size == 1:
                    # The answer machine polls the ring detector here with a
                    # direct `in al, 0x14` at 0x70fb4 and 0x70fc1. An idle
                    # subscriber line is not ringing, and leaving the bit
                    # floating high reads as a ring that never ends, which
                    # parks that state machine in its first state forever.
                    peer_ringing = bool(
                        self.dsp_bridge is not None
                        and self.dsp_bridge.line is not None
                        and self.dsp_bridge.line.peer_ringing
                    )
                    exchange_ringing = bool(
                        self.dsp_bridge is not None
                        and self.dsp_bridge.exchange is not None
                        and self.dsp_bridge.exchange.ringing
                    )
                    if (
                        peer_ringing
                        or exchange_ringing
                        or (self.ring is not None and self.ring.present(self.instructions))
                    ):
                        value |= RING_DETECT_BIT
                        if self._serial_input_pending:
                            # The line is ringing: the host may answer now.
                            self.serial_rx.extend(self._serial_input_pending)
                            self._serial_input_pending.clear()
                            self._terminal_connected = True
                            self._trace_serial("ring: released held AT input")
                    else:
                        value &= ~RING_DETECT_BIT
                if self.nvram is not None and port == 0x10 and size == 1:
                    # Board latch 0 reads back the settings EEPROM's ready and
                    # data-out pins; every other bit keeps its floating level.
                    value = (value & ~(NVRAM_INPUT_BITS)) | self.nvram.read_latch()
            value &= mask
            if (
                self.dsp_bridge is not None
                and getattr(self.dsp_bridge, "_completion_probe", False)
                and port in (0x20, 0x1C, 0x1E)
                and len(self.serial_trace) < 2048
            ):
                self.serial_trace.append(
                    f"call-gate in{port:02x}={value:04x} pc={current_pc():05x}"
                )
            self._record_io("in", port, size, value, current_pc())
            if port in (0x5C, 0x5E) and self.dsp_bridge is not None and len(self.serial_trace) < 2048:
                self.serial_trace.append(f"status-in {port:02x}={value:02x} pc={current_pc():05x}")
            return value

        def on_out(_uc: Any, port: int, size: int, value: int, _data: Any) -> None:
            sync_device_time()
            if self.quad_c50 is not None:
                self.quad_c50.write(port, size, value)
            if self.quad_board is not None and self.quad_board.write(port, size, value):
                self._record_io("out", port, size, value, current_pc())
                return
            if self.quad_usart is not None and self.quad_usart.write(port, size, value):
                self._record_io("out", port, size, value, current_pc())
                return
            mask = (1 << (size * 8)) - 1
            value &= mask
            self.output_latches[port] = value
            if self._lane_io is not None and port in self._lane_out_ports:
                self._lane_io.clear_seen(port)
            if self.uart is not None and port == 0 and size == 1:
                # 0x81703 raises bit 0x40 and drops it again in the next
                # instruction pair. Count the rising edges: the cadence is the
                # evidence about what it drives, and it is not the speaker.
                if value & PORT0_STROBE and not self.port0_latch & PORT0_STROBE:
                    self.port0_strobes += 1
                self.port0_latch = value
            pc = current_pc()
            self._record_io("out", port, size, value, pc)
            if size == 1:
                previous_hook = self.panel.off_hook
                self.panel.observe_write(port, value, pc, self.instructions)
                if (
                    self.dsp_bridge is not None
                    and self.panel.off_hook != previous_hook
                ):
                    # The hook relay is a board output like any other, so the
                    # line hears the seizure the firmware actually performed.
                    self.dsp_bridge.set_line_hook(self.panel.off_hook)
                    self._trace_serial(
                        f"hook {'off' if self.panel.off_hook else 'on'} pc={pc:05x}"
                    )
                if self.nvram is not None and port == 0x10:
                    self.nvram.write_latch(value)
            if 0xFF00 <= port <= 0xFFFF:
                # The boot block programs the peripheral control block through
                # I/O space, before the relocation register moves it into
                # memory, so the same model has to see both.
                self.timers.write(port, size, value, self.instructions)
                update_flash_mapping(port, size, value)
            if self.dsp_bridge is not None:
                self.dsp_bridge.write(port, size, value, pc)
            if port in self.uart_ports:
                self._capture_serial(value)
            # OUT to the UART data register is TX regardless of which IRQ
            # reason the harness requested; an RX IRQ can find RX empty.
            if (
                self._serial_started
                and port == 0x0A
                and size == 1
            ):
                terminal_value = serial_wire_value(value & 0xFF)
                if terminal_value == 0xFF:
                    self.serial_trace.append(f"tx-idle pc={current_pc():05x}")
                    self._serial_empty_probes += 1
                    # Online receive data can arrive long after the last DTE
                    # input. Keep servicing the genuine TX-empty ISR instead
                    # of permanently stopping after three idle probes.
                    self._serial_tx_pump = self.online_mode or self._serial_empty_probes < 3
                    self._serial_cooldown = 4096
                else:
                    if self.online_mode:
                        self.data_tx_bytes += 1
                    self.serial_trace.append(f"tx {terminal_value:02x} pc={current_pc():05x}")
                    self._capture_serial(terminal_value)
                    self._serial_empty_probes = 0
                    self._serial_tx_pump = True

        def service_parameter_flash(_uc: Any) -> bool:
            """Answer the boot block's flash call, which an XMF lacks.

            BL carries the service letter and ES selects the sector. Only the
            two the parameter store uses are answered; anything else is left
            to stop the run, because a guessed answer to a firmware-update
            service would corrupt an image rather than fail visibly.
            """
            if self.parameter_flash is None:
                return False
            service = _uc.reg_read(UC_X86_REG_BX) & 0xFF
            if service not in (SERVICE_ERASE, SERVICE_WRITE):
                return False
            physical = (_uc.reg_read(UC_X86_REG_ES) << 4) & 0xFFFFF
            if not SECTOR_BASE <= physical < SECTOR_BASE + FLASH_SIZE:
                return False
            offset = physical - SECTOR_BASE
            if service == SERVICE_ERASE:
                start, size = self.parameter_flash.erase_sector(offset)
                _uc.mem_write(SECTOR_BASE + start, bytes([0xFF] * size))
                self._trace_serial(f"flash erase sector {start // SECTOR_SIZE}")
            else:
                target = offset + _uc.reg_read(UC_X86_REG_DI)
                if not 0 <= target < FLASH_SIZE - 1:
                    return False
                value = _uc.reg_read(UC_X86_REG_AX) & 0xFFFF
                programmed = self.parameter_flash.program_word(target, value)
                _uc.mem_write(
                    SECTOR_BASE + target, programmed.to_bytes(2, "little")
                )
                _uc.reg_write(UC_X86_REG_DI, (_uc.reg_read(UC_X86_REG_DI) + 2) & 0xFFFF)
            # Both report success by returning with carry clear; the writer
            # at 0x7dfb3 abandons the sector on carry.
            _uc.reg_write(
                UC_X86_REG_FLAGS, _uc.reg_read(UC_X86_REG_FLAGS) & ~0x0001
            )
            return True

        def on_interrupt(_uc: Any, number: int, _data: Any) -> None:
            if number == self.hardware_map.flash_service_vector and service_parameter_flash(_uc):
                # The hook already reports IP past the `int`, so resuming
                # from here is resuming after the call the service answered.
                self._service_resume = True
                _uc.emu_stop()
                return
            # A CPU fault pushes the address of the faulting instruction,
            # not the one after it, so it cannot go out as a software
            # interrupt. The interpreter sets `fault` to say which it is.
            if getattr(_uc, "fault", None) is not None:
                self.cpu_fault = number
                _uc.fault = None
                _uc.emu_stop()
                return
            self.interrupt = number
            _uc.emu_stop()

        native_board_irq = os.environ.get("COURIER_NATIVE_BOARD_IRQ") == "1"
        count_native_board_irq = native_board_irq and os.environ.get("COURIER_COUNT_BOARD_IRQ") == "1"
        self._native_board_irqs = self._native_board_irq_fallbacks = 0

        def dispatch_interrupt(number: int, *, software: bool = True,
                               fault: bool = False) -> int:
            """Take a real-mode software interrupt through the vector table.

            The ROM's boot block copies itself over the bottom of memory, so
            the first 0x400 bytes of that copy are the vector table it then
            enters through.
            """
            if (native_board_irq and not software and not fault
                    and self.cpu_engine == "interpreter" and self._rom_link_errors is None
                    and uc._native is not None):
                pc = uc._native.dispatch_board_irq(uc, number)
                if pc is not None:
                    self._track_external_interrupt(number)
                    if count_native_board_irq:
                        self._native_board_irqs += 1
                    return pc
                if count_native_board_irq:
                    self._native_board_irq_fallbacks += 1
            ip = uc.reg_read(UC_X86_REG_IP)
            cs = uc.reg_read(UC_X86_REG_CS)
            ss = uc.reg_read(UC_X86_REG_SS)
            sp = uc.reg_read(UC_X86_REG_SP)
            flags = uc.reg_read(UC_X86_REG_FLAGS) & 0xFFFF
            # `int n` is two bytes and resumes after itself; a hardware
            # interrupt resumes at the instruction it interrupted.
            resume = (ip + 2) & 0xFFFF if software else ip
            for value in (flags, cs, resume):
                sp = (sp - 2) & 0xFFFF
                uc.mem_write((ss * 16 + sp) & 0xFFFFF, value.to_bytes(2, "little"))
            uc.reg_write(UC_X86_REG_SP, sp)
            vector = bytes(uc.mem_read(number * 4, 4))
            offset = int.from_bytes(vector[:2], "little")
            segment = int.from_bytes(vector[2:], "little")
            if not software:
                # A CPU fault is not a controller request: nothing will EOI
                # it, so entering it here would leave a stale number for the
                # next EOI write to pop.
                if not fault:
                    self._track_external_interrupt(number)
                uc.reg_write(UC_X86_REG_FLAGS, flags & ~0x0200)
            uc.reg_write(UC_X86_REG_CS, segment)
            uc.reg_write(UC_X86_REG_IP, offset)
            return (segment * 16 + offset) & 0xFFFFF

        def on_mmio_read(_uc: Any, _access: int, address: int, size: int, _value: int, _data: Any) -> None:
            sync_device_time()
            if self.uart is not None:
                self.uart.advance(self.instructions, self.timers.timebase.cycles_per_instruction)
            self.mmio_counts[("read", address, size)] += 1
            # The hook runs before the read is satisfied, so a timer register
            # is answered by putting the modelled value where the read will
            # find it. Everything else in the control block stays plain memory.
            # Both of a ROM's DSP transfer routines escape every handshake
            # wait on timer 2's max count, so the acceleration that hands that
            # bit to a calibrated delay at its first poll would report a
            # transfer failure instead. The XMF supervisor's download loop has
            # the same collision, handled by address above.
            span = self._rom_transfer_span
            grant = span is None or not span[0] <= current_pc() < span[1]
            modelled = self.timers.read(
                address, size, self.instructions, grant=grant
            )
            if modelled is None and self.flash_bus is not None:
                modelled = self.flash_bus.read_register(address, size)
            if modelled is None and self.uart is not None:
                modelled = self.uart.read(address, size)
            if modelled is None and self._supervisor_23 and address == S0STS:
                # Update-payload TX is captured synchronously by the existing
                # DTE path. Its holding register is therefore empty on every
                # status read, including the dialer's flush at 593E2. Answer
                # the device register, not just the printf poll at 59435.
                modelled = int.from_bytes(_uc.mem_read(address, size), "little") | TRANSMIT_READY
            if modelled is not None:
                _uc.mem_write(address, modelled.to_bytes(size, "little"))
            elif (
                address == 0xFF5A
                and size == 1
                and self.dsp_bridge is not None
                and self.dsp_bridge.connected_event_queued
                and hasattr(self.dsp_bridge.core, "data")
                and self.dsp_bridge.core.data(0x039F) & 0x0100
            ):
                # The supervisor's 7a59:1e7c completion wait samples ASIC
                # latch ff5a. The C52 customer-ROM scheduler exposes the same
                # completion edge as ready bit 8 in data cell 039f.
                value = bytes(_uc.mem_read(address, size))[0] | 0x20
                _uc.mem_write(address, bytes((value,)))
                if len(self.serial_trace) < 2048:
                    self.serial_trace.append("call-gate ff5a=20")
            if address == 0xFF5A and self._supervisor_23:
                # The original kind<6 DTR monitor (BC 5AC91/5ACC4) samples
                # EB P1.6, not the ASIC GPIO ports used by the other UARTs.
                sampled = bytes(_uc.mem_read(address, size))
                pin = 0 if self._dtr_asserted else 0x40
                _uc.mem_write(address, bytes(((sampled[0] & ~0x40) | pin,)) + sampled[1:])
            if address == 0xFF5A and self.nvram is not None:
                # Present the chip's DO on the same pin 7 the driver samples.
                sampled = bytes(_uc.mem_read(address, size))
                bit = 0x80 if self.nvram.read_latch() & BIT_DATA else 0x00
                _uc.mem_write(address, bytes(((sampled[0] & 0x7F) | bit,)) + sampled[1:])
            if address == 0xFF5A and self.uart is not None:
                # Port 2 pin 5 is the physical serial receive line. Read the
                # wire at the instant the firmware looks at it: idle is mark,
                # and a character in progress is a start bit, eight data bits
                # and a stop bit spread over real time. Both revisions of this
                # board's firmware assemble that character with their own
                # timer, from routines 0x300 apart between the two images, and
                # neither needs to be recognised here for the level to be
                # right.
                sampled = bytes(_uc.mem_read(address, size))
                bit = 0x20 if self.dte_line.level(self.instructions) else 0x00
                _uc.mem_write(address, bytes(((sampled[0] & 0xDF) | bit,)) + sampled[1:])
            if (
                self.dsp_bridge is not None
                and getattr(self.dsp_bridge, "_completion_probe", False)
                and len(self.serial_trace) < 2048
            ):
                value = int.from_bytes(_uc.mem_read(address, size), "little")
                self.serial_trace.append(
                    f"call-gate mmio {address:04x}={value:04x} pc={current_pc():05x}"
                )
            if len(self.mmio_events) < self.max_io_events:
                value = int.from_bytes(_uc.mem_read(address, size), "little")
                self.mmio_events.append(MmioEvent("read", address, size, value, current_pc()))

        def on_mmio_write(_uc: Any, _access: int, address: int, size: int, value: int, _data: Any) -> None:
            sync_device_time()
            if self.uart is not None:
                self.uart.advance(self.instructions, self.timers.timebase.cycles_per_instruction)
            self.mmio_counts[("write", address, size)] += 1
            update_flash_mapping(address, size, value)
            if self.quad_board is not None:
                self.quad_board.write_register(address, size, value)
            self.timers.write(address, size, value, self.instructions)
            if address == 0xFF02 and not eoi_applied[0]:
                self._complete_external_interrupt(value)
            if address == self.hardware_map.dsp_reset_port and self.dsp_bridge is not None:
                # The board holds the C52 in reset through this bit, and a part
                # in reset drives nothing: its transfer interface reads back as
                # all ones. Both firmwares reset the coprocessor by pulsing the
                # bit low and then wait for that all-ones state - the ROM at
                # 8e3aa, the payload at 69c61 - so the bus floats on the edge
                # the board actually produces rather than at either of those
                # addresses. probe_transport models the same edge.
                #
                # This net is shared: DSP `RS` (pin 127) also reaches the
                # codec's RESET pin, so on the board every one of these pulses
                # resets the codec too and returns its registers to defaults.
                # Nothing below models that - see docs/asic-pinout.md.
                asserted = not value & self._dsp_reset_bit
                self.dsp_bridge.set_reset(asserted)
                self._dsp_in_reset = asserted
                # Measured P1.7 -> DSP INT1. Masking is the DSP's decision.
                self.dsp_bridge.set_cpu_int1(not bool(value & 0x0080))
                # The NMI line is the other CPU pin on this latch. A falling
                # edge is the kick; the part keeps everything it holds.
                nmi_low = not value & DSP_NMI_BIT
                if nmi_low and not self._dsp_nmi_low:
                    self.dsp_bridge.pulse_nmi()
                self._dsp_nmi_low = nmi_low
            if self.uart is not None:
                sent = self.uart.write(address, size, value)
                if sent is not None:
                    self._capture_serial(sent)
            elif self._supervisor_23 and address == S0TBUF:
                # The original foreground kick primes the EB transmitter
                # here (BC 5C943); subsequent byte-front-end IRQs use OUT 0A.
                # Capture the register, not a printf PC: that also observes
                # the online ring's first byte. In 7-bit framing bit 7 is the
                # firmware-generated parity bit, not terminal data.
                parity_framing = bytes(_uc.mem_read(ram(0x2712), 1))[0] == 0
                sent = value & self._dte_data_mask(0x7f if parity_framing else 0xff)
                if self.online_mode:
                    self.data_tx_bytes += 1
                self.serial_trace.append(f"tx-mmio {sent:02x} pc={current_pc():05x}")
                self._capture_serial(sent)
            if self.nvram is not None:
                # The ROM's EEPROM driver shares one data line on port 2 pin 7:
                # it drives the latch at ff5e while the direction bit in ff58 is
                # clear, then sets that bit and samples the same pin at ff5a.
                # Chip select and clock are ff56 bits 0x20 and 0x04. Translate
                # those into the latch encoding the 93C66 model already speaks.
                if address == 0xFF5E:
                    self._eeprom_data_in = bool(value & 0x80)
                elif address == 0xFF56:
                    latch = 0
                    if value & 0x20:
                        latch |= BIT_CHIP_SELECT
                    if value & 0x04:
                        latch |= BIT_CLOCK
                    if self._eeprom_data_in:
                        latch |= BIT_DATA
                    self.nvram.write_latch(latch)
            if len(self.mmio_events) < self.max_io_events:
                self.mmio_events.append(MmioEvent("write", address, size, value, current_pc()))

        def on_mem_watch(
            _uc: Any, _access: int, address: int, size: int, value: int, _data: Any
        ) -> None:
            if len(self.mem_watch_events) >= MEM_WATCH_EVENTS:
                self.mem_watch_events.pop(0)
            self.mem_watch_events.append({
                "address": f"{address:04x}",
                "size": size,
                "value": f"{value & 0xFFFF:04x}",
                "pc": f"{current_pc():05x}",
                "instructions": self.instructions,
            })

        def on_serial_tx_callback_write(
            _uc: Any, _access: int, _address: int, _size: int, _value: int, _data: Any
        ) -> None:
            # The firmware has rewritten the transmit callback - a board
            # discovery, a reset, or the front end taking it down. Drop the
            # cached word so the pump reads the new one.
            self._serial_tx_callback = None

        def on_dsp_queue_write(
            _uc: Any, _access: int, address: int, size: int, value: int, _data: Any
        ) -> None:
            # The board-command producer writes a pending word at 0x02ca or
            # entries in the 24-word ring at 0x02e0..0x030f. Keep this trace
            # separate from peripheral MMIO so the producer PCs survive long
            # runs whose ordinary I/O trace has already filled.
            pc = current_pc()
            source = ""
            if pc in (0x5D79E, 0x6B083):
                # These are the stores inside the pending-word and ring-queue
                # helpers. Their saved near return addresses identify the
                # actual command producers.
                sp = _uc.reg_read(UC_X86_REG_SP)
                ss = _uc.reg_read(UC_X86_REG_SS)
                stack_skip = 4 if pc == 0x5D79E else 6
                return_offset = int.from_bytes(
                    _uc.mem_read(((ss << 4) + sp + stack_skip) & 0xFFFFF, 2), "little"
                )
                cs = _uc.reg_read(UC_X86_REG_CS)
                caller = ((cs << 4) + return_offset) & 0xFFFFF
                source = f" caller={caller:05x}"
                if caller in (0x5D76A, 0x6B066):
                    outer_skip = stack_skip + 2
                    outer_offset = int.from_bytes(
                        _uc.mem_read(((ss << 4) + sp + outer_skip) & 0xFFFFF, 2),
                        "little",
                    )
                    outer_segment = cs
                    if caller == 0x5D76A:
                        outer_segment = int.from_bytes(
                            _uc.mem_read(
                                ((ss << 4) + sp + outer_skip + 2) & 0xFFFFF, 2
                            ),
                            "little",
                        )
                    source += (
                        f" producer={((outer_segment << 4) + outer_offset) & 0xFFFFF:05x}"
                    )
            self.dsp_queue_write_counts[
                f"pc={pc:05x}{source} address={address:04x} size={size} "
                f"value={value:0{size * 2}x}"
            ] += 1
            self.dsp_queue_writes.append(
                MmioEvent("write", address, size, value, pc)
            )
            if len(self.dsp_queue_writes) > self.max_io_events:
                del self.dsp_queue_writes[0]


        # The harness clock. Unicorn will say how big a basic block is but not
        # how many instructions are in it, so each distinct block is
        # disassembled once and counted; there are a few hundred in a run. The
        # block hook fires about once per three instructions instead of once
        # per instruction, and carries the periodic service with it.
        block_instructions: dict[tuple[int, int], int] = {}
        disassembler = None
        if _capstone is not None:
            disassembler = _capstone.Cs(_capstone.CS_ARCH_X86, _capstone.CS_MODE_16)

        def count_block(address: int, size: int) -> int:
            try:
                data = bytes(uc.mem_read(address, size))
            except Exception:
                return 1
            return max(1, sum(1 for _ in disassembler.disasm(data, address)))

        def on_block(_uc: Any, address: int, size: int, _data: Any) -> None:
            key = (address, size)
            count = block_instructions.get(key)
            if count is None:
                count = count_block(address, size)
                block_instructions[key] = count
            self.instructions += count
            if self.instructions >= self._next_service:
                elapsed = self.instructions - self._last_service
                self._last_service = self.instructions
                self._next_service = self.instructions + SERVICE_INSTRUCTIONS
                service_chunk(_uc, elapsed)

        def on_code_counting(_uc: Any, address: int, _size: int, _data: Any) -> None:
            """The clock and the service, one instruction at a time.

            The fallback for a build with no capstone to size a basic block
            with. Correct, and about four times slower.
            """
            self.instructions += 1
            if self.instructions >= self._next_service:
                elapsed = self.instructions - self._last_service
                self._last_service = self.instructions
                self._next_service = self.instructions + SERVICE_INSTRUCTIONS
                service_chunk(_uc, elapsed)

        def on_firmware_bank(_uc: Any, address: int, _size: int, _data: Any) -> None:
            nonlocal key_wait_tests
            mode = 'bootmodem' if address == 0x3FFF0 else 'normal'
            cold_entry = self._power_on_loader_active
            if mode == self.image.firmware_mode and not cold_entry:
                return
            from .firmware3453 import profile_for
            image = self.image.select_mode(mode)
            profile = profile_for(image)
            if profile is None:
                raise ValueError('no guarded execution profile for switched supervisor')
            # Memory mapping is driven by chip-select writes, not this PC.
            # The entry hook only selects the guarded DTE execution ABI.
            self._select_dte_framing(image.data)
            self.image = image
            self.hardware_map = courier_machine_map(image)
            self._profile3453 = profile
            self._pc_canonical = {actual: canonical for canonical, actual in profile.pc.items()}
            self._actual_hot_addresses = {profile.address(pc) for pc in _HOT_ADDRESSES}
            self._milestone_addresses = {profile.address(pc): 'main-loop' for pc in (0x61CE2, 0x61D0C)}
            self._serial_callbacks = profile.ram.get(0x2A8, 0x2A8)
            self._rom_transfer_span = (profile.address(0x66638)-0x100, profile.address(0x667B0)+0x180)
            self._serial_started = False
            self._3453_line_pending = False
            self._3453_parser_started = False
            self._serial_in_handler = False
            self._serial_irq_requested = False
            self._serial_irq_mode = None
            self._serial_tx_callback = None
            self._serial_tx_pump = False
            self._int0_pending = None
            self._int0_in_service = False
            self._previous_address = None
            self.last_addresses.clear()
            self._alternate_line.clear()
            key_wait_tests = self._key_wait_tests()
            if self.dsp_bridge is not None:
                self.dsp_bridge.image = image
                self.dsp_bridge.expected_bootstrap = image.dsp_program_segments()[0][1]
            if cold_entry:
                self._power_on_loader_active = False
                self._power_on_state['selected_mode'] = mode
                self._power_on_state['loader_exit_instruction'] = self.instructions
            else:
                self._firmware_mode_switches.append({'mode': mode, 'instruction': self.instructions})
            self._trace_serial(f'firmware bank -> {mode}')

        def on_power_on_loader(_uc: Any, address: int, _size: int, _data: Any) -> None:
            # Observation only: the real loader computes the CRC over the
            # entire application and decides which far jump to execute.
            if not self._power_on_loader_active:
                return
            if address == 0xFFFF0:
                self._power_on_state['reset_vector_executed'] = True
            elif address == 0xFDE04:
                self._power_on_state['normal_crc_valid'] = not bool(_uc.reg_read(UC_X86_REG_FLAGS) & 1)
            elif address == 0xFDE08:
                self._power_on_state['boot_select_normal'] = bool(_uc.reg_read(UC_X86_REG_AX) & 0x40)

        if self._power_on_loader_active:
            for address in (0xFFFF0, 0xFDE04, 0xFDE08):
                uc.hook_add(UC_HOOK_CODE, on_power_on_loader, None, address, address)

        whole_flash = hasattr(self.image, 'select_mode')
        if whole_flash and self._profile3453:
            from .firmware3453 import PROFILES
            hot_addresses = {profile.address(pc) for profile in PROFILES.values() for pc in _HOT_ADDRESSES}
            milestone_addresses = {profile.address(pc) for profile in PROFILES.values() for pc in (0x61CE2, 0x61D0C)}
            uc.hook_add(UC_HOOK_CODE, on_firmware_bank, None, 0x3FFF0, 0x3FFF0)
            uc.hook_add(UC_HOOK_CODE, on_firmware_bank, None, 0x402E0, 0x402E0)
        else:
            hot_addresses = {self._profile3453.address(pc) for pc in _HOT_ADDRESSES} if self._profile3453 else _HOT_ADDRESSES
            milestone_addresses = self._milestone_addresses
        for _low, _high in _hot_hook_ranges(hot_addresses, _HOT_RANGE_GAP):
            uc.hook_add(UC_HOOK_CODE, on_hot_code, None, _low, _high)
        for _address in milestone_addresses:
            uc.hook_add(UC_HOOK_CODE, on_milestone_code, None, _address, _address)
        if self._needs_code_hook():
            uc.hook_add(UC_HOOK_CODE, on_code)
        # Complete ROM runs have hardware-facing UART and interrupt models and
        # normally need no per-instruction diagnostic state. Count their basic
        # blocks in a native hook: the equivalent Python callback crosses the
        # FFI boundary for almost every two guest instructions and is slower
        # than the emulation itself. Payload and diagnostic runs retain the
        # Python hook because their traces consume its per-block state.
        fast_rom_clock = bool(
            self.cpu_engine != "interpreter"
            and self._rom_tick
            and disassembler is not None
            and not self._needs_code_hook()
        )
        def native_service(total: int, elapsed: int) -> None:
            self.instructions = total
            self._last_service = total
            service_chunk(uc, elapsed)
            self._next_service = total + NATIVE_ROM_SERVICE_INSTRUCTIONS

        native_clock = (
            NativeX86Clock(
                uc, self.instructions,
                NATIVE_ROM_SERVICE_INSTRUCTIONS,
                native_service,
            )
            if fast_rom_clock else None
        )
        def sync_device_time() -> None:
            """Bring the instruction clock up to the access a device sees.

            The fast clocks only publish the count at each service, up to
            NATIVE_ROM_SERVICE_INSTRUCTIONS apart, so a register read between
            services was answered from the last one. The 80186 timer counts
            then stood still for up to 1024 instructions (~300 us): a pair of
            reads a few instructions apart returned the same count, and the
            403's V.42 link setup failed on it (A cleared down with reason
            0e). The per-instruction diagnostic hooks hid this by servicing
            every 64.
            """
            if native_clock is not None:
                self.instructions = native_clock.instructions
            elif self.cpu_engine == "interpreter":
                self.instructions = interpreter_instruction_base + uc.retired

        if self.cpu_engine == "interpreter":
            # Keep the scheduler deadline inside the interpreter's dispatch
            # loop. Crossing into Python once per instruction made normal ROM
            # execution behave like a tracing run; devices need service only
            # at this bounded interval.
            instruction_base = self.instructions - uc.retired
            interpreter_period = min(self._interrupt_poll_instructions,
                self._frame_irq_poll_instructions if self._xf_frame_source() else
                NATIVE_ROM_SERVICE_INSTRUCTIONS
                if self._rom_tick and not self._needs_code_hook() and not self._xf_frame_source()
                else SERVICE_INSTRUCTIONS)


            def interpreter_service(_uc: Any, retired: int, _data: Any) -> None:
                total = instruction_base + retired
                self.instructions = total
                elapsed = total - self._last_service
                self._last_service = total
                self._next_service = total + interpreter_period
                worker_arm[0] = True
                if fast_service_on and fast_service(_uc, elapsed):
                    return
                if inline_frame_irq:
                    in_full_clock_callback[0] = True
                    try:
                        service_chunk(_uc, elapsed)
                    finally:
                        in_full_clock_callback[0] = False
                    finish_deferred_frame(_uc)
                else:
                    service_chunk(_uc, elapsed)

            uc.instruction_clock_add(interpreter_period, interpreter_service)
        elif disassembler is not None and not fast_rom_clock:
            uc.hook_add(UC_HOOK_BLOCK, on_block)
        elif disassembler is None:
            uc.hook_add(UC_HOOK_CODE, on_code_counting)
        uc.hook_add(UC_HOOK_INSN, on_in, None, 1, 0, UC_X86_INS_IN)
        uc.hook_add(UC_HOOK_INSN, on_out, None, 1, 0, UC_X86_INS_OUT)
        uc.hook_add(UC_HOOK_INTR, on_interrupt)
        if (
            self.cpu_engine == "interpreter"
            and self.quad_c50 is None and self.quad_board is None
            and self.quad_usart is None
            and not self.io_watch
            and 0x14 not in self.uart_ports
            and (self.dsp_bridge is None
                 or not getattr(self.dsp_bridge, "asic_transparent", False))
        ):
            def apply_native_panel_writes(events: memoryview, count: int) -> None:
                # Port 0x14 is a front-panel latch: nothing but the lamp model
                # and the I/O tallies look at a write, and an IN of the port
                # reads the panel's inputs, not this latch. Replaying in order
                # before the next handled access keeps those identical; only
                # the instruction stamp and pc on the record are approximate.
                latch = self.panel.latches.get(0x14)
                end = count * 4
                if (latch is not None and not self.io_watch
                        and len(self.io_events) >= self.max_io_events
                        and bytes(events[2:end:4]).count(latch) == count
                        and bytes(events[0:end:4]).count(0x14) == count
                        and bytes(events[1:end:4]).count(0) == count):
                    # A polling loop rewriting the lamps it already shows:
                    # all the loop below would change is the tallies.
                    self.output_latches[0x14] = latch
                    self.io_counts[("out", 0x14, 1)] += count
                    self.panel.writes[0x14] = self.panel.writes.get(0x14, 0) + count
                    return
                for offset in range(0, count * 4, 4):
                    port = events[offset] | events[offset + 1] << 8
                    value = events[offset + 2]
                    self.output_latches[port] = value
                    self._record_io("out", port, 1, value, 0)
                    self.panel.observe_write(port, value, 0, self.instructions)

            # Neutral: the worker's native poll looks at the lamp writes still
            # waiting for this replay itself (see courier_worker_poll).
            uc.native_out_batch_add((), apply_native_panel_writes, byte_ports=(0x14,),
                                    neutral_ports=(0x14,))
        def install_worker_poll(bridge: Any) -> None:
            """Let the x86 engine run the services fast_service would take.

            See courier_emu/worker_poll.py. Python arms the native poll at the
            start of the batch after each service of its own, when every test
            fast_service makes of state only Python changes comes out the fast
            way, and sets a deadline before anything it cannot see coming: a
            timer's max count, the board tick, typed input, the end of the run.
            Whatever the engine hands back, the fields come back first.
            """
            from .worker_poll import NO_LATCH, STACK_SLOTS, WorkerPoll, first_instruction_at_tick

            poll = self._worker_poll = WorkerPoll()
            state = poll.state
            line_buffer_address = ctypes.addressof(state.line_buffer)
            timers = self.timers
            seen = [0]
            # These configuration fields cannot change within this run. Keep
            # timer/codec cadence and core-dependent counters in arm() below.
            frame_xf = self._xf_frame_source()
            state.instruction_base = instruction_base
            state.timer_poll_period = self._interrupt_poll_instructions
            state.frame_auto = self._adaptive_frame_cadence()
            state.frame_codec_samples = self._frame_codec_samples
            state.frame_xf = frame_xf
            state.int0_ok = bool(self._rom_tick)
            state.codec_present = bridge.codec is not None
            state.line_frame_instructions = LINE_FRAME_INSTRUCTIONS

            def first_instruction_at(tick: int) -> int:
                return first_instruction_at_tick(tick, timers.timebase.ticks_per_instruction)

            def arm() -> None:
                worker_arm[0] = False
                core = bridge.core
                quiet_sip = bridge.sip_clock_waiting(interpreter_period)
                if (core is None or len(self._interrupt_stack) > STACK_SLOTS
                        or not fast_service_static()
                        or not (quiet_sip or bridge.fast_clock_static())
                        or not timer_poll_static()):
                    return
                # Automatic XF native polling is limited to passes which do
                # not run either DSP or exchange work. Existing DSP-stepping
                # native XF polling still requires explicit opt-in.
                if frame_xf and worker_poll_mode != '1' and not quiet_sip:
                    return
                state.quiet_sip = quiet_sip
                state.quiet_laneio = self._lane_io.context if quiet_sip and self._lane_io else None
                deadlines = [instruction_limit - 2 * interpreter_period]
                if quiet_sip:
                    deadlines.extend((
                        self.instructions + bridge.batch - bridge._x86_ticks,
                        self.instructions + bridge.batch - bridge._exchange_instructions))
                if self._serial_input_schedule:
                    deadlines.append(self._serial_input_schedule[0][0])
                serial_until = self._serial_receive_quiet_until(self.instructions)
                if serial_until is not None:
                    deadlines.append(serial_until)
                transmit_until = self._serial_transmit_quiet_until(self.instructions)
                if transmit_until is not None:
                    deadlines.append(transmit_until)
                if (self._rom_tick or self._quad_modem_tick) and self.tick_ms:
                    deadlines.append(
                        self._last_tick + math.ceil(self.tick_ms * INSTRUCTIONS_PER_MS))
                for timer in timers.timers:
                    remaining = timer.ticks_to_max_count()
                    if remaining is not None:
                        deadlines.append(first_instruction_at(timer.origin + remaining))
                elide_until = max(0, min(deadlines))
                # The native poll itself yields at this boundary. If its very
                # first poll cannot commit, do not prepare a useless snapshot.
                if instruction_base + uc._clock_next >= elide_until:
                    return
                state.core = core.handle
                state.elide_until = elide_until
                state.last_service = self._last_service
                state.timer_poll_owed = self._timer_poll_owed
                state.last_frame = self._last_frame
                state.frame_instructions = self.frame_instructions
                state.frame_fallback = self._frame_fallback
                state.frame_codec_active = self._frame_codec_active
                same_frame_core = self._frame_xf_core is core
                state.frame_xf_seen = self._frame_xf_seen if same_frame_core else 0
                state.frame_xf_sample = self._frame_xf_sample if same_frame_core else 0
                state.frame_xf_generation = self._frame_xf_generation if same_frame_core else 0
                state.frame_xf_delivered = self._frame_xf_delivered
                state.frame_xf_coalesced = self._frame_xf_coalesced
                state.diagnostic_trace = (self._lane_io.context
                                          if self.trace_rom_link_errors and self._lane_io else None)
                state.int0_in_service = bool(self._int0_in_service)
                stack = self._interrupt_stack
                state.stack_depth = len(stack)
                for index, vector in enumerate(stack):
                    state.stack[index] = vector
                state.bridge_instructions = bridge._instructions
                state.probe_last = getattr(bridge, "_probe_clock_last", 0)
                state.codec_instructions = bridge._codec_instructions
                state.x86_ticks = bridge._x86_ticks
                state.batch = bridge.batch
                if quiet_sip:
                    # This mode cannot touch line/DSP state. Avoid copying a
                    # resampler/socket snapshot just to recognize IRQs before
                    # the next Python batch deadline.
                    state.physical_codec_rate = 0
                    latch = self.panel.latches.get(0x14)
                    state.panel_latch = NO_LATCH if latch is None else latch
                    state.frame_ok = 0
                    state.io_cursor = state.mmio_cursor = 0
                    state.dirty = 0
                    seen[0] = state.polls
                    state.armed = 1
                    return
                state.debt = bridge._dsp_cycle_debt
                state.cpi = bridge._dsp_cpi
                state.cycles_per_x86 = bridge.dsp_cycles_per_x86
                state.line_codec_last = bridge._line_codec_last
                state.line_skipped = bridge._line_service_skipped
                state.line_min_samples, state.line_max_skip = bridge.line_service_limits()
                physical_rate = (getattr(bridge, '_physical_codec_rate', bridge.codec_sample_rate())
                                 if bridge._exchange_tx_index else bridge.codec_sample_rate())
                state.physical_codec_rate = (round(physical_rate * 1000)
                    if getattr(bridge.line, 'codec_direct', False) else 0)
                state.boot_rom = bool(bridge.boot_rom_enabled)
                state.mailbox_writes = bridge._dsp_mailbox_writes
                state.overlay_active = bool(bridge._call_overlay_active)
                state.host_port = HOST_WORD_CELL
                state.loader_in_loop = core.pc() in C51_ROM_LOADER_LOOP
                state.loader_first = C51_ROM_LOADER_LOOP.start
                state.loader_end = C51_ROM_LOADER_LOOP.stop
                latch = self.panel.latches.get(0x14)
                state.panel_latch = NO_LATCH if latch is None else latch
                # The line service: the resampler's native state once it has
                # retuned, and where the exchange buffer and its counts stand.
                timed = getattr(bridge._codec_to_line, "_timed", None)
                # Codec-direct hardware must never enter the native 8 kHz
                # socket resampler. A null timed state makes the poll yield
                # to Python exactly when its codec batch becomes due.
                state.timed = (timed.handle if timed is not None
                               and not getattr(bridge.line, "codec_direct", False) else None)
                state.line_rate = float(LINE_RATE)
                state.line_frame_samples = LINE_FRAME_SAMPLES
                buffer = bridge._exchange_line_buffer
                if len(buffer) > len(state.line_buffer):
                    return
                state.line_buffer_count = len(buffer)
                if buffer:
                    seed = array("h", buffer)
                    ctypes.memmove(line_buffer_address, seed.buffer_info()[0], 2 * len(seed))
                state.tx_index = bridge._exchange_tx_index
                state.peak_codec = bridge._line_service["tx_peak_codec"]
                state.peak_line = bridge._line_service["tx_peak_line"]
                state.line_calls = state.tx_consumed = state.resampled = 0
                state.frame_ok = 0
                # Arming the frame exchange costs more than the frame saves
                # unless one is near: within about three line services.
                if native_frames and len(buffer) >= LINE_FRAME_SAMPLES - FRAME_ARM_MARGIN:
                    arm_frames(bridge)
                state.io_cursor = state.mmio_cursor = 0
                state.dirty = 0
                seen[0] = state.polls
                state.armed = 1

            FRAME_ARM_MARGIN = 48
            native_frames = os.environ.get("COURIER_NATIVE_FRAMES", "1") != "0"

            def arm_frames(bridge: Any) -> None:
                """The frame exchange, for a call that is through and steady."""
                line, daa, core = bridge.line, bridge.daa, bridge.core
                service = bridge._line_service
                registers = bridge._codec_registers_seen
                clock = bridge._codec_clock_seen
                state.frame_ok = 0
                state.frames_done = state.daa_samples = state.daa_line_state = 0
                state.tx_record_count = state.rx_record_count = state.rx_log_count = 0
                if not (
                    isinstance(line, LineLink) and line.connected and not line.audio_only
                    and LINE_WINDOW_FRAMES == 1 and not line._inbound and not line._presend
                    and (line.record_prefix is None
                         or (line._tx_record is not None and line._rx_record is not None))
                    and bridge._call_state == CALL_ANSWERED
                    and line.peer_off_hook and not line.peer_ringing
                    and line.peer_call_state <= CALL_ANSWERED
                    and service.get("call_state") == CALL_STATE_NAMES[CALL_ANSWERED]
                    and "rx_empty_connected" in service
                    and daa is not None and daa.off_hook
                    and daa.operation not in ("originate", "dialing")
                    and not bridge._peer_ring_last
                    and not bridge.legacy_carrier_fallback and not bridge._carrier_probe
                    and bridge.boot_rom_enabled
                    and hasattr(core, "queue_line_rx") and hasattr(core, "queue_codec_rx")
                    and hasattr(core, "codec_state") and not getattr(core, "closed", False)
                    and not getattr(core, "_si3034_codec", False)
                    and hasattr(bridge, "_codec_empty_seen")
                    and registers is not None and len(registers) == 9 and clock is not None
                ):
                    return
                state.socket_fd = line._socket.fileno()
                state.loss_gain = line.loss_gain
                budget = bridge.line_frame_budget
                state.frame_budget = ((1 << 64) - 1 if budget is None
                                      or bridge.on_line_frame_budget is None else budget)
                state.line_frame_period = LINE_FRAME_INSTRUCTIONS
                state.line_frames = line.frames
                state.frames_received = line.frames_received
                state.sent_frames = line._sent_frames
                state.sent_samples = line.sent_samples
                state.received_samples = line.received_samples
                state.peer_instructions = line.peer_instructions
                state.peer_off_hook = line.peer_off_hook
                state.peer_ringing = line.peer_ringing
                state.peer_call_state = line.peer_call_state
                for index, value in enumerate(registers):
                    state.codec_registers[index] = value
                state.codec_mclk, state.codec_rate_seen = clock
                state.codec_empty_seen = bridge._codec_empty_seen
                state.detector_present = bool(daa.detector_present)
                state.line_rx_peak = bridge._line_rx_peak
                state.codec_in_peak = bridge._codec_in_peak
                state.codec_handed_peak = bridge._codec_handed_peak
                state.codec_handed_at = bridge._codec_handed_at
                state.codec_handed_ever = bridge._codec_handed_ever
                state.codec_queue_peak = bridge._codec_queue_peak
                state.in_flight_length = len(bridge._codec_in_flight)
                state.record = line.record_prefix is not None
                state.frame_ok = 1

            def take_back_frames(bridge: Any) -> None:
                line, daa = bridge.line, bridge.daa
                line.frames = state.line_frames
                line.frames_received = state.frames_received
                line._sent_frames = state.sent_frames
                line.sent_samples = state.sent_samples
                line.received_samples = state.received_samples
                line.peer_instructions = state.peer_instructions
                line.peer_off_hook = bool(state.peer_off_hook)
                line.peer_ringing = bool(state.peer_ringing)
                line.peer_call_state = state.peer_call_state
                if state.record:
                    line._tx_record.writeframesraw(
                        array("h", state.tx_record[:state.tx_record_count]).tobytes())
                    line._rx_record.writeframesraw(
                        array("h", state.rx_record[:state.rx_record_count]).tobytes())
                bridge._line_service["drained_frames"] += state.frames_done
                bridge._line_tx_index = state.tx_index
                bridge._line_rx_peak = state.line_rx_peak
                bridge._codec_in_peak = state.codec_in_peak
                bridge._codec_handed_peak = state.codec_handed_peak
                bridge._codec_handed_at = state.codec_handed_at
                bridge._codec_handed_ever = state.codec_handed_ever
                bridge._codec_queue_peak = state.codec_queue_peak
                in_flight = bridge._codec_in_flight
                in_flight.extend(state.rx_log[:state.rx_log_count])
                while len(in_flight) > state.in_flight_length:
                    in_flight.popleft()
                daa.line_state = "ringing" if state.daa_line_state == 2 else "quiet"
                if state.daa_samples:
                    daa.generated_samples += state.daa_samples
                    daa.qualified_samples += state.daa_samples
                state.frames_done = state.daa_samples = state.daa_line_state = 0
                state.tx_record_count = state.rx_record_count = state.rx_log_count = 0

            def before_run() -> None:
                if worker_arm[0]:
                    arm()

            def after_run() -> None:
                state.armed = 0
                if state.presend_error:
                    # A frame the native service sent and took back: the
                    # harness's exchange of it must not send it again.
                    if bridge.line is not None:
                        bridge.line._presend = state.presend_error
                    state.presend_error = 0
                if not state.dirty:
                    return
                state.dirty = 0
                self._int0_in_service = bool(state.int0_in_service)
                self._interrupt_stack[:] = state.stack[:state.stack_depth]
                if state.polls == seen[0]:
                    return
                seen[0] = state.polls
                total = state.last_service
                self.instructions = total
                self._last_service = total
                self._next_service = total + interpreter_period
                self._timer_poll_owed = state.timer_poll_owed
                self._last_frame = state.last_frame
                self.frame_instructions = state.frame_instructions
                self._frame_codec_active = bool(state.frame_codec_active)
                if state.frame_xf:
                    self._frame_xf_core = bridge.core
                    self._frame_xf_seen = state.frame_xf_seen
                    self._frame_xf_sample = state.frame_xf_sample
                    self._frame_xf_generation = state.frame_xf_generation
                    self._frame_xf_delivered = state.frame_xf_delivered
                    self._frame_xf_coalesced = state.frame_xf_coalesced
                if state.quiet_sip:
                    bridge._exchange_instructions += state.bridge_instructions - bridge._instructions
                bridge._instructions = state.bridge_instructions
                bridge._codec_instructions = state.codec_instructions
                bridge._x86_ticks = state.x86_ticks
                if state.quiet_sip:
                    return
                bridge._dsp_cycle_debt = state.debt
                bridge._dsp_cpi = state.cpi
                bridge._line_service_skipped = state.line_skipped
                bridge._dsp_mailbox_writes = state.mailbox_writes
                if state.line_calls:
                    service = bridge._line_service
                    service["calls"] += state.line_calls
                    service["tx_consumed"] += state.tx_consumed
                    service["tx_index"] = state.tx_index
                    service["tx_peak_codec"] = state.peak_codec
                    service["tx_peak_line"] = state.peak_line
                    bridge._exchange_tx_index = state.tx_index
                    bridge._line_codec_last = state.line_codec_last
                    bridge._line_instructions = 0
                    bridge._exchange_line_buffer[:] = state.line_buffer[:state.line_buffer_count]
                    bridge._codec_to_line.converted += state.resampled
                    state.line_calls = state.tx_consumed = state.resampled = 0
                    if state.frames_done:
                        take_back_frames(bridge)

            def resume(_uc: Any, _total: int, code: int) -> None:
                # The native poll did the service up to and including the DSP
                # step; this is what fast_service does from there.
                if code == 3:
                    bridge.error = state.error.decode("utf-8", "replace")
                else:
                    bridge.finish_fast_clock(state.step_writes, bool(state.step_tdm))
                fast_service_rest(_uc, state.resume_elapsed)
                worker_arm[0] = True

            uc.native_before_run = before_run
            # These are sufficient rejection conditions, not a replacement
            # for arm's eligibility/deadline checks. Exact classes only: the
            # extension must not bypass a subclass's attribute dispatch.
            uc.native_before_run_gate = (
                (before_run, worker_arm, self,
                 ('_serial_started', 'online_mode', 'serial_rx'), deque)
                if type(self) is CourierMachine and type(bridge) is CourierDspBridge
                and os.environ.get('COURIER_NATIVE_ARM_GATE', '1') != '0' else None)
            uc.native_after_run = after_run
            uc.native_after_run_gate = (
                (after_run, *poll.after_run_gate) if poll.after_run_gate is not None else None)
            uc.native_poll = (poll.function, poll.context)
            uc.native_poll_resume = resume

        bridge = self.dsp_bridge
        if (
            self.cpu_engine == "interpreter"
            and bridge is not None
            and getattr(bridge, "boot_rom_enabled", False)
            and getattr(bridge, "board3453", None) is None
            and hasattr(bridge, "_lanes_live")
            # LaneHostIo uses the fixed ROM runtime lane layout. XMF's
            # download window ends at 0x4e, even on DSPs with a boot ROM;
            # those images must retain the regular bridge I/O callbacks.
            and all(port in bridge._lanes for port in range(
                LANE_FIRST_PORT, LANE_FIRST_PORT + 4 * LANE_BANKS, 2))
            and uc.native_enabled
        ):
            from .dsp import LaneHostIo, NativeC5x

            lane_io = self._lane_io = LaneHostIo()
            if self.trace_rom_link_errors:
                lane_io.set_recent()
            command_port = bridge.transfer.command_port
            lane_ports = range(LANE_FIRST_PORT, LANE_FIRST_PORT + 4 * LANE_BANKS)
            host_ports = bytearray(65536)
            for port in (command_port, LANE_RX_ACK_PORT, *lane_ports):
                host_ports[port] |= 1
            for port in (command_port, LANE_RX_ACK_PORT, *lane_ports[::2]):
                host_ports[port] |= 2
            # The host-port status and overlay-strobe registers: see
            # LaneHostIo.serve_mailbox. Only when the transfer protocol is not
            # itself using them as its command port.
            mailbox_ports = (
                getattr(bridge, "board3453", None) is None
                and self.quad_c50 is None and self.quad_board is None
                and self.quad_usart is None
                and 0x1C not in (command_port, LANE_RX_ACK_PORT)
                and 0x1E not in (command_port, LANE_RX_ACK_PORT)
                and getattr(bridge, "transfer_start_command", 4) != 0
                and 0 not in getattr(bridge, "_windows", {0: 0})
            )
            if mailbox_ports:
                for port in (0x1C, 0x1E):
                    host_ports[port] |= 3
            # Fixed for the run: what the answers further down depend on.
            runtime_static = (
                mailbox_ports and bridge.boot_rom_enabled
                and getattr(bridge.image, "supervisor_offset", 0) != 0x17BB0
            )
            overlay_static = mailbox_ports and command_port != 0x1E
            for index in range(2 * LANE_BANKS):
                strobe, lane = bridge._lanes[LANE_FIRST_PORT + 2 * index]
                lane_io.set_lane(index, bridge._windows[strobe], lane)
            # A mid-call overlay's half-block strobes: one OUT 1e per four
            # bytes, and each `2` commits a group to the C51 loader. Served in
            # Python they cost an engine exit apiece - about ten thousand in
            # a row, a 300 ms stall in a live call. COURIER_NATIVE_OVERLAY=0
            # leaves them to `bridge.write`.
            overlay_native = (
                overlay_static and bridge.boot_rom_enabled
                and os.environ.get("COURIER_NATIVE_OVERLAY", "1") != "0"
            )
            # COURIER_LANE_CAPTURE=PATH records the lanes' traffic to PATH
            # (16-byte records; LaneHostIo::record), appended at each flush.
            # `{pid}` in PATH separates the two ends of a `link` pair.
            self._lane_capture = os.environ.get("COURIER_LANE_CAPTURE", "").replace(
                "{pid}", str(os.getpid()))
            if self._lane_capture:
                open(self._lane_capture, "wb").close()
                lane_io.set_capture(True)
            # The boot download: the mask-ROM loader's strobes on the command
            # port and the window bytes on 58..5e, ~21k OUTs that each left
            # the engine. COURIER_NATIVE_BOOT=0 leaves them to `bridge.write`.
            boot_native = (
                bridge.boot_rom_enabled
                and bridge.transfer.mailbox_shares_window
                and all(port in bridge._lanes for port in DSP_RUNTIME_PORTS)
                and os.environ.get("COURIER_NATIVE_BOOT", "1") != "0"
            )
            if boot_native:
                lane_io.configure_boot(
                    dict(bridge._windows),
                    [(bridge._windows[bridge._lanes[port][0]], bridge._lanes[port][1])
                     for port in DSP_RUNTIME_PORTS],
                    first=bridge.transfer.first_strobe,
                    checksum=bridge.transfer.checksum_strobe)
                for port in DSP_RUNTIME_PORTS:
                    host_ports[port] |= 2
                bridge._native_boot = lane_io
            if overlay_native:
                lane_io.set_overlay_window(
                    bridge._windows[bridge.transfer.first_strobe],
                    first=bridge.transfer.first_strobe,
                    start=bridge.transfer_start_command,
                    strobes=tuple(bridge._windows))
                bridge._native_overlay = lane_io

            watched = bool(self.io_watch) or bridge.asic_transparent
            flagged = (command_port, LANE_RX_ACK_PORT, *lane_ports, 0x1C, 0x1E)
            applied: list[Any] = [None]
            applied_boot: list[Any] = [None]

            pending_lanes = (
                lane_io.has_pending if boot_native and overlay_native
                and os.environ.get("COURIER_COMBINED_LANE_POLL") == "1" else None
            )

            lane_snapshot = (
                lane_io.snapshot if boot_native and overlay_native
                and os.environ.get("COURIER_NATIVE_LANE_SNAPSHOT") == "1" else None
            )
            lane_xf_snapshot = (lane_io.snapshot_xf
                                if fused_lane_xf and lane_snapshot is not None else None)
            native_lane_snapshots = 0
            native_lane_xf_snapshots = 0

            def refresh_native_lanes(capture_frame=False):
                # What the native strobes did is replayed before anything here
                # reads the state they changed. Only reuse the sampled PC if
                # neither queue requires replay; errors take the old path too.
                nonlocal native_lane_snapshots, native_lane_xf_snapshots
                pc = None
                frame_snapshot = None
                if lane_snapshot is not None and type(bridge.core) is NativeC5x:
                    core = bridge.core
                    if capture_frame and lane_xf_snapshot is not None:
                        snapshot, count, generation = lane_xf_snapshot(core.handle)
                        if not snapshot & 0x30000:
                            frame_snapshot = (core, count, generation)
                            native_lane_xf_snapshots += 1
                    else:
                        snapshot = lane_snapshot(core.handle)
                    if not snapshot & 0x30000:
                        pc = snapshot & 0xFFFF
                        native_lane_snapshots += 1
                    else:
                        bridge._drain_native_boot()
                        bridge._drain_native_overlay()
                elif pending_lanes is None or pending_lanes():
                    bridge._drain_native_boot()
                    bridge._drain_native_overlay()
                served = (
                    not watched
                    and not bridge._completion_probe
                    # The first events are kept verbatim; the model only takes
                    # over once there is nothing left to record.
                    and len(self.io_events) >= self.max_io_events
                    and not (self.port_values
                             and any(port in self.port_values for port in flagged))
                )
                active = served and bridge.active
                state = (
                    bridge.core.handle if served else None,
                    served and (bridge._lanes_live() if pc is None else bridge._lanes_live(pc)),
                    runtime_static and active and bridge._runtime_mode
                    and not bridge._completion_probe,
                    bridge._runtime_pending is not None,
                    bool(bridge._runtime_inbound),
                    overlay_static and active
                    and not bridge._overlay_destination_pending,
                    bridge._overlay_status & 0xFF,
                )
                if boot_native:
                    boot = (
                        served and not bridge.active and bridge._loader_started,
                        served and not bridge.active,
                        bridge.bootstrap_target_size - len(bridge.bootstrap),
                    )
                    if boot != applied_boot[0]:
                        applied_boot[0] = boot
                        lane_io.set_boot_state(
                            strobes=boot[0], stores=boot[1], remaining=boot[2])
                if state != applied[0]:
                    lane_io.set_overlay_strobes(bool(overlay_native and state[5]))
                    applied[0] = state
                    lane_io.configure(
                        state[0], state[1],
                        command_port=command_port, ack_port=LANE_RX_ACK_PORT,
                        lane_first=LANE_FIRST_PORT, banks=LANE_BANKS,
                        dsp_first=LANE_DSP_FIRST, dsp_status=LANE_DSP_STATUS)
                    lane_io.configure_mailbox(
                        runtime=bool(state[2]), pending=state[3],
                        inbound=state[4], overlay=bool(state[5]),
                        overlay_status=state[6], zero_ok=bool(served and mailbox_ports),
                        status_cell=HOST_STATUS_CELL)
                return frame_snapshot

            # The panel's input latch at 0x14 reads as a function of a few
            # things only the harness can see. It works that out here and
            # hands the native model the answer, which stays good until a
            # panel port is written; every change to what it depends on goes
            # through a Python callback that publishes it again.
            panel_inputs_native = (
                self.quad_c50 is None and self.quad_board is None
                and self.quad_usart is None and self.ring is None
                and 0x14 not in (command_port, LANE_RX_ACK_PORT, 0x1C, 0x1E, *lane_ports)
                and not bridge.handles(0x14)
            )

            panel = self.panel
            # What the latch reads as before the board's own state is
            # applied: no switch is closed on it unless the run says so.
            base_14 = 0xFF & ~panel.dip_input(0x14, rom=self._rom_serial is not None)
            published = [None]    # the answer the native model was last given

            def panel_input_14() -> int | None:
                if 0x14 in self.port_values:
                    return None
                connected = self._terminal_connected
                if not connected and (self.serial_rx or self.console is not None):
                    # Reading the latch is what notices a terminal; leave
                    # that to the read.
                    return None
                line = bridge.line
                exchange = bridge.exchange
                if (line is not None and line.peer_ringing) or (
                        exchange is not None and exchange.ringing):
                    return None
                value = base_14
                if panel.board_id is not None:
                    if panel.strap_sense():
                        value |= STRAP_SENSE_BIT
                    else:
                        value &= ~STRAP_SENSE_BIT
                asserted = connected if self.terminal_dtr is None else self.terminal_dtr
                active_low_dtr = self._supervisor_23 or self._rom_serial is not None
                high = not asserted if active_low_dtr else asserted
                value = value | 0x01 if high else value & ~0x01
                return value & ~RING_DETECT_BIT & 0xFF

            def refresh_fixed_inputs(force: bool = False) -> None:
                answer = None
                if applied[0] is not None and applied[0][0] is not None:
                    answer = panel_input_14()
                # The native side only drops its copy when a panel port is
                # written, and those writes come back through `after_io` or
                # the panel replay, which both force.
                if force or answer != published[0]:
                    published[0] = answer
                    lane_io.set_fixed_input(0x14, answer)

            if panel_inputs_native:
                host_ports[0x14] |= 1
                for port in PANEL_PORTS:
                    host_ports[port] |= 2
                    lane_io.invalidate_on_write(port)
                fixed_refresh[0] = refresh_fixed_inputs

            self._lane_out_ports = frozenset(
                (command_port, LANE_RX_ACK_PORT, *lane_ports[::2], 0x1C, 0x1E,
                 *(DSP_RUNTIME_PORTS if boot_native else ())))
            self._refresh_native_lanes = refresh_native_lanes
            self._native_lane_snapshot_count = lambda: native_lane_snapshots
            self._native_lane_xf_snapshot_count = lambda: native_lane_xf_snapshots
            uc.native_host_io = (lane_io.function, lane_io.context, host_ports)
            if fixed_refresh[0] is not None:
                def after_io() -> None:
                    refresh_native_lanes()
                    refresh_fixed_inputs(True)
                uc.native_after_io = after_io
            else:
                uc.native_after_io = refresh_native_lanes
            refresh_native_lanes()
            worker_poll_mode = os.environ.get('COURIER_WORKER_POLL')
            if (fast_service_on and uc.native_enabled and worker_poll_mode != '0'
                    and (not self._xf_frame_source() or worker_poll_mode == '1'
                         or getattr(bridge, '_sip_line', None) is not None)):
                # SIP may elide only quiet, pre-batch passes automatically.
                # DSP-stepping native XF remains an explicit comparison.
                install_worker_poll(bridge)
        mmio = self.hardware_map.mmio
        dsp_queue = self.hardware_map.dsp_queue
        serial_callback = self.hardware_map.serial_callback
        if self.quad_line_kind is not None:
            def on_quad_identity_read(uc, access, address, size, value, user_data):
                # Chassis line-availability input used by f3691, f651d and
                # f86fd. Low bits: 0 dual/unspecified, 1 analogue, 2 digital.
                # Startup clears the RAM window; this external identity input
                # must remain visible afterwards. Preserve all other bits.
                if address <= 0xb4b5 < address + size:
                    previous = uc.mem_read(0xb4b5, 1)[0]
                    uc.mem_write(0xb4b5, bytes(((previous & ~3) | self.quad_line_kind,)))
            uc.hook_add(UC_HOOK_MEM_READ, on_quad_identity_read, None, 0xb4b5, 0xb4b5)
        uc.hook_add(UC_HOOK_MEM_READ, on_mmio_read, None, mmio.first, mmio.last)
        uc.hook_add(UC_HOOK_MEM_WRITE, on_mmio_write, None, mmio.first, mmio.last)
        uc.hook_add(
            UC_HOOK_MEM_WRITE, on_dsp_queue_write, None,
            dsp_queue.first, dsp_queue.last,
        )
        callback_ranges = ((0x2A6, 0x2A7), (0x2AA, 0x2AB)) if whole_flash else (
            (serial_callback.first, serial_callback.last),)
        for first, last in callback_ranges:
            uc.hook_add(UC_HOOK_MEM_WRITE, on_serial_tx_callback_write, None, first, last)
        if self.mem_watch is not None:
            uc.hook_add(
                UC_HOOK_MEM_WRITE, on_mem_watch, None, self.mem_watch[0], self.mem_watch[1]
            )
        if self.trace_rom_link_errors:
            from .rom_link_errors import RomLinkErrorObserver
            self._rom_link_errors = RomLinkErrorObserver(self, trace_lapm=self.trace_rom_lapm)
        status = "instruction-limit"
        error: str | None = None
        try:
            begin = self.image.entry_physical
            interpreter_instruction_base = self.instructions
            if self._resume_state is not None:
                # Turn-taking: this machine ran before, yielded, and is being
                # handed back. run() always builds a fresh Uc, so the previous
                # CPU state is written back into it and execution continues from
                # where it stopped instead of from the reset vector. Memory is
                # restored by the caller, which owns the channel it is shared
                # with; only the processor state belongs here.
                state = self._resume_state
                self._resume_state = None
                _x86 = self._x86_const
                for name, value in state["registers"].items():
                    uc.reg_write(getattr(_x86, f"UC_X86_REG_{name}"), value)
                self.instructions = state["instructions"]
                begin = state["pc"]
            while self.instructions < instruction_limit and not self.stop_requested:
                # A real 80186 wraps segment:offset addresses at 20 bits.  In
                # particular this firmware reaches F800:8000 (linear 1 MiB)
                # during startup and continues at physical zero.  Passing 1
                # MiB as Unicorn's optional stop PC terminates the run at that
                # boundary before Unicorn can apply real-mode wrapping.
                uc.emu_start(begin, 0, count=instruction_limit - self.instructions)
                if native_clock is not None:
                    self.instructions = native_clock.instructions
                elif self.cpu_engine == "interpreter":
                    self.instructions = interpreter_instruction_base + uc.retired
                # Unicorn returns after HLT. Modem schedulers use STI/HLT
                # between events; clocks and peripherals (including the DSP)
                # continue while the host CPU sleeps. Advance the same bounded
                # simulation clock, then deliver the interrupt after HLT.
                if (bytes(uc.mem_read((current_pc() - 1) & 0xfffff, 1)) == b"\xf4"
                        and uc.reg_read(UC_X86_REG_FLAGS) & 0x0200):
                    while self.instructions < instruction_limit and not self.stop_requested:
                        if (self._external_interrupt_pending is not None
                                or self._int0_pending is not None
                                or self._int1_pending is not None
                                or self._timer_interrupt_pending is not None
                                or self.uart is not None and self.uart.pending):
                            break
                        elapsed = min(SERVICE_INSTRUCTIONS, instruction_limit - self.instructions)
                        self.instructions += elapsed
                        service_chunk(uc, elapsed)
                        self._last_service = self.instructions
                        self._next_service = self.instructions + SERVICE_INSTRUCTIONS
                    # Both counting clocks only see executed instructions, and
                    # the next service sets self.instructions from them, so
                    # without this every halt rewound the 80186's timers and
                    # frame edges while the DSP kept the time. The Quad halts
                    # hundreds of times a run on the interpreter.
                    if native_clock is not None:
                        native_clock.advance(self.instructions - native_clock.instructions)
                    elif self.cpu_engine == "interpreter":
                        halted = self.instructions - (interpreter_instruction_base + uc.retired)
                        if halted > 0:
                            instruction_base += halted
                            interpreter_instruction_base += halted
                if self._service_resume:
                    # A flash service was answered in place of the boot
                    # block; resume at the instruction after its call.
                    self._service_resume = False
                    begin = current_pc()
                    continue
                if self.emulate_interrupts and self.cpu_fault is not None:
                    self.cpu_faults[self.cpu_fault] += 1
                    begin = dispatch_interrupt(self.cpu_fault, software=False, fault=True)
                    self.cpu_fault = None
                elif self.emulate_interrupts and self.interrupt is not None:
                    begin = dispatch_interrupt(self.interrupt)
                    self.interrupt = None
                    continue
                if self._external_interrupt_pending is not None:
                    begin = dispatch_interrupt(
                        self._external_interrupt_pending, software=False
                    )
                    self._external_interrupt_pending = None
                    continue
                if self._int0_pending is not None:
                    self._int0_in_service = True
                    begin = dispatch_interrupt(self._int0_pending, software=False)
                    self._int0_pending = None
                    continue
                if self.uart is not None and self.uart.pending:
                    begin = dispatch_interrupt(
                        self.uart.take_interrupt(), software=False
                    )
                    continue
                if self._int1_pending is not None:
                    begin = dispatch_interrupt(self._int1_pending, software=False)
                    self._int1_pending = None
                    continue
                if self._timer_interrupt_pending is not None:
                    begin = dispatch_interrupt(
                        self._timer_interrupt_pending, software=False
                    )
                    self._timer_interrupt_pending = None
                    self.timer_interrupts += 1
                    continue
                if not (self._serial_irq_requested or self._timer_irq_requested):
                    break
                if self._serial_irq_requested:
                    injected = inject_serial_interrupt()
                    if not injected:
                        self._serial_cooldown = 64
                        self._serial_irq_requested = False
                else:
                    injected = inject_timer_interrupt()
                    if not injected:
                        self._timer_cooldown = 64
                        self._timer_irq_requested = False
                begin = current_pc()
                if self._serial_in_handler:
                    self.serial_trace.append(f"resume {begin:05x}")
            if self.interrupt is not None:
                status = "software-interrupt"
            elif self.stop_requested:
                status = "stop-requested"
            elif self.instructions < instruction_limit:
                status = "stopped"
            elif "main-loop" in self.milestones:
                status = "main-loop"
        except UcError as exc:
            status = "emulation-error"
            error = str(exc)

        register_ids = {
            "ax": UC_X86_REG_AX,
            "bx": UC_X86_REG_BX,
            "cx": UC_X86_REG_CX,
            "dx": UC_X86_REG_DX,
            "si": UC_X86_REG_SI,
            "di": UC_X86_REG_DI,
            "bp": UC_X86_REG_BP,
            "sp": UC_X86_REG_SP,
            "cs": UC_X86_REG_CS,
            "ip": UC_X86_REG_IP,
            "ds": UC_X86_REG_DS,
            "es": UC_X86_REG_ES,
            "ss": UC_X86_REG_SS,
            "flags": UC_X86_REG_FLAGS,
        }
        registers = {name: uc.reg_read(reg) for name, reg in register_ids.items()}
        self._flush_native_io()
        # Physical PCM cannot wait for DSP snapshots/JSON after CPU execution
        # has stopped. End that external stream explicitly before reporting;
        # ordinary simulated lines have no such lifecycle operation.
        finish_stream = getattr(self.dsp_bridge.line, 'finish_stream', None) if self.dsp_bridge else None
        if finish_stream is not None:
            try:
                finish_stream()
            except (OSError, RuntimeError) as exc:
                error = error or str(exc)
        final_callbacks = bytes(uc.mem_read(self._serial_callbacks, 6))
        self.serial_trace.append(
            f"final callbacks[{self._serial_callbacks:03x}]="
            + ",".join(
                f"{int.from_bytes(final_callbacks[index:index + 2], 'little'):04x}"
                for index in range(0, 6, 2)
            )
        )
        serial_settings = (0x652, 0x92E, 0x92F, 0x8ED, 0x1FEC, 0x1CF0)
        self.serial_trace.append(
            "final settings="
            + ",".join(f"{address:04x}:{bytes(uc.mem_read(address, 1))[0]:02x}" for address in serial_settings)
        )
        if self.interrupt is not None:
            error = f"software interrupt {self.interrupt:#x}"
        bridge_result = asdict(self.dsp_bridge.status()) if self.dsp_bridge is not None else None
        if bridge_result is not None and isinstance(bridge_result.get('line'), dict):
            poll = getattr(self, "_worker_poll", None)
            bridge_result["line"]["native_worker_polls"] = int(poll.state.polls) if poll else 0
            bridge_result["line"]["native_worker_installed"] = poll is not None
            bridge_result["line"]["native_lane_io"] = self._lane_io is not None
            count = getattr(self, "_native_lane_snapshot_count", None)
            bridge_result["line"]["native_lane_snapshots"] = count() if count else 0
            count = getattr(self, "_native_lane_xf_snapshot_count", None)
            bridge_result["line"]["native_lane_xf_snapshots"] = count() if count else 0
            bridge_result["line"]["verified_lane_xf_checks"] = getattr(self, "_verified_lane_xf_checks", 0)
            if count_native_board_irq:
                bridge_result["line"]["native_board_irqs"] = self._native_board_irqs
                bridge_result["line"]["native_board_irq_fallbacks"] = self._native_board_irq_fallbacks
            if inline_frame_irq:
                bridge_result["line"]["inline_frame_irqs"] = self._inline_frame_irqs
                bridge_result["line"]["inline_frame_fallbacks"] = self._inline_frame_fallbacks
            if getattr(self, "_fused_board_polls", 0):
                bridge_result["line"]["fused_board_polls"] = self._fused_board_polls
                bridge_result["line"]["fused_board_uart_polls"] = self._fused_board_uart_polls
        if self.dsp_bridge is not None and self.dsp_tx_pcm:
            self.dsp_bridge.save_tx_pcm(self.dsp_tx_pcm)
        vector_data = bytes(uc.mem_read(0, 0x400))
        interrupt_vectors: dict[str, str] = {}
        for vector in range(256):
            offset = int.from_bytes(vector_data[vector * 4 : vector * 4 + 2], "little")
            segment = int.from_bytes(vector_data[vector * 4 + 2 : vector * 4 + 4], "little")
            if offset or segment:
                interrupt_vectors[f"{vector:#04x}"] = f"{segment:04x}:{offset:04x}"
        if self.dsp_bridge is not None:
            self.dsp_bridge.close()
        if native_clock is not None:
            native_clock.close()
        nvram_result = None
        if self.nvram is not None:
            nvram_result = self.nvram.status()
            self.nvram.save()
        flash_result = ({'format': '3453-flash', 'firmware_mode': self.image.firmware_mode,
                         'mode_switches': self._firmware_mode_switches,
                         'complete_flash': self.image.complete_flash}
                        if hasattr(self.image, 'firmware_mode') else None)
        if self.flash_bus is not None:
            if flash_result is None:
                flash_result = {}
            flash_result['bus'] = self.flash_bus.status()
        if flash_result is not None and self._power_on_state is not None:
            flash_result['power_on'] = self._power_on_state
        if self.parameter_flash is not None:
            parameters = self.parameter_flash.status()
            if flash_result is None:
                flash_result = parameters
            else:
                flash_result['parameters'] = parameters
            self.parameter_flash.save()
        console_result = None
        serial_trace = self.serial_trace
        if self.console is not None:
            console_result = self.console.summary()
            self.console.close()
            # A console session traces for as long as someone keeps typing,
            # so report its tail rather than an unbounded transcript.
            serial_trace = serial_trace[-MAX_SERIAL_TRACE_EVENTS:]
        return RunResult(
            status=status,
            instructions=self.instructions,
            registers=registers,
            milestones=self.milestones,
            io_events=self.io_events,
            mmio_events=self.mmio_events,
            dsp_queue_writes=self.dsp_queue_writes,
            dsp_queue_write_counts=dict(self.dsp_queue_write_counts.most_common()),
            io_event_count=sum(self.io_counts.values()),
            mmio_event_count=sum(self.mmio_counts.values()),
            io_summary=self._summarize(self.io_counts),
            port0_strobes=self.port0_strobes,
            output_latches={
                f"{port:#06x}": value for port, value in sorted(self.output_latches.items())
            },
            mmio_summary=self._summarize(self.mmio_counts),
            hot_addresses=self.executed.most_common(20),
            pc_watch=self.pc_watch_events,
            peek=self._peek_values(),
            rom_link_errors=self._rom_link_errors.status() if self._rom_link_errors else {},
            mem_watch=self.mem_watch_events,
            io_watch=self.io_watch_events,
            pc_watch_counts=dict(self.pc_watch_counts),
            last_addresses=list(self.last_addresses),
            serial_text=self.serial.decode("ascii", "backslashreplace"),
            serial_hex=self.serial.hex(),
            data_rx_bytes=self.data_rx_bytes,
            data_tx_bytes=self.data_tx_bytes,
            online_mode=self.online_mode,
            serial_truncated=self.serial_truncated,
            serial_bytes_total=self.serial_bytes_total,
            serial_input_remaining=len(self.serial_rx),
            serial_uart=self.uart.status() if self.uart else None,
            dte_input_timing=self._dte_input_timing.status(),
            serial_interrupts=self.serial_interrupts,
            timer_interrupts=self.timer_interrupts,
            ticks=self.ticks,
            serial_trace=serial_trace,
            console=console_result,
            accelerated_delays=self.accelerated_delays,
            error=error,
            dsp_bridge=bridge_result,
            supervisor_call_cells={
                f"{address:04x}": int.from_bytes(uc.mem_read(address, 2), "little")
                for address in (0x0158, 0x027B, 0x027C, 0x0941, 0x094E, 0x094F, 0x0950,
                                0x1CF0, 0x1CF1, 0x0681, 0x0682, 0x0683,
                                0x1C77, 0x0283, 0x0285, 0x026A, 0x0313,
                                0x031A, 0x0607, 0x0695, 0x0EA7, 0x0B7C,
                                # Original 403 disconnect cause is the low byte
                                # of 03d7; retain raw data for other ROMs.
                                0x0B7E, 0x0B88, 0x0A96, 0x033E, 0x03D7, 0x3424,
                                0x3CA4, 0x0298, 0x026E, 0x0B8E)
            },
            panel=self.panel.status(),
            nvram=nvram_result,
            flash=flash_result,
            ring=self.ring.status() if self.ring is not None else None,
            timers=self.timers.status(),
            timebase={
                **self.timebase.describe(),
                "identified": self.timers.timebase_pinned,
                "frame_instructions": self.frame_instructions,
                "frame_codec_samples": self._frame_codec_samples,
                "frame_cadence": ('dsp-xf' if self._frame_xf_core is not None else
                                  'fixed' if self._frame_hz is not None else
                                  'codec-derived' if self._frame_codec_active else 'legacy'),
                "frame_effective_hz": (self.timebase.cpu_clock_hz /
                    self.timebase.cycles_per_instruction / self.frame_instructions
                    if not self._xf_frame_source() else None),
                "interrupt_poll_instructions": self._interrupt_poll_instructions,
                "frame_irq_poll_instructions": (min(self._frame_irq_poll_instructions,
                    self._interrupt_poll_instructions) if self._xf_frame_source()
                    else self._interrupt_poll_instructions),
                **({'frame_irq_source': 'dsp-xf',
                    'frame_xf_seen': self._frame_xf_seen,
                    'frame_xf_delivered': self._frame_xf_delivered,
                    'frame_xf_coalesced': self._frame_xf_coalesced,
                    'interrupt_poll_instructions': self._interrupt_poll_instructions}
                   if self._xf_frame_source() else {}),
            },
            interrupt_vectors=interrupt_vectors,
        )

    def _flush_native_io(self) -> None:
        """Fold what the native port model served into the I/O tallies.

        Those accesses never reached `_record_io`; their counts and the last
        value written to each port are what everything downstream reads.
        """
        lane_io = self._lane_io
        if lane_io is None or not lane_io.context:
            return
        if getattr(self, "_lane_capture", None):
            with open(self._lane_capture, "ab") as capture:
                capture.write(lane_io.take_capture())
        reads, writes, last, seen = lane_io.take_counts()
        for port in range(256):
            if reads[port]:
                self.io_counts[("in", port, 1)] += reads[port]
            if writes[port]:
                self.io_counts[("out", port, 1)] += writes[port]
            if seen[port]:
                self.output_latches[port] = last[port]

    def _record_io(self, direction: str, port: int, size: int, value: int, pc: int) -> None:
        self.io_counts[(direction, port, size)] += 1
        if len(self.io_events) < self.max_io_events:
            self.io_events.append(IoEvent(direction, port, size, value, pc))
        if port in self.io_watch and len(self.io_watch_events) < IO_WATCH_EVENTS:
            self.io_watch_events.append({
                "direction": direction, "port": f"{port:02x}", "size": size,
                "value": f"{value:02x}", "pc": f"{pc:05x}",
                "instructions": self.instructions,
            })

    @staticmethod
    def _summarize(counts: Counter[tuple[str, int, int]]) -> dict[str, int]:
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return {
            f"{direction} {address:#06x}/{size}": count
            for (direction, address, size), count in ordered
        }
