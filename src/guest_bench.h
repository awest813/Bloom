// SPDX-License-Identifier: GPL-2.0-only
#ifndef BLOOM_GUEST_BENCH_H
#define BLOOM_GUEST_BENCH_H
#include <stdint.h>

/* Fixed-work benchmark support (WITH_GUEST_BENCH).
 *
 * Presentations per second depend on what the game happens to be doing, and
 * input injected by an emulator arrives at a different guest frame on every
 * build, so two boots never run the same scene. Here everything is keyed on
 * the guest's own vblank counter instead:
 *
 * - port 1's PSX button word is recorded whenever it changes (trace), so a
 *   hand- or Lua-driven boot yields a script;
 * - WITH_INPUT_SCRIPT ("frame:buttons,frame:buttons,...", hex or decimal,
 *   ascending frames; buttons are PSX DKEY bits) replays such a script and
 *   ignores the physical pad from its first entry on;
 * - every BLOOM_GUEST_BENCH_STEP guest frames a checkpoint stores the
 *   Dreamcast millisecond clock and a checksum of PSX main RAM.
 *
 * Equal checksums mean equal guest work, and then the clock difference
 * between two checkpoints is a like-for-like cost. An external reader polls
 * `checkpoints`; entries below it are final. */
#define BLOOM_GUEST_BENCH_MAGIC 0x67626e31u /* "gbn1" */
#define BLOOM_GUEST_BENCH_STEP 300u
#define BLOOM_GUEST_BENCH_MAX 160u
#define BLOOM_GUEST_BENCH_EVENTS 64u

struct bloom_guest_bench {
	uint32_t magic, step, max_checkpoints, max_events;
	uint32_t checkpoints, events, script_entries, script_position;
	struct {
		uint32_t frame, ms, ram_sum, presentations;
	} checkpoint[BLOOM_GUEST_BENCH_MAX];
	struct {
		uint32_t frame, buttons;
	} event[BLOOM_GUEST_BENCH_EVENTS];
};
extern struct bloom_guest_bench bloom_guest_bench;

/* Called from the port 1 pad read with the buttons the pad produced
 * (active high). Returns the buttons the guest should see. */
uint16_t bloom_guest_bench_pad(uint16_t buttons);

/* Counts completed presentations for the checkpoints. */
void bloom_guest_bench_present(void);

#endif
