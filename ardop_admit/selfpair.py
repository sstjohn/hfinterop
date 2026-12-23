# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Identity self-pairs with complete receipts and bounded teardown/cleanup gates."""
import argparse
import json
from pathlib import Path

from channel_validation import require_validation
from interop_kit import write_receipt
from throughput_plan import build_plans
from throughput_runner import observe


def run(receipt, out, validation):
    admission = json.loads(Path(receipt).read_text())
    demand = admission['feeder']['native_round_demand']
    kit, bandwidth = demand['kit'], demand['setting_hz']
    plans = build_plans('throughput-hf/1', [dict(protocol='ardop1', stations=[kit], pairs=[[kit, kit]],
                       bandwidths_hz=[bandwidth])], full=True, smoke=True, smoke_cells=24,
                       disk_budget=70000000000, root_seed='0'*32,
                       admissions={f'ardop1:{kit}:{bandwidth}': admission})
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    plan = plans['plans'][0]
    write_receipt(out/'plan.json', plan)
    cells = [c for c in plan['cells'] if c['channel']['model'] == 'identity/1']
    if len(cells) != 2 or any(c['resolved']['comparison']['blocked_reasons'] for c in cells):
        raise ValueError('full-receipt identity pair admission blocked')
    checked = require_validation(validation, True)
    results = []
    for index, cell in enumerate(cells):
        directory = out/str(index)
        directory.mkdir()
        row = observe(cell, directory, checked)
        write_receipt(directory/'result.json', row)
        results.append(row)
        # Saturation leaves native work at cutoff; observe() requires retirement
        # and two live peers for draining-at-cutoff, without claiming a close.
        if (row['infrastructure_status'] != 'ok' or not row['valid_protocol_observation'] or
                not row.get('connected') or row.get('close_status') not in ('orderly', 'draining-at-cutoff') or
                row['cleanup_status'] != 'ok' or not row.get('useful_bits') or
                any(t['integrity_failure'] for t in row['transfers'])):
            raise ValueError('full-receipt self-pair failed; see retained result')
    write_receipt(out/'assessment.json', dict(passed=True, results=[str(out/str(i)/'result.json') for i in range(len(results))]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('validation', type=Path)
    args = parser.parse_args()
    run(args.receipt, args.out, args.validation)


if __name__ == '__main__':
    main()
