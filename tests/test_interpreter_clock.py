import pytest

from courier_emu import x86_interpreter as x86


def _cpu(code: bytes):
    cpu = x86.Uc(0, 0, profile="186eb")
    cpu.mem_map(0, 0x1000)
    cpu.mem_write(0, code)
    return cpu


def test_instruction_clock_calls_at_bounded_intervals():
    cpu = _cpu(b"\x90" * 12)
    calls = []
    cpu.instruction_clock_add(4, lambda _cpu, total, _user: calls.append(total))

    cpu.emu_start(0, 0, count=10)

    assert calls == [4, 8]
    assert cpu.retired == 10


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('global_hook', [False, True])
def test_clock_can_install_code_hook_during_current_run(native, global_hook):
    cpu = _cpu(b'\x90' * 12)
    cpu.native_enabled = native
    seen = []

    def install(cpu, total, _user):
        if total == 4:
            bounds = {} if global_hook else dict(begin=3, end=5)
            cpu.hook_add(x86.UC_HOOK_CODE,
                         lambda _cpu, address, _size, _user: seen.append(address),
                         **bounds)

    cpu.instruction_clock_add(4, install)
    cpu.emu_start(0, 0, count=10)
    assert seen == (list(range(3, 10)) if global_hook else [3, 4, 5])
    assert cpu.retired == 10
    assert cpu.reg_read(x86.UC_X86_REG_IP) == 10


@pytest.mark.parametrize('native', [False, True])
def test_memory_callback_can_install_code_hook_for_following_instruction(native):
    cpu = _cpu(bytes.fromhex('c606000201') + b'\x90' * 4)
    cpu.native_enabled = native
    seen = []

    def install(cpu, *_args):
        cpu.hook_add(x86.UC_HOOK_CODE,
                     lambda _cpu, address, _size, _user: seen.append(address),
                     begin=5, end=6)

    cpu.hook_add(x86.UC_HOOK_MEM_WRITE, install, begin=0x200, end=0x200)
    cpu.emu_start(0, 0, count=5)
    assert seen == [5, 6]
    assert cpu.retired == 5
    assert cpu.mem_read(0x200, 1) == b'\x01'


def test_single_global_hook_refreshes_when_it_adds_a_ranged_hook():
    cpu = _cpu(b'\x90' * 4)
    seen = []

    def install(cpu, address, _size, _user):
        if address == 0:
            cpu.hook_add(x86.UC_HOOK_CODE,
                         lambda _cpu, address, _size, _user: seen.append(address),
                         begin=1, end=2)

    cpu.hook_add(x86.UC_HOOK_CODE, install)
    cpu.emu_start(0, 0, count=4)
    assert seen == [1, 2]
    assert cpu.retired == 4


def test_instruction_clock_can_stop_before_boundary_instruction():
    cpu = _cpu(b"\x90" * 12)

    def stop(cpu, _total, _user):
        cpu.emu_stop()

    cpu.instruction_clock_add(4, stop)
    cpu.emu_start(0, 0, count=10)

    assert cpu.retired == 3
    assert cpu.reg_read(x86.UC_X86_REG_IP) == 3
