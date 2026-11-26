// SPDX-License-Identifier: GPL-2.0-only
#ifndef BLOOM_PC_SAMPLER_H
#define BLOOM_PC_SAMPLER_H
#include <stdint.h>

/* Statistical profiler: a TMU1 interrupt histograms the interrupted program
 * counter. Unlike WITH_CORE_PROFILE it adds no per-call work, so it measures
 * the ordinary build's workload. Counters only ever increase; an external
 * reader takes two snapshots and subtracts them.
 *
 * Bucket i covers [BLOOM_PC_SAMPLER_BASE + (i << SHIFT), +(1 << SHIFT)).
 * Samples inside the Lightrec code buffer count as jit, anything else
 * outside the image as other (other_pc keeps the most recent few). */
#define BLOOM_PC_SAMPLER_BASE 0x8c010000u
#define BLOOM_PC_SAMPLER_SHIFT 5
#define BLOOM_PC_SAMPLER_BUCKETS 36864u
#define BLOOM_PC_SAMPLER_HZ 997

struct bloom_pc_sampler {
	uint32_t magic, base, shift, buckets;
	uint32_t total, jit, other, other_next;
	uint32_t other_pc[16];
	uint32_t count[BLOOM_PC_SAMPLER_BUCKETS];
};
extern struct bloom_pc_sampler bloom_pc_sampler;

void bloom_pc_sampler_start(void);
void bloom_pc_sampler_stop(void);

#endif
