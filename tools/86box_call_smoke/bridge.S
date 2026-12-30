/* IBM PC/XT guest that joins COM1, the modem at 19200, to COM2 at 38400, or as the
 * two DIVISORs say, so that a program on the host can use the modem. */
.code16
.section .text
.set RING, 0x9000               # what came from COM2 and still has to go to COM1
.set MASK, 0x3fff
.ifndef MODEM_DIVISOR
.set MODEM_DIVISOR, 6
.set TERMINAL_DIVISOR, 3
.endif
.global _start
_start:
    cli
    xorw %ax,%ax
    movw %ax,%ds
    movw %ax,%es
    movw %ax,%ss
    movw $0x7c00,%sp
    sti
    movw $0x3f8,%bp
    movb $MODEM_DIVISOR,%bl
    call init_uart
    movw $0x2f8,%bp
    movb $TERMINAL_DIVISOR,%bl
    call init_uart
    xorw %si,%si
    xorw %di,%di
loop:
    movw $0x3fd,%dx             # COM1 to COM2, which is twice as fast
    inb %dx,%al
    movb %al,%bl
    testb $1,%al
    jz 1f
    movw $0x2fd,%dx
    inb %dx,%al
    testb $0x20,%al
    jz 1f
    movw $0x3f8,%dx
    inb %dx,%al
    movw $0x2f8,%dx
    outb %al,%dx
1:  movw $0x2fd,%dx             # COM2 to the ring
    inb %dx,%al
    testb $1,%al
    jz 2f
    movw $0x2f8,%dx
    inb %dx,%al
    movb %al,RING(%di)
    incw %di
    andw $MASK,%di
2:  cmpw %si,%di                # the ring to COM1
    je loop
    testb $0x20,%bl
    jz loop
    movw $0x3fe,%dx
    inb %dx,%al
    testb $0x10,%al             # CTS
    jz loop
    movb RING(%si),%al
    movw $0x3f8,%dx
    outb %al,%dx
    incw %si
    andw $MASK,%si
    jmp loop
init_uart:                      # 8N1, DTR and RTS, FIFOs; divisor in BL
    leaw 3(%bp),%dx
    movb $0x80,%al
    outb %al,%dx
    movw %bp,%dx
    movb %bl,%al
    outb %al,%dx
    incw %dx
    xorb %al,%al
    outb %al,%dx
    incw %dx
    movb $7,%al
    outb %al,%dx
    incw %dx
    movb $3,%al
    outb %al,%dx
    incw %dx
    outb %al,%dx
    ret
