"""Board interrupt entry must preserve the existing stack/vector semantics."""
import random
from courier_emu import x86_interpreter as x
from courier_emu.x86_native import NativeInterpreter


def python_board_irq(cpu, vector):
    ip, cs, ss, sp, flags = (cpu.reg_read(r) for r in
                            (x.UC_X86_REG_IP, x.UC_X86_REG_CS, x.UC_X86_REG_SS,
                             x.UC_X86_REG_SP, x.UC_X86_REG_FLAGS))
    for value in (flags & 65535, cs, ip):
        sp = (sp - 2) & 65535
        cpu.mem_write((ss * 16 + sp) & 0xfffff, value.to_bytes(2, "little"))
    cpu.reg_write(x.UC_X86_REG_SP, sp)
    table = bytes(cpu.mem_read(vector * 4, 4))
    offset, segment = int.from_bytes(table[:2], "little"), int.from_bytes(table[2:], "little")
    cpu.reg_write(x.UC_X86_REG_FLAGS, flags & ~0x200)
    cpu.reg_write(x.UC_X86_REG_CS, segment)
    cpu.reg_write(x.UC_X86_REG_IP, offset)
    return (segment * 16 + offset) & 0xfffff


def cpus():
    a,b=x.Uc(0,0),x.Uc(0,0)
    for c in (a,b): c.mem_map(0,len(c.memory))
    return a,b,NativeInterpreter(b)


def test_random_board_irq_entry_matches_reference():
    rng=random.Random(0x80186)
    a,b,native=cpus()
    for _ in range(20000):
        vector=rng.randrange(256)
        r=[rng.randrange(65536) for _ in range(14)]
        if rng.randrange(4)==0:
            # Include wrap of SP and deliberately stack on the vector table.
            r[x.UC_X86_REG_SS]=0
            r[x.UC_X86_REG_SP]=vector*4+rng.choice((0,2,4,6,8))
        sp,ss=r[x.UC_X86_REG_SP],r[x.UC_X86_REG_SS]
        addresses=[(ss*16+((sp-2*i)&65535))&0xfffff for i in (1,2,3)]
        if 0xfffff in addresses:
            continue
        a.regs[:]=b.regs[:]=r
        table=vector*4
        raw=rng.randbytes(4)
        a.memory[table:table+4]=b.memory[table:table+4]=raw
        pc=python_board_irq(a,vector)
        assert native.dispatch_board_irq(b,vector)==pc
        assert a.regs==b.regs
        for address in addresses:
            assert a.memory[address:address+2]==b.memory[address:address+2]
        assert a.memory[table:table+4]==b.memory[table:table+4]
    assert a.memory==b.memory


def test_declines_hooks_before_any_mutation():
    for which in ("stack","second-stack","vector","global"):
        a,b,native=cpus()
        b.reg_write(x.UC_X86_REG_SP,0x100)
        address={"stack":0xfe,"second-stack":0xfc}.get(which,0x30)
        if which=="global":
            b.hook_add(x.UC_HOOK_MEM_WRITE,lambda *args:None)
        else:
            kind=x.UC_HOOK_MEM_WRITE if which.endswith("stack") else x.UC_HOOK_MEM_READ
            b.hook_add(kind,lambda *args:None,None,address,address)
        regs,mem=b.regs[:],bytes(b.memory)
        assert native.dispatch_board_irq(b,12) is None
        assert b.regs==regs and b.memory==mem


def test_declines_outside_mapping_and_odd_wrap():
    a,b,native=cpus()
    b.reg_write(x.UC_X86_REG_SS,0xffff)
    b.reg_write(x.UC_X86_REG_SP,0x11) # first push starts at fffff
    regs,mem=b.regs[:],bytes(b.memory)
    assert native.dispatch_board_irq(b,12) is None
    assert b.regs==regs and b.memory==mem
    b.mapped[:]=[(0,0x1000,7)]
    assert native.dispatch_board_irq(b,12) is None


def test_zero_vector_and_tf_are_not_worker_semantics():
    a,b,native=cpus()
    for cpu in (a,b):
        cpu.reg_write(x.UC_X86_REG_SP,0x100)
        cpu.reg_write(x.UC_X86_REG_FLAGS,0x302)
    assert native.dispatch_board_irq(b,12)==python_board_irq(a,12)==0
    assert b.regs==a.regs
    assert b.reg_read(x.UC_X86_REG_FLAGS)==0x102


def test_old_library_and_386ex_decline_without_mutation():
    _,cpu,native=cpus()
    native._dispatch_board_irq=None
    before=cpu.regs[:],bytes(cpu.memory)
    assert native.dispatch_board_irq(cpu,12) is None
    assert (cpu.regs,bytes(cpu.memory))==before
    other=x.Uc(0,0,profile="386ex")
    other.mem_map(0,len(other.memory))
    assert NativeInterpreter(other).dispatch_board_irq(other,12) is None
