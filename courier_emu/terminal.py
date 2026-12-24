"""The terminal side of a live console session.

The emulation runs in the worker child process, so the byte channel that
`SerialConsole` reads and writes has to reach it as an inherited descriptor.
This module makes that channel and either drives it from the launching
terminal (`--console`) or hands it out as a device node for another program to
open (`--serial-pty`).
"""

from __future__ import annotations

import argparse
import json
import os
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
from typing import TextIO

# Ctrl-] , as in telnet: raw mode passes everything else through to the
# firmware, including Ctrl-C, which a modem is entitled to receive.
DETACH_BYTE = 0x1D
POLL_SECONDS = 0.05
# Long enough for the worker to leave its emulation loop and serialize a
# result, short enough that a wedged child does not hold the terminal.
SHUTDOWN_SECONDS = 10.0


def _pty_channel() -> tuple[int, int, str]:
    """Return (worker end, terminal end, device path) for a pty pair.

    The worker holds the master so that whoever opens the slave path speaks
    to the firmware. Raw mode keeps the line discipline from echoing bytes or
    rewriting the carriage returns the AT parser terminates on.
    """
    import pty
    import tty

    master, slave = pty.openpty()
    tty.setraw(slave)
    return master, slave, os.ttyname(slave)


def _serial_listener(address: str) -> tuple[socket.socket, str | None]:
    """Listen on a Unix socket path, or on HOST:PORT for a loopback host.

    TCP is for a client that cannot open a Unix socket, such as 86Box on
    Windows with this modem under WSL. Nothing on the wire authenticates the
    peer, so it is refused on any address another machine could reach.
    Returns the socket and the path to unlink afterwards, if any.
    """
    host, separator, port = address.rpartition(":")
    if separator and port.isdigit() and "/" not in address:
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("--serial-socket only listens on 127.0.0.1")
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", int(port)))
        listener.listen(1)
        return listener, None
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    if os.path.exists(address) and stat.S_ISSOCK(os.stat(address).st_mode):
        # Left by a run that was killed, unless something still answers it.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            try:
                probe.connect(address)
            except ConnectionRefusedError:
                os.unlink(address)
    previous_umask = os.umask(0o177)
    try:
        listener.bind(address)
    finally:
        os.umask(previous_umask)
    listener.listen(1)
    return listener, address


def run_console(
    args: argparse.Namespace, command: list[str], environment: dict[str, str]
) -> int:
    socket_path = getattr(args, "serial_socket", None)
    if sum(bool(x) for x in (args.console, args.serial_pty, socket_path)) > 1:
        raise ValueError("use only one of --console, --serial-pty, --serial-socket")
    listener = unlink_path = None

    keep_open: int | None = None
    lamps_read: int | None = None
    lamps_write: int | None = getattr(args, "lamps_fd", None)
    if lamps_write is not None and not args.console:
        raise ValueError("--lamps-fd requires --console")
    if socket_path:
        listener, unlink_path = _serial_listener(socket_path)
        print(f"serial signal socket on {socket_path}", file=sys.stderr, flush=True)
        worker_end, terminal, device = listener.fileno(), None, socket_path
    elif args.serial_pty:
        worker_end, keep_open, device = _pty_channel()
        terminal: socket.socket | None = None
    else:
        left, right = socket.socketpair()
        worker_end, terminal, device = right.fileno(), left, ""
        # The lamps get the terminal's bottom line, which only means something
        # when stdout is a terminal; a redirected session stays byte-exact.
        if lamps_write is None and sys.stdout.isatty():
            lamps_read, lamps_write = os.pipe()

    extra = ["--serial-fd", str(worker_end)]
    passed = [worker_end]
    if socket_path:
        extra += ["--serial-signals"]
    if lamps_write is not None:
        extra += ["--lamps-fd", str(lamps_write)]
        passed.append(lamps_write)
    process = subprocess.Popen(
        command + extra,
        pass_fds=tuple(passed),
        stdout=subprocess.PIPE,
        # Physical-line helpers report live safety diagnostics and final
        # on-hook readback here. Do not buffer (or discard) them until exit.
        stderr=None if getattr(args, "apple_modem", None) else subprocess.PIPE,
        text=True,
        env=environment,
    )
    # The worker owns its end now; holding a second copy open here would keep
    # the channel from ever reporting that the far side has gone.
    if socket_path:
        listener.close()
    elif args.serial_pty:
        os.close(worker_end)
    else:
        right.close()
    if lamps_write is not None:
        os.close(lamps_write)

    captured: tuple[str, str] | None = None
    try:
        if socket_path:
            _forward_termination(process)
            captured = process.communicate()
        elif args.serial_pty:
            print(f"serial console on {device}", file=sys.stderr)
            print(f"attach with: screen {device}", file=sys.stderr)
            print("stop with: Ctrl-C here", file=sys.stderr, flush=True)
            _forward_termination(process)
            # communicate() rather than wait(): the worker's result can be
            # larger than a pipe buffer, and nothing would be draining it.
            captured = process.communicate()
        else:
            assert terminal is not None
            _drive_terminal(terminal, process, lamps_read)
    except KeyboardInterrupt:
        # Nothing has closed the channel, so ask the run to wind itself up
        # rather than waiting out the shutdown timeout.
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
    finally:
        if terminal is not None:
            terminal.close()
        if keep_open is not None:
            os.close(keep_open)
        if unlink_path is not None:
            os.unlink(unlink_path)
        if lamps_read is not None:
            os.close(lamps_read)

    # In a terminal session stdout is the modem, so the run's own report goes
    # to stderr and `--console > session.txt` captures exactly what the
    # firmware said. A pty session leaves stdout free for the report itself.
    return _finish(
        process,
        summary=args.summary,
        stream=sys.stdout if args.serial_pty or socket_path else sys.stderr,
        captured=captured,
    )


