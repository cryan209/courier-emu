#!/usr/bin/env python3
"""The services behind a Courier in 86Box: PPP with a login, SLIP, CSLIP and Telnet.

The guest only joins COM1, the modem, to COM2, which is a terminal of this
program. This program dials, and has its own small PPP, SLIP, TCP or Telnet end.
IP is tested with a ping and, through 86Box's NAT, UDP and TCP to servers here.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import pathlib
import select
import socket
import struct
import subprocess
import tempfile
import threading
import time

if os.name == "posix":
    import pty
    import tty
else:
    import _winapi
    import msvcrt

HERE = pathlib.Path(__file__).resolve().parent
GATEWAY, HOST = bytes((10, 0, 2, 2)), bytes((10, 0, 2, 15))
USER, PASSWORD = b"scott", b"pa55 word"
PATTERN = bytes((n + (n >> 8)) & 0xFF for n in range(3000))  # every byte, 0xFF, 0xC0 and 0xDB too
CASES = {  # connection type, or Telnet; and who the caller says it is
    "ppp": (0, None), "ppp-pap": (0, "pap"), "ppp-chap": (0, "md5"), "ppp-mschap2": (0, "v2"),
    "ppp-wrong": (0, "pap"), "ppp-chap-wrong": (0, "md5"), "ppp-none": (0, None),
    "slip": (1, None), "slip-login": (1, "login"), "slip-wrong": (1, "login"),
    "cslip": (2, None), "cslip-login": (2, "login"),
    "telnet": (0, None), "telnet-off": (0, None), "telnet-in": (0, None),
    "tcp-close": (0, None),
}


class Modem:
    """The other end of the guest's COM2."""

    device = "serial_passthrough"

    def __init__(self) -> None:
        self.master, self.slave = pty.openpty()
        tty.setraw(self.slave)
        self.path = os.ttyname(self.slave)
        self.config = f"[Serial Passthrough (COM) #2]\npath = {self.path}\n"
        self.buffer = b""

    def write(self, data: bytes) -> None:
        for at in range(0, len(data), 64):  # no faster than the modem's port
            os.write(self.master, data[at:at + 64])
            time.sleep(0.04)

    def fill(self, wait: float) -> bool:
        if select.select([self.master], [], [], max(0, wait))[0]:
            self.buffer += os.read(self.master, 4096)
            return True
        return False

    def opened(self, box: subprocess.Popen) -> None:
        """Once 86Box is there."""

    def until(self, *wanted: bytes, wait: float = 20) -> bytes:
        end = time.monotonic() + wait
        while not any(w in self.buffer for w in wanted):
            left = end - time.monotonic()
            assert left > 0, f"no {wanted} in {self.buffer[-300:]!r}"
            self.fill(left)
        at = min(self.buffer.index(w) + len(w) for w in wanted if w in self.buffer)
        got, self.buffer = self.buffer[:at], self.buffer[at:]
        return got

    def carrier_lost(self, wait: float = 30) -> None:
        self.until(b"NO CARRIER", wait=wait)


if os.name != "posix":
    class Modem(Modem):  # noqa: F811, the same over a named pipe
        device = "pipe"

        def __init__(self) -> None:
            self.path = rf"\\.\pipe\courier-{os.getpid()}-{id(self)}"
            self.config = f"[Named Pipe (COM) #2]\npath = {self.path}\nmode = 1\n"
            self.buffer = b""

        def opened(self, box: subprocess.Popen) -> None:
            for _ in range(300):
                try:
                    self.master = os.open(self.path, os.O_RDWR | os.O_BINARY)
                    return
                except OSError:
                    assert box.poll() is None, "86Box ended"
                    time.sleep(0.1)
            raise AssertionError("86Box made no pipe")

        def fill(self, wait: float) -> bool:
            """A read that waits would keep the writes waiting as well."""
            end = time.monotonic() + wait
            while True:
                if _winapi.PeekNamedPipe(msvcrt.get_osfhandle(self.master), 0)[0]:
                    self.buffer += os.read(self.master, 4096)
                    return True
                if time.monotonic() >= end:
                    return False
                time.sleep(0.005)


# IP

def checksum(data: bytes) -> int:
    data += b"\0" * (len(data) & 1)
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


