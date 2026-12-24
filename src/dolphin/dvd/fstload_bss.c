#include "types.h"

/* Retail fstload owns this .bss; the matching fstload.c still refers to the
 * fallback names so MWCC keeps the same lis/addi addressing. */
u8 bb2Buf_802F4978[63] __attribute__((section(".bss")));
u8 fstloadBlock_802F49B8[0x30] __attribute__((section(".bss")));
