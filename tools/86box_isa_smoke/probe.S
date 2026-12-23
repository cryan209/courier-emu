/* IBM PC/XT second-stage integration probe for the internal Courier ISA PnP
 * card. Real 279h/A79h/283h PnP isolation and 16550 UART I/O, no host AT shim. */
.code16
.section .text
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
    # Ordinary COM1 is an independent 115200/8N1 evidence logger.
    # It never accesses the PnP card or the modem's data path.
    movw $0x3fb,%dx
    movb $0x80,%al
    outb %al,%dx
    movw $0x3f8,%dx
    movb $1,%al
    outb %al,%dx
    incw %dx
    xorb %al,%al
    outb %al,%dx
    movw $0x3fb,%dx
    movb $3,%al
    outb %al,%dx
    movw $0x3fc,%dx
    outb %al,%dx
    movb $'B',%al
    call logbyte
    call key
    movw $0x0602,%ax       # reset CSNs and return to WAIT_FOR_KEY
    call pnp_write
    call key
    movw $0xa000,%ax       # RD_DATA = 283h
    call pnp_write
    movw $0x0003,%ax       # Wake[0]
    call pnp_write
    movw $0x279,%dx
    movb $1,%al
    outb %al,%dx
    movw $0x283,%dx
    movw $(idbuf-_start+0x8000),%di
    movw $9,%cx
read_byte:
    movb $8,%bh
    xorb %bl,%bl
read_bit:
    inb %dx,%al
    cmpb $0x55,%al
    jne zero_bit
    inb %dx,%al
    cmpb $0xaa,%al
    je 9f
    jmp fail
9:
    stc
    jmp bit_done
zero_bit:
    testb %al,%al
    je 9f
    jmp fail
9:
    inb %dx,%al
    testb %al,%al
    je 9f
    jmp fail
9:
    clc
bit_done:
    rcrb $1,%bl
    decb %bh
    jnz read_bit
    movb %bl,%al
    stosb
    loop read_byte
    movb $'I',%al
    call logbyte
    movw $(idbuf-_start+0x8000),%si
    movw $9,%cx
logid:
    lodsb
    call logbyte
    loop logid
    cmpw $0x7256,(idbuf-_start+0x8000)
    je 9f
    jmp fail
9:
    cmpw $0x0900,(idbuf-_start+0x8002)
    je 9f
    jmp fail
9:
    movw $0x0106,%ax       # assign CSN1
    call pnp_write
    movw $0x0007,%ax       # select LDN0
    call pnp_write
    movw $0x0030,%ax
    call pnp_write
    movw $0x3ed,%dx
    inb %dx,%al
    call logbyte
    cmpb $0xff,%al
    je 9f
    jmp fail
9:
    # Activate at COM3 03E8 IRQ4.
    movw $0x0360,%ax
    call pnp_write
    movw $0xe861,%ax
    call pnp_write
    movw $0x0470,%ax
    call pnp_write
    movw $0x0271,%ax       # high edge
    call pnp_write
    movw $0x0130,%ax
    call pnp_write
    movw $0x3ed,%dx
    inb %dx,%al
    call logbyte
    cmpb $0x60,%al
    je 9f
    jmp fail
9:
    movb $'A',%al
    call logbyte
    movw $0x3e8,%bp
    call init_uart
    # Bring up DTR after changing PnP resources; allow initial native
    # autobaud/setup scheduling time without generating AT retries.
    movw $18,%cx
    call waitticks
    movw $(msg1-_start+0x8000),%si
    call send
    call waitok
    movb $1,%al
    call logbyte
    movw $(msg2-_start+0x8000),%si
    call send
    call waitok
    movb $2,%al
    call logbyte
    # Release old I/O address and move to COM4 (02E8 IRQ3).
    movw $0x0030,%ax
    call pnp_write
    movw $0x3ed,%dx
    inb %dx,%al
    call logbyte
    cmpb $0xff,%al
    je 9f
    jmp fail