class Ip:
    """What the link gives: send(packet) and receive(wait), which is None after that time."""
    mine = HOST
    peer = GATEWAY
    ident = 0

    def ip(self, protocol: int, payload: bytes) -> None:
        Ip.ident += 1
        header = struct.pack("!BBHHHBBH", 0x45, 0, 20 + len(payload), Ip.ident, 0, 64, protocol, 0) + self.mine + self.peer
        self.send(header[:10] + struct.pack("!H", checksum(header)) + header[12:] + payload)

    def packet(self, protocol: int, end: float) -> bytes | None:
        while (left := end - time.monotonic()) > 0:
            got = self.receive(left)
            if got and got[0] >> 4 == 4:
                size = (got[0] & 15) * 4
                assert checksum(got[:size]) == 0, "IP checksum"
                got = got[:struct.unpack("!H", got[2:4])[0]]
                if got[9] == protocol:
                    return got[size:]
        return None

    def ping(self) -> None:
        body = struct.pack("!BBHHH", 8, 0, 0, 7, 1) + PATTERN[128:512]
        body = body[:2] + struct.pack("!H", checksum(body)) + body[4:]
        for _ in range(4):  # the first can go before the other end is up
            self.ip(1, body)
            reply = self.packet(1, time.monotonic() + 4)
            if reply:
                assert reply[0] == 0 and reply[4:] == body[4:], "the ping's reply is wrong"
                return
        raise AssertionError("no reply to ping")

    def udp(self, port: int) -> None:
        for size in (1, 900):
            data = PATTERN[200:200 + size]
            for _ in range(3):
                self.ip(17, struct.pack("!HHHH", 4000, port, 8 + size, 0) + data)
                if reply := self.packet(17, time.monotonic() + 4):
                    break
            assert reply and reply[8:] == data, f"UDP, {size} bytes: {reply and reply[:40]!r}"

    def tcp(self, port: int) -> None:
        """Send PATTERN, get it back, on a line without loss."""
        seq, ack, got, sent, unacked = 1000, 0, b"", 0, 0

        def segment(flags: int, data: bytes = b"") -> None:
            head = struct.pack("!HHIIBBHHH", 4001, port, seq + sent, ack, 5 << 4, flags, 4000, 0, 0)
            pseudo = self.mine + self.peer + struct.pack("!HH", 6, 20 + len(data))
            self.ip(6, head[:16] + struct.pack("!H", checksum(pseudo + head + data)) + head[18:] + data)

        def receive(wait: float) -> tuple[int, int, int, bytes] | None:
            nonlocal unacked
            raw = self.packet(6, time.monotonic() + wait)
            if not raw:
                return None
            pseudo = self.peer + self.mine + struct.pack("!HH", 6, len(raw))
            assert checksum(pseudo + raw) == 0, f"TCP checksum: {len(raw)} bytes, {raw[:60].hex()}"
            _, _, their, acked, size, flags = struct.unpack("!HHIIBB", raw[:14])
            unacked = acked - seq
            return their, acked, flags, raw[(size >> 4) * 4:]

        for _ in range(3):
            segment(2)
            if answer := receive(5):
                break
        assert answer and answer[2] == 0x12, f"no SYN+ACK: {answer}"
        ack, seq = answer[0] + 1, seq + 1
        unacked = 0
        segment(0x10)
        end = time.monotonic() + 40
        while len(got) < len(PATTERN):
            assert time.monotonic() < end, f"TCP: {len(got)} bytes back, {sent} sent, {unacked} acknowledged"
            if sent < len(PATTERN) and sent == unacked:
                part = PATTERN[sent:sent + 400]
                segment(0x18, part)
                sent += len(part)
            if (answer := receive(3)) and answer[3]:
                if answer[0] == ack:
                    got += answer[3]
                    ack += len(answer[3])
                segment(0x10)
        assert got == PATTERN, "the data that came back differs"


# SLIP

