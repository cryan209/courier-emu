"""Exercise the I-modem's original LAPM ACK and poll-recovery handlers."""
from pathlib import Path

import pytest

from courier_emu import x86_interpreter as x86
from courier_emu.nac import NacImage


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('previous,ack,next_ns,expected_timer', [
    (95, 96, 101, 30), (59, 60, 64, 30),  # ACK advances, so refresh the timer.
    (97, 97, 106, 11),  # Same ACK edge: does not refresh the countdown.
])
def test_rr_accepts_ack_without_rewinding_until_poll_final(native, previous, ack, next_ns, expected_timer):
    path = Path(__file__).resolve().parents[1] / 'Ie030002.nac'
    if not path.is_file():
        pytest.skip('original I-modem image unavailable')
    base, flat = NacImage.load(path).flatten()
    for address, signature in {
        0xaf0eb: 'e889ff723ac6069de501eb2e',  # RR command with P=1
        0xaf0f8: 'f606b1e501742ce875ff7226e8c5f6c606b1e500',  # RR response with F=1
        0xaf113: 'a0aae5a2a9e5c606a5e503',  # Rewind next NS to acknowledged edge
        0xaf0cb: 'a2aae52a06a9e5',  # Store cumulative ACK edge
        0xaedeb: 'a0a9e53a06a8e575662a06aae5',  # Choose retry or compare outstanding window
    }.items():
        assert flat[address - base:address - base + len(bytes.fromhex(signature))] == bytes.fromhex(signature)
    cpu = x86.Uc(0, 0, profile='386ex')
    cpu.native_enabled = native
    cpu.mem_map(0, 0x200000)
    cpu.mem_write(base, flat)
    for segment in (x86.UC_X86_REG_DS, x86.UC_X86_REG_ES, x86.UC_X86_REG_SS):
        cpu.reg_write(segment, 0x2600)

    def put(offset, value):
        cpu.mem_write(0x26000 + offset, bytes([value]))

    def get(offset):
        return cpu.mem_read(0x26000 + offset, 1)[0]

    for address in (0xaf1b6, 0xaee0e, 0xaee5a):
        cpu.hook_add(x86.UC_HOOK_CODE, lambda uc, *_: uc.emu_stop(), None, address, address)

    def run(start, end):
        cpu.reg_write(x86.UC_X86_REG_CS, 0xa000)
        cpu.reg_write(x86.UC_X86_REG_IP, start - 0xa0000)
        cpu.reg_write(x86.UC_X86_REG_AX, ack)
        cpu.reg_write(x86.UC_X86_REG_SP, 0x8000)
        cpu.mem_write(0x2e000, (end - 0xa0000).to_bytes(2, 'little'))
        cpu.emu_start(start, end, count=150)
        assert cpu.reg_read(x86.UC_X86_REG_IP) == end - 0xa0000

    for offset, value in {0xe5a5: 3, 0xe5a8: next_ns, 0xe5a9: next_ns,
                          0xe5aa: previous, 0xe5bc: 15, 0xe537: 30, 0xe57f: 11}.items():
        put(offset, value)
    # The synthetic descriptor table is empty: this only exercises the ACK
    # bookkeeping and branch selection, not freeing saved payload buffers.
    run(0xaf0eb, 0xaf1b6)
    assert get(0xe5aa) == ack
    assert get(0xe5a9) == next_ns
    assert get(0xe59d) == 1
    assert get(0xe5b0) == 1
    assert get(0xe57f) == expected_timer
    run(0xaedeb, 0xaee0e)  # Window permits a visit to new-payload availability.

    # Reconstruct the state at the second RR's receive hook, after the local
    # timer has initiated a poll. The F=1 RR carries the *same* ACK edge.
    for offset, value in {0xe5a5: 4, 0xe5b1: 1, 0xe57e: 29}.items():
        put(offset, value)
    run(0xaf0f8, 0xaf1b6)
    assert get(0xe5aa) == ack
    assert get(0xe5a9) == ack
    assert get(0xe5a8) == next_ns
    assert get(0xe5a5) == 3 and get(0xe5b1) == get(0xe57e) == 0
    run(0xaedeb, 0xaee5a)  # Goes to the retransmit path, not new-payload lookup.
