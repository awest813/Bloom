#!/usr/bin/env python3
"""Compare WITH_GUEST_BENCH checkpoint logs over a fixed span of guest frames.

Each CSV comes from scripts/flycast-guest-bench-log.lua. The span is given in
checkpoint indices. Runs are comparable only while their guest frame numbers
and RAM checksums agree with the first file's; the first divergence is
reported and a run that diverges inside the span is marked not comparable.
"""
import argparse
import csv
import json


def load(path):
    with open(path, newline='', encoding='utf-8') as file:
        return {int(row['index']): row for row in csv.DictReader(file)}


def summarize(rows, first, last):
    if first not in rows or last not in rows or last <= first:
        raise ValueError('Span is not covered by the log')
    a, b = rows[first], rows[last]
    seconds = ((int(b['dc_ms']) - int(a['dc_ms'])) & 0xffffffff) / 1000
    frames = int(b['guest_frame']) - int(a['guest_frame'])
    shown = int(b['presentations']) - int(a['presentations'])
    return dict(guest_frames=frames, dc_seconds=seconds,
                guest_frames_per_second=frames / seconds,
                presentations=shown, presentations_per_second=shown / seconds)


def first_divergence(reference, rows):
    for index in sorted(set(reference) & set(rows)):
        for key in ('guest_frame', 'ram_sum'):
            if reference[index][key] != rows[index][key]:
                return index
    return None


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', nargs='+')
    parser.add_argument('--first', type=int, required=True)
    parser.add_argument('--last', type=int, required=True)
    args = parser.parse_args()
    reference = load(args.csv[0])
    results = []
    for path in args.csv:
        rows = load(path)
        result = summarize(rows, args.first, args.last)
        diverged = first_divergence(reference, rows)
        result.update(source=path, first_divergent_checkpoint=diverged,
                      same_guest_work=diverged is None or diverged > args.last)
        results.append(result)
    base = results[0]['dc_seconds']
    for result in results:
        result['dc_seconds_vs_first_percent'] = 100 * (result['dc_seconds'] / base - 1)
    print(json.dumps(results, indent=2))
