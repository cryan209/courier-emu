"""The I-modem programs master ICW4=11h and conditionally EOIs its cascade."""
import ctypes
import struct

import pytest

from courier_emu.pic import InterruptControllers
from courier_emu.poll_state import PollState


@pytest.fixture(params=['python', 'native'])
def controller(request):
    pics = InterruptControllers()
    state = PollState()
    pics.bind(state)
    state.ips = 5_000_000
    resources = []
    if request.param == 'python':
        write, read, take = pics.write, pics.read, pics.pending_vector
    else:
        from courier_emu.dsp import ImodemHostIo, ImodemShared, NativeC5x
        from courier_emu.native_bearer import NativeBearer
        from tests.test_board_service_trace import PollCpu
        from tests.test_native_port_models import access

        shared = ImodemShared()
        shared.elide_on, shared.elide_until, shared.clock_frame = 1, 1_000_000, 16
        core = NativeC5x.from_program(0, struct.pack('<2H', 0x7980, 0))
        bearer = NativeBearer()
        bearer.configure(True, [], [None, None], 0)
        model = ImodemHostIo(shared, cycles_per_instruction=8.064, read_quantum=0)
        resources.extend([model, bearer, core])
        model.set_poll_state(state)
        model.set_bearer(bearer)
        model.configure(core.handle, True)
        registers = (ctypes.c_uint32 * 14)()
        registers[4] = 0x9000
        memory = (ctypes.c_uint8 * 0x100000)()
        for vector in range(0x20, 0x30):
            memory[vector * 4:vector * 4 + 4] = struct.pack('<HH', 0x100 + vector, 0x1000)
        cpu = PollCpu(registers, ctypes.addressof(memory), len(memory), None, None, 0, None, 0, 0)
        poll = model.library.courier_imodemio_poll
        poll.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_void_p]
        poll.restype = ctypes.c_int
        now = 0

        def write(port, value):
            assert access(model, 2, port, value, now=now)[0] == 1

        def read(port):
            served, value = access(model, 1, port, now=now)
            assert served == 1
            return value

        def take():
            nonlocal now
            now += 512
            registers[13] = 0x202  # The ISR has executed STI before nesting.
            result = poll(model.context, now, 0x202, ctypes.byref(cpu))
            assert result in (1, 4)
            return registers[12] - 0x100 if result == 4 else None

    for port, value in ((0xf020, 0x11), (0xf021, 0x20), (0xf021, 4), (0xf021, 0x11),
                        (0xf021, 0), (0xf0a0, 0x11), (0xf0a1, 0x28), (0xf0a1, 2),
                        (0xf0a1, 1), (0xf0a1, 0)):
        write(port, value)
    try:
        yield pics, write, read, take
    finally:
        for resource in resources:
            resource.close()


def test_timer_can_preempt_mailbox_and_outer_slave_remains_in_service(controller):
    pics, write, read, take = controller
    pics.raise_irq(13)
    assert take() == 0x2d
    pics.raise_irq(10)
    assert take() == 0x2a
    assert pics.master.isr == 4 and pics.slave.isr == 0x24
    # Original firmware BC150..BC167: slave EOI, read slave ISR, master
    # EOI only when that read is zero. Nested return must retain outer IRQ13.
    write(0xf0a0, 0x20)
    write(0xf0a0, 0x0b)
    assert read(0xf0a0) == 0x20
    pics.raise_irq(14)
    assert take() is None
    write(0xf0a0, 0x20)
    assert read(0xf0a0) == 0
    write(0xf020, 0x20)
    assert take() == 0x2e


def test_would_deliver_predicts_nested_timer_without_mutating_registers(controller):
    pics, _, _, take = controller
    pics.raise_irq(13)
    assert take() == 0x2d
    before = pics.status()
    assert pics.would_deliver([10])
    assert pics.status() == before


def test_ordinary_fully_nested_mode_still_blocks_slave_nesting(controller):
    pics, write, _, take = controller
    write(0xf020, 0x11)
    for value in (0x20, 4, 1, 0):
        write(0xf021, value)
    pics.raise_irq(13)
    assert take() == 0x2d
    pics.raise_irq(10)
    assert take() is None
    write(0xf0a0, 0x20)
    write(0xf020, 0x20)
    assert take() == 0x2a


def test_higher_master_irq_still_blocks_nested_slave_until_eoi(controller):
    pics, write, _, take = controller
    pics.raise_irq(13)
    assert take() == 0x2d
    pics.raise_irq(1)
    assert take() == 0x21
    pics.raise_irq(10)
    assert take() is None
    write(0xf020, 0x20)
    assert take() == 0x2a


@pytest.mark.parametrize('masked', ['master-cascade', 'slave-timer'])
def test_masks_do_not_allow_nested_slave_or_unblock_lower_master_irq(controller, masked):
    pics, write, _, take = controller
    pics.raise_irq(13)
    assert take() == 0x2d
    port, mask = (0xf021, 4) if masked == 'master-cascade' else (0xf0a1, 4)
    write(port, mask)
    pics.raise_irq(10)
    pics.raise_irq(3)
    assert take() is None
    assert not pics.would_deliver([])
    write(port, 0)
    assert take() == 0x2a
    assert pics.master.isr == 4


def test_original_firmware_eoi_sequence_preserves_outer_slave_service(controller):
    from pathlib import Path
    from courier_emu.isdn import IsdnMachine
    from courier_emu.nac import NacImage
    from courier_emu import x86_interpreter as x86

    image = Path('Ie030002.nac')
    if not image.exists():
        pytest.skip('optional original I-modem firmware')
    base, flat = IsdnMachine(NacImage.load(image))._flat_image()
    # The original IRQ13 wrapper explicitly permits nesting (STI; PUSHA).
    assert flat[0x40616 - base:0x40618 - base] == bytes.fromhex('fb60')
    start, end = 0xbc150, 0xbc168
    expected = bytes.fromhex('baa0f0b0209cfaeeecb00beeec0ac07507ba20f0b020eeec')
    assert flat[start - base:end - base] == expected
    pics, write, read, take = controller
    pics.raise_irq(13)
    assert take() == 0x2d
    pics.raise_irq(10)
    assert take() == 0x2a
    cpu = x86.Uc(x86.UC_ARCH_X86, x86.UC_MODE_16, profile='386ex')
    cpu.native_enabled = False
    cpu.mem_map(0, 0x200000)
    cpu.mem_write(base, flat)
    cpu.reg_write(x86.UC_X86_REG_SS, 0x2600)
    cpu.reg_write(x86.UC_X86_REG_SP, 0x8000)
    cpu.hook_add(x86.UC_HOOK_INSN, lambda _cpu, port, size, data: read(port),
                 None, 1, 0, x86.UC_X86_INS_IN)
    cpu.hook_add(x86.UC_HOOK_INSN, lambda _cpu, port, size, value, data: write(port, value),
                 None, 1, 0, x86.UC_X86_INS_OUT)
    for expected_slave, expected_master in [(0x20, 4), (0, 0)]:
        cpu.reg_write(x86.UC_X86_REG_CS, 0xb3d9)
        cpu.reg_write(x86.UC_X86_REG_IP, start - 0xb3d90)
        cpu.emu_start(start, end, count=100)
        assert pics.slave.isr == expected_slave and pics.master.isr == expected_master


def test_icw4_mode_and_reinitialization_are_shared_with_native_model(controller):
    pics, write, _, _ = controller
    assert pics.master.special_fully_nested is True
    assert pics.slave.special_fully_nested is False
    write(0xf020, 0x11)
    assert pics.master.special_fully_nested is False
