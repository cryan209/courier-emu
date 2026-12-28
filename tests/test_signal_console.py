import socket

from courier_emu.console import SignalConsole
from courier_emu.panel import CourierPanel
from courier_emu.uart import EbSerial, CLEAR_TO_SEND, S0STS


def test_literal_binary_and_fragmented_signal_records():
    client, server = socket.socketpair()
    cable = SignalConsole(server.detach())
    try:
        # Split records across reads; two control edges must remain separate.
        client.sendall(b'\x01')
        assert cable.poll() == b''
        assert cable.control == 0
        client.sendall(b'\x03\x01\x00\x00\xff\x00\x00')
        assert cable.poll() == b'' and cable.control == 3
        assert cable.poll() == b'' and cable.control == 0
        assert cable.poll(1) == b'\xff'
        assert cable.poll(1) == b'\x00'
        # Settings are independently tagged and never injected as AT bytes.
        client.sendall(bytes([2, 7, 3, 0, 4, 1, 5, 0xb0, 6, 4, 7, 0, 8, 0]))
        assert cable.poll() == b'' and cable.baud == 1200
        assert cable.configuration[:3] == b'\x07\x00\x01'
        cable.write(0xff)
        cable.write(0x00)
        cable.show_status(0x90)
        cable.show_status(0x90)  # unchanged status is not a new event
        assert client.recv(6) == b'\x00\xff\x00\x00\x01\x90'
    finally:
        cable.close()
        client.close()


def test_explicit_rts_does_not_get_overridden_by_data():
    uart = EbSerial(terminal_rts=False)
    uart.deliver(0x41)
    assert not uart.read(S0STS, 2) & CLEAR_TO_SEND
    uart.terminal_rts = True
    uart.deliver(0x42)
    assert uart.read(S0STS, 2) & CLEAR_TO_SEND


def test_native_302_serial_pnp_identifier():
    """Drive DTR/RTS from a local cable; firmware creates all identifier bytes."""
    from pathlib import Path
    import pytest
    from courier_emu.images import load_image
    from courier_emu.machine import CourierMachine

    firmware = Path(__file__).resolve().parents[1] / 'IDSDL302.ROM'
    if not firmware.is_file():
        pytest.skip('optional external Courier ROM unavailable')
    client, server = socket.socketpair()
    client.setblocking(False)

    class PnpProbe(SignalConsole):
        phase = 0
        response = bytearray()
        tail = bytearray()

        def poll(self, limit=4096):
            # The real OS waits 30–50 ticks between DTR and RTS. Use the native
            # ROM's countdown as a virtual-time test clock rather than flaky
            # host wall-clock delays or a spoofed identifier.
            state = int.from_bytes(machine.uc.mem_read(0x31f, 2), 'little')
            if self.phase == 0 and state == 0x2b0f:
                client.sendall(bytes((1, 0)))
                self.phase = 1
            elif self.phase == 1 and state == 0x2b2d:
                client.sendall(bytes((1, 1)))
                self.phase = 2
            elif self.phase == 2 and state == 0x2b5c:
                lo, hi = machine.uc.mem_read(0x321, 2)
                if lo == 0 and hi > 1:
                    client.sendall(bytes((1, 3)))
                    self.phase = 3
            payload = super().poll(limit)
            try:
                self.tail.extend(client.recv(8192))
            except BlockingIOError:
                pass
            while len(self.tail) >= 2:
                tag, value = self.tail[:2]
                del self.tail[:2]
                if tag == 0:
                    self.response.append(value)
            if self.response.endswith(b')'):
                machine.request_stop()
            return payload

    cable = PnpProbe(server.detach())
    try:
        client.sendall(bytes((2,7,3,0,4,1,5,0xb0,6,4,7,0,8,0)))
        machine = CourierMachine(load_image(firmware), board_id=7, console=cable)
        result = machine.run(20_000_000).to_dict()
        assert result['error'] is None
        assert cable.phase == 3
        assert bytes(cable.response) == b'(\x01$USR0100\\00000000\\MODEM\\PNPC107\\Courier V.Everything EXT0F)'
        assert int(cable.response[-3:-1], 16) == (sum(cable.response[:-3]) + cable.response[-1]) & 0xff
        assert result['console']['received'] == 0
    finally:
        if not cable.closed:
            cable.close()
        client.close()


