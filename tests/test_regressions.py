#!/usr/bin/env python3
"""Host checks for portable routines, with hardware calls replaced by stubs.

Compile the full audio driver and extract the VMU/PVR routines so these checks need
neither KOS headers nor a copy of the implementation. This is not a Dreamcast
integration test.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
_HOST_CC = None


def _skip_c_noise(source, i):
    """Skip comments and quoted literals so brace matching follows C structure."""
    n = len(source)
    if i + 1 < n and source[i] == "/":
        nxt = source[i + 1]
        if nxt == "/":
            end = source.find("\n", i + 2)
            return n if end < 0 else end
        if nxt == "*":
            end = source.find("*/", i + 2)
            return n if end < 0 else end + 2
    if source[i] in "\"'":
        quote = source[i]
        i += 1
        while i < n:
            if source[i] == "\\":
                i += 2
                continue
            if source[i] == quote:
                return i + 1
            i += 1
        return n
    return i


def _match_pair(source, open_idx, open_ch, close_ch):
    depth = 0
    i = open_idx
    while i < len(source):
        skipped = _skip_c_noise(source, i)
        if skipped != i:
            i = skipped
            continue
        ch = source[i]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _line_looks_like_definition(source, line_start):
    nl = source.find("\n", line_start)
    line = source[line_start:] if nl < 0 else source[line_start:nl]
    stripped = line.lstrip()
    return not stripped.startswith(("#", "//", "/*", "*"))


def extract_function(source, name):
    """Return one C function definition, matching braces across lines."""
    # Stop the prefix at '(' so a later same-name token on the line is not used.
    pattern = re.compile(r"(?m)^[^\n(]*\b" + re.escape(name) + r"\s*\(")
    for match in pattern.finditer(source):
        line_start = source.rfind("\n", 0, match.start()) + 1
        if not _line_looks_like_definition(source, line_start):
            continue
        paren = match.end() - 1
        close_paren = _match_pair(source, paren, "(", ")")
        if close_paren < 0:
            continue
        i = close_paren + 1
        while i < len(source):
            skipped = _skip_c_noise(source, i)
            if skipped != i:
                i = skipped
                continue
            if source[i] in " \t\r\n":
                i += 1
                continue
            break
        if i >= len(source) or source[i] != "{":
            continue
        close = _match_pair(source, i, "{", "}")
        if close < 0:
            continue
        return source[line_start:close + 1]
    raise AssertionError("Missing production function: " + name)


def functions(path, names):
    source = (ROOT / path).read_text()
    return "\n".join(extract_function(source, name) for name in names)


def host_cc():
    """Prefer $CC, then gcc, then clang, using the first that links ASan/UBSan."""
    global _HOST_CC
    if _HOST_CC:
        return _HOST_CC

    ordered = []
    env_cc = os.environ.get("CC")
    if env_cc:
        ordered.append(env_cc)
    for candidate in ("gcc", "clang"):
        if candidate not in ordered and shutil.which(candidate):
            ordered.append(candidate)

    errors = []
    for compiler in ordered:
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / "probe.c"
            out = Path(directory) / "probe"
            src.write_text("int main(void) { return 0; }\n")
            probe = subprocess.run(
                [compiler, "-fsanitize=address,undefined", str(src), "-o", str(out)],
                capture_output=True, text=True)
            if probe.returncode == 0:
                _HOST_CC = compiler
                return compiler
            errors.append("%s: %s" % (compiler, (probe.stderr or probe.stdout).strip()))

    raise AssertionError(
        "No compiler with address/undefined sanitizers. Tried:\n" + "\n".join(errors))


class RegressionTests(unittest.TestCase):
    def test_timer2_read_preserves_all_rates_and_cycle_wraparound(self):
        from benchmark_timer2 import source
        self.compile_and_run(source())

    def test_event_scan_preserves_callbacks_wraparound_and_exceptions(self):
        source = (ROOT / "tests/psxevents.c").read_text().replace(
            "/* Production functions inserted here. */",
            functions("deps/pcsx_rearmed/libpcsxcore/psxevents.c",
                      ["schedule_timeslice", "irq_test_cpu", "irq_test", "gen_interupt"]))
        self.compile_and_run(source)

    def test_light_frameskip_is_bounded_and_preserves_other_modes(self):
        source = (ROOT / "tests/light_frameskip.c").read_text().replace(
            "/* Insert production decision function here. */",
            functions("deps/pcsx_rearmed/plugins/gpulib/gpu.c", ["decide_frameskip"]))
        for period in (4, 8, 16, 60):
            with self.subTest(period=period):
                self.compile_and_run(source, extra_flags=[f"-DBLOOM_LIGHT_FRAME_PERIOD={period}"])

    def test_gpu_status_poll_preserves_values_cycles_and_first_sync(self):
        production = functions("deps/pcsx_rearmed/libpcsxcore/lightrec/plugin.c", ["hw_read_word"])
        reference = production.replace("hw_read_word(", "hw_read_word_ref(").replace(
            "val = gpuStatusAtCycle(status, psxRegs.cycle, idle_after, hsync);",
            "val = psxHwRead32(mem);")
        reference = re.sub(r"\s*u32 (?:status|idle_after|hsync) = [^;]+;", "", reference)
        skip = ("\t\t\tif (val == old_gpusr)\n"
                "\t\t\t\tpsxRegs.cycle = gpuConstantPollEnd(status, psxRegs.cycle,\n"
                "\t\t\t\t\tpsxRegs.next_interupt, diff, hsync);\n")
        self.assertIn(skip, reference)
        reference = reference.replace(skip, "")
        source = (ROOT / "tests/gpu_status_poll.c").read_text().replace(
            "/* Production polling and reference functions are inserted here. */",
            production + reference)
        self.compile_and_run(source)

    def test_reaper_empty_dispatch_and_concurrent_publication(self):
        reaper = (ROOT / "deps/lightrec/reaper.c").read_text()
        reaper = re.sub(r'^#include "[^"\n]+"\n', '', reaper, flags=re.M)
        source = (ROOT / "tests/reaper.c").read_text().replace(
            "/* Production reaper is inserted here by test_regressions.py. */", reaper)
        self.compile_and_run(source, extra_flags=["-pthread"])

    def test_core_profile_wrappers_preserve_calls_and_nested_attribution(self):
        profiler = (ROOT / "src/core_profile.c").read_text().replace(
            "#include <arch/timer.h>", "")
        source = (ROOT / "tests/core_profile_wrappers.c").read_text().replace(
            "/* Production profiler is inserted here by test_regressions.py. */",
            profiler)
        self.compile_and_run(source)

    def test_countdown_poll_preserves_guest_memory_registers_and_cycles(self):
        self.compile_and_run((ROOT / "tests/countdown_poll.c").read_text())

    def test_timer_poll_preserves_cycles_registers_and_mode(self):
        self.compile_and_run((ROOT / "tests/timer_poll.c").read_text())

    def test_gpu_dma_empty_links_preserve_commands_timing_and_progress(self):
        source = (ROOT / "tests/gpu_dma_chain.c").read_text().replace(
            "/* Production DMA is inserted here by test_regressions.py. */",
            functions("deps/pcsx_rearmed/plugins/gpulib/gpu.c", ["GPUdmaChain"]))
        self.compile_and_run(source)

    def test_sh4_gte_divider_normalization_all_denominators(self):
        source = '''#include <stdint.h>
#include <assert.h>
typedef uint8_t u8; typedef uint16_t u16;
''' + functions("deps/pcsx_rearmed/libpcsxcore/gte_divider.c", ["gte_clz16"])
        source += '''
int main(void) {
    for (unsigned d = 1; d < 65536; d++)
        assert(gte_clz16(d) == __builtin_clz(d) - 16);
}
'''
        self.compile_and_run(source)

    def test_direct_hw_read_preserves_handlers_load_delays_and_map_priority(self):
        code = (ROOT / "deps/lightrec/lightrec.c").read_text()
        private = (ROOT / "deps/lightrec/lightrec-private.h").read_text()
        decoder = (ROOT / "deps/lightrec/disassembler.h").read_text()
        layout = decoder[decoder.index("struct opcode_i {"):decoder.index("struct opcode_j {")]
        support = '''
#define __packed __attribute__((packed))
#define unlikely(x) (x)
#define OPT_HANDLE_LOAD_DELAYS 1
enum { OP_LB=32, OP_LBU=36, OP_LH=33, OP_LHU=37, OP_LW=35 };
struct lightrec_state {
    struct lightrec_registers regs;
    u32 temp_reg;
    unsigned char in_delay_slot_n;
    bool direct_hw_read;
    unsigned nb_maps;
    const struct lightrec_mem_map *maps;
};
''' + layout + 'union code { u32 opcode; struct opcode_i i; };\n'
        support += extract_function(private, 'kunseg')
        support += extract_function(code, 'lightrec_hw_read_map_ok')
        support += extract_function(code, 'lightrec_read_hw_fast')
        source = (ROOT / "tests/direct_hw_read.c").read_text().replace(
            "/* Production opcode layout and functions are inserted here. */", support)
        self.compile_and_run(source, extra_flags=["-O2"])

    def test_gte_mac_experiment_portable_reference(self):
        from benchmark_gte_mac import source
        self.compile_and_run(source(), extra_flags=["-fwrapv", "-fno-sanitize=shift"])

    def test_core_profile_excludes_nested_work_and_serial_output(self):
        accounting = (ROOT / "src/core_profile.c").read_text().split("/* GNU ld")[0]
        accounting = accounting.replace("#include <arch/timer.h>", "")
        source = (ROOT / "tests/core_profile.c").read_text().replace(
            "/* Production accounting is inserted here by test_regressions.py. */",
            accounting)
        self.compile_and_run(source)

    def test_presentation_lifecycle_waits_before_texture_reuse_and_free(self):
        source = (ROOT / "tests/platform_lifecycle.c").read_text().replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            functions("src/platform.c", ["dc_vout_open", "dc_vout_close", "dc_vout_flip"])
            + functions("src/emu.c", ["emu_open_game_plugins"]))
        for hardware in (0, 1):
            with self.subTest(hardware=hardware):
                self.compile_and_run(f"#define USE_PVR_RENDERER {hardware}\n" + source)

    def test_pvr_state_restore_drains_draws_before_changing_state(self):
        self.compile_and_run(r'''
#include <assert.h>
#include <stdint.h>
static int state = 3, pending = 1, rendered, queued_state;
static void process_gpu_commands(void) {
    if (pending) { rendered = state; pending = 0; }
    if (queued_state) { state = queued_state; queued_state = 0; }
}
static int do_cmd_list(uint32_t *cmds, int count, int *sum, int *last, int *cmd) {
    assert(count == 6 && *last == 0);
    assert(rendered == 3 && state == 3);
    queued_state = cmds[0];
    return count;
}
static void sw_sync_ecmds(uint32_t *cmds) { assert((uint32_t)state == cmds[1]); }
''' + functions("src/pvr.c", ["renderer_sync_ecmds"]) + r'''
int main(void) {
    uint32_t restored[7] = {0, 9};
    renderer_sync_ecmds(restored);
    assert(rendered == 3 && state == 9 && !pending && !queued_state);
    return 0;
}
''')

    def test_skipped_polygons_preserve_texture_page_for_later_sprites(self):
        source = (ROOT / "tests/gpu_skip_state.c").read_text().replace(
            "/* Insert production skip parser here. */",
            functions("deps/pcsx_rearmed/plugins/gpulib/gpu.c", ["do_cmd_list_skip"]))
        self.compile_and_run(source)

    def test_pvr_frameskip_preserves_scene_origin_and_submitted_geometry(self):
        source = (ROOT / "tests/pvr_skip_scene.c").read_text().replace(
            "/* Insert production lace notification here. */",
            functions("src/pvr.c", ["renderer_notify_update_lace"]))
        self.compile_and_run(source)

    def test_pvr_software_visible_pixels_readback_and_texture_reuse(self):
        source = (ROOT / "tests/pvr_software.c").read_text().replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            functions("src/pvr.c", ["psx_coord", "sw_bbox_offscreen", "sw_hardware_only", "sw_texel",
                                     "sw_plot", "sw_shade", "sw_edge", "sw_edge_bias", "sw_triangle_flat",
                                     "sw_triangle", "sw_draw", "renderer_sync"]))
        self.compile_and_run(source)

    def test_pvr_mirror_offset_preserves_triangle_orientation_and_texture_depth(self):
        source = (ROOT / "tests/pvr_mirror.c").read_text().replace(
            "/* Production mirror offset is inserted here by test_regressions.py. */",
            functions("src/pvr.c", ["uv_mirror_offset"]))
        self.compile_and_run(source)

    def test_pvr_visible_drawing_area_never_needs_software(self):
        source = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#define WITH_PVR_SOFTWARE 0
#define PSX_GPU_STATUS_BLANKING (1u << 23)
static struct { unsigned status; struct { unsigned hres,vres; } screen; } gpu;
static struct { unsigned start_x,start_y; } pvr;
static struct { int x1,y1,x2,y2; } sw;
static unsigned rng=1234567;
static unsigned random32(void) {rng^=rng<<13;rng^=rng>>17;rng^=rng<<5;return rng;}
""" + functions("src/pvr.c", ["overlap_draw_area", "sw_bbox_offscreen", "sw_hardware_only"]) + r"""
int main(void) {
 unsigned hits=0;
 for(unsigned i=0;i<1000000;i++) {
  pvr.start_x=random32()%800;pvr.start_y=random32()%400;
  gpu.screen.hres=1+random32()%640;gpu.screen.vres=1+random32()%480;
  sw.x1=random32()%1024;sw.x2=sw.x1+1+random32()%(1024-sw.x1);
  sw.y1=random32()%512;sw.y2=sw.y1+1+random32()%(512-sw.y1);
  gpu.status=i%8==0?PSX_GPU_STATUS_BLANKING:0;
  int x0=(int)(random32()%4096)-2048,x1=x0+random32()%2048;
  int y0=(int)(random32()%4096)-2048,y1=y0+random32()%2048;
  if(sw_hardware_only()) {hits++;assert(!sw_bbox_offscreen(&x0,&y0,&x1,&y1));}
  if(gpu.status) assert(!sw_hardware_only());
 }
 assert(hits>1000);
}
"""
        self.compile_and_run(source)

    def test_pvr_draw_state_windows_coordinates_and_clipping(self):
        source = (ROOT / "tests/pvr_draw_state.c").read_text().replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            functions("src/pvr.c", ["pvr_set_texture_page", "texwin_span", "texwin_set",
                                     "texwin_range_fits", "psx_coord", "sw_sync_ecmds",
                                     "draw_textured_sprite"]))
        self.compile_and_run(source)

    def test_scanout_copy_alignment_padding_and_vram_bounds(self):
        source = (ROOT / "tests/scanout_copy.c").read_text().replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            functions("src/platform.c", ["rgb_24_to_16", "copy_scanout"]))
        self.compile_and_run(source)

    def test_presentation_stats_use_elapsed_time_and_reset_baselines(self):
        source = (ROOT / "tests/platform_stats.c").read_text().replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            functions("src/platform.c", ["dc_vout_report_stats"]))
        for logging, hardware in ((0, 1), (1, 1), (1, 0)):
            with self.subTest(perf_logging=logging, hardware=hardware):
                self.compile_and_run(
                    f"#define WITH_PERF_LOG {logging}\n"
                    f"#define HARDWARE_ACCELERATED {hardware}\n" + source)

    def test_scanout_phase_stats_average_samples_and_reset(self):
        source = (ROOT / "tests/scanout_stats.c").read_text().replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            functions("src/platform.c", ["scanout_report"]))
        self.compile_and_run(source)

    def test_pvr_sparse_texture_uploads_preserve_order_and_cache(self):
        source = (ROOT / "tests/pvr_uploads.c").read_text().replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            functions("src/pvr.c", ["pvr_perf_report", "update_texture"]))
        for logging in (0, 1):
            with self.subTest(perf_logging=logging):
                self.compile_and_run(f"#define WITH_PERF_LOG {logging}\n" + source)

    def test_software_scanout_enables_only_the_buffered_command_list(self):
        source = r'''
#include <assert.h>
#include <stdbool.h>
#define PVR_BINSIZE_0 0
#define PVR_BINSIZE_8 8
#define PVR_BINSIZE_16 16
typedef struct {
    int opb_sizes[5], vertex_buf_size, dma_enabled, fsaa_enabled, opb_overflow_count;
} pvr_init_params_t;
static int bloom_settings_clipping(void) { return 1; }
static int bloom_settings_fsaa(void) { return 0; }
''' + functions("src/emu.c", ["emu_pvr_params"]) + r'''
int main(void) {
    pvr_init_params_t params;
    emu_pvr_params(&params);
    assert(params.opb_sizes[0] != 0);
    if (HARDWARE_ACCELERATED && !WITH_PVR_SOFTWARE) {
        assert(!params.dma_enabled);
        assert(params.opb_sizes[2] && params.opb_sizes[3] && params.opb_sizes[4]);
    } else {
        assert(params.dma_enabled);
        /* Every enabled software list needs a buffer; only OP is bound. */
        for (int i = 1; i < 5; ++i) assert(params.opb_sizes[i] == 0);
    }
    return 0;
}
'''
        for hardware, software in ((0, 0), (1, 0), (1, 1)):
            with self.subTest(hardware=hardware, software=software):
                self.compile_and_run(f"#define HARDWARE_ACCELERATED {hardware}\n"
                                     f"#define WITH_PVR_SOFTWARE {software}\n" + source)

    def test_pvr_line_interpolation_matches_division_reference(self):
        source = (ROOT / "tests/pvr_lines.c").read_text()
        self.compile_and_run(source.replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            functions("src/pvr.c", ["sw_line_advance", "sw_line"])))

    def test_pvr_flat_triangles_match_pixel_reference(self):
        source = (ROOT / "tests/pvr_triangles.c").read_text()
        production = functions("src/pvr.c", ["sw_texel", "sw_plot", "sw_shade",
                                              "sw_edge", "sw_edge_bias", "sw_triangle_flat", "sw_triangle"])
        self.compile_and_run(source.replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            production))

    def test_pvr_block_mask_fast_path_preserves_all_edges_and_degenerate_ranges(self):
        source = (ROOT / "tests/pvr_block_mask.c").read_text().replace(
            "/* Production block mask is inserted here by test_regressions.py. */",
            functions("src/pvr.c", ["get_block_mask"]))
        self.compile_and_run(source)

    def test_pvr_texture_update_edges(self):
        self.compile_and_run(r'''
#include <assert.h>
#include <stdint.h>
#define BIT(n) (1u << (n))
''' + functions("src/pvr.c", ["get_block_mask", "vram_update_block_mask"]) + r'''
int main(void) {
    /* Check every single-pixel update, including page/block edges. */
    for (unsigned y = 0; y < 512; y++)
        for (unsigned x = 0; x < 1024; x++) {
            uint64_t expected = UINT64_C(1) << (((y % 256) / 16) * 4 + (x % 64) / 16);
            assert(vram_update_block_mask(x, x + 1, y, y + 1) == expected);
        }
    assert(vram_update_block_mask(0, 64, 0, 256) == UINT64_MAX);
    assert(vram_update_block_mask(64, 128, 256, 512) == UINT64_MAX);
    assert(vram_update_block_mask(15, 17, 15, 17) == UINT64_C(0x33));
    assert(vram_update_block_mask(16, 16, 0, 10) == 0);
    assert(vram_update_block_mask(0, 10, 16, 16) == 0);
    for (unsigned x0 = 0; x0 < 64; x0 += 7)
        for (unsigned x1 = x0 + 1; x1 <= 64; x1 += 5)
            for (unsigned y0 = 0; y0 < 256; y0 += 31)
                for (unsigned y1 = y0 + 1; y1 <= 256; y1 += 29) {
                    uint64_t expected = 0;
                    for (unsigned y = y0; y < y1; y++)
                        for (unsigned x = x0; x < x1; x++)
                            expected |= UINT64_C(1) << ((y / 16) * 4 + x / 16);
                    assert(vram_update_block_mask(x0, x1, y0, y1) == expected);
                }
    return 0;
}
''')

    def test_pvr_clut_invalidation_is_block_granular_and_never_stale(self):
        self.compile_and_run(r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#define BIT(n) (1u << (n))
#define likely(x) (x)
#define unlikely(x) (x)
struct texture_clut { uint16_t clut; uint16_t inval_counter; };
static struct {
    uint16_t inval_counter;
    struct { struct { uint16_t inval_counter; } base; } textures4[32];
} pvr;
static uint16_t clut_block_inval[32][64];
''' + functions("src/pvr.c", ["get_block_mask", "vram_update_block_mask",
                               "counter_is_older", "clut_get_texture_page",
                               "clut_get_block", "clut_is_outdated",
                               "invalidate_clut_blocks"]) + r'''
static unsigned rng = 2463534242u;
static unsigned random32(void) { rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5; return rng; }

/* Same page walk as pvr_update_caches(). */
static void vram_write(unsigned x, unsigned y, unsigned w, unsigned h)
{
    unsigned x2 = x + w, y2 = y + h;

    pvr.inval_counter++;
    for (unsigned dy = y & -256; dy < y2; dy += 256)
        for (unsigned dx = x & -64; dx < x2; dx += 64) {
            unsigned xmin = dx > x ? dx : x, ymin = dy > y ? dy : y;
            unsigned xmax = dx + 64 < x2 ? dx + 64 : x2;
            unsigned ymax = dy + 256 < y2 ? dy + 256 : y2;
            unsigned page = ((dy & 511) >> 4) + ((dx & 1023) >> 6);

            invalidate_clut_blocks(page, vram_update_block_mask(xmin, xmax, ymin, ymax));
            pvr.textures4[page].base.inval_counter = pvr.inval_counter;
        }
}

static bool blocks_overlap(uint16_t clut, unsigned cells,
                           unsigned x, unsigned y, unsigned w, unsigned h)
{
    unsigned cx = (clut & 0x3f) * 16, cy = (clut >> 6) & 0x1ff;

    return (x & -16u) < cx + cells * 16 && ((x + w + 15) & -16u) > cx
        && (y & -16u) <= cy && ((y + h + 15) & -16u) > cy;
}

int main(void)
{
    /* A palette row under the framebuffers survives draw-area invalidation. */
    struct texture_clut below = { .clut = (480 << 6) | 2 };
    below.inval_counter = pvr.inval_counter;
    for (unsigned frame = 0; frame < 200; frame++) {
        vram_write(0, frame & 1 ? 240 : 0, 320, 240);
        assert(!clut_is_outdated(&below, true));
    }
    vram_write(40, 480, 1, 1);
    assert(clut_is_outdated(&below, true));

    /* The first pass stays below one wrap of the 16-bit stamps and must be
     * exact. Later passes wrap them repeatedly: a block that was never
     * written may then look newer than the palette, which only costs a
     * reload, but a written palette must still never be reported clean. */
    for (unsigned pass = 0; pass < 8; pass++)
    for (unsigned bpp4 = 0; bpp4 < 2; bpp4++) {
        unsigned cells = bpp4 ? 1 : 16;

        for (unsigned round = 0; round < 45; round++) {
            /* Keep 256-entry palettes inside one VRAM row. */
            unsigned cx = random32() % (bpp4 ? 64 : 49), cy = random32() % 512;
            struct texture_clut clut = { .clut = (uint16_t)((cy << 6) | cx) };
            bool dirty = false;

            clut.inval_counter = pvr.inval_counter;
            for (unsigned step = 0; step < 600; step++) {
                unsigned x = random32() % 1024, y = random32() % 512;
                unsigned w = 1 + random32() % (random32() & 7 ? 48 : 1024 - x);
                unsigned h = 1 + random32() % (random32() & 7 ? 24 : 512 - y);
                bool outdated;

                if (x + w > 1024) w = 1024 - x;
                if (y + h > 512) h = 512 - y;
                vram_write(x, y, w, h);
                dirty |= blocks_overlap(clut.clut, cells, x, y, w, h);

                /* Palettes are not looked up after every write. */
                if (random32() & 3)
                    continue;
                outdated = clut_is_outdated(&clut, bpp4);
                assert(!dirty || outdated);
                if (!pass)
                    assert(outdated == dirty);
                if (outdated) {
                    clut.inval_counter = pvr.inval_counter;
                    dirty = false;
                }
            }
        }
    }
    return 0;
}
''')

    def test_pvr_hybrid_overflow_closes_pt_before_tr(self):
        self.compile_and_run(r'''
#include <assert.h>
''' + functions("src/pvr.c", ["pvr_hybrid_enqueue_kind"]) + r'''
int main(void) {
    /* PT, or TR after the list is already open, draws immediately. */
    assert(pvr_hybrid_enqueue_kind(0, 1, 0, 8) == 0);
    assert(pvr_hybrid_enqueue_kind(1, 0, 8, 8) == 0);
    /* TR buffers until the cap, then asks for a PT->TR flush. */
    assert(pvr_hybrid_enqueue_kind(0, 0, 0, 8) == 1);
    assert(pvr_hybrid_enqueue_kind(0, 0, 7, 8) == 1);
    assert(pvr_hybrid_enqueue_kind(0, 0, 8, 8) == 2);
    assert(pvr_hybrid_enqueue_kind(0, 0, 0, 0) == 2);
    return 0;
}
''')

    def test_pvr_bilinear_applies_when_list_opens(self):
        src = (ROOT / "src/pvr.c").read_text()
        start = src.find("void pvr_renderer_init(void)")
        end = src.find("\nint renderer_init", start)
        self.assertGreater(start, 0)
        self.assertGreater(end, start)
        self.assertNotIn("poly_textured", src[start:end])
        list_fn = src.find("static void pvr_set_list(")
        self.assertGreater(list_fn, 0)
        self.assertIn("filter_mode = PVR_OPT_BILINEAR()", src[list_fn:list_fn + 500])

    def test_pvr_blanked_display_writes_vram_without_hardware_queues(self):
        source = (ROOT / "tests/pvr_blanking.c").read_text()
        production = functions("src/pvr.c", ["psx_coord", "sw_bbox_offscreen", "sw_hardware_only", "sw_draw",
                                              "sw_line_advance", "sw_line", "sw_draw_lines", "process_poly"])
        self.compile_and_run(source.replace(
            "/* Production functions are inserted here by test_regressions.py. */",
            production))

    def test_extracts_real_production_functions(self):
        pvr = (ROOT / "src/pvr.c").read_text()
        hybrid = extract_function(pvr, "pvr_hybrid_enqueue_kind")
        mask = extract_function(pvr, "get_block_mask")
        self.assertIn("buffered < cap", hybrid)
        self.assertNotIn("poly_get_block_mask", mask)
        self.assertIn("return get_block_mask",
                      extract_function(pvr, "vram_update_block_mask"))
        aica = (ROOT / "src/aica_out.c").read_text()
        feed = extract_function(aica, "aica_feed")
        self.assertIn("ring_drop", feed)
        drop = extract_function(aica, "ring_drop")
        self.assertIn("ring_count", drop)
        self.assertIn("RING_SAMPLES", drop)
        self.assertTrue(shutil.which(host_cc()))

    def test_extractor_ignores_noise_and_prototypes(self):
        source = r'''
int decoy(int x); /* decoy() { return 0; } */
#define decoy(x) { (x); }
// decoy(int x) { return "{"; }
int decoy(int x) {
    /* unmatched { in a comment */
    const char *s = "braces { } inside a string";
    if (x) {
        return x;
    }
    return 0;
}
'''
        body = extract_function(source, "decoy")
        self.assertIn("braces { } inside a string", body)
        self.assertIn("unmatched { in a comment", body)
        self.assertTrue(body.strip().endswith("}"))
        self.assertNotIn("#define decoy", body)
        with self.assertRaises(AssertionError):
            extract_function("int missing(void);\n", "missing")

    def test_unai_raw16_sprite_preserves_vram_and_feedback(self):
        from benchmark_unai_sprite import source
        # Sanitizers may ignore the unrolling annotation. Check the exact pixel
        # operations here; the native benchmark verifies SH-4 emitted code.
        program = source(production=True).replace("#pragma GCC unroll 2", "")
        self.compile_and_run("#define SPRITE_CHECK_ONLY 1\n" + program,
                             extra_flags=["-O2"], cxx=True)

    def test_spu_nointerp_cursor_preserves_samples_and_callbacks(self):
        from benchmark_spu_cursor import source
        self.compile_and_run("#define CHECK_ONLY 1\n" + source(), extra_flags=["-O2"])

    def test_gte_bounds_preserve_complete_registers_and_flags(self):
        from benchmark_gte_bounds import source
        # Existing GTE arithmetic uses wrapping signed operations and shifts
        # of negative values. Keep address/other UB checks enabled.
        self.compile_and_run("#define CHECK_ONLY 1\n" + source(production=True),
                             extra_flags=["-O2", "-fwrapv", "-fno-sanitize=shift"])

    def test_pvr_trace_distinguishes_vertex_continuations(self):
        self.compile_and_run((ROOT / "tests/pvr_trace.c").read_text())

    def compile_and_run(self, source, extra_sources=None, extra_flags=None, cxx=False):
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / ("check.cpp" if cxx else "check.c")
            binary = Path(directory) / "check"
            source_path.write_text(source)
            compiler = os.environ.get("CXX", "g++") if cxx else host_cc()
            command = [compiler, "-std=gnu++11" if cxx else "-std=gnu11",
                       "-g", "-Wall", "-Wextra", "-Werror",
                       "-Wno-unused-function", "-Wno-unused-parameter",
                       "-fno-omit-frame-pointer",
                       "-fsanitize=address,undefined",
                       "-fno-sanitize-recover=all",
                       "-I" + str(ROOT),
                       "-I" + str(ROOT / "src"),
                       "-I" + str(ROOT / "tests/stubs"),
                       "-I" + str(ROOT / "deps/pcsx_rearmed/plugins/dfsound"),
                       str(source_path)]
            for extra in extra_sources or []:
                command.append(str(extra))
            command.extend(extra_flags or [])
            command.extend(["-o", str(binary)])
            compiled = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(compiled.returncode, 0,
                             compiled.stdout + compiled.stderr)
            env = os.environ.copy()
            env["ASAN_OPTIONS"] = "detect_leaks=1:abort_on_error=1"
            env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
            result = subprocess.run([str(binary)], capture_output=True,
                                    text=True, env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_vmu_ports_and_incomplete_reads(self):
        self.compile_and_run(r'''
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#define MCD_SIZE (128 * 1024)
struct maple_device { unsigned int port, unit; bool valid; };
static struct { char Mcd1[20], Mcd2[20]; } Config = { "/dev/mcd0", "/dev/mcd1" };
static char Mcd1Data[MCD_SIZE], Mcd2Data[MCD_SIZE], CdromId[] = "TEST";
static int McdDisable[2], opens, read_size = MCD_SIZE;
static bool missing, corrupt;
static void *gzopen(const char *path, const char *mode) {
    (void)path; (void)mode; opens++;
    return missing ? NULL : (void *)1;
}
static int gzread(void *hnd, void *data, unsigned int size) {
    assert(hnd && size == MCD_SIZE);
    memset(data, 0, size);
    if (!corrupt) memcpy(data, "MC", 2);
    return read_size;
}
static int gzclose(void *hnd) { assert(hnd); return 0; }
''' + functions("src/mcd.c", ["mcd_valid", "mcd_fs_hotplug_vmu"]) + r'''
int main(void) {
    struct maple_device dev = { .port = 2, .unit = 1, .valid = true };
    mcd_fs_hotplug_vmu(&dev);
    dev.port = 3; mcd_fs_hotplug_vmu(&dev);
    dev.port = 0; dev.unit = 2; mcd_fs_hotplug_vmu(&dev);
    assert(opens == 0);
    dev.unit = 1;
    for (dev.port = 0; dev.port < 2; dev.port++) {
        missing = false; corrupt = false; read_size = MCD_SIZE;
        mcd_fs_hotplug_vmu(&dev);
        assert(McdDisable[dev.port] == 0);
        read_size = 2; mcd_fs_hotplug_vmu(&dev);
        assert(McdDisable[dev.port] == 1);
        read_size = MCD_SIZE; corrupt = true; mcd_fs_hotplug_vmu(&dev);
        assert(McdDisable[dev.port] == 1);
        missing = true; mcd_fs_hotplug_vmu(&dev);
        assert(McdDisable[dev.port] == 1);
        dev.valid = false; mcd_fs_hotplug_vmu(&dev);
        assert(McdDisable[dev.port] == 1);
        dev.valid = true;
    }
    return 0;
}
''')

    def test_audio_driver_lifecycle_and_buffering(self):
        self.compile_and_run((ROOT / "tests/audio_driver.c").read_text())

    def test_save_metadata_bounds(self):
        self.compile_and_run(r'''
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
typedef int file_t;
struct vmu_pkg {
    char desc_short[16], desc_long[32], app_id[16];
    unsigned int icon_cnt, icon_anim_speed;
    uint16_t icon_pal[16];
    uint8_t *icon_data;
};
static int headers;
static void fs_vmu_set_header(int fd, struct vmu_pkg *pkg) {
    (void)fd;
    assert(pkg->icon_cnt >= 1 && pkg->icon_cnt <= 3);
    assert(memchr(pkg->desc_long, 0, sizeof(pkg->desc_long)));
    headers++;
}
static const char jis_b2_chars[] = " ,.,. :;?!";
''' + functions("src/mcd.c", ["mcd_valid", "mcd_get_file", "bgr1555_to_argb4444",
                               "mcd_convert_icon", "shift_jis_to_ascii",
                               "mcd_set_header"]) + r'''
int main(void) {
    char title[64], output[65], card[128 * 1024] = { 'M', 'C' };
    memset(title, 'A', sizeof(title));
    shift_jis_to_ascii(output, sizeof(output), title);
    assert(strlen(output) == 64);
    char small[32];
    shift_jis_to_ascii(small, sizeof(small), title);
    assert(strlen(small) == 31);
    shift_jis_to_ascii(NULL, 0, title);
    shift_jis_to_ascii(small, 1, title);
    assert(small[0] == 0);
    title[0] = (char)0x82; title[1] = 0x60; title[2] = 0;
    shift_jis_to_ascii(small, sizeof(small), title);
    assert(strcmp(small, "A") == 0);
    mcd_set_header(0, card); /* No allocated save block. */
    assert(headers == 0);
    card[128] = 0x51;
    card[0x2000] = 'S'; card[0x2001] = 'C';
    memset(card + 0x2004, 'A', 64);
    for (int icon = 0; icon < 256; icon++) {
        card[0x2002] = icon;
        int before = headers;
        mcd_set_header(0, card);
        assert(headers - before == (icon >= 0x11 && icon <= 0x13));
    }
    return 0;
}
''')


    def test_menu_helpers(self):
        source = r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "menu_util.h"
'''
        self.compile_and_run(source + r'''
int main(void) {
    char buf[64];

    assert(menu_is_cd_image_ext(".CHD", true));
    assert(!menu_is_cd_image_ext(".CHD", false));
    assert(menu_is_cd_image_ext(".Bin", true));
    assert(menu_is_cd_image_ext(".img", false));
    assert(!menu_is_cd_image_ext(".txt", true));
    assert(!menu_is_cd_image_ext("", true));

    assert(menu_is_browser_root("cd"));
    assert(menu_is_browser_root("sd"));
    assert(!menu_is_browser_root("rd"));
    assert(!menu_is_browser_root("credits"));
    assert(menu_path_allowed("/"));
    assert(menu_path_allowed("/sd/games"));
    assert(!menu_path_allowed("/rd/credits"));
    assert(!menu_path_allowed("/sd/../ide"));
    assert(!menu_path_allowed("sd/games"));
    assert(strcmp(menu_volume_label("cd"), "CD-ROM") == 0);
    assert(strcmp(menu_volume_label("ide"), "Hard drive") == 0);
    assert(strcmp(menu_volume_label("other"), "other") == 0);

    assert(strcmp(menu_cd_error_text(MENU_CD_ERR_CDR), "Could not open CD-ROM") == 0);
    assert(strcmp(menu_cd_error_text(MENU_CD_ERR_SPU), "Could not open audio") == 0);
    assert(strcmp(menu_cd_error_text(MENU_CD_ERR_GPU), "Could not open GPU") == 0);
    assert(strcmp(menu_cd_error_text(MENU_CD_ERR_NOT_PSX), "Not a PlayStation disc image") == 0);
    assert(strcmp(menu_cd_error_text(MENU_CD_ERR_NO_DISC), "No PlayStation disc detected") == 0);
    assert(menu_cd_error_from_open(0) == MENU_CD_OK);
    assert(menu_cd_error_from_open(-MENU_CD_ERR_CDR) == MENU_CD_ERR_CDR);
    assert(menu_cd_error_from_open(-MENU_CD_ERR_SPU) == MENU_CD_ERR_SPU);
    assert(menu_cd_error_from_open(-MENU_CD_ERR_GPU) == MENU_CD_ERR_GPU);
    assert(menu_cd_error_from_open(-99) == MENU_CD_ERR_PLUGIN);

    menu_truncate(buf, sizeof(buf), "short", 8);
    assert(strcmp(buf, "short") == 0);
    menu_truncate(buf, sizeof(buf), "abcdefghijk", 8);
    assert(strcmp(buf, "abcde...") == 0);
    menu_truncate(buf, 4, "abcdefghijk", 8);
    assert(strlen(buf) < 4);

    menu_format_location(buf, sizeof(buf), "/");
    assert(strcmp(buf, "Select a device") == 0);
    menu_format_location(buf, sizeof(buf), "/cd");
    assert(strcmp(buf, "CD-ROM") == 0);
    menu_format_location(buf, sizeof(buf), "/sd/games");
    assert(strcmp(buf, "SD card / games") == 0);
    menu_format_location(buf, sizeof(buf), "/ide/psx/iso");
    assert(strcmp(buf, "Hard drive / psx/iso") == 0);

    assert(menu_page_step(92, 400, 20) == 15);
    assert(menu_page_step(92, 400, 0) == 1);
    assert(menu_wrap_index(-1, 5) == 4);
    assert(menu_wrap_index(5, 5) == 0);
    assert(menu_wrap_index(2, 5) == 2);
    assert(menu_wrap_index(-6, 5) == 4);
    assert(menu_wrap_index(7, 5) == 2);
    assert(menu_clamp_index(-3, 5) == 0);
    assert(menu_clamp_index(9, 5) == 4);
    assert(menu_clamp_index(1, 0) == 0);

    const char *names[] = {"cd", "sd", "game.bin"};
    assert(menu_find_name(names, 3, "sd") == 1);
    assert(menu_find_name(names, 3, "missing") == 0);
    return 0;
}
''', extra_sources=[ROOT / "src/menu_util.c"])

    def test_input_combos_sticks_and_multitap(self):
        self.compile_and_run(r'''
#include <assert.h>
#include "input_util.h"

int main(void) {
    uint8_t start_mask = 0, old_start = 0, combo = 0;
    uint8_t lx, ly, rx, ry;

    assert(bloom_analog_scale(128) == 128);
    assert(bloom_analog_scale(0) == 0);
    assert(bloom_analog_scale(255) == 255);
    assert(bloom_clamp8(-4) == 0 && bloom_clamp8(300) == 255);

    /* Tap START: two frames of Start, then idle. */
    assert(bloom_start_buttons(1, 0, &start_mask, &old_start, &combo, 3) == 0);
    assert(start_mask == 1 && combo == 0);
    assert(bloom_start_buttons(0, 0, &start_mask, &old_start, &combo, 3) == (1u << 3));
    assert(bloom_start_buttons(0, 0, &start_mask, &old_start, &combo, 3) == (1u << 3));
    assert(bloom_start_buttons(0, 0, &start_mask, &old_start, &combo, 3) == 0);

    start_mask = old_start = combo = 0;
    bloom_start_buttons(1, 0, &start_mask, &old_start, &combo, 3);
    assert(bloom_button_combo(0, 1, 8, 10, &combo) == (1u << 8));
    assert(combo == 1);
    assert(bloom_start_buttons(0, 0, &start_mask, &old_start, &combo, 3) == 0);

    bloom_map_analog_combo(1, 10, 200, 128, 128, &combo, 1, &lx, &ly, &rx, &ry);
    assert(lx == 128 && ly == 128 && rx == 10 && ry == 200);
    assert(combo & (1u << 1));
    bloom_map_analog_combo(0, 40, 50, 60, 70, &combo, 1, &lx, &ly, &rx, &ry);
    assert(lx == 40 && ly == 50 && rx == 60 && ry == 70);

    assert(bloom_pad_wants_multitap(0, 1));
    assert(!bloom_pad_wants_multitap(1, 1));
    assert(!bloom_pad_wants_multitap(0, 0));
    assert(bloom_rumble_should_run(1, 0, 40));
    assert(!bloom_rumble_should_run(1, 0, 0));
    assert(!bloom_rumble_should_run(0, 7, 9));
    assert(!bloom_button_combo(8, 1, 1, 2, &combo));
    return 0;
}
''', extra_sources=[ROOT / "src/input_util.c"])

    def test_settings_parse_cycle_and_paths(self):
        self.compile_and_run(r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "settings.h"

static const char *readable;

static int is_readable(const char *path) {
    return readable && strcmp(path, readable) == 0;
}

int main(void) {
    struct bloom_settings s;
    struct bloom_settings_boot boot = {
        .video_480p = 1, .allow_480p = 1, .allow_aica = 1, .allow_bilinear = 1,
        .hybrid = 1, .allow_hybrid = 1, .clipping = 1, .allow_clipping = 1,
        .fsaa = 0, .allow_fsaa = 1,
    };
    char line[80];
    const char *paths[] = { "/sd/bloom.cfg", "/ide/bloom.cfg", "/ram/bloom.cfg" };
    FILE *fp = tmpfile();
    char buf[256];

    bloom_settings_reset(&s, &boot);
    assert(s.rumble && s.analog && s.video_480p && !s.bilinear && !s.silent_audio);
    assert(s.hybrid && s.clipping && !s.fsaa);
    assert(bloom_settings_parse_line(&s, "last_path=/etc/passwd") == 1);
    assert(s.last_path[0] == 0);
    assert(bloom_settings_parse_line(&s, "last_path=/sd/games"));
    assert(bloom_settings_parse_line(&s, " silent_audio = on "));
    assert(bloom_settings_parse_line(&s, "hybrid=off"));
    assert(bloom_settings_parse_line(&s, "# comment") == 0);
    assert(s.silent_audio && !s.hybrid);
    assert(strcmp(s.last_path, "/sd/games") == 0);
    assert(bloom_settings_write_to(&s, fp) == 0);
    rewind(fp);
    bloom_settings_reset(&s, &boot);
    assert(bloom_settings_load_from(&s, fp) >= 4);
    assert(s.silent_audio && strcmp(s.last_path, "/sd/games") == 0);
    fclose(fp);

    bloom_settings_init(&boot);
    bloom_settings_set_last_path("/ide/iso");
    assert(bloom_settings_cycle(BLOOM_SET_SILENT_AUDIO));
    assert(bloom_want_silent_audio());
    bloom_settings_line(BLOOM_SET_SILENT_AUDIO, line, sizeof(line));
    assert(strstr(line, "Silent"));
    bloom_settings_line(BLOOM_SET_HYBRID, line, sizeof(line));
    assert(strstr(line, "PT/TR"));
    bloom_settings_line(BLOOM_SET_FSAA, line, sizeof(line));
    assert(strstr(line, "FSAA"));
    assert(bloom_settings_cycle(BLOOM_SET_RUMBLE));
    assert(!bloom_settings_rumble());
    assert(bloom_settings_cycle(BLOOM_SET_HYBRID));
    assert(!bloom_settings_hybrid());
    assert(bloom_settings_cycle(BLOOM_SET_CLIPPING));
    assert(!bloom_settings_clipping());
    assert(bloom_settings_cycle(BLOOM_SET_FSAA));
    assert(bloom_settings_fsaa());
    assert(bloom_settings_cycle(BLOOM_SET_BILINEAR));
    assert(bloom_settings_bilinear());

    struct bloom_settings_boot locked = { .silent_audio = 1 };
    bloom_settings_init(&locked);
    assert(bloom_want_silent_audio());
    assert(!bloom_settings_video_480p());
    assert(!bloom_settings_bilinear());
    assert(!bloom_settings_hybrid());
    assert(!bloom_settings_clipping());
    assert(!bloom_settings_fsaa());
    assert(!bloom_settings_cycle(BLOOM_SET_SILENT_AUDIO));
    assert(!bloom_settings_cycle(BLOOM_SET_VIDEO_480P));
    assert(!bloom_settings_cycle(BLOOM_SET_BILINEAR));
    assert(!bloom_settings_cycle(BLOOM_SET_HYBRID));
    assert(!bloom_settings_cycle(BLOOM_SET_CLIPPING));
    assert(!bloom_settings_cycle(BLOOM_SET_FSAA));

    bloom_settings_reset(&s, &locked);
    assert(bloom_settings_parse_line(&s, "hybrid=1"));
    assert(bloom_settings_parse_line(&s, "clipping=1"));
    assert(bloom_settings_parse_line(&s, "fsaa=1"));
    fp = tmpfile();
    assert(fp && bloom_settings_write_to(&s, fp) == 0);
    rewind(fp);
    bloom_settings_reset(&s, &locked);
    assert(bloom_settings_load_from(&s, fp) >= 3);
    fclose(fp);
    assert(!s.hybrid && !s.clipping && !s.fsaa);

    readable = "/ide/bloom.cfg";
    assert(strcmp(bloom_settings_choose_path(is_readable, paths, 3),
                  "/ide/bloom.cfg") == 0);
    readable = NULL;
    assert(bloom_settings_choose_path(is_readable, paths, 3) == NULL);
    (void)buf;
    return 0;
}
''', extra_sources=[ROOT / "src/settings.c", ROOT / "src/menu_util.c"])

    def test_openbios_image_matches_published_checksum(self):
        blob = (ROOT / "openbios/openbios.bin").read_bytes()
        self.assertEqual(len(blob), 512 * 1024)
        expected = (ROOT / "openbios/openbios.bin.sha512").read_text().split()[0]
        self.assertEqual(hashlib.sha512(blob).hexdigest(), expected)


if __name__ == "__main__":
    unittest.main()
