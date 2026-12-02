// SPDX-License-Identifier: Apache-2.0 OR MIT
/*
 * G12 staging copier, run by the BootROM from its image window: copy the data
 * that follows it to its destination, count the bytes that differ after the
 * copy, and return to the BootROM's USB loop.
 *
 * The image payload, loaded at 0xfffa1000, holds this code, the parameters at
 * 0xc0 and the data at 0x100: see stage.py. The code must end before 0xc0.
 *
 * Build, giving the g12_stage.bin that stage.py loads:
 *   aarch64-linux-gnu-gcc -Os -ffreestanding -fno-tree-loop-distribute-patterns \
 *       -nostdlib -static -Wl,-Ttext=0xfffa1000 -o g12_stage.elf g12_stage.c
 *   aarch64-linux-gnu-objcopy -O binary -j .text g12_stage.elf g12_stage.bin
 */
#include <stdint.h>

#define PAYLOAD 0xfffa1000UL
#define DONE 0x454e4f44 /* "DONE" */

struct params {
	uint32_t dest;
	uint32_t size;	 /* bytes */
	uint32_t differ; /* written back: bytes that differ after the copy */
	uint32_t done;	 /* written back: DONE */
};

static inline void barrier(void)
{
	__asm__ volatile("dsb sy");
}

void _start(void)
{
	volatile struct params *params = (void *)(PAYLOAD + 0xc0);
	const uint8_t *data = (void *)(PAYLOAD + 0x100);
	volatile uint8_t *dest = (void *)(uintptr_t)params->dest;
	uint32_t size = params->size;
	uint32_t differ = 0;
	uint32_t i;

	for (i = 0; i < size; i++)
		dest[i] = data[i];
	barrier();

	for (i = 0; i < size; i++)
		differ += dest[i] != data[i];

	params->differ = differ;
	params->done = DONE;
	barrier();
}
