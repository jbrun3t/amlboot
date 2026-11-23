/*
 * G12 staging copier, run by the BootROM from its image window: copy the
 * payload that follows it to its destination, count the bytes that differ
 * after the copy, and return to the BootROM's USB loop.
 *
 * Layout from the start of the image payload (0xfffa1000), see stage.py:
 *   0x0c0  u32 destination, u32 size in bytes
 *   0x0c8  u32 written back: bytes that differ after the copy
 *   0x0cc  u32 written back: 0x454e4f44 ("DONE")
 *   0x100  data
 *
 * Build: aarch64-linux-gnu-gcc -nostdlib -static -Wl,-Ttext=0xfffa1000 \
 *          -o g12_stage.elf g12_stage.S
 *        aarch64-linux-gnu-objcopy -O binary -j .text g12_stage.elf g12_stage.bin
 * then paste the code before 0xc0 into stage.py's COPIER.
 */
	.text
	.globl	_start
_start:
	adr	x0, params
	ldr	w1, [x0]
	ldr	w2, [x0, #4]
	adr	x3, data
	mov	x4, #0
1:	cmp	x4, x2
	b.hs	2f
	ldrb	w5, [x3, x4]
	strb	w5, [x1, x4]
	add	x4, x4, #1
	b	1b
2:	dsb	sy
	mov	x4, #0
	mov	w6, #0
3:	cmp	x4, x2
	b.hs	4f
	ldrb	w5, [x3, x4]
	ldrb	w7, [x1, x4]
	cmp	w5, w7
	cinc	w6, w6, ne
	add	x4, x4, #1
	b	3b
4:	str	w6, [x0, #8]
	movz	w5, #0x4f44
	movk	w5, #0x454e, lsl #16
	str	w5, [x0, #12]
	dsb	sy
	ret

	.org	0xc0
params:
	.word	0, 0, 0, 0

	.org	0x100
data:
