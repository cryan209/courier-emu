# BIOS boot-sector probe: external serial Plug and Play (no AT commands).
.code16
.section .text
.global _start
_start:
    cli
    xorw %ax,%ax
    movw %ax,%ds
    movw %ax,%ss
    movw $0x7c00,%sp
    sti
    cld
    # COM2 9600/8N1 evidence logger (not attached to the modem).
    movw $0x2fb,%dx
    movb $0x80,%al
    outb %al,%dx
    movw $0x2f8,%dx
    movb $12,%al
    outb %al,%dx
    incw %dx
    xorb %al,%al
    outb %al,%dx
    movw $0x2fb,%dx
    movb $3,%al
    outb %al,%dx
    movw $0x2fc,%dx
    movb $3,%al
    outb %al,%dx
    movb $'B',%al
    call logbyte
    # COM1 1200/7N1, standard PnP physical link.
    movw $0x3fb,%dx
    movb $0x80,%al
    outb %al,%dx
    movw $0x3f8,%dx
    movb $96,%al
    outb %al,%dx
    incw %dx
    xorb %al,%al
    outb %al,%dx
    movw $0x3fb,%dx
    movb $2,%al
    outb %al,%dx
    # Allow modem firmware to complete self-test. BIOS tick ~54.9ms.
    movw $180,%cx
    call waitticks
    movw $1,%bp
trial:
    # DTR=RTS=0, then DTR only, then DTR+RTS. Sweep BIOS-timed wait
    # values because host modem and guest emulated clocks are independent.
    movw $0x3fc,%dx
    xorb %al,%al
    outb %al,%dx
    movw $6,%cx
    call waitticks
    movw $0x3fc,%dx
    movb $1,%al
    outb %al,%dx
    movw %bp,%cx
    call waitticks
    movw $0x3fc,%dx
    movb $3,%al
    outb %al,%dx
    movb $'T',%al
    call logbyte
    movw %bp,%ax
    call logbyte
    # Wait up to 2 secs for actual opening delimiter. If nothing received,
    # repeat with a new delay. No fabricated device string or AT query.
    movw 0x46c,%di
find_start:
    movw $0x3fd,%dx
    inb %dx,%al
    testb $1,%al
    jnz startbyte
    movw 0x46c,%ax
    subw %di,%ax
    cmpw $36,%ax
    jb find_start
    incw %bp
    cmpw $24,%bp
    jb trial
    movb $'F',%al
    call logbyte
    jmp done
startbyte:
    movw $0x3f8,%dx
    inb %dx,%al
    cmpb $'(',%al
    jne find_start
    # The complete observed identifier, up to 256 bytes, is sent via COM2
    # to the host evidence file for exact content and checksum checking.
    call logbyte
    movw $255,%si
    movw 0x46c,%di
get_id:
    movw $0x3fd,%dx
    inb %dx,%al
    testb $1,%al
    jnz idbyte
    movw 0x46c,%ax
    subw %di,%ax
    cmpw $54,%ax
    jb get_id
    jmp done
idbyte:
    movw $0x3f8,%dx
    inb %dx,%al
    pushw %ax
    call logbyte
    popw %ax
    cmpb $')',%al
    je done
    decw %si
    jnz get_id
done:
    hlt
    jmp done
waitticks:
    movw 0x46c,%bx
1:  movw 0x46c,%ax
    subw %bx,%ax
    cmpw %cx,%ax
    jb 1b
    ret
logbyte:
    pushw %ax
    pushw %dx
    pushw %bx
    movb %al,%bl
2:  movw $0x2fd,%dx
    inb %dx,%al
    testb $0x20,%al
    jz 2b
    movw $0x2f8,%dx
    movb %bl,%al
    outb %al,%dx
    popw %bx
    popw %dx
    popw %ax
    ret
