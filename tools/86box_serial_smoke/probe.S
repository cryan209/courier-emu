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
    # COM1 9600 8N1
    movw $0x3fb,%dx
    movb $0x80,%al
    outb %al,%dx
    movw $0x3f8,%dx
    movb $12,%al
    outb %al,%dx
    incw %dx
    xorb %al,%al
    outb %al,%dx
    movw $0x3fb,%dx
    movb $3,%al
    outb %al,%dx
    movw $0x3fc,%dx
    movb $3,%al
    outb %al,%dx
    movw $(msg1-_start+0x7c00),%si
    call send
    call waitok
    movw $(msg2-_start+0x7c00),%si
    call send
    call waitok
    movw $(msg3-_start+0x7c00),%si
    call send
    call waitok
    movw $(msg4-_start+0x7c00),%si
    call send
    call waitok
    movw $(msg5-_start+0x7c00),%si
    call send
    call waitok
    movw $(msg6-_start+0x7c00),%si
    call send
done: hlt
    jmp done
send:
    lodsb
    testb %al,%al
    jz ret_send
    movb %al,%bl
txpoll:
    movw $0x3fd,%dx
    inb %dx,%al
    testb $0x20,%al
    jz txpoll
    movw $0x3f8,%dx
    movb %bl,%al
    outb %al,%dx
    jmp send
ret_send:
    ret
waitok:
    movw $(ok_line-_start+0x7c00),%si
rxpoll:
    movw $0x3fd,%dx
    inb %dx,%al
    testb $1,%al
    jz rxpoll
    movw $0x3f8,%dx
    inb %dx,%al
    cmpb (%si),%al
    jne mismatch
    incw %si
    cmpb $0,(%si)
    jnz rxpoll
    ret
mismatch:
    movw $(ok_line-_start+0x7c00),%si
    cmpb $13,%al
    jne rxpoll
    incw %si
    jmp rxpoll
ok_line: .asciz "\r\nOK\r\n"
msg1: .asciz "AT\r"
msg2: .asciz "ATI3\r"
msg3: .asciz "ATI4\r"
msg4: .asciz "ATI7\r"
msg5: .asciz "ATS0?\r"
msg6: .asciz "AT\r"