class Slip(Ip):
    def __init__(self, modem: Modem, compressed: bool) -> None:
        self.modem, self.compressed = modem, compressed
        self.saved: dict[int, bytearray] = {}
        self.slot = 0
        self.kinds = [0, 0, 0]
        self.sent: bytes | None = None

    def send(self, packet: bytes) -> None:
        if self.compressed and packet[9] == 6 and packet[33] & 0x17 == 0x10:
            packet = self.compress(packet)
        self.modem.write(b"\xc0" + packet.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc") + b"\xc0")

    def compress(self, packet: bytes) -> bytes:
        """RFC 1144. Uncompressed the first time; then what changed, without the special cases."""
        old, self.sent = self.sent, packet[:40]
        if old is None:
            return bytes((packet[0] | 0x30,)) + packet[1:9] + b"\0" + packet[10:]  # slot 0
        changes, body = 0, b""
        def number(value: int) -> bytes:
            return bytes((value,)) if 0 < value < 256 else b"\0" + struct.pack("!H", value)
        for at, size, bit in ((34, 2, 2), (28, 4, 4), (24, 4, 8)):
            change = int.from_bytes(packet[at:at + size], "big") - int.from_bytes(old[at:at + size], "big")
            if change:
                changes |= bit
                body += number(change & 0xFFFF)
        if not changes:  # as a repeated one has to be
            return bytes((packet[0] | 0x30,)) + packet[1:9] + b"\0" + packet[10:]
        change = int.from_bytes(packet[4:6], "big") - int.from_bytes(old[4:6], "big")
        if change != 1:
            changes |= 0x20
            body += number(change & 0xFFFF)
        if packet[33] & 8:
            changes |= 0x10
        if changes & 15 in (11, 15):  # these two mean something else
            return bytes((packet[0] | 0x30,)) + packet[1:9] + b"\0" + packet[10:]
        return bytes((0x80 | changes,)) + packet[36:38] + body + packet[40:]

    def receive(self, wait: float) -> bytes | None:
        end = time.monotonic() + wait
        while True:
            while b"\xc0" in self.modem.buffer:
                frame, self.modem.buffer = self.modem.buffer.split(b"\xc0", 1)
                if frame:
                    frame = frame.replace(b"\xdb\xdc", b"\xc0").replace(b"\xdb\xdd", b"\xdb")
                    return self.expand(frame) if self.compressed else frame
            if (left := end - time.monotonic()) <= 0:
                return None
            self.modem.fill(left)

    def expand(self, frame: bytes) -> bytes:
        if frame[0] >> 4 == 4:
            self.kinds[0] += 1
            return frame
        if frame[0] >> 4 == 7:
            self.kinds[1] += 1
            self.slot = frame[9]
            packet = bytes((frame[0] & 0x4F,)) + frame[1:9] + b"\6" + frame[10:]
            size = (packet[0] & 15) * 4
            self.saved[self.slot] = bytearray(packet[:size + (packet[size + 12] >> 4) * 4])
            return packet
        assert frame[0] & 0x80, f"neither IP nor compressed: {frame[:20]!r}"
        self.kinds[2] += 1
        changes, at = frame[0], 1
        if changes & 0x40:
            self.slot, at = frame[at], at + 1
        head = self.saved[self.slot]
        size = (head[0] & 15) * 4
        tcp = size
        head[tcp + 16:tcp + 18] = frame[at:at + 2]
        at += 2

        def number() -> int:
            nonlocal at
            at += 1
            if frame[at - 1]:
                return frame[at - 1]
            at += 2
            return struct.unpack("!H", frame[at - 2:at])[0]

        def add(where: int, length: int, value: int) -> None:
            old = int.from_bytes(head[where:where + length], "big")
            head[where:where + length] = ((old + value) % (1 << 8 * length)).to_bytes(length, "big")

        head[tcp + 13] = head[tcp + 13] & ~8 | (8 if changes & 0x10 else 0)
        last = struct.unpack("!H", head[2:4])[0] - len(head)
        if changes & 15 == 11:
            add(tcp + 8, 4, last)
            add(tcp + 4, 4, last)
        elif changes & 15 == 15:
            add(tcp + 4, 4, last)
        else:
            if changes & 1:
                head[tcp + 13] |= 0x20
                head[tcp + 18:tcp + 20] = struct.pack("!H", number())
            else:
                head[tcp + 13] &= ~0x20
            for bit, where, length in ((2, 14, 2), (4, 8, 4), (8, 4, 4)):
                if changes & bit:
                    add(tcp + where, length, number())
        add(4, 2, number() if changes & 0x20 else 1)
        head[2:4] = struct.pack("!H", len(head) + len(frame) - at)
        head[10:12] = b"\0\0"
        head[10:12] = struct.pack("!H", checksum(bytes(head[:size])))
        return bytes(head) + frame[at:]


# PPP

def fcs(data: bytes) -> int:
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = value >> 1 ^ (0x8408 if value & 1 else 0)
    return value


def md4(data: bytes) -> bytes:
    size = len(data) * 8
    data += b"\x80" + b"\0" * ((55 - len(data)) % 64) + struct.pack("<Q", size)
    state = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476]
    order = (list(range(16)), [0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15],
             [0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15])
    shifts = ((3, 7, 11, 19), (3, 5, 9, 13), (3, 9, 11, 15))
    mix = (lambda x, y, z: x & y | ~x & z, lambda x, y, z: x & y | x & z | y & z, lambda x, y, z: x ^ y ^ z)
    for at in range(0, len(data), 64):
        words = struct.unpack("<16I", data[at:at + 64])
        a, b, c, d = state
        for turn, constant in enumerate((0, 0x5A827999, 0x6ED9EBA1)):
            for n, word in enumerate(order[turn]):
                value = (a + mix[turn](b, c, d) + words[word] + constant) & 0xFFFFFFFF
                shift = shifts[turn][n % 4]
                a, b, c, d = d, (value << shift | value >> 32 - shift) & 0xFFFFFFFF, b, c
        state = [(x + y) & 0xFFFFFFFF for x, y in zip(state, (a, b, c, d))]
    return struct.pack("<4I", *state)


