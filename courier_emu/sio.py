"""The 386EX SIO channels, with a receive path.

The I-modem's command interface is SIO0 at ``0xf8f8``, driven entirely by
interrupt.  The firmware's own ISR is the evidence for every register decode
here.  Vector 0x23 -- IRQ3 on the master 8259, which the firmware unmasks --
points at ``0xb2aa2``, and that routine reads a port held in ``2600:e83a``,
tests bit 0 for "no interrupt pending", and dispatches on the remaining value
through a four-entry table at ``2600:e830``:

    iir 0 -> b2ac8   reads [e83e], tests 0x01/0x10/0x02   modem status
    iir 2 -> b2c84   clears a transmit-busy flag          holding register empty
    iir 4 -> b2c8d   reads [e840], optionally echoes it   received data
    iir 6 -> b2aec   reads [e83c], tests 0x10/0x08        line status

The four port variables are filled in at init and read back from a live run as
``fa f8 / fd f8 / fe f8 / f8 f8`` -- base+2, base+5, base+6, base+0 of a 16550
at ``0xf8f8``.  So the identification is the part's, not an assumption: IIR,
LSR, MSR, RBR/THR in their standard places.

The modem-status inputs are wired DCE-side.  The signal query at ``0xa5e0e``
selects MSR masks by logical signal: 0x0424 reads 0x80 or 0x20 depending on a
mode flag at ``[d2c3]``, and 0x8024 reads 0x10 -- that is DCD-or-DSR for "the
terminal is there" and CTS for flow control, i.e. the DTE's DTR and RTS
arriving on this part's inputs.  Asserting all three is what a connected,
ready terminal looks like; which of DCD and DSR a given board strap uses is
the flag's business, not ours, so both are asserted.
"""

from __future__ import annotations

from collections import deque

from .pit import INSTRUCTIONS_PER_SECOND
from typing import Any

# Register offsets from the channel base, with DLAB clear.
RBR = 0
THR = 0
IER = 1
IIR = 2
LCR = 3
MCR = 4
LSR = 5
MSR = 6
SCR = 7

LSR_DATA_READY = 0x01
LSR_TX_READY = 0x60  # holding register empty | shift register empty

IER_RX = 0x01
IER_THRE = 0x02
IER_LINE = 0x04
IER_MSR = 0x08

IIR_MODEM = 0x00
IIR_NONE = 0x01
IIR_THRE = 0x02
IIR_RX = 0x04

MSR_DELTA_CTS = 0x01
MSR_DELTA_DSR = 0x02
MSR_TERI = 0x04
MSR_DELTA_DCD = 0x08
MSR_CTS = 0x10
MSR_DSR = 0x20
MSR_RI = 0x40
MSR_DCD = 0x80

# A terminal that is plugged in and ready -- which on this board means the
# modem-status bits read *clear*, not set.
#
# The firmware's signal query at 0xa5e0e masks the MSR and then does `sete al`,
# so it reports a signal present when its bit reads 0; the matching set/clear
# routines at 0xa5ebf and 0xa5f2b drive the MCR the same way round, asserting a
# signal by clearing its bit. That is the inversion an external unit's RS-232
# transceivers put in the path.
#
# It is load-bearing, not cosmetic. With DSR reading 1 the firmware decides no
# terminal is attached and answers a bare AT but goes silent on anything
# longer: ATI7 prints nothing at all. With it reading 0, ATI7 prints its whole
# configuration profile.
TERMINAL_PRESENT = 0x00

LCR_DLAB = 0x80

MCR_DTR = 0x01
MCR_RTS = 0x02
MCR_OUT2 = 0x08
MCR_LOOPBACK = 0x10

MAX_SERIAL_BYTES = 64 * 1024

# Compatibility value for callers that explicitly request a fixed receive
# pacing. The default derives a complete character time from the divisor the
# guest programmes and the clock the board feeds the part.
RX_INSTRUCTIONS_PER_BYTE = 20000

