import socket

from courier_emu.console import SignalConsole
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
