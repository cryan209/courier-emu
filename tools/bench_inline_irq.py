#!/usr/bin/env python3
"""Compare stopping/resuming versus inline hardware IRQ entry in a CPU loop."""
import argparse
from time import process_time
from courier_emu import x86_interpreter as x
from courier_emu.x86_native import NativeInterpreter


def trial(inline, count, period):
    cpu = x.Uc(0, 0)
    cpu.mem_map(0, len(cpu.memory))
    cpu.mem_write(0x100, b"\x40\xeb\xfd") # INC AX; loop
    cpu.mem_write(0x200, b"\x43\xcf") # INC BX; IRET
    cpu.mem_write(48, b"\x00\x02\x00\x00")
    cpu.reg_write(x.UC_X86_REG_IP, 0x100)
    cpu.reg_write(x.UC_X86_REG_SP, 0x800)
    cpu.reg_write(x.UC_X86_REG_FLAGS, 0x202)
    native = NativeInterpreter(cpu)
    pending = False
    entries = 0
    def service(uc, retired, _):
        nonlocal pending, entries
        if uc.reg_read(x.UC_X86_REG_FLAGS) & 0x200:
            if inline:
                assert native.dispatch_board_irq(uc, 12, require_redirect=True) == 0x200
                uc.board_irq_reentry = True
                entries += 1
            else:
                pending = True
                uc.emu_stop()
    cpu.instruction_clock_add(period, service)
    start = process_time()
    while cpu.retired < count:
        cpu.emu_start(cpu.reg_read(x.UC_X86_REG_IP), 0, count=count-cpu.retired)
        if pending:
            assert native.dispatch_board_irq(cpu, 12) == 0x200
            pending = False
            entries += 1
    return process_time()-start, cpu.regs, bytes(cpu.memory), cpu.retired, cpu._clock_next, entries


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instructions",type=int,default=300000)
    parser.add_argument("--period",type=int,default=16)
    parser.add_argument("--trials",type=int,default=3)
    args=parser.parse_args()
    for i in range(args.trials):
        order=(False,True) if i%2==0 else (True,False)
        results={mode:trial(mode,args.instructions,args.period) for mode in order}
        separate,inline=results[False],results[True]
        assert separate[1:]==inline[1:]
        print(f"outer={separate[0]:.6f}s inline={inline[0]:.6f}s entries={inline[-1]} "
              f"reduction={100*(1-inline[0]/separate[0]):.1f}% exact",flush=True)

if __name__=="__main__":
    main()
