# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""One managed process per capture; fresh native TNCs for each case/check."""
import json
from pathlib import Path
import subprocess
from ardop.demand_capture import interval

FINGERPRINT = ('pcm_hash', 'pulled_hash', 'state_hash', 'tx_count')
PERTURBED = ('consumed_original', 'triggered_consumed', 'pcm_hash', 'pulled_hash',
             'actual_mode', 'tx_count', 'final_state', 'retained', 'final_origin',
             'final_admitted', 'final_queue')


def validate_runs(case, runs):
    def read_fingerprint(row):
        return [{k: v for k, v in e.items() if k not in ('at', 'stage', 'barrier')}
                for e in row['events'] if e['event'] == 'read']
    if len(runs) != 3:
        raise ValueError('M0LTE missing neutrality/block run')
    observed, baseline, perturbed = runs
    if baseline != {k: observed[k] for k in FINGERPRINT}:
        raise ValueError(f'observation changed native PCM/state: {case}')
    for row in (observed, perturbed):
        if row['case'] != case:
            raise ValueError('executed M0LTE case differs')
        interval(row)
    if (read_fingerprint(observed) != read_fingerprint(perturbed) or
            any(observed[k] != perturbed[k] for k in PERTURBED)):
        raise ValueError(f'native reads/demand/TX PCM changed with block size: {case}')
    return observed


def capture(argv, header, path):
    path = Path(path)
    manifest = path.with_suffix('.demand-input.json')
    raw = path.with_suffix('.demand-native.jsonl')
    stderr = path.with_suffix('.demand-stderr.log')
    with manifest.open('x') as output:
        json.dump(dict(setting_hz=header['setting_hz'], cases=header['matrix']['cases']), output)
    rows = []
    with path.open('x') as output:
        output.write(json.dumps(header, sort_keys=True)+'\n')
        output.flush()
        with raw.open('x') as native, stderr.open('x') as errors:
            result = subprocess.run([*argv, str(manifest)], stdout=native, stderr=errors,
                                    cwd=path.parent, timeout=7200)
        with raw.open() as native:
            for index, line in enumerate(native):
                if index >= len(header['matrix']['cases']):
                    raise ValueError('extra native M0LTE case')
                row = validate_runs(header['matrix']['cases'][index], json.loads(line))
                rows.append(row)
                output.write(json.dumps(row, sort_keys=True)+'\n')
                output.flush()
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode, result.args, stderr=stderr.read_text())
        if len(rows) != len(header['matrix']['cases']):
            raise ValueError('missing native M0LTE cases')
    return rows