9:
    movw $0x0260,%ax
    call pnp_write
    movw $0xe861,%ax
    call pnp_write
    movw $0x0370,%ax
    call pnp_write
    movw $0x0130,%ax
    call pnp_write
    movw $0x2ed,%dx
    inb %dx,%al
    call logbyte
    cmpb $0x60,%al
    je 9f
    jmp fail
9:
    movb $'M',%al
    call logbyte
    movw $0x2e8,%bp
    call init_uart
    movw $18,%cx
    call waitticks
    movw $(msg3-_start+0x8000),%si
    call send
    call waitok
    movb $3,%al
    call logbyte
    movw $(msg4-_start+0x8000),%si
    call send
    call waitok
    movb $4,%al
    call logbyte
    movb $'P',%al
    call logbyte
    movw $(passmsg-_start+0x8000),%si
    jmp print
fail:
    pushw %ax
    movb $'F',%al
    call logbyte
    popw %ax
    call logbyte
    movw $(failmsg-_start+0x8000),%si
print:
    lodsb
    testb %al,%al
    jz done
    movb $0x0e,%ah
    xorw %bx,%bx
    int $0x10
    jmp print
done: hlt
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
2:  movw $0x3fd,%dx
    inb %dx,%al
    testb $0x20,%al
    jz 2b
    movw $0x3f8,%dx
    movb %bl,%al
    outb %al,%dx
    popw %bx
    popw %dx
    popw %ax
    ret
key:
    movw $0x279,%dx
    xorb %al,%al
    outb %al,%dx
    outb %al,%dx
    movw $(pnpkey-_start+0x8000),%si
    movw $32,%cx
keyloop: lodsb
    outb %al,%dx
    loop keyloop
    ret
pnp_write:
    movw $0x279,%dx
    outb %al,%dx
    movb %ah,%al
    movw $0xa79,%dx
    outb %al,%dx
    ret
init_uart:
    leaw 3(%bp),%dx
    movb $0x80,%al
    outb %al,%dx
    movw %bp,%dx
    movb $12,%al
    outb %al,%dx
    incw %dx
    xorb %al,%al
    outb %al,%dx
    leaw 3(%bp),%dx
    movb $3,%al
    outb %al,%dx
    incw %dx
    outb %al,%dx
    ret
send:
    lodsb
    testb %al,%al
    jz sendend
    movb %al,%bl
txpoll:
    leaw 5(%bp),%dx
    inb %dx,%al
    testb $0x20,%al
    jz txpoll
    movw %bp,%dx
    movb %bl,%al
    outb %al,%dx
    jmp send
sendend: ret
waitok:
    movw $(ok_line-_start+0x8000),%si
rxpoll:
    leaw 5(%bp),%dx
    inb %dx,%al
    testb $1,%al
    jz rxpoll
    movw %bp,%dx
    inb %dx,%al
    cmpb (%si),%al
    jne mismatch
    incw %si
    cmpb $0,(%si)
    jnz rxpoll
    ret
mismatch:
    movw $(ok_line-_start+0x8000),%si
    cmpb $13,%al
    jne rxpoll
    incw %si
    jmp rxpoll
pnpkey: .byte 0x6a,0xb5,0xda,0xed,0xf6,0xfb,0x7d,0xbe,0xdf,0x6f,0x37,0x1b,0x0d,0x86,0xc3,0x61,0xb0,0x58,0x2c,0x16,0x8b,0x45,0xa2,0xd1,0xe8,0x74,0x3a,0x9d,0xce,0xe7,0x73,0x39
idbuf: .space 9
ok_line: .asciz "\r\nOK\r\n"
msg1: .asciz "AT\r"
msg2: .asciz "ATI3\r"
msg3: .asciz "ATI4\r"
msg4: .asciz "ATI7\r"
passmsg: .asciz "PASS: USR0009 COM3/COM4\r\n"
failmsg: .asciz "FAIL: ISA PnP\r\n"
