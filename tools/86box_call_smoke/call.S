/* IBM PC/XT guest with a modem on COM1 and another on COM2. COM1 dials, and
 * once both have carrier each sends COUNT bytes to the other. Whatever either
 * modem says goes to LPT1 as its port, 0 or 1, and the byte.
 * With OUTSIDE set there is only COM1, and the other end is not in the
 * machine: 1 calls it, 2 calls it with pulses, 3 is called by it. */
.code16
.section .text
.ifndef COUNT
.set COUNT, 2000
.endif
.ifndef OUTSIDE
.set OUTSIDE, 0
.endif
/* setup.txt and called.txt are what COM1 and COM2 are told first, without the AT. */
.ifndef DIVISOR
.set DIVISOR, 12
.endif
.ifndef CARDS
.set CARDS, 0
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
    cld
.if CARDS & 1
    movw $0x0100,%bx       # socket A, index 1 (COM1)
    movw $0x03f8,%bp
    call init_card
.endif
.if CARDS & 2
    movw $0x0340,%bx       # socket B, index 3 (COM2 on SDL0716)
    movw $0x02f8,%bp
    call init_card
.endif
    movw $0x3f8,%bp
    call init_uart
    movw $0x2f8,%bp
    call init_uart
    movw 0x46c,%ax
    movw %ax,(start-_start+0x8000)
    movw $(dial-_start+0x8000),%si
    xorw %di,%di            # 0 waiting to dial, 1 dialling, 2 sending
loop:
    movw $0x3f8,%bp
    movb $0,%bl
    call receive
.if !OUTSIDE
    movw $0x2f8,%bp
    movb $1,%bl
    call receive
.endif
    cmpw $1,%di
    je dialling
    ja sending
    movw 0x46c,%ax
    subw (start-_start+0x8000),%ax
    cmpw $150,%ax           # 8 s for the modems to start
    jb loop
.if !OUTSIDE
    # A modem learns the speed of its port from a command.
    movw $(hello-_start+0x8000),%bx
3:  movw $0x2fd,%dx
    inb %dx,%al
    testb $0x20,%al
    jz 3b
    movb (%bx),%al
    movw $0x2f8,%dx
    outb %al,%dx
    incw %bx
    cmpb $0,(%bx)
    jne 3b
.endif
    incw %di
    jmp loop
dialling:
    cmpb $0,(%si)
    je carrier
    movw $0x3fd,%dx
    inb %dx,%al
    testb $0x20,%al
    jz loop
    lodsb
    movw $0x3f8,%dx
    outb %al,%dx
    jmp loop
carrier:
.if CARDS
    # SDL0716 can assert DCD before reporting the negotiated connection.
    # Don't send data while the modem can still echo it as AT input.
    cmpb $8,(seen_connect-_start+0x8000)
    jne wait_carrier
.if !OUTSIDE
    cmpb $8,(seen_connect-_start+0x8001)
    jne wait_carrier
.endif
.endif
    movw $0x3fe,%dx
    inb %dx,%al
.if !OUTSIDE
    movb %al,%ah
    movw $0x2fe,%dx
    inb %dx,%al
    andb %ah,%al
.endif
    testb $0x80,%al
    jnz 1f
wait_carrier:
    movw 0x46c,%ax
    movw %ax,(start-_start+0x8000)
    jmp loop
1:  movw 0x46c,%ax
    subw (start-_start+0x8000),%ax
    cmpw $36,%ax            # carrier for 2 s
    jb loop
    incw %di
    jmp loop
sending:
    movw $0x3f8,%bp
    movw $(sent-_start+0x8000),%si
    call transmit
.if !OUTSIDE
    movw $0x2f8,%bp
    movw $(sent-_start+0x8002),%si
    call transmit
.endif
    jmp loop

.if CARDS
/* Cirrus PD6722 ExCA at 3E0h. Map attribute space at D0000h, set
 * COR, then leave only the eight UART ports mapped. */
init_card:
    movw $0x03e0,%dx
    movb %bl,%al
    orb $1,%al
    outb %al,%dx
    incw %dx
    inb %dx,%al
    andb $0x0c,%al
    cmpb $0x0c,%al
    jne card_failed
    movw $(card_regs-_start+0x8000),%si
1:  lodsw
    cmpb $0xff,%al
    je 2f
    call card_reg
    jmp 1b
