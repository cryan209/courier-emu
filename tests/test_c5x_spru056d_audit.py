"""Five places the core departed from SPRU056D, found auditing it for MICA."""
import struct

from courier_emu.dsp import NativeC5x

OVM, OV, C = 1 << 6, 1 << 5, 1 << 3

# Pieces used below (SPRU056D chapter 6 opcodes).
CLRC_SXM, SETC_SXM, SETC_C, SETC_OVM = 0xBE46, 0xBE47, 0xBE4F, 0xBE43
SFL, SACB = 0xBE09, 0xBE1E
ACC_80000000 = (CLRC_SXM, 0xBF8F, 0x8000, SFL)   # lacc #8000, 15 ; sfl


def program(*words: int) -> bytes:
    return struct.pack(f"<{len(words)}H", *words)


def run(*words: int, steps: int, ports=()) -> tuple[dict, list[int]]:
    with NativeC5x.from_program(0, program(*words), rebuild=True) as core:
        core.step(steps)
        return core.state(), [core.io_output(port) for port in ports]


def test_subc_sets_ov_without_saturating():
    # 80000000h - (1 << 15) overflows to positive: OV is set, OVM is not
    # consulted, and C is set because the unsigned subtraction does not borrow.
    state, _ = run(0xAE60, 0x0001, *ACC_80000000, SETC_OVM, 0x0A60, steps=7)
    assert state["acc"] & 0xFFFFFFFF == 0xFFFF0001
    assert state["flags"] & OV
    assert state["flags"] & C


def test_sbbb_affects_c_only():
    # 80000000h - 1 - 0: no OV and no saturation even under OVM.
    state, _ = run(0xB901, SACB, *ACC_80000000, SETC_C, SETC_OVM, 0xBE19, steps=9)
    assert state["acc"] & 0xFFFFFFFF == 0x7FFFFFFF
    assert not state["flags"] & OV
    assert state["flags"] & C


def test_adcb_keeps_the_carry_when_accb_is_all_ones():
    # 5 + FFFFFFFFh + 1 = 5 with a carry out; folding C into ACCB first
    # wrapped it to 0 and lost the carry.
    state, _ = run(SETC_SXM, 0xBF80, 0xFFFF, SACB, 0xB905, SETC_C, 0xBE11, steps=6)
    assert state["acc"] & 0xFFFFFFFF == 5
    assert state["flags"] & C
    assert not state["flags"] & OV


def test_mac_loads_treg1_when_trm_is_clear():
    # TRM is clear out of reset. MAC is a 'C2x instruction, so its data
    # operand reaches TREG1 too, and SATL then shifts by it.
    state, _ = run(0xAE60, 0x0004, 0xA260, 0x0000, 0xB980, 0xBE5B, steps=4)
    assert state["acc"] & 0xFFFFFFFF == 0x08


def test_repeated_out_writes_consecutive_ports():
    state, ports = run(0xAE60, 0x1234, 0xBB02, 0x0C60, 0x0200, steps=3,
                       ports=(0x200, 0x201, 0x202))
    assert ports == [0x1234, 0x1234, 0x1234]


def test_trap_and_nmi_instructions_take_their_vectors():
    # Both push the next PC, which the POP at each vector shows; NMI alone
    # masks interrupts.
    INTM, CLRC_INTM, NOP, POP = 1 << 7, 0xBE40, 0x8B00, 0xBE32
    for opcode, vector, masked in ((0xBE51, 0x22, False), (0xBE52, 0x24, True)):
        words = [NOP] * 0x28
        words[0], words[1], words[vector] = CLRC_INTM, opcode, POP
        state, _ = run(*words, steps=3)
        assert state["pc"] == vector + 1
        assert state["acc"] & 0xFFFF == 2
        assert bool(state["flags"] & INTM) == masked


def test_sach_postshift_discards_high_bits_even_with_ovm():
    # Vi synthesis uses SACH with shift 4. The postscaler loses high
    # bits without saturating or affecting the accumulator (6-221).
    state, ports = run(SETC_OVM, 0xBF8F, 0x1100, 0x9C60, 0x0C60, 0x0200,
                       steps=4, ports=(0x200,))
    assert ports == [0x8800]
    assert state["acc"] == 0x08800000
    assert not state["flags"] & OV
