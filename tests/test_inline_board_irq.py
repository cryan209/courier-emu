"""Inline clock-boundary IRQ entry must match outer-loop stop and resume."""
import pytest
from courier_emu import x86_interpreter as x
from courier_emu.x86_native import NativeInterpreter


def run(inline, period, watched):
    cpu=x.Uc(0,0)
    cpu.mem_map(0,len(cpu.memory))
    # Main increments AX then loops; handler increments BX and IRET.
    cpu.mem_write(0x100,b"\x40\xeb\xfd")
    cpu.mem_write(0x200,b"\x43\xcf")
    cpu.mem_write(12*4,b"\x00\x02\x00\x00")
    cpu.reg_write(x.UC_X86_REG_IP,0x100)
    cpu.reg_write(x.UC_X86_REG_SP,0x800)
    cpu.reg_write(x.UC_X86_REG_FLAGS,0x202)
    if watched:
        hooks=[]
        cpu.hook_add(x.UC_HOOK_CODE,lambda uc,pc,size,user:hooks.append((uc.retired,pc)),None,0x100,0x102)
        cpu.hook_add(x.UC_HOOK_CODE,lambda uc,pc,size,user:hooks.append((uc.retired,pc)),None,0x200,0x201)
    else:
        hooks=[]
    native=NativeInterpreter(cpu)
    pending=False
    entries=0
    clock=[]
    def service(uc,retired,_):
        nonlocal pending,entries
        clock.append((retired,uc.reg_read(x.UC_X86_REG_IP),uc.reg_read(x.UC_X86_REG_FLAGS)))
        if uc.reg_read(x.UC_X86_REG_FLAGS)&0x200:
            if inline:
                assert native.dispatch_board_irq(uc,12,require_redirect=True)==0x200
                uc.board_irq_reentry=True
                entries+=1
            else:
                pending=True
                uc.emu_stop()
    cpu.instruction_clock_add(period,service)
    count=period*20+7
    while cpu.retired<count:
        pc=cpu.reg_read(x.UC_X86_REG_IP)
        cpu.emu_start(pc,0,count=count-cpu.retired)
        if pending:
            assert native.dispatch_board_irq(cpu,12)==0x200
            pending=False
            entries+=1
    assert not cpu.board_irq_reentry
    return cpu.regs,bytes(cpu.memory),cpu.retired,cpu._clock_next,entries,clock,hooks


@pytest.mark.parametrize("period",[1,4,16,64])
@pytest.mark.parametrize("watched",[False,True])
def test_inline_entry_matches_stopping_at_boundary(period,watched):
    assert run(False,period,watched)==run(True,period,watched)


def test_same_pc_declines_without_state_change():
    cpu=x.Uc(0,0)
    cpu.mem_map(0,len(cpu.memory))
    cpu.reg_write(x.UC_X86_REG_IP,0x100)
    cpu.reg_write(x.UC_X86_REG_SP,0x800)
    cpu.mem_write(12*4,b"\x00\x01\x00\x00")
    native=NativeInterpreter(cpu)
    before=cpu.regs[:],bytes(cpu.memory)
    assert native.dispatch_board_irq(cpu,12,require_redirect=True) is None
    assert (cpu.regs,bytes(cpu.memory))==before
    native._dispatch_board_irq_redirect=None
    assert native.dispatch_board_irq(cpu,12,require_redirect=True) is None