def des(key: bytes, block: bytes) -> bytes:
    bits = int.from_bytes(key, "big")
    full = bytes((bits >> 49 - 7 * n & 0x7F) << 1 for n in range(8))
    return subprocess.run(["openssl", "enc", "-des-ede3", "-nopad", "-K", full.hex() * 3],
                          input=block, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout


def mschap2(password: bytes, user: bytes, theirs: bytes, ours: bytes) -> bytes:
    challenge = hashlib.sha1(ours + theirs + user).digest()[:8]
    key = md4(password.decode().encode("utf-16-le")).ljust(21, b"\0")
    return ours + bytes(8) + b"".join(des(key[n:n + 7], challenge) for n in (0, 7, 14)) + b"\0"


assert md4(b"abc").hex() == "a448017aaf21d8525fc10ae87aa6729d"


class Ppp(Ip):
    OFFER = {"pap": b"\xc0\x23", "md5": b"\xc2\x23\x05", "v2": b"\xc2\x23\x81"}

    def __init__(self, modem: Modem, login: str | None, password: bytes) -> None:
        self.modem, self.login, self.password = modem, login, password
        self.packets: list[bytes] = []
        self.asked: bytes | None = None
        self.log: list[str] = []
        self.up = {0xC021: [False, False], 0x8021: [False, False]}
        self.passed = self.refused = False

    def frame(self, protocol: int, body: bytes) -> None:
        data = b"\xff\x03" + struct.pack("!H", protocol) + body
        data += struct.pack("<H", fcs(data) ^ 0xFFFF)
        self.modem.write(b"\x7e" + b"".join(bytes((0x7D, b ^ 0x20)) if b < 0x20 or b in (0x7D, 0x7E) else bytes((b,)) for b in data) + b"\x7e")

    def code(self, protocol: int, code: int, ident: int, body: bytes) -> None:
        self.log.append(f"> {protocol:04x} {code} {body[:40].hex()}")
        self.frame(protocol, struct.pack("!BBH", code, ident, 4 + len(body)) + body)

    def send(self, packet: bytes) -> None:
        self.frame(0x21, packet)

    def receive(self, wait: float) -> bytes | None:
        end = time.monotonic() + wait
        while not self.packets:
            if (left := end - time.monotonic()) <= 0:
                return None
            self.poll(left)
        return self.packets.pop(0)

    def poll(self, wait: float) -> None:
        self.modem.fill(min(wait, 0.5))
        while b"\x7e" in self.modem.buffer:
            raw, self.modem.buffer = self.modem.buffer.split(b"\x7e", 1)
            data = bytearray()
            escaped = False
            for byte in raw:
                if byte == 0x7D:
                    escaped = True
                elif byte >= 0x20 or not escaped:
                    data.append(byte ^ 0x20 if escaped else byte)
                    escaped = False
            if len(data) < 5 or fcs(bytes(data)) != 0xF0B8:
                continue
            body = bytes(data[2 if data[:2] == b"\xff\x03" else 0:-2])
            protocol = struct.unpack("!H", body[:2])[0]
            if protocol == 0x21:
                self.packets.append(body[2:])
            else:
                self.control(protocol, body[2:])

    def control(self, protocol: int, body: bytes) -> None:
        code, ident, size = struct.unpack("!BBH", body[:4])
        body = body[4:size]
        self.log.append(f"< {protocol:04x} {code} {body[:40].hex()}")
        if protocol in self.up:
            if code == 1:
                nak, reject, at = b"", b"", 0
                while at < len(body):
                    kind, option = body[at], body[at:at + body[at + 1]]
                    at += body[at + 1]
                    if protocol == 0xC021 and kind == 3:
                        if not self.login:
                            reject += option
                        elif option[2:] != self.OFFER[self.login]:
                            want = self.OFFER[self.login]
                            nak += bytes((3, 2 + len(want))) + want
                    elif protocol == 0x8021 and kind == 3:
                        self.peer = option[2:]
                    elif not (protocol == 0xC021 and kind in (1, 2, 5)):
                        reject += option
                if reject or nak:
                    self.code(protocol, 4 if reject else 3, ident, reject or nak)
                else:
                    self.code(protocol, 2, ident, body)
                    self.up[protocol][1] = True
            elif code == 2:
                self.up[protocol][0] = True
            elif code == 3 and protocol == 0x8021:
                self.mine = body[2:6]
                self.code(protocol, 1, ident + 1, b"\3\6" + self.mine)
            elif code == 5:
                self.refused = True
                self.code(protocol, 6, ident, b"")
            elif code == 9:
                self.code(protocol, 10, ident, bytes(4))
        elif protocol == 0xC023:
            self.passed, self.refused = code == 2, code == 3
        elif protocol == 0xC223:
            if code == 1:
                value = body[1:1 + body[0]]
                if self.login == "md5":
                    value = hashlib.md5(bytes((ident,)) + self.password + value).digest()
                else:
                    value = mschap2(self.password, USER, value, os.urandom(16))
                self.code(protocol, 2, ident, bytes((len(value),)) + value + USER)
            else:
                self.passed, self.refused = code == 3, code == 4
        else:  # nothing else here: compression, multilink, IPv6
            self.code(0xC021, 8, 1, struct.pack("!H", protocol) + struct.pack("!BBH", code, ident, size) + body)

    def start(self) -> bool:
        """True once there is an IP address, False if the other end refuses the caller."""
        def wait(done, ask=None) -> bool:
            end, again = time.monotonic() + 30, 0.0
            while not done():
                assert time.monotonic() < end, "PPP stopped at:\n" + "\n".join(self.log[-14:])
                if self.refused or b"NO CARRIER" in self.modem.buffer:
                    return False
                if ask and time.monotonic() > again:
                    ask()
                    again = time.monotonic() + 4
                self.poll(0.5)
            return True

        if not wait(lambda: all(self.up[0xC021]), lambda: None if self.up[0xC021][0] else self.code(0xC021, 1, 1, b"")):
            return False
        if self.login == "pap":
            ask = lambda: self.code(0xC023, 1, 1, bytes((len(USER),)) + USER + bytes((len(self.password),)) + self.password)
            if not wait(lambda: self.passed, ask):
                return False
        elif self.login and not wait(lambda: self.passed):
            return False
        return wait(lambda: all(self.up[0x8021]), lambda: None if self.up[0x8021][0] else self.code(0x8021, 1, 1, b"\3\6" + bytes(4) if self.mine is HOST else b"\3\6" + self.mine))


# Servers

def echo_servers() -> int:
    """UDP and TCP on one port, which send back what they get."""
    while True:
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("127.0.0.1", 0))
        port = udp.getsockname()[1]
        try:
            tcp = socket.create_server(("127.0.0.1", port))
            break
        except OSError:
            udp.close()

    def datagrams() -> None:
        while True:
            udp.sendto(*udp.recvfrom(4096))

    def stream() -> None:
        while True:
            peer = tcp.accept()[0]
            with contextlib.suppress(ConnectionResetError):  # by 86Box, as it is ended
                while data := peer.recv(4096):
                    peer.sendall(data)
            peer.close()

    for server in (datagrams, stream):
        threading.Thread(target=server, daemon=True).start()
    return port


