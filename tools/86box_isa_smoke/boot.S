/* BIOS first stage: load two following floppy sectors at 0000:8000. */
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
    movw $0x8000,%bx
    movw $0x0202,%ax
    xorw %cx,%cx
    movb $2,%cl
    xorb %dh,%dh
    int $0x13
    jc failed
    ljmp $0,$0x8000
failed:
    hlt
    jmp failed