2:  movw $0xd000,%ax
    movw %ax,%es
    cmpb $1,%es:0           # CISTPL_DEVICE in attribute space
    jne card_failed
    movb %bh,%al
    movb %al,%es:0x1e6      # SDL0716 COR: select the matching fixed COM address
    cmpb %al,%es:0x1e6
    jne card_failed
    cmpb $0x0e,%es:0x1ea    # PRR: ready, battery good
    jne card_failed
    xorw %ax,%ax
    movw %ax,%es
    movw %bp,%cx
    movb $0x08,%al
    movb %cl,%ah
    call card_reg
    movb $0x09,%al
    movb %ch,%ah
    call card_reg
    movb $0x0a,%al
    movb %cl,%ah
    addb $7,%ah
    call card_reg
    movb $0x0b,%al
    movb %ch,%ah
    call card_reg
    movw $0x4006,%ax       # enable I/O window, close attribute window
    jmp card_reg
card_failed:
    movb $5,%al            # error record: socket number follows
    call logbyte
    movb %bl,%al
    shrb $6,%al
    call logbyte
    jmp .
card_reg:
    movw $0x03e0,%dx
    orb %bl,%al
    outb %al,%dx
    incw %dx
    movb %ah,%al
    outb %al,%dx
    ret
card_regs:
    .byte 0x02,0x90, 0x03,0x60   # power on, release RESET, I/O card
    .byte 0x10,0xd0, 0x11,0x00   # memory window D0000-D0FFF
    .byte 0x12,0xd0, 0x13,0x00
    .byte 0x14,0x30, 0x15,0x7f   # page offset -D0, attribute space
    .byte 0x06,0x01, 0xff,0x00
.endif

/* The next byte of a count, if there is room for it and CTS is on. COM2's are
 * the complement of COM1's. */
transmit:
    cmpw $COUNT,(%si)
    jae 2f
    call uart_status
    testb $0x20,%al
    jz 2f
    incw %dx
    inb %dx,%al
    testb $0x10,%al
    jz 2f
    movw (%si),%ax
    addb %ah,%al
    cmpw $0x2f8,%bp
    jne 1f
    notb %al
1:  movw %bp,%dx
    outb %al,%dx
    incw (%si)
2:  ret
/* Reading LSR clears overrun, including when polling for transmit space.
 * During payload transfer emit (3 for COM1 or 4 for COM2, LSR) on LPT1. */
uart_status:
    leaw 5(%bp),%dx
    inb %dx,%al
    cmpw $2,%di
    jne status_done
    testb $2,%al
    jz status_done
    pushw %ax
    movb $3,%al
    cmpw $0x3f8,%bp
    je report_overrun
    incb %al
report_overrun:
    call logbyte
    popw %ax
    pushw %ax
    call logbyte
    popw %ax
    leaw 5(%bp),%dx
status_done:
    ret
receive:
    call uart_status
    testb $1,%al
    jz 2b
    movb %bl,%al
    call logbyte
    movw %bp,%dx
    inb %dx,%al
.if CARDS
    pushw %bx
    pushw %di
    xorb %bh,%bh
    leaw (seen_connect-_start+0x8000)(%bx),%di
    movb (%di),%bl
    cmpb $8,%bl
    je 1f
    cmpb (connect_word-_start+0x8000)(%bx),%al
    jne 3f
    incb (%di)
    jmp 1f
3:  movb $0,(%di)
    cmpb $'C',%al
    jne 1f
    incb (%di)
1:  popw %di
    popw %bx
.endif
logbyte:
    movw 0x408,%dx          # LPT1 base, from the BIOS
    outb %al,%dx
    incw %dx
    incw %dx
    movb $0x0d,%al          # pulse STROBE
    outb %al,%dx
    movb $0x0c,%al
    outb %al,%dx
    ret
init_uart:                  # 8N1, DTR and RTS
    leaw 3(%bp),%dx
    movb $0x80,%al
    outb %al,%dx
    movw %bp,%dx
    movb $DIVISOR,%al       # the modem connects no faster than its port
    outb %al,%dx
    incw %dx
    xorb %al,%al
    outb %al,%dx
    incw %dx                # FCR at base + 2
    movb $7,%al             # enable FIFO, clear receive and transmit queues
    outb %al,%dx
    incw %dx                # LCR
    movb $3,%al
    outb %al,%dx
    incw %dx
    outb %al,%dx
    ret
.if CARDS
seen_connect: .byte 0,0
connect_word: .ascii "CONNECT "
.endif
start: .word 0
sent: .word 0,0
hello: .ascii "AT"
    .incbin "called.txt"
    .asciz "\r"
.if OUTSIDE == 3
dial: .ascii "AT"
    .incbin "setup.txt"
    .asciz "\r"
.elseif OUTSIDE == 2
dial: .ascii "AT"
    .incbin "setup.txt"
    .asciz "DP5550102\r"
.else
dial: .ascii "AT"
    .incbin "setup.txt"
    .asciz "DT5550102\r"
.endif
