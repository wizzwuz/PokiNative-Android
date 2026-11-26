// FP control on ARM64: FPCR (rounding control bits 22-23, FZ bit 24).
// Inline on purpose: lifted FP code (simd.h) reads and writes it on every operation that depends on the guest FPCR.
#pragma once
#include <stdint.h>

#define PLAT_FP_RC_MASK 0x00C00000u   // rounding control: 0 nearest, 0x400000 +inf, 0x800000 -inf, 0xC00000 zero
#define PLAT_FP_RC_RN   0x00000000u
#define PLAT_FP_RC_RP   0x00400000u
#define PLAT_FP_RC_RM   0x00800000u
#define PLAT_FP_RC_RZ   0x00C00000u
#define PLAT_FP_FTZ     0x01000000u
#define PLAT_FP_DAZ     0x00000000u

static inline uint32_t plat_fp_get(void) {
    uint64_t v;
    __asm__ volatile("mrs %0, fpcr" : "=r"(v));
    return (uint32_t)v;
}

static inline void plat_fp_set(uint32_t v) {
    __asm__ volatile("msr fpcr, %0" :: "r"((uint64_t)v));
}