# The board's two UART input clocks, and the rate ranges each one serves.
#
# Both are recovered from the firmware's own baud-rate table rather than
# assumed. The rate setter at 0xc7ae7 takes a rate code 1..12, indexes a
# twelve-word table at c774:04db, and writes that word into the divisor latch:
#
#     1 2 4 6 40 80 161 322 643 1286 2572 1782
#
# It also records 0x0c - code at [d1db], and the setup menu at 0xc0570 labels
# those display indices -- 5 is "4800 bps", 6 "9600", 7 "19200", 8 "38400",
# 9 "57600", 10 "115200". So code 1 is 230400 and code 11 is 300, and every
# divisor in the table is then exact:
#
#     code 1..4    230400 115200 57600 38400   ->  1 2 4 6         3.6864 MHz
#     code 5..11    19200 9600 4800 2400 1200 600 300
#                                  -> 40 80 161 322 643 1286 2572  12.3456 MHz
#
# Each group is exact to the rounding a divisor needs -- 12.3456 MHz over
# 16*4800 is 160.75 and the table holds 161, over 16*2400 is 321.5 and the
# table holds 322 -- and neither group fits the other's clock. Code 12's 1782
# has no menu entry and is not interpreted here.
#
# The setter picks between them itself: after loading the divisor it reads
# 0xf836, clears bit 1 for codes 1..4 and sets it for codes 5..12, and writes
# it back. That boundary is exactly the boundary between the two clocks, so
# bit 1 of 0xf836 is the board's UART clock select. (It is where the 386EX
# puts its serial configuration register, which is consistent, but the split
# is established by the table, not by the part number.)
UART_CLOCK_HIGH_RATES_HZ = 3_686_400   # 38400..230400, clock-select bit clear
UART_CLOCK_LOW_RATES_HZ = 12_345_600   # 300..19200, clock-select bit set
# The internal card's part is a 16550 on the host's ISA bus, not the 386EX's
# own SIO, so it runs on the PC-AT reference clock. The firmware's own rate
# table - eleven divisors at 0xb2be4, 1 2 3 6 12 24 48 96 192 384 - is that
# clock's: 115200 down to 300.
PC_AT_UART_CLOCK_HZ = 1_843_200

# The instruction clock, which is pit.py's now rather than a second opinion.
#
# This used to read ATI7's "Clock Freq 20.16Mhz" as the CPU's and put the CPU
# at 20,160,000 instructions a second. The board carries two oscillators and
# that is the other one: the 40.320M that clocks the ASIC and the DSP, halved,
# where the 386EX has its own 50.000M halved to 25 MHz
# (docs/imodem-board-map.md). Twenty million instructions a second off a
# 25 MHz 386 would be 1.24 cycles each.
#
# What that figure bought was a 9600-baud character at about 21,000
# instructions, which had been checked against this firmware and works. It
# still does, because what the firmware sees is the ratio of a character to
# the timer tick, and the tick was being measured against a different clock
# again - 2,500,000 - so a character was 0.84 ticks where it should be 0.104.
# One clock for both puts that right.
CPU_INSTRUCTIONS_PER_SECOND = INSTRUCTIONS_PER_SECOND

# An erased external firmware boot with stored framing uses 7E1: start,
# seven data bits, even
# parity, stop. It produces that frame from a transmitter it has programmed
# 8N1 (``LCR = 0x03``), which works because the two frames are the same bits
# in the same order - an 8N1 frame's eighth data bit sits exactly where a 7E1
# frame's parity bit sits, and both are ten bits long. Computing parity into
# the top bit and letting the part shift out eight "data" bits therefore puts
# a real 7E1 frame on the wire. Doing it in software rather than in the LCR is
# what lets the firmware offer every parity setting without touching the line
# format. The evidence is both halves agreeing: over a full banner-and-result-
# code stream 73 bytes of 73 carry correct even parity, and ATI4 states the
# link in words - "BAUD=9600 PARITY=E WORDLEN=7".
#
# The receive direction is the same technique in reverse: the firmware takes
# eight bits and masks the top one off, so the parity a terminal sends is
# accepted and discarded rather than checked.