def _listening():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    address = listener.getsockname()
    return SignalConsole(listener_fd=listener.detach()), address


def _poll_until(cable, condition):
    import time
    deadline = time.monotonic() + 5
    while not condition() and time.monotonic() < deadline:
        cable.poll()
    assert condition()


def test_modem_survives_the_computer_being_reset():
    cable, address = _listening()
    try:
        cable.show_status(0x30)
        cable.write(0x41)  # nobody attached: not kept for whoever comes next
        for attempt in (1, 2):
            client = socket.create_connection(address, timeout=5)
            _poll_until(cable, lambda: cable.connections == attempt)
            assert client.recv(8) == b'\x01\x30'
            client.sendall(b'\x01\x03')
            _poll_until(cable, lambda: cable.control == 3)
            client.sendall(b'\x00')  # half a record must not shift the next session
            client.close()
            _poll_until(cable, lambda: cable.fd is None)
            assert cable.control == 0 and not cable.closed
    finally:
        cable.close()


def test_lamps_are_sent_only_to_a_client_that_asks():
    client, server = socket.socketpair()
    cable = SignalConsole(server.detach())
    try:
        client.settimeout(5)
        cable.show_lamps("AA .. .. MR .. ... ...")
        cable.show_status(0x10)
        assert client.recv(8) == b'\x01\x10'
        client.sendall(b'\x09\x01')
        assert cable.poll() == b''
        assert client.recv(8) == b'\x09\x09'
        cable.show_lamps("AA CD OH MR CS ... ARQ")
        cable.show_lamps("AA CD OH MR CS ... ARQ")
        assert client.recv(8) == b'\x09\x5f'
    finally:
        cable.close()
        client.close()


def test_speaker_sound_is_opt_in_and_never_costs_data():
    client, server = socket.socketpair()
    cable = SignalConsole(server.detach())
    try:
        client.settimeout(5)
        client.sendall(b'\x09\x01')
        cable.poll()
        cable.play([1000])
        client.sendall(b'\x09\x03')
        cable.poll()
        cable.play([0], 0.0)  # the firmware has the speaker off
        cable.play([0, 8000], 0.5)
        cable.write(0x41)
        assert client.recv(8) == b'\x0a\xff\x0a\xaf\x00\x41'
        for _ in range(40):
            cable._sound_due = 0.0  # the pacing is not under test
            cable.play([1] * 4000)
        assert not cable.closed and cable.dropped == 0
    finally:
        cable.close()
        client.close()


def test_speaker_follows_the_firmware_latch():
    panel = CourierPanel()
    assert panel.speaker_gain == 0.0
    # ATL0 to ATL3 off hook, then the gate released.
    levels = []
    for value in (0x0D, 0x2D, 0x4D, 0x6D, 0x7D):
        panel.observe_write(0x12, value, 0, 0)
        levels.append(panel.speaker_gain)
    assert levels == sorted(levels[:4]) + [0.0] and levels[3] == 1.0


def test_disconnect_drains_complete_records_before_dropping_lines():
    cable, address = _listening()
    try:
        with socket.create_connection(address, timeout=5) as client:
            client.sendall(b'\x01\x03\x00A\x00B\x01\x01\x00C\x00')
        import time
        deadline = time.monotonic() + 5
        observed = []
        while time.monotonic() < deadline:
            data = cable.poll(1)
            if data:
                observed.append((data, cable.control))
            if cable.connections and cable.fd is None:
                break
        assert observed == [(b'A', 3), (b'B', 3), (b'C', 1)]
        assert cable.fd is None and cable.control == 0
    finally:
        cable.close()
