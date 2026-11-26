// SPDX-License-Identifier: GPL-2.0-only
/*
 * Low-overhead PC sampling profiler for Dreamcast builds.
 */
#include <arch/irq.h>
#include <arch/timer.h>
#include <kos/irq.h>
#include <stdint.h>

#include "pc_sampler.h"

extern void *code_buffer;

struct bloom_pc_sampler bloom_pc_sampler = {
	.magic = 0x70637331, /* "pcs1" */
	.base = BLOOM_PC_SAMPLER_BASE,
	.shift = BLOOM_PC_SAMPLER_SHIFT,
	.buckets = BLOOM_PC_SAMPLER_BUCKETS,
};

static void pc_sampler_irq(irq_t code, irq_context_t *context, void *data)
{
	struct bloom_pc_sampler *s = &bloom_pc_sampler;
	uint32_t pc = context->pc;
	uint32_t bucket = (pc - BLOOM_PC_SAMPLER_BASE) >> BLOOM_PC_SAMPLER_SHIFT;

	(void)code;
	(void)data;

	s->total++;
	if (bucket < BLOOM_PC_SAMPLER_BUCKETS) {
		s->count[bucket]++;
	} else if (pc - (uint32_t)code_buffer < CODE_BUFFER_SIZE) {
		s->jit++;
	} else {
		s->other_pc[s->other_next++ & 15] = pc;
		s->other++;
	}

	timer_clear(TMU1);
}

void bloom_pc_sampler_start(void)
{
	irq_set_handler(EXC_TMU1_TUNI1, pc_sampler_irq, NULL);
	timer_prime(TMU1, BLOOM_PC_SAMPLER_HZ, 1);
	timer_clear(TMU1);
	timer_start(TMU1);
}

void bloom_pc_sampler_stop(void)
{
	timer_stop(TMU1);
	irq_set_handler(EXC_TMU1_TUNI1, NULL, NULL);
}