# The DTE format is one two-bit configuration field, and the firmware derives
# both halves of the format from it. Its own ATI4 formatter is what names the
# values: the parity letter comes out of 0xc385d, which answers N for zero, M
# for one, O for two and E for three, and the word length comes out of 0xc3888,
# which answers 8 for zero and 7 for everything else. So there is no space
# parity here and no eight-bit-with-parity; zero is 8N1 and the rest are seven
# data bits with that parity above them.
#
# The transmitter at 0xa5047 agrees, and adds one case the field cannot
# express: it returns without touching the byte at all when the product-type
# cell's Internal bit is set, so an internal unit passes eight data bits
# whatever the field says. Otherwise it masks to seven bits, computes even
# parity into bit 7, and then adjusts bit 7 for mark, odd or none.
# See docs/imodem-at-interface.md.
NONE, MARK, ODD, EVEN = 0, 1, 2, 3

FRAMING_NAMES = {NONE: "8N1", MARK: "7M1", ODD: "7O1", EVEN: "7E1"}


def framing_of(setting: int, internal: bool) -> int:
    """The framing the firmware's two cells select, as it reads them."""
    if internal:
        return NONE
    return setting if setting in (NONE, MARK, ODD) else EVEN


def framed(value: int, framing: int = EVEN) -> int:
    """One byte as this framing puts it on the wire, bit 7 included."""
    if framing == NONE:
        return value & 0xFF
    value &= 0x7F
    if framing == MARK:
        return value | 0x80
    even = value | (0x80 if bin(value).count("1") % 2 else 0)
    return even ^ 0x80 if framing == ODD else even


def received(data: bytes | bytearray, framing: int = EVEN) -> bytes:
    """What a terminal set to this framing takes off the wire.

    Three of the four framings carry the data in the low seven bits and a
    parity bit above it, which the receiver drops; 8N1 has no such bit and
    every bit is data. Reading a seven-bit frame whole leaves bit 7 set on
    half the characters, which looks exactly like line corruption; masking an
    eight-bit frame destroys real data. Which one it is comes from the
    firmware, not from an assumption here - see `IsdnMachine.dte_framing`.
    """
    if framing == NONE:
        return bytes(data)
    return bytes(byte & 0x7F for byte in data)


