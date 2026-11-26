"""Attribute WITH_PC_SAMPLER snapshots to functions.

Takes two snapshots written by flycast-pc-sample-log.lua and the output of
`sh-elf-nm -n --defined-only bloom.elf` for the same ELF.
"""
import argparse
import bisect
import collections
import json
import struct

MAGIC = 0x70637331
HEADER_WORDS = 24


def load(path):
    data = open(path, 'rb').read()
    words = struct.unpack('<%dI' % (len(data) // 4), data)
    if words[0] != MAGIC or len(words) != HEADER_WORDS + words[3]:
        raise ValueError('%s is not a sampler snapshot' % path)
    return dict(base=words[1], shift=words[2], total=words[4], jit=words[5],
                other=words[6], other_pc=words[8:24], count=words[HEADER_WORDS:])


def load_symbols(path):
    symbols = []
    for line in open(path, encoding='utf-8', errors='replace'):
        fields = line.split()
        if len(fields) == 3 and fields[1] in 'tTwW':
            symbols.append((int(fields[0], 16), fields[2]))
    symbols.sort()
    return symbols


def summarize(first, last, symbols):
    if (first['base'], first['shift'], len(first['count'])) != \
            (last['base'], last['shift'], len(last['count'])):
        raise ValueError('Snapshots use different layouts')
    total = last['total'] - first['total']
    if total <= 0:
        raise ValueError('No samples between snapshots')
    addresses = [address for address, _ in symbols]
    functions = collections.Counter()
    for index, (before, after) in enumerate(zip(first['count'], last['count'])):
        if after < before:
            raise ValueError('Counter went backwards')
        if after == before:
            continue
        # A bucket is charged to the function containing its midpoint.
        address = first['base'] + (index << first['shift']) + (1 << first['shift']) // 2
        slot = bisect.bisect_right(addresses, address) - 1
        functions[symbols[slot][1] if slot >= 0 else '?'] += after - before
    functions['[lightrec code buffer]'] = last['jit'] - first['jit']
    functions['[outside image]'] = last['other'] - first['other']
    # The reader is not synchronized with the interrupt, so a snapshot can
    # include a few samples taken while it was being copied. Use the bucket
    # sum as the denominator and reject anything beyond that small drift.
    counted = sum(functions.values())
    if abs(counted - total) > max(8, total // 1000):
        raise ValueError('Snapshot is inconsistent with its sample total')
    return counted, functions


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first')
    parser.add_argument('last')
    parser.add_argument('--symbols', required=True)
    parser.add_argument('--groups', help='JSON object mapping group name to symbol-name prefixes')
    parser.add_argument('--top', type=int, default=40)
    args = parser.parse_args()
    first, last = load(args.first), load(args.last)
    total, functions = summarize(first, last, load_symbols(args.symbols))
    print('samples %d' % total)
    for name, count in functions.most_common(args.top):
        print('%6.2f%% %7d %s' % (100 * count / total, count, name))
    if last['other'] != first['other']:
        print('recent outside-image PCs: ' + ' '.join('%08x' % pc for pc in last['other_pc']))
    if args.groups:
        groups = json.load(open(args.groups, encoding='utf-8'))
        totals = collections.Counter()
        for name, count in functions.items():
            for group, prefixes in groups.items():
                if any(name.startswith(prefix) for prefix in prefixes):
                    totals[group] += count
                    break
            else:
                totals['(ungrouped)'] += count
        print()
        for group, count in totals.most_common():
            print('%6.2f%% %7d %s' % (100 * count / total, count, group))