def _forward_termination(process: subprocess.Popen[str]) -> None:
    """Pass a termination signal on, so the run still reports itself."""

    def handler(*_: object) -> None:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)

    signal.signal(signal.SIGTERM, handler)


class LampLine:
    """The front-panel lamps, held on the terminal's bottom row.

    A scroll region over every row but the last keeps the firmware's output
    scrolling above it; each redraw saves the cursor, paints the last row, and
    puts the cursor back, so the serial stream never sees it.
    """

    LIT = "\x1b[1;31m"   # Courier lamps are red
    DIM = "\x1b[2m"
    RESET = "\x1b[0m"

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.rows = 0
        self.line = ""

    def _write(self, text: str) -> None:
        os.write(self.fd, text.encode())

    def _reserve(self) -> None:
        rows = shutil.get_terminal_size().lines
        if rows == self.rows or rows < 2:
            return
        # A newline first, so a cursor already on the last row is lifted
        # into the region rather than left under the lamps.
        self._write(f"\n\x1b[1A\x1b7\x1b[1;{rows - 1}r\x1b8")
        self.rows = rows

    def show(self, line: str) -> None:
        self.line = line
        self._reserve()
        if not self.rows:
            return
        parts = []
        for token in line.split():
            if token.strip(".?"):
                parts.append(f"{self.LIT}{token}{self.RESET}")
            else:
                parts.append(f"{self.DIM}{token}{self.RESET}")
        self._write(f"\x1b7\x1b[{self.rows};1H\x1b[2K {'  '.join(parts)}\x1b8")

    def refresh(self) -> None:
        """Redraw after a resize, which resets nothing on its own."""
        if self.line and shutil.get_terminal_size().lines != self.rows:
            self.show(self.line)

    def close(self) -> None:
        if not self.rows:
            return
        self._write(f"\x1b7\x1b[r\x1b[{self.rows};1H\x1b[2K\x1b8")
        self.rows = 0


def _drive_terminal(
    terminal: socket.socket,
    process: subprocess.Popen[str],
    lamps_fd: int | None = None,
) -> None:
    """Shuttle bytes between this terminal and the modelled DTE."""
    raw = sys.stdin.isatty()
    lamps = LampLine(sys.stdout.fileno()) if lamps_fd is not None else None
    pending = b""
    if raw:
        import termios
        import tty

        saved = termios.tcgetattr(sys.stdin)
        print(
            "console attached; type AT commands, Ctrl-] to detach",
            file=sys.stderr,
            flush=True,
        )
        tty.setraw(sys.stdin)
    stdin_open = True
    try:
        while process.poll() is None:
            watched: list = [terminal]
            if stdin_open:
                watched.append(sys.stdin)
            if lamps_fd is not None:
                watched.append(lamps_fd)
            readable, _, _ = select.select(watched, [], [], POLL_SECONDS)
            if lamps is not None:
                if lamps_fd in readable:
                    chunk = os.read(lamps_fd, 4096)
                    if not chunk:
                        lamps_fd = None
                    pending += chunk
                    # Only the newest complete line matters.
                    if b"\n" in pending:
                        complete, _, pending = pending.rpartition(b"\n")
                        latest = complete.rpartition(b"\n")[2]
                        lamps.show(latest.decode("ascii", "replace"))
                lamps.refresh()
            if sys.stdin in readable:
                typed = os.read(sys.stdin.fileno(), 1024)
                if not typed:
                    # A pipe has delivered everything it holds. A terminal
                    # reports the same on Ctrl-D, and either way there is no
                    # more input; keep printing what the firmware says.
                    stdin_open = False
                elif DETACH_BYTE in typed:
                    terminal.sendall(typed[: typed.index(DETACH_BYTE)])
                    break
                else:
                    terminal.sendall(typed)
            if terminal in readable:
                received = terminal.recv(4096)
                if not received:
                    break
                os.write(sys.stdout.fileno(), received)
    finally:
        if lamps is not None:
            lamps.close()
        if raw:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved)
            print(file=sys.stderr)


def _finish(
    process: subprocess.Popen[str],
    *,
    summary: bool,
    stream: TextIO,
    captured: tuple[str, str] | None = None,
) -> int:
    """Close the session down and report what the run recorded."""
    if captured is not None:
        stdout, stderr = captured
    else:
        try:
            stdout, stderr = process.communicate(timeout=SHUTDOWN_SECONDS)
        except subprocess.TimeoutExpired:
            process.send_signal(signal.SIGTERM)
            try:
                stdout, stderr = process.communicate(timeout=SHUTDOWN_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
    if process.returncode not in (0, -signal.SIGTERM):
        detail = (stderr or "").strip() or (stdout or "").strip()
        print(f"execution worker failed (exit {process.returncode})", file=sys.stderr)
        if detail:
            print(detail, file=sys.stderr)
        return 2
    if not (stdout or "").strip():
        return 0
    result = json.loads(stdout)
    if summary:
        result.pop("io_events", None)
        result.pop("mmio_events", None)
        result.pop("last_addresses", None)
    print(json.dumps(result, indent=2, sort_keys=True), file=stream)
    return 0
