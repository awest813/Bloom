-- Log WITH_GUEST_BENCH checkpoints and recorded input (src/guest_bench.h).
-- Set bloom_guest_bench_address to this ELF's bloom_guest_bench symbol and
-- bloom_guest_bench_prefix to an output path prefix. Writes
-- <prefix>-checkpoints.csv (one row per checkpoint, appended as they
-- complete) and <prefix>-input.txt (rewritten on change; its last line is a
-- ready-made WITH_INPUT_SCRIPT value).
assert(type(bloom_guest_bench_address) == 'number', 'Missing guest bench address')
assert(type(bloom_guest_bench_prefix) == 'string', 'Missing output prefix')
local base = bloom_guest_bench_address
local csv = bloom_guest_bench_prefix .. '-checkpoints.csv'
local existing = io.open(csv, 'r')
if existing then existing:close(); error('Output already exists') end
local out = assert(io.open(csv, 'w'))
out:write('index,guest_frame,dc_ms,ram_sum,presentations\n'); out:close()
local previous, done, events_done = bloom_test_observer, 0, 0
local read32 = flycast.memory.read32
bloom_test_observer = function()
    if previous then previous() end
    if read32(base) ~= 0x67626e31 then return end
    local max_cp, max_ev = read32(base + 8), read32(base + 12)
    local count, events = read32(base + 16), read32(base + 20)
    if count > max_cp or events > max_ev then return end
    if count > done then
        local row = assert(io.open(csv, 'a'))
        for i = done, count - 1 do
            local at = base + 32 + i * 16
            row:write(string.format('%d,%d,%d,%08x,%d\n', i, read32(at),
                read32(at + 4), read32(at + 8), read32(at + 12)))
        end
        row:close(); done = count
    end
    if events > events_done then
        local at = base + 32 + max_cp * 16
        local parts = {}
        for i = 0, events - 1 do
            parts[#parts + 1] = string.format('%d:0x%x',
                read32(at + i * 8), read32(at + i * 8 + 4))
        end
        local file = assert(io.open(bloom_guest_bench_prefix .. '-input.txt', 'w'))
        file:write(string.format('entries %d of %d, script entries %d\n',
            events, max_ev, read32(base + 24)))
        file:write(table.concat(parts, ','), '\n'); file:close()
        events_done = events
    end
end
