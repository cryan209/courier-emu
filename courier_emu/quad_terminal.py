"""Opt-in, CPU-only byte terminal for the recovered QF060003 modem.

This substitutes for raw-pin autobaud, not the AT parser or result generator.
It installs the firmware's fixed-baud receive entry and attention callback at
command boundaries. Online data is delivered to the UART without changing
any of the guest's receive callbacks. The scheduler, command buffer, command dispatcher, Q/V
settings and every output byte remain firmware-owned. It is deliberately not
an assertion that the Quad DSP, NIC or physical DTE timing is emulated.
"""
from dataclasses import dataclass
from typing import Any


# ATI4 labels for the high-speed entries of QF's autobaud table at e5946.
QF_DTE_RATES = {38400: 8, 57600: 9, 115200: 10}


@dataclass
class QuadTerminal:
    next_byte: int = 2_000_000
    interval: int = 100_000
    online_interval: int | None = None
    command_start: bool = True
    received: int = 0
    opened: int = 0
    output_start: int | None = None
    attention_baud: int | None = None
    cts_pauses: int = 0
    cts_blocked: bool = False

    # QF autobaud publishes the active framing here (e571b / e58d5).
    # ATI4 reads it at e0c01; ATI5's 8633 is a separate stored setting.
    FRAMING_ADDRESS = 0xa88a

    def __post_init__(self):
        if self.interval <= 0 or (self.online_interval is not None and self.online_interval <= 0):
            raise ValueError("terminal byte intervals must be positive")

    @staticmethod
    def validate(image: Any) -> None:
        # QF's selected modem flash has a different segment and RAM layout
        # from both the chassis controller and the standalone Courier ROMs.
        signatures = {
            0x11b0: '1e60 8cd0 8ed8 fc a168ff c6066f9f04 ff16f481',
            0xfc6d: 'c606b48900 3c61 7404 3c41 7510',
            0x2572d: 'a289a8 32c0 a2b489',
            0x258cf: '3c54 752a 32c0 a28aa8',
            0x25946: '1580 2b80 4080',
            0x2d754: 'b82904 e85a06 cb',
            0x2d763: 'b82904 e8fd05 cb',
            0x2de04: '9000 9200 9400',
            0x961b: '93 c706f881af92 f8 c3',
            0x9581: 'c706f881e691',
        }
        if (getattr(image, 'quad_role', None) != 'modem'
                or image.load_base != 0xc0000
                or any(image.data[offset:offset + len(bytes.fromhex(code))]
                       != bytes.fromhex(code) for offset, code in signatures.items())):
            raise ValueError('Quad byte terminal requires the recovered QF060003 modem layout')

    def service(self, machine: Any, interrupts_on: bool) -> None:
        if (not interrupts_on or not machine.serial_rx or machine.instructions < self.next_byte
                or not machine.uart.receive_available):
            return
        # Interrupt dispatch can clear pending before the ISR reads S0RBUF.
        # This byte adapter is backpressured: never overwrite that unread byte,
        # even if its instruction-based character deadline has elapsed.
        uc = machine.uc
        state = int.from_bytes(uc.mem_read(0x81f8, 2), 'little')
        # In particular, do not inject the next command while the preceding
        # command is still being parsed or its result is being transmitted.
        command_mode = state in (0x91e6, 0x92af)
        # Preserve command serialization, but a TX interrupt does not occupy
        # the independent RX holding register during full-duplex data.
        if command_mode and machine.uart.pending:
            return
        online = bool(uc.mem_read(0x8311, 1)[0] & 4)
        if not command_mode and (not online or not machine.uart.receive_enabled):
            return
        if not command_mode:
            # QF's ring high/low watermarks call ed75b/ed74c with selector
            # 0429. The port table at ede04 maps this to active-low CTS on
            # latch 92 bit 2, not the EB UART's opposite-direction CTS input.
            if machine.output_latches.get(0x92, 0) & 4:
                if not self.cts_blocked:
                    self.cts_pauses += 1
                    self.cts_blocked = True
                return
            self.cts_blocked = False
        if command_mode and self.command_start:
            if state != 0x91e6:
                return
            if self.output_start is None:
                self.output_start = len(machine.serial)
            # Same fixed-baud contract installed by QF at e51be and cfc5f.
            # Only the byte front end is replaced; never force command idle.
            uc.mem_write(0x81f4, (0xf85d).to_bytes(2, 'little'))
            uc.mem_write(0x8988, b'\x02')
            if self.attention_baud is not None:
                # QF publishes the detected speed alongside framing (e572d).
                # Leave the divisor, &B policy and online speed to the guest.
                uc.mem_write(0xa889, bytes([QF_DTE_RATES[self.attention_baud]]))
            machine._accept_dte_attention(uc)
            uc.mem_write(0x50, bytes.fromhex('a00d41c0'))
            for address, value in ((0xff1a, 8), (0xff3e, 0x6001),
                                   (0xff46, 0x6001)):
                machine.timers.write(address, 2, value, machine.instructions)
                uc.mem_write(address, value.to_bytes(2, 'little'))
            machine.uart.control = 0x21
            uc.mem_write(0xff64, b'\x21\x00')
            self.opened += 1
        byte = machine.serial_rx.popleft()
        machine.uart.deliver(byte)
        self.received += 1
        if command_mode:
            self.command_start = byte == 13
        interval = self.interval if command_mode or self.online_interval is None else self.online_interval
        if not command_mode:
            # The adapter supplies complete bytes, not start bits. Even a
            # continuously writing DTE must wait for the next UART frame.
            interval = max(interval, machine.uart.async_frame_instructions)
        self.next_byte = machine.instructions + interval
