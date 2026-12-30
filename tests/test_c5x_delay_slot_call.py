"""A CALL in a delayed branch's slot runs, and returns to the branch's target."""
import struct
import pytest
from courier_emu.dsp import NativeC5x


# The Sportster Vi's speech decoder does this with BD at 8476 and 8488.
@pytest.mark.parametrize('branch', [(0x7d80, 0x6010), (0xf300, 0x6010)])
def test_call_in_delay_slot_returns_to_branch_target(branch):
    program = [0x8b00] * 0x30
    program[0:6] = [*branch, 0x7a80, 0x6020, 0xae62, 0xdead]  # bd 6010 / call 6020
    program[0x10:0x12] = [0xae61, 0x2222]                     # splk @61, #2222
    program[0x20:0x23] = [0xae60, 0x1111, 0xef00]             # splk @60, #1111 / ret
    with NativeC5x.from_program(0x6000, struct.pack('<48H', *program)) as core:
        core.set_pc(0x6000)
        core.step(4)
        assert [core.data(a) for a in (0x60, 0x61, 0x62)] == [0x1111, 0x2222, 0]
