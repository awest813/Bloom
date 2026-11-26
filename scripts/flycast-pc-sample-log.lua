-- Snapshot the WITH_PC_SAMPLER histogram (src/pc_sampler.h) to binary files.
-- Counters only increase; scripts/summarize-pc-samples.py subtracts two
-- snapshots. Set bloom_pc_sampler_address to this ELF's bloom_pc_sampler
-- symbol and bloom_pc_sampler_prefix to an output path prefix. A snapshot is
-- written each time the frame-sample sequence advances by
-- bloom_pc_sampler_every (default 20, about ten emulated seconds).
assert(type(bloom_pc_sampler_address) == 'number', 'Missing sampler address')
assert(type(bloom_pc_sampler_prefix) == 'string', 'Missing output prefix')
assert(type(bloom_frame_address) == 'number', 'Missing frame snapshot address')
local every = bloom_pc_sampler_every or 20
local previous, last = bloom_test_observer, 0
local function u32(value)
    return string.char(value % 256, math.floor(value / 256) % 256,
        math.floor(value / 65536) % 256, math.floor(value / 16777216) % 256)
end
bloom_test_observer = function()
    if previous then previous() end
    local seq = flycast.memory.read32(bloom_frame_address)
    if seq == 0 or seq % 2 ~= 0 or seq < last + every then return end
    local base = bloom_pc_sampler_address
    if flycast.memory.read32(base) ~= 0x70637331 then return end
    local buckets = flycast.memory.read32(base + 12)
    if buckets == 0 or buckets > 262144 then return end
    local words = 24 + buckets
    local parts = {}
    for i = 0, words - 1 do parts[#parts + 1] = u32(flycast.memory.read32(base + i * 4)) end
    local path = string.format('%s-%06d.bin', bloom_pc_sampler_prefix, seq)
    local out = assert(io.open(path, 'wb'))
    out:write(table.concat(parts)); out:close()
    last = seq
end