class TelnetServer:
    """What a server that follows RFC 854 makes of the bytes, and what it says at the start."""
    HELLO = bytes((255, 253, 24, 255, 253, 31, 255, 251, 1, 255, 251, 3))  # DO TTYPE, DO NAWS, WILL ECHO, WILL SGA
    BINARY = bytes((255, 251, 0, 255, 253, 0))
    ASK = bytes((255, 250, 24, 1, 255, 240))  # SB TTYPE SEND SE

    def __init__(self, protocol: bool, port: int = 0, copies: int = 1) -> None:
        self.protocol, self.data, self.options, self.raw = protocol, b"", [], b""
        self.copies = copies  # more than one: send them and hang up
        self.listener = None if port else socket.create_server(("127.0.0.1", 0))
        self.port = port or self.listener.getsockname()[1]
        self.peer: socket.socket | None = None

    def run(self) -> None:
        self.peer = self.peer or self.listener.accept()[0]
        hello = b"login: "
        reply = PATTERN
        if self.protocol:
            hello = self.HELLO + hello[:3] + self.ASK + hello[3:] + self.BINARY
            reply = reply.replace(b"\xff", b"\xff\xff")
        self.peer.sendall(hello + reply * self.copies + b"<end>")
        if self.copies > 1:
            self.peer.close()
            return
        state, command = "data", 0
        while got := self.peer.recv(4096):
            self.raw += got
            for byte in got:
                if not self.protocol or state == "data" and byte != 255:
                    self.data += bytes((byte,))
                elif state == "data":
                    state = "iac"
                elif state == "iac":
                    if byte == 255:
                        self.data += b"\xff"
                        state = "data"
                    elif byte in (251, 252, 253, 254):
                        state, command = "option", byte
                    else:
                        state = "data"
                else:
                    self.options.append((command, byte))
                    state = "data"

    def start(self) -> None:
        def run() -> None:
            with contextlib.suppress(ConnectionResetError):  # by 86Box, as it is ended
                self.run()

        threading.Thread(target=run, daemon=True).start()


