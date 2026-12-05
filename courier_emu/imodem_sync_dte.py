"""Clocked external DTE port for the Ie030002 64 kbit/s &M1/&X0 path.

Byte boundaries of the synchronous shifters, not their electrical edges.
Guest IRQ6 reads/writes every byte; the queues never see the BRI or DSP
bearer. IRQ13's XF source is a behavioral model of the board service
clock while the guest has stopped TOUT, not a measured pin assignment.
"""
from collections import deque

from .isdn import UART_A_IRQ, IsdnMachine
from .nac import NacImage
from .pit import INSTRUCTIONS_PER_SECOND

SUPPORTED_IMAGE_SHA256 = "3f9a7aa8033323c28eebfee950b53267a67b7ad9141ebf30271918d0babbe358"
PORT_STATUS = 0x00
PORT_DATA = 0x0A
PORT_MODE = 0x0C
# Low/high pairs updated by the corresponding branches of the IRQ6 handler.
DIVIDER_PORTS = {0x02: (0, 0), 0x04: (0, 8), 0x06: (1, 0), 0x08: (1, 8)}
MODE_SYNC_INTERNAL_CLOCK = 0x3C
MODE_ASYNC_RESTORE = 0x40
TX_PENDING = 0x04
RX_PENDING = 0x08
DTE_IRQ = 6
SERVICE_IRQ = 13
OCTETS_PER_SECOND = 8_000
BYTE_PERIOD = INSTRUCTIONS_PER_SECOND // OCTETS_PER_SECOND
DIVIDER_CLOCK_HZ = 20_160_000
NOMINAL_DIVIDER = DIVIDER_CLOCK_HZ // (8 * OCTETS_PER_SECOND) - 1
# A 512-instruction poll left too little time to service IRQ6 before the next
# 625-instruction deadline. The fallback machine uses the same tighter poll.
POLL_PERIOD = 256
REVERSE_BITS = bytes(int(f"{value:08b}"[::-1], 2) for value in range(256))


class ClockedDte:
    def __init__(self):
        self.enabled = False
        self.status = 0
        self.divider = [NOMINAL_DIVIDER, NOMINAL_DIVIDER]
        # One unit is the reciprocal of the product of the clocks. Keep
        # fractional guest-instruction deadlines rather than rounding bytes.
        self.due = [0, 0]
        self.host_input = deque()
        self.host_output = bytearray()
        self.bytes_in = 0
        self.bytes_out = 0
        self.busy_polls = 0

    def set_enabled(self, enabled, now):
        if self.enabled != enabled:
            self.enabled = enabled
            self.status = 0
            self.due[:] = [now * DIVIDER_CLOCK_HZ] * 2
            if not enabled:
                self.host_input.clear()

    def queue_data(self, data):
        self.host_input.extend(data)

    def take_output(self):
        data = bytes(self.host_output)
        self.host_output.clear()
        return data

    def write_divider(self, port, value):
        direction, shift = DIVIDER_PORTS[port]
        before = self.divider[direction]
        self.divider[direction] = (before & ~(0xff << shift)) | ((value & 0xff) << shift)

    def clock(self, now):
        """Latch a ready byte independently for each completed shifter."""
        if not self.enabled:
            return False
        phase = now * DIVIDER_CLOCK_HZ
        raised = False
        for direction, flag in enumerate((TX_PENDING, RX_PENDING)):
            if phase < self.due[direction]:
                continue
            if self.status & flag:
                self.busy_polls += 1
                continue
            self.status |= flag
            self.due[direction] += (self.divider[direction] + 1) * 8 * INSTRUCTIONS_PER_SECOND
            raised = True
        return raised

    def read_data(self):
        if not self.status & RX_PENDING:
            return 0xff
        self.status &= ~RX_PENDING
        if not self.host_input:
            return 0xff
        self.bytes_in += 1
        return REVERSE_BITS[self.host_input.popleft()]

    def write_data(self, value):
        if not self.status & TX_PENDING:
            return
        self.status &= ~TX_PENDING
        self.host_output.append(REVERSE_BITS[value & 0xff])
        self.bytes_out += 1


class SyncDteMachine(IsdnMachine):
    """Opt-in board variant for the external Ie030002 synchronous probe."""

    timer_poll_instructions = POLL_PERIOD
    allow_native_poll_elision = False

    def __init__(self, image, *args, **kwargs):
        if not isinstance(image, NacImage) or image.digest != SUPPORTED_IMAGE_SHA256:
            raise ValueError("clocked DTE requires the qualified Ie030002.nac image")
        super().__init__(image, *args, **kwargs)
        if self.product_type != 'external' or not self.with_dsp or not self.bri:
            raise ValueError("clocked DTE requires an external I-Modem, DSP and BRI")
        self.clocked_dte = ClockedDte()
        self._sync_xf = None

    @property
    def synchronous_dte_ready(self):
        """The firmware has armed IRQ6 and handed off from the AT UART."""
        mask = self.pic.master.mask
        return (self.clocked_dte.enabled and not mask & (1 << DTE_IRQ)
                and bool(mask & (1 << UART_A_IRQ)))

    def read_port(self, port):
        if self.clocked_dte.enabled:
            if port == PORT_STATUS:
                return self.clocked_dte.status
            if port == PORT_DATA:
                return self.clocked_dte.read_data()
        return super().read_port(port)

    def write_port(self, port, value):
        super().write_port(port, value)
        if port in DIVIDER_PORTS:
            self.clocked_dte.write_divider(port, value)
        elif port == PORT_DATA and self.clocked_dte.enabled:
            self.clocked_dte.write_data(value)
        elif port == PORT_MODE:
            if value == MODE_SYNC_INTERNAL_CLOCK and self.bri.call_state == 'active':
                self.clocked_dte.set_enabled(True, self.instructions)
                self._sync_xf = None
            elif value == MODE_ASYNC_RESTORE:
                self.clocked_dte.set_enabled(False, self.instructions)

    def poll_timers(self, resume=0):
        super().poll_timers(resume)
        dte = self.clocked_dte
        if not dte.enabled:
            return
        if self.bri.call_state != 'active':
            dte.set_enabled(False, self.instructions)
            self._sync_xf = None
            return
        core = self.mailbox.core
        if core is not None:
            xf = core.xf_falling_edges()
            if self._sync_xf is not None and xf > self._sync_xf:
                self.pic.raise_irq(SERVICE_IRQ)
            self._sync_xf = xf
        if not self.pic.master.mask & (1 << DTE_IRQ) and dte.clock(self.instructions):
            self.pic.raise_irq(DTE_IRQ)
