# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Derive default tables from audio produced by each implementation."""
import argparse
from collections import Counter
from pathlib import Path
import sys
import time

from interop_receipts import recover, write_json, recovery_outcomes
from receipt_producers import produce

PRODUCERS = ('kestrel', 'xaranext', 'xara-streisand', 'xara', 'speedbird', 'opennms')
INELIGIBLE = {'vara-by-ear': 'Producer is outside the default-table fixture.'}


def score_label(score):
    counts = Counter(r['status'] for r in score['tables'].values())
    return ('match' if score['complete_key_pass'] else 'unqualified') + ' (' + ', '.join(
        f'{v} {k}' for k, v in sorted(counts.items())) + ')'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--producer', choices=(*PRODUCERS, *INELIGIBLE, 'all'), default='all')
    parser.add_argument('--out', type=Path, default=None)
    parser.add_argument('--frames-per-level', type=int, default=4)
    parser.add_argument('--timeout', type=float, default=1800)
    args = parser.parse_args(sys.argv[2:] if argv is None else argv)
    if args.frames_per_level < 4: parser.error('--frames-per-level must be at least 4')
    out = (args.out or Path('results') / time.strftime('defaults-%Y%m%d-%H%M%S')).resolve()
    if out.exists(): parser.error('--out must be fresh')
    out.mkdir(parents=True)
    report = dict(schema='hfinterop.defaults/1', frames_per_level=args.frames_per_level,
                  producers={}, live_processes=0)
    rows = ['| Producer | hfmodem | vara-by-ear |', '| --- | --- | --- |']
    for producer in (*PRODUCERS, *INELIGIBLE) if args.producer == 'all' else (args.producer,):
        target = out / producer
        target.mkdir()
        try:
            if producer in INELIGIBLE:
                report['producers'][producer] = dict(status='not-applicable', reason=INELIGIBLE[producer])
                labels = ['not applicable (outside default-table fixture)'] * 2
            else:
                produce(producer, 'builtin', target, timeout=args.timeout,
                        frames_per_level=args.frames_per_level)
                result = recover(target, timeout=args.timeout, full_scan=True, generated_independence=True)
                labels = [score_label(result['cells'][a]) for a in ('hfmodem', 'vara-by-ear')]
                report['producers'][producer] = result
                report['live_processes'] += sum(s.get('worker', {}).get('live_processes', 0)
                                                for s in result['cells'].values())
        except (RuntimeError, ValueError, OSError) as exc:
            report['producers'][producer] = dict(error=str(exc))
            labels = ['unavailable', 'unavailable']
        rows.append('| ' + ' | '.join((producer, *labels)) + ' |')
        write_json(out / 'result.json', report)
        (out / 'summary.md').write_text('\n'.join(rows) + '\n')
    print('\n'.join(rows))
    print(f'Results: {out}')
    eligible = [p for p in report['producers'].values() if p.get('status') != 'not-applicable']
    if not eligible:
        return 2
    return int(any('error' in p or not all(c['complete_key_pass'] for c in p['cells'].values())
                   or not all(row['ok'] for row in recovery_outcomes(p['cells']).values())
                   for p in eligible))