def dial(modem: Modem, number: str, options: str = "") -> str:
    time.sleep(8)  # the modem's own start
    for _ in range(4):
        modem.write(f"AT&F1&K0S39=8{options}\r".encode())
        try:
            modem.until(b"OK\r", wait=5)
            break
        except AssertionError:
            pass
    if number:
        modem.write(f"ATDT{number}\r".encode())
    modem.until(b"CONNECT", b"NO CARRIER", b"BUSY", b"NO DIAL", wait=70)
    return modem.until(b"\r\n", wait=5).strip().decode(errors="replace")


def check(case: str, modem: Modem, port: int, server: TelnetServer | None) -> str:
    kind, login = CASES[case]
    wrong = case.endswith("wrong")
    if server:
        if case == "telnet-in":
            threading.Thread(target=lambda: (time.sleep(14), setattr(server, "peer", socket.create_connection(("127.0.0.1", server.port))), server.run()), daemon=True).start()
        rate = dial(modem, "" if case == "telnet-in" else "5550102")
        got = modem.until(b"<end>", b"NO CARRIER", wait=40)
        assert got == b"login: " + PATTERN * server.copies + b"<end>", f"the guest got {len(got)} bytes, {got[:40]!r}"
        if server.copies > 1:
            modem.carrier_lost()
            return f"{rate}; {len(got)} bytes, then the end of the call"
        modem.write(PATTERN)
        end = time.monotonic() + 10
        while len(server.data) < len(PATTERN) and time.monotonic() < end:
            time.sleep(0.1)
        assert server.data == PATTERN, f"the server got {len(server.data)} of {len(PATTERN)} bytes; options {server.options}"
        return f"{rate}; options {server.options}"
    rate = dial(modem, "5551234")
    if kind == 0:
        link = Ppp(modem, login, b"wrong" if wrong else PASSWORD)
        up = link.start()
        if wrong or case == "ppp-none":
            assert not up, "the caller was let in"
            if wrong:  # it is the caller who ends the link
                link.code(0xC021, 5, 9, b"")
            modem.carrier_lost()
            return f"{rate}; refused and hung up"
        assert up, "refused:\n" + "\n".join(link.log[-14:])
    else:
        if login:
            for attempt in range(3 if wrong else 1):
                modem.until(b"login: ")
                modem.write(USER + b"\r")
                modem.until(b"Password: ")
                modem.write((b"wrong" if wrong else PASSWORD) + b"\r")
            if wrong:
                modem.until(b"Login incorrect")
                modem.carrier_lost()
                return f"{rate}; refused and hung up"
            modem.until(b"starting...\r\n")
        link = Slip(modem, kind == 2)
    link.ping()
    link.udp(port)
    link.tcp(port)
    more = f"; {link.kinds[2]} compressed headers" if kind == 2 else ""
    assert kind != 2 or link.kinds[2], "no header was compressed"
    return f"{rate}; {'.'.join(map(str, link.mine))}, ping, UDP and TCP{more}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--box", required=True, type=pathlib.Path)
    parser.add_argument("--roms", required=True, type=pathlib.Path)
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    parser.add_argument("--direct", action="store_true", help="stop the modems once they have connected")
    parser.add_argument("case", choices=CASES)
    args = parser.parse_args()
    work = pathlib.Path(tempfile.mkdtemp(prefix=f"courier-{args.case}.", dir="/tmp" if os.name == "posix" else None))
    parts = []
    for source in (HERE.parent / "86box_isa_smoke" / "boot.S", HERE / "bridge.S"):
        stem = work / source.stem
        subprocess.run([args.clang, "-target", "i386-none-elf", "-c", str(source), "-o", f"{stem}.o"], check=True)
        subprocess.run([args.objcopy, "-O", "binary", "-j", ".text", f"{stem}.o", f"{stem}.bin"], check=True)
        parts.append(pathlib.Path(f"{stem}.bin").read_bytes())
    (work / "guest.img").write_bytes((parts[0].ljust(510, b"\0") + b"\x55\xaa" + parts[1]).ljust(360 * 1024, b"\0"))
    modem = Modem()
    kind, login = CASES[args.case]
    server = None
    options = ""
    if args.case.startswith(("telnet", "tcp")):
        if args.case == "telnet-in":
            with socket.create_server(("127.0.0.1", 0)) as spare:
                server = TelnetServer(True, spare.getsockname()[1])
            options = f"listen_port = {server.port}\n"
        else:
            server = TelnetServer(args.case == "telnet", copies=7 if args.case == "tcp-close" else 1)
            server.start()
            (work / "phonebook.txt").write_text(f"5550102 127.0.0.1:{server.port}\n")
            options = f"phonebook_file = {work / 'phonebook.txt'}\n"
        options += f"telnet_mode = {int(server.protocol)}\n"
    if login or args.case == "ppp-none":
        options += f"username = {USER.decode()}\npassword = {PASSWORD.decode()}\n"
    (work / "86box.cfg").write_text(f"""[General]
vid_renderer = qt_software
[Machine]
machine = ibmxt
mem_size = 64
[Video]
gfxcard = cga
[Ports (COM & LPT)]
serial_board = isa_serial_16550
serial1_enabled = 1
serial1_device = courier
serial2_enabled = 1
serial2_device = {modem.device}
{modem.config}[USRobotics Courier V.Everything #1]
direct = {int(args.direct)}
line = 2
modem_standard = 6
connection_type = {kind + 1}
{options}
[Floppy and CD-ROM drives]
fdd_01_type = 525_2dd
fdd_01_fn = {work / 'guest.img'}
fdd_01_writeprot = 1
""")
    port = echo_servers()
    with (work / "86box.stdout").open("wb") as out:
        box = subprocess.Popen(
            [str(args.box.resolve()), "-N", "-W", "-P", str(work), "-O", str(work / "global.cfg"),
             "-R", str(args.roms.resolve()), "-L", str(work / "86box.log"), "-C", str(work / "86box.cfg")],
            cwd=work, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), stdout=out, stderr=subprocess.STDOUT)
    started = time.monotonic()
    try:
        modem.opened(box)
        result = check(args.case, modem, port, server)
        print(f"PASS {args.case} in {time.monotonic() - started:.0f} s: {result}")
    except AssertionError as error:
        raise SystemExit(f"FAIL {args.case}: {error}\nevidence: {work}")
    finally:
        box.kill()  # it does not act on SIGTERM
        box.wait()


if __name__ == "__main__":
    main()
