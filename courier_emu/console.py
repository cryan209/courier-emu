"""A live byte channel between the modelled DTE and an attached terminal.

The batch `--at` and `--serial-input` options queue every byte before the
firmware boots. A console instead carries bytes in both directions while the
run continues, which is what lets a terminal - or any program that speaks to a
modem - hold a real command-mode conversation with the firmware.

The machine owns one of these and touches it in two places: it writes each
captured transmit byte out, and it polls for input every few thousand
instructions and appends what arrives to the receive queue.
"""

from __future__ import annotations

import errno
import os
import socket
import time

from .g711_native import encode_pcm16

# The firmware runs at roughly a million instructions a second, so this polls
# the terminal about a hundred times a second: far below the cost of the
# instruction hook itself, and far above what a typist can notice.
DEFAULT_POLL_INSTRUCTIONS = 8192

# A terminal that stops reading must not stall the emulation or grow without
# bound; past this the console drops the oldest unsent output.
MAX_PENDING_OUTPUT = 64 * 1024
# Half a second of speaker sound.
MAX_PENDING_SOUND = 8 * 1024
# How far ahead of real time the modem may get, in seconds.
SOUND_LEAD = 0.04


class SerialConsole:
    """Non-blocking byte transport over an inherited file descriptor."""

    def __init__(
        self,
        fd: int | None,
        *,
        poll_instructions: int = DEFAULT_POLL_INSTRUCTIONS,
        lamps_fd: int | None = None,
    ) -> None:
        self.fd = fd
        # A second, one-way channel carrying the front-panel lamp line to the
        # terminal, which draws it apart from the serial stream.
        self.lamps_fd = lamps_fd
        self._lamps = ""
        self.poll_instructions = poll_instructions
        self.received = 0
        self.sent = 0
        self.dropped = 0
        self.closed = False
        self._pending = bytearray()
        if fd is not None:
            os.set_blocking(fd, False)
        if lamps_fd is not None:
            os.set_blocking(lamps_fd, False)

    def poll(self, limit: int = 4096) -> bytes:
        """Return what the terminal has typed since the last call, at most `limit`.

        Bytes left unread stay in the pty, and once it fills the program
        writing to it blocks - the backpressure a serial line's own baud rate
        gives a real terminal.
        """
        self._drain()
        if self.closed or limit <= 0:
            return b""
        try:
            data = os.read(self.fd, limit)
        except BlockingIOError:
            return b""
        except OSError as exc:
            # A pty master reports the far end closing as EIO rather than EOF.
            if exc.errno in (errno.EIO, errno.EBADF):
                self.closed = True
                return b""
            raise
        if not data:
            self.closed = True
            return b""
        self.received += len(data)
        return data

    def write(self, value: int) -> None:
        """Queue one transmitted byte for the terminal."""
        self._pending.append(value & 0xFF)
        if len(self._pending) > MAX_PENDING_OUTPUT:
            excess = len(self._pending) - MAX_PENDING_OUTPUT
            del self._pending[:excess]
            self.dropped += excess
        self._drain()

    def show_lamps(self, line: str) -> None:
        """Send the lamp line on, but only when it differs from the last one sent.

        A full pipe means the terminal is behind; the line is retried at the
        next poll rather than queued, since only the latest state matters.
        """
        if self.lamps_fd is None or line == self._lamps:
            return
        try:
            os.write(self.lamps_fd, line.encode("ascii") + b"\n")
        except BlockingIOError:
            return
        except OSError as exc:
            if exc.errno in (errno.EPIPE, errno.EBADF):
                self.lamps_fd = None
                return
            raise
        self._lamps = line

    def _drain(self) -> None:
        while self._pending and not self.closed:
            try:
                written = os.write(self.fd, self._pending)
            except BlockingIOError:
                return
            except OSError as exc:
                if exc.errno in (errno.EIO, errno.EPIPE, errno.EBADF):
                    self.closed = True
                    return
                raise
            if not written:
                return
            del self._pending[:written]
            self.sent += written

    def close(self) -> None:
        self._drain()
        self.closed = True
        for fd in (self.fd, self.lamps_fd):
            if fd is None:
                continue
            try:
                os.close(fd)
            except OSError:
                pass

    def summary(self) -> dict[str, int | bool]:
        return {
            "received": self.received,
            "sent": self.sent,
            "dropped": self.dropped,
            "pending": len(self._pending),
            "closed": self.closed,
        }


