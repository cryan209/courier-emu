#!/usr/bin/env python3
"""Isolate hardware interrupt entry CPU time on the 80186 board."""
import argparse
from time import process_time
from courier_emu import x86_interpreter as x
from courier_emu.x86_native import NativeInterpreter


def python_entry(cpu, vector):
    ip = cpu.reg_read(x.UC_X86_REG_IP)
    cs = cpu.reg_read(x.UC_X86_REG_CS)
    ss = cpu.reg_read(x.UC_X86_REG_SS)
    sp = cpu.reg_read(x.UC_X86_REG_SP)
    flags = cpu.reg_read(x.UC_X86_REG_FLAGS) & 65535
    for value in (flags, cs, ip):
        sp = (sp - 2) & 65535
        cpu.mem_write((ss * 16 + sp) & 0xfffff, value.to_bytes(2, "little"))
    cpu.reg_write(x.UC_X86_REG_SP, sp)
    table = bytes(cpu.mem_read(vector * 4, 4))
    offset = int.from_bytes(table[:2], "little")
    segment = int.from_bytes(table[2:], "little")
    cpu.reg_write(x.UC_X86_REG_FLAGS, flags & ~0x200)
    cpu.reg_write(x.UC_X86_REG_CS, segment)
    cpu.reg_write(x.UC_X86_REG_IP, offset)
    return (segment * 16 + offset) & 0xfffff


def trial(fast, count):
    cpu = x.Uc(0, 0)
    cpu.mem_map(0, len(cpu.memory))
    native = NativeInterpreter(cpu)
    # Real board-style device hooks, but no hook on this stack/vector.
    cpu.hook_add(x.UC_HOOK_MEM_WRITE, lambda *a: None, None, 0x2a6, 0x2ab)
    cpu.hook_add(x.UC_HOOK_MEM_WRITE, lambda *a: None, None, 0xff00, 0xffff)
    cpu.hook_add(x.UC_HOOK_MEM_READ, lambda *a: None, None, 0xff00, 0xffff)
    cpu.memory[48:52] = bytes.fromhex("34120080")
    start = process_time()
    for i in range(count):
        cpu.regs[x.UC_X86_REG_SP] = 0x180
        cpu.regs[x.UC_X86_REG_CS] = 0x8000
        cpu.regs[x.UC_X86_REG_IP] = i & 65535
        cpu.regs[x.UC_X86_REG_FLAGS] = 0x302
        pc = native.dispatch_board_irq(cpu, 12) if fast else python_entry(cpu, 12)
        assert pc == 0x81234
    return process_time() - start, cpu.regs, bytes(cpu.memory[0x17a:0x180])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--irqs", type=int, default=300000)
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()
    for i in range(args.trials):
        order = (False, True) if i % 2 == 0 else (True, False)
        result = {mode: trial(mode, args.irqs) for mode in order}
        a, b = result[False], result[True]
        assert a[1:] == b[1:]
        print(f"python={a[0]:.6f}s native={b[0]:.6f}s speedup={a[0]/b[0]:.2f}x exact",
              flush=True)


if __name__ == "__main__":
    main()
