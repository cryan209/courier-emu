"""Typing at the I-modem's command interface.

SIO0 is the AT port (see courier_emu/sio.py).  Both drivers here are the same
shape: a callback the harness invokes from `poll_timers`, which queues
whatever the host has to say and takes whatever the firmware has said back.

One thing about the timing is worth knowing before reading a transcript.
The firmware needs a warm-up - the command task is created late in the VRTX
startup, and anything typed before it exists is discarded. The external
board's DTE front-end then routes each line through the firmware's attention
receiver, which consumes AT and resets the command buffer before handing the
body to the parser. See docs/imodem-terminal-framing.md.

CourierEmu defaults to 8N1; an unconfigured external firmware boot with
framing preserved uses 7E1. The firmware generates the parity bit itself
rather than asking the part for it - see the framing section of
courier_emu/sio.py for why a transmitter programmed 8N1 emits exactly that
frame.  Which framing it is on any given run comes from the firmware's own
configuration, through `IsdnMachine.dte_framing`; this terminal reads and
types in whichever one that is.

The firmware masks the parity bit on receive rather than checking it, so what
this sends in is not load-bearing: a line sent with parity and a line sent
without it produce identical answers.  It is here because it is what the DTE
at the other end puts on the wire, not because anything depends on it.
"""

from __future__ import annotations

import os
import select
import sys
import time
from typing import Any, Callable, Iterable

from .pit import INSTRUCTIONS_PER_SECOND
from .sio import EVEN, framed, received

# Long enough for the kernel to create and first-run the command task; the
# nine-task startup completes a little before 3M instructions.
SERIAL_WARMUP_INSTRUCTIONS = 5_000_000
# Long enough for a command to be parsed and its result code transmitted.
SERIAL_LINE_INSTRUCTIONS = 20_000_000

# Ctrl-], as in telnet.
DETACH_BYTE = 0x1D

_ESCAPES = {"r": "\r", "n": "\n", "t": "\t", "0": "\0", "\\": "\\"}


def unescape(text: str) -> str:
    """Expand the backslash escapes a shell would otherwise eat."""
    out: list[str] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text):
            replacement = _ESCAPES.get(text[index + 1])
            if replacement is not None:
                out.append(replacement)
                index += 2
                continue
        out.append(character)
        index += 1
    return "".join(out)


def command_line(text: str) -> str:
    """A line as the parser wants it: escapes expanded, terminated by CR."""
    expanded = unescape(text)
    if expanded.endswith(("\r", "\n")):
        return expanded
    return expanded + "\r"


def scripted_pump(
    lines: Iterable[str],
    *,
    after: int = SERIAL_WARMUP_INSTRUCTIONS,
    every: int = SERIAL_LINE_INSTRUCTIONS,
    transcript: list[tuple[int, str, str]] | None = None,
) -> Callable[[Any], None]:
    """Type `lines` on SIO0, waiting for each command's result code.

    `transcript` collects `(instructions, "sent"|"received", text)` in order,
    so a run's report can show the session rather than just the final stream.

    ``every`` is a minimum interval between commands, not permission to type
    over a command which is still running.  That distinction matters for
    configuration writes: ``AT&W`` can spend longer than the nominal interval
    erasing and programming flash.  The old absolute schedule sent the next
    line regardless and the firmware silently discarded it.
    """
    commands = [command_line(line) for line in lines]
    commands.reverse()
    log = transcript if transcript is not None else []
    next_send = [after]
    waiting = [False]
    response = bytearray()

    def pump(machine: Any) -> None:
        incoming = machine.take_serial()
        sending = (commands and not waiting[0]
                   and machine.instructions >= next_send[0])
        if not incoming and not sending:
            return
        framing = machine.dte_framing()
        if incoming:
            log.append((machine.instructions, "received", _readable(incoming, framing)))
            if waiting[0]:
                response.extend(received(incoming, framing))
                if _has_result_code(response):
                    waiting[0] = False
        if (commands and not waiting[0]
                and machine.instructions >= next_send[0]):
            line = commands.pop()
            machine.send_serial(_on_the_wire(line, framing))
            log.append((machine.instructions, "sent", line))
            response.clear()
            waiting[0] = True
            next_send[0] = machine.instructions + every

    def next_due(machine: Any) -> int | None:
        """The instruction count at which `pump` next has something to do, or None.

        Output the firmware has sent and nobody has read is something to do
        now; otherwise only the next command, once its turn comes.
        """
        channel = machine.channels[machine.command_base]
        if channel.output_pending:
            return 0
        if commands and not waiting[0]:
            return next_send[0]
        return None

    pump.next_due = next_due  # type: ignore[attr-defined]
    return pump


_RESULT_CODES = {
    b"OK", b"CONNECT", b"NO CARRIER", b"ERROR", b"NO DIALTONE",
    b"NO DIAL TONE", b"BUSY", b"NO ANSWER",
}


def _has_result_code(response: bytes | bytearray) -> bool:
    """Whether a modem response contains a complete final result-code line."""
    # Do not release on the result's terminating CR alone.  The firmware has
    # not returned its command receiver to idle until it transmits the LF; a
    # line injected in that one-character window is received by the UART but
    # discarded by the command task.
    framed = b"\r\n" + bytes(response)
    return any(b"\r\n" + code + b"\r\n" in framed for code in _RESULT_CODES)