# Local serial socket wire format: fixed pairs of octets (tag, value).
# 0 carries a literal byte, 1 is DTE control (DTR=1, RTS=2, BREAK=0x40)
# or DCE status (CTS=0x10, DSR=0x20, RI=0x40, DCD=0x80), 2..8 are
# guest line settings (data bits, parity, stop bits, baud little-endian).
# 9 is optional: a client that can draw the front panel sends it with the
# protocol revision, and from then on receives it back carrying one bit per
# lamp, in FRONT_PANEL_LEDS order (AA CD OH MR CS SYN ARQ, bit 0 upwards). A
# client that never sends it never sees it.
# No byte value is reserved or escaped, and no result code is synthesized.
class SignalConsole(SerialConsole):
    """Framed bidirectional serial cable over an inherited stream socket.

    With `listener_fd` the modem is a box on the desk rather than one end of a
    single conversation: it runs whether or not a computer is plugged in, and
    unplugging one (an emulated PC closes its ports on every hard reset) drops
    DTR and leaves it waiting for the next.
    """

    def __init__(self, fd: int | None = None, *, listener_fd: int | None = None, **kwargs):
        if (fd is None) == (listener_fd is None):
            raise ValueError("a signal console needs a connected or a listening socket")
        super().__init__(fd, **kwargs)
        self._listener = None
        if listener_fd is not None:
            self._listener = socket.socket(fileno=listener_fd)
            self._listener.setblocking(False)
        self.connections = int(fd is not None)
        self._lamp_bits: int | None = None
        self._lamps_wanted = False
        self._speaker_wanted = False
        self.speaker_samples = 0
        self._sound_due = 0.0
        self.control = 0
        self.status = None
        self.configuration = bytearray(7)
        self._wire_in = bytearray()
        self._control_changes = 0
        self.control_history = []
        self._started = time.monotonic()

    @property
    def baud(self) -> int:
        return int.from_bytes(self.configuration[3:], 'little')

    def _attach(self) -> None:
        """Take the next waiting client, if there is one."""
        try:
            peer, _ = self._listener.accept()
        except (BlockingIOError, ConnectionAbortedError, InterruptedError):
            return
        if peer.family != socket.AF_UNIX:
            peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        peer.setblocking(False)
        self.fd = peer.detach()
        self.connections += 1
        if self.status is not None:
            self._record(1, self.status)

    def _detach(self) -> None:
        """The computer has gone: its lines go low and nothing is held for it."""
        os.close(self.fd)
        self.fd = None
        self.closed = False
        self.control = 0
        self._lamps_wanted = False
        self._speaker_wanted = False
        self._wire_in.clear()
        self._pending.clear()

    def _drain(self) -> None:
        if self.fd is not None:
            super()._drain()

    def poll(self, limit: int = 4096) -> bytes:
        if self._listener is not None:
            if self.closed and self.fd is not None:
                self._detach()
            if self.fd is None:
                self._attach()
            if self.fd is None:
                return b""
        payload = self._exchange(limit)
        if self.closed and self._listener is not None:
            self._detach()
        return payload

    def _exchange(self, limit: int) -> bytes:
        self._drain()
        # Drain complete records before looking for EOF. A control edge or
        # the UART input limit can leave several polls in a single read.
        if not self.closed and len(self._wire_in) < 2:
            try:
                data = os.read(self.fd, min(8192, MAX_PENDING_OUTPUT-len(self._wire_in)))
                if not data:
                    self.closed = True
                self._wire_in.extend(data)
            except BlockingIOError:
                pass
            except OSError as exc:
                if exc.errno not in (errno.EIO, errno.EBADF, errno.ECONNRESET):
                    raise
                self.closed = True
        out = bytearray()
        used = 0
        while used + 2 <= len(self._wire_in):
            tag, value = self._wire_in[used:used+2]
            if tag == 0:
                if len(out) >= max(0, limit):
                    break
                out.append(value)
            elif tag == 1:
                # Do not reorder a control transition ahead of accepted data,
                # or collapse several guest edges in the same machine poll.
                if out:
                    break
                self.control = value
                self._control_changes += 1
                if len(self.control_history) < 256:
                    self.control_history.append((round(time.monotonic()-self._started, 6), value))
                used += 2
                break
            elif 2 <= tag <= 8:
                self.configuration[tag-2] = value
            elif tag == 9:
                self._lamps_wanted = bool(value & 1)
                self._speaker_wanted = bool(value & 2)
                if self._lamps_wanted and self._lamp_bits is not None:
                    self._record(9, self._lamp_bits)
            else:
                self.closed = True  # never interpret a malformed tag as data
                break
            used += 2
        del self._wire_in[:used]
        self.received += len(out)
        return bytes(out)

    def _record(self, tag: int, value: int) -> None:
        if self.fd is None or self.closed:
            return
        if len(self._pending) + 2 > MAX_PENDING_OUTPUT:
            # A dropped control transition would make the virtual cable lie.
            # Close on backpressure instead of silently losing its framing.
            self.closed = True
            self.dropped += 2
            return
        self._pending.extend((tag, value & 0xff))
        self._drain()

    def write(self, value: int) -> None:
        self._record(0, value)

    def show_status(self, status: int) -> None:
        if status != self.status:
            self.status = status
            self._record(1, status)

    def show_lamps(self, line: str) -> None:
        super().show_lamps(line)
        bits = sum(1 << index for index, lamp in enumerate(line.split())
                   if lamp.strip(".?"))
        if bits != self._lamp_bits:
            self._lamp_bits = bits
            if self._lamps_wanted:
                self._record(9, bits)

    @property
    def speaker_wanted(self) -> bool:
        return self.fd is not None and not self.closed and self._speaker_wanted

    def play(self, samples: list[int], gain: float = 1.0) -> None:
        """Send the speaker's sound: 8 kHz mu-law, a sample to a record.

        The samples also keep the modem to real time, heard or not. A host
        with speed to spare would otherwise dial faster than it can be played.

        Unlike everything else on the cable it can be thrown away, and is when
        the computer has fallen behind: it never costs a data byte its place.
        """
        if not samples:
            return
        now = time.monotonic()
        self._sound_due = max(self._sound_due, now) + len(samples) / 8000
        if self._sound_due - now > SOUND_LEAD:
            time.sleep(min(self._sound_due - now - SOUND_LEAD, 0.05))
        if not gain or not self.speaker_wanted or len(self._pending) > MAX_PENDING_SOUND:
            return
        samples = [int(sample * gain) for sample in samples]
        encoded = encode_pcm16(samples, 0)
        if encoded is None:
            from .sip import linear_to_ulaw
            encoded = bytes(map(linear_to_ulaw, samples))
        records = bytearray([10]) * (2 * len(samples))
        records[1::2] = encoded
        self._pending.extend(records)
        self.speaker_samples += len(samples)
        self._drain()

    def close(self) -> None:
        super().close()
        if self._listener is not None:
            self._listener.close()

    def summary(self):
        return dict(super().summary(), control=self.control,
                    connections=self.connections, lamps=self._lamp_bits,
                    speaker_samples=self.speaker_samples,
                    status=self.status, control_changes=self._control_changes,
                    control_history=self.control_history,
                    configuration=list(self.configuration), baud=self.baud)