class SerialChannel:
    """One 16550 channel: a transmit sink, a receive queue, and its interrupt.

    ``irq`` is the 8259 line this channel's INT pin reaches, or ``None`` when
    the wiring is not recovered -- in which case the channel still works by
    polling and simply never raises anything.
    """

    def __init__(
        self,
        base: int,
        *,
        irq: int | None = None,
        signals: int = TERMINAL_PRESENT,
        max_bytes: int = MAX_SERIAL_BYTES,
        pace: int | None = None,
        input_clock_hz: int = UART_CLOCK_LOW_RATES_HZ,
        host_flow_control: bool = False,
    ) -> None:
        self.base = base
        self.irq = irq
        self.max_bytes = max_bytes
        self.pace = pace
        # Which of the board's two clocks reaches this part. The firmware
        # selects it through 0xf836 as part of setting the rate; the default
        # is the one that serves 9600, which is where it starts.
        self.input_clock_hz = input_clock_hz
        self.staged: deque[int] = deque()
        self._next_byte = 0
        # With the harness polling every `poll_period` instructions, a pass
        # that finds the channel idle only moves `_next_byte`. A harness that
        # skips such passes sets the period, and the first pass after a gap
        # finds `_next_byte` where the skipped one would have left it.
        self.poll_period: int | None = None
        self._advanced_at: int | None = None
        # External DTE driver policy. The UART itself does not gate RX on
        # MCR: the host observes the board's inverted CTS output instead.
        self.host_flow_control = host_flow_control
        self._rx_inflight = False
        self._flow_paused = False
        self.flow_control_stops = 0
        self.flow_control_polls = 0
        self.rx: deque[int] = deque()
        self.tx = bytearray()  # Bounded report capture, not the live DTE stream.
        self._output = bytearray()
        self.output_dropped = 0
        self.ier = 0
        self.lcr = 0
        self.mcr = 0
        self.scratch = 0
        self.divisor = 0
        self.signals = signals & 0xF0
        # A cold read should tell the firmware the lines just changed, the way
        # a part powering up beside an already-cabled terminal would. This is
        # deliberately not derived from the signal levels: on this board an
        # asserted line reads 0 (see TERMINAL_PRESENT), so deriving it would
        # report no change for exactly the case that wants one.
        self.deltas = MSR_DELTA_CTS | MSR_DELTA_DSR | MSR_DELTA_DCD | MSR_TERI
        self.thre = False
        self.tx_holding: int | None = None
        self.tx_shift: int | None = None
        self._tx_complete = 0
        self.overruns = 0
        self.received = 0
        self.transmitted = 0

    # -- host side ---------------------------------------------------------

    def host_open(self, divisor: int, lcr: int) -> None:
        """Program the part from the host's side of the bus.

        An internal card's UART is the PC's own serial port, and it is the
        host's driver that sets the rate and the frame on it. The firmware
        does not choose them and is not told them: its attention receiver
        reads the divisor latch and the LCR straight out of the part when it
        sees the A, and adopts what it finds. So the port has to have been
        opened before anything is typed at it, exactly as a driver would,
        or the receiver reads the firmware's own power-on defaults and
        rejects every attention it is sent.
        """
        self.divisor = divisor
        self.lcr = lcr

    def feed(self, data: bytes | bytearray | str) -> int:
        """Queue bytes as if a terminal had typed them. Returns the count."""
        if isinstance(data, str):
            data = data.encode("ascii", "replace")
        self.staged.extend(data)
        return len(data)

    def advance(self, instructions: int) -> None:
        """Release staged bytes onto the wire at the modelled line rate."""
        character_time = self.character_instructions
        previous = self._advanced_at
        self._advanced_at = instructions
        blocked = self._host_transmit_blocked()
        if blocked:
            if self.staged:
                self.flow_control_polls += 1
            # CTS cannot retract the character whose start bit was already
            # sent. Do not start another, or bank credit while stopped.
            if self._rx_inflight and instructions >= self._next_byte:
                self._receive(self.staged.popleft())
                self._rx_inflight = False
            if not self._rx_inflight:
                self._next_byte = instructions + max(1, character_time)
            self._flow_paused = True
        elif self._flow_paused:
            # CTS may resume before the next service poll. If the in-flight
            # character is due, finish just that character, not a burst
            # charged to the elapsed time while the wire was stopped.
            if self._rx_inflight and instructions >= self._next_byte:
                self._receive(self.staged.popleft())
                self._rx_inflight = False
            if not self._rx_inflight:
                self._next_byte = instructions + max(1, character_time)
            self._flow_paused = False
        elif (self.staged and self.poll_period is not None and previous is not None
                and instructions - previous > self.poll_period):
            self._next_byte = instructions - self.poll_period + character_time
        if blocked:
            pass  # Modem-to-host transmission below continues independently.
        elif not self.staged:
            # An idle line does not bank up credit for a later burst.
            self._next_byte = instructions + character_time
        elif character_time <= 0:
            while self.staged:
                self._receive(self.staged.popleft())
        else:
            while self.staged and instructions >= self._next_byte:
                self._next_byte += character_time
                self._receive(self.staged.popleft())
            if instructions >= self._next_byte:
                self._next_byte = instructions + character_time

        if not blocked:
            self._rx_inflight = bool(self.staged)

        # THR and the shift register are distinct. A write fills THR; on the
        # next clock advance it transfers to an idle shifter and only then
        # raises THRE. The byte reaches the host after a complete frame.
        while self.tx_shift is not None and instructions >= self._tx_complete:
            self.transmitted += 1
            if len(self.tx) < self.max_bytes:
                self.tx.append(self.tx_shift)
            if len(self._output) < self.max_bytes:
                self._output.append(self.tx_shift)
            else:
                self.output_dropped += 1
            self.tx_shift = None
        if self.tx_shift is None and self.tx_holding is not None:
            self.tx_shift = self.tx_holding
            self.tx_holding = None
            self._tx_complete = instructions + max(1, character_time)
            self.thre = True

    def _host_transmit_blocked(self) -> bool:
        return bool(self.host_flow_control and self.mcr & MCR_RTS
                    and not self.mcr & MCR_LOOPBACK)

    def stable_modem_status(self) -> int | None:
        """MSR snapshot only if reading it would acknowledge nothing.

        Keep the first read of modem deltas, and all loopback reads, on the
        register-file path. Do not call read(MSR) to obtain this snapshot:
        publishing a snapshot must never itself acknowledge an interrupt.
        """
        if self.deltas or self.mcr & MCR_LOOPBACK:
            return None
        return self.signals

    def quiet_until(self) -> int | None:
        """Next transmit event, or None if the next poll must advance us.

        A running shifter (even with THR full) cannot change status before
        its completion deadline. Pending receive bytes retain their existing
        per-poll arrival semantics; an idle shifter with THR full must start
        on the next advance, not at a guessed future completion time.
        """
        if self.staged:
            return None
        if self.tx_shift is not None:
            return self._tx_complete
        if self.tx_holding is not None:
            return None
        return 1 << 62

    @property
    def baud(self) -> int:
        """The line rate this channel is running at, as the part derives it."""
        return self.input_clock_hz // (16 * max(1, self.divisor))

    @property
    def character_instructions(self) -> int:
        """One serial frame at the divisor, clock and format the guest set."""
        if self.pace is not None:
            return self.pace
        divisor = max(1, self.divisor)
        data_bits = 5 + (self.lcr & 0x03)
        stop_bits = 2 if self.lcr & 0x04 else 1
        parity_bits = 1 if self.lcr & 0x08 else 0
        frame_bits = 1 + data_bits + parity_bits + stop_bits
        numerator = CPU_INSTRUCTIONS_PER_SECOND * 16 * divisor * frame_bits
        return max(1, (numerator + self.input_clock_hz - 1) // self.input_clock_hz)

    def _receive(self, value: int) -> None:
        self.rx.append(value)
        self.received += 1

    @property
    def queued(self) -> int:
        return len(self.rx) + len(self.staged)

    def take_output(self) -> bytes:
        """What the firmware has transmitted since the last call.

        ``tx`` is a bounded prefix for reports. Live delivery must continue
        after that capture fills; draining this queue frees host capacity.
        """
        sent = bytes(self._output)
        self._output.clear()
        return sent

    @property
    def output_pending(self) -> int:
        return len(self._output)

    def set_signals(self, signals: int) -> None:
        signals &= 0xF0
        changed = signals ^ self.signals
        self.signals = signals
        self.deltas |= self._deltas_for(changed)

    @staticmethod
    def _deltas_for(changed: int) -> int:
        delta = 0
        if changed & MSR_CTS:
            delta |= MSR_DELTA_CTS
        if changed & MSR_DSR:
            delta |= MSR_DELTA_DSR
        if changed & MSR_DCD:
            delta |= MSR_DELTA_DCD
        if changed & MSR_RI:
            delta |= MSR_TERI
        return delta

    # -- interrupts --------------------------------------------------------

    def pending(self) -> int:
        """The IIR value, highest priority first, without side effects."""
        if self.ier & IER_RX and self.rx:
            return IIR_RX
        if self.ier & IER_THRE and self.thre:
            return IIR_THRE
        if self.ier & IER_MSR and self.deltas:
            return IIR_MODEM
        return IIR_NONE

    def interrupting(self) -> bool:
        return self.pending() != IIR_NONE

    # -- register file -----------------------------------------------------

    def handles(self, port: int) -> bool:
        return self.base <= port < self.base + 8

    def read(self, port: int) -> int:
        offset = port - self.base
        dlab = bool(self.lcr & LCR_DLAB)
        if offset == RBR:
            if dlab:
                return self.divisor & 0xFF
            return self.rx.popleft() if self.rx else 0
        if offset == IER:
            if dlab:
                return (self.divisor >> 8) & 0xFF
            return self.ier
        if offset == IIR:
            value = self.pending()
            if value == IIR_THRE:
                # Reading IIR is what clears a transmit-empty interrupt.
                self.thre = False
            return value
        if offset == LCR:
            return self.lcr
        if offset == MCR:
            return self.mcr
        if offset == LSR:
            tx_status = 0
            if self.tx_holding is None:
                tx_status |= 0x20
            if self.tx_holding is None and self.tx_shift is None:
                tx_status |= 0x40
            return tx_status | (LSR_DATA_READY if self.rx else 0)
        if offset == MSR:
            if self.mcr & MCR_LOOPBACK:
                value = self._loopback_status()
            else:
                value = self.signals | self.deltas
            self.deltas = 0
            return value
        return self.scratch

    def write(self, port: int, value: int) -> None:
        offset = port - self.base
        value &= 0xFF
        dlab = bool(self.lcr & LCR_DLAB)
        if offset == THR:
            if dlab:
                self.divisor = (self.divisor & 0xFF00) | value
                return
            if self.mcr & MCR_LOOPBACK:
                self.rx.append(value)
            else:
                # Firmware must wait for THRE before replacing this byte. Keep
                # the latest write if it violates that contract, matching a
                # one-byte holding register rather than an unbounded sink.
                self.tx_holding = value
            self.thre = False
            return
        if offset == IER:
            if dlab:
                self.divisor = (self.divisor & 0x00FF) | (value << 8)
                return
            enabled = value & ~self.ier
            self.ier = value
            # Arming the transmit interrupt on an idle holding register is
            # itself an interrupt; a driver that primes its output this way
            # would otherwise never get its first callback.
            if enabled & IER_THRE:
                self.thre = True
            return
        if offset == LCR:
            self.lcr = value
            return
        if offset == MCR:
            was_blocked = self._host_transmit_blocked()
            self.mcr = value
            if not was_blocked and self._host_transmit_blocked():
                self._flow_paused = True
                self.flow_control_stops += 1
            return
        if offset == SCR:
            self.scratch = value
            return
        # FCR and LSR writes change nothing this model represents.

    def _loopback_status(self) -> int:
        """MCR outputs folded back onto the status inputs, as the part does."""
        value = 0
        if self.mcr & MCR_RTS:
            value |= MSR_CTS
        if self.mcr & MCR_DTR:
            value |= MSR_DSR
        if self.mcr & MCR_OUT2:
            value |= MSR_DCD
        return value

    # -- reporting ---------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "base": f"{self.base:#06x}",
            "irq": self.irq,
            "ier": self.ier,
            "lcr": self.lcr,
            "mcr": self.mcr,
            "divisor": self.divisor,
            "input_clock_hz": self.input_clock_hz,
            "baud": self.baud,
            "character_instructions": self.character_instructions,
            "signals": self.signals,
            "queued": self.queued,
            "received": self.received,
            "transmitted": self.transmitted,
            "output_pending": self.output_pending,
            "output_dropped": self.output_dropped,
            "capture_truncated": self.transmitted > len(self.tx),
            "overruns": self.overruns,
            "host_flow_control": self.host_flow_control,
            "flow_control_stops": self.flow_control_stops,
            "flow_control_polls": self.flow_control_polls,
        }