def _readable(data: bytes, framing: int = EVEN) -> str:
    """Decode what a terminal set to this framing reads.

    On every framing but the eight-bit one, bit 7 of what the firmware
    transmits is the parity it generates in software on a part it has
    programmed for eight data bits and none: over a full banner-and-result-
    code stream, 73 bytes of 73 agree, and ATI4 describes the link the same
    way - ``PARITY=E WORDLEN=7``. A terminal set the matching way never sees
    it. Which framing that is comes from the firmware; see
    `IsdnMachine.dte_framing`.
    """
    return received(data, framing).decode("ascii", "replace")


def _on_the_wire(text: str | bytes, framing: int = EVEN) -> bytes:
    """What a terminal set to this framing puts on the line for this text."""
    data = text.encode("ascii", "replace") if isinstance(text, str) else bytes(text)
    return bytes(framed(byte, framing) for byte in data)


def interactive_pump(
    *,
    after: int = SERIAL_WARMUP_INSTRUCTIONS,
    input_stream: Any = None,
    output_stream: Any = None,
    local_echo: bool = True,
    ready_notice: Any = None,
    binary_io: bool = False,
) -> Callable[[Any], None]:
    """Hand this terminal to the command port until Ctrl-] is typed.

    **Echo is local, and has to be.** The modem does not echo: the firmware's
    only character echo is in the serial ISR at 0xb2ca0, gated on `[d2c3]`
    bit 3, and that bit is *Internal* - the external unit never takes that
    branch. Raw mode has already turned the terminal driver's own echo off, so
    without this a person types completely blind, sees a reply appear only
    when they press Return, and reasonably concludes the thing has buffered
    their input and is replaying it. Set `local_echo=False` to see the literal
    stream instead.

    Raw mode is the caller's business (`raw_terminal` below); this only moves
    bytes, so it works just as well against a pipe. ``binary_io`` disables
    local echo, LF translation and the Ctrl-] escape, and writes framing-decoded
    bytes without ASCII replacement. It requires an 8N1 firmware setting for
    eight-bit transparency; EOF stops the machine in this mode.
    Input is left unread
    until `after`, which is what makes a piped script behave the same as a
    person: everything typed before the command task exists is discarded by
    the firmware, and a pipe delivers its whole script in the first
    millisecond.
    """
    source = input_stream if input_stream is not None else sys.stdin
    sink = output_stream if output_stream is not None else (sys.stdout.buffer if binary_io else sys.stdout)
    notice = ready_notice
    announced = [False]
    detached = [False]
    clock_origin: list[tuple[int, float] | None] = [None]
    next_clock_sync = [after]

    def pump(machine: Any) -> None:
        framing = machine.dte_framing()
        incoming = machine.take_serial()
        if incoming:
            sink.write(received(incoming, framing) if binary_io else _readable(incoming, framing))
            sink.flush()
        if detached[0] or machine.instructions < after:
            return
        if notice is not None and not announced[0]:
            # Anything typed before this point is discarded by the firmware,
            # so say when it stops being discarded. Goes to stderr, because
            # stdout is the serial stream.
            announced[0] = True
            notice.write("[command port ready]\n")
            notice.flush()
        live_clock = (getattr(machine, 'with_dsp', False)
                      and machine._live_bearer())
        if live_clock:
            # SIP already clocks the DSP and supervisor peripherals from
            # monotonic time. An additional instruction-count throttle holds
            # the CPU asleep while the DSP needs its data banks serviced.
            # In particular the three-bit FSK word stream must not acquire
            # host sleep gaps between otherwise correct bit patterns.
            clock_origin[0] = None
            next_clock_sync[0] = machine.instructions
        else:
            if clock_origin[0] is None:
                clock_origin[0] = (machine.instructions, time.monotonic())
            if machine.instructions >= next_clock_sync[0]:
                guest_start, wall_start = clock_origin[0]
                guest_seconds = (
                    machine.instructions - guest_start
                ) / INSTRUCTIONS_PER_SECOND
                delay = wall_start + guest_seconds - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                next_clock_sync[0] = machine.instructions + INSTRUCTIONS_PER_SECOND // 100
        try:
            ready, _, _ = select.select([source], [], [], 0)
        except (OSError, ValueError):  # pragma: no cover - closed stream
            detached[0] = True
            return
        if not ready:
            return
        data = os.read(source.fileno(), 256)
        if not data:
            detached[0] = True
            if binary_io:
                machine.stop("binary terminal EOF")
            return
        if not binary_io and DETACH_BYTE in data:
            data = data[: data.index(DETACH_BYTE)]
            detached[0] = True
        if data:
            # A terminal sends CR for Return; the parser wants exactly that.
            if not binary_io:
                data = data.replace(b"\n", b"\r")
            if local_echo and not binary_io:
                # Show it the way a terminal would: Return moves to column one
                # and down a line.
                sink.write(data.decode("ascii", "replace").replace("\r", "\r\n"))
                sink.flush()
            machine.send_serial(_on_the_wire(data, framing))
        if detached[0]:
            machine.stop("detached")

    return pump


class raw_terminal:
    """Put the controlling terminal in raw mode for the length of a session.

    A no-op when stdin is not a tty, so piping a script in still works.
    """

    def __init__(self, stream: Any = None) -> None:
        self.stream = stream if stream is not None else sys.stdin
        self.saved: Any = None

    def __enter__(self) -> "raw_terminal":
        try:
            import termios
            import tty
        except ImportError:  # pragma: no cover - not a POSIX host
            return self
        if not self.stream.isatty():
            return self
        self.saved = termios.tcgetattr(self.stream)
        tty.setraw(self.stream.fileno())
        return self

    def __exit__(self, *_exception: Any) -> None:
        if self.saved is None:
            return
        import termios

        termios.tcsetattr(self.stream, termios.TCSADRAIN, self.saved)
