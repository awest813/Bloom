// SPDX-License-Identifier: GPL-2.0-only
/*
 * Fixed-work benchmark support: guest-frame keyed input record/replay and
 * checkpoints. See guest_bench.h.
 */

#include <arch/timer.h>
#include <stdbool.h>
#include <stdlib.h>

#include <libpcsxcore/psxcounters.h>
#include <libpcsxcore/psxmem.h>

#include "bloom-config.h"
#include "guest_bench.h"

struct bloom_guest_bench bloom_guest_bench = {
	.magic = BLOOM_GUEST_BENCH_MAGIC,
	.step = BLOOM_GUEST_BENCH_STEP,
	.max_checkpoints = BLOOM_GUEST_BENCH_MAX,
	.max_events = BLOOM_GUEST_BENCH_EVENTS,
};

static struct {
	uint32_t frame;
	uint16_t buttons;
} script[BLOOM_GUEST_BENCH_EVENTS];
static bool script_parsed;
static uint32_t presentations;
static uint16_t last_buttons;

static void script_parse(void)
{
	const char *pos = WITH_INPUT_SCRIPT;
	uint32_t n = 0;
	char *end;

	script_parsed = true;

	while (*pos && n < BLOOM_GUEST_BENCH_EVENTS) {
		script[n].frame = strtoul(pos, &end, 0);
		if (end == pos || *end != ':')
			break;
		pos = end + 1;
		script[n].buttons = (uint16_t)strtoul(pos, &end, 0);
		if (end == pos)
			break;
		n++;
		pos = *end == ',' ? end + 1 : end;
	}

	bloom_guest_bench.script_entries = n;
}

static uint32_t ram_sum(void)
{
	const uint32_t *ram = (const uint32_t *)psxM;
	uint32_t i, sum = 0;

	/* Rotate so that swapped words do not cancel. */
	for (i = 0; i < 0x200000 / 4; i++)
		sum = ((sum << 1) | (sum >> 31)) + ram[i];

	return sum;
}

void bloom_guest_bench_present(void)
{
	presentations++;
}

uint16_t bloom_guest_bench_pad(uint16_t buttons)
{
	struct bloom_guest_bench *bench = &bloom_guest_bench;
	uint32_t frame = frame_counter, n;

	if (!script_parsed)
		script_parse();

	if (bench->script_entries) {
		n = bench->script_position;
		while (n < bench->script_entries && script[n].frame <= frame)
			n++;
		bench->script_position = n;

		/* The pad stays live until the script's first entry. */
		if (n)
			buttons = script[n - 1].buttons;
	}

	if (buttons != last_buttons && bench->events < BLOOM_GUEST_BENCH_EVENTS) {
		bench->event[bench->events].frame = frame;
		bench->event[bench->events].buttons = buttons;
		bench->events++;
	}
	last_buttons = buttons;

	n = bench->checkpoints;
	if (n < BLOOM_GUEST_BENCH_MAX && frame >= (n + 1) * BLOOM_GUEST_BENCH_STEP) {
		/* Clock first: the checksum is charged to the next span. */
		bench->checkpoint[n].ms = (uint32_t)timer_ms_gettime64();
		bench->checkpoint[n].frame = frame;
		bench->checkpoint[n].presentations = presentations;
		bench->checkpoint[n].ram_sum = ram_sum();
		bench->checkpoints = n + 1;
	}

	return buttons;
}
