# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native reader measurements for diagnostic smoke; no comparison admission claim."""
import itertools
import json
from pathlib import Path
import subprocess

from interop_kit import sha256
from interop_sweep import exclusive_json
from throughput_admission import binding
from throughput_workload import HIGH, CHUNK


def expected_rows(ceiling):
    return {(mode, speed, lng, turn, pattern, available)
            for mode in range(1, ceiling + 1)
            for speed, lng, turn, pattern, available in itertools.product(
                range(1, (2 if mode == 1 else 4 if mode == 2 else 6) + 1),
                range(1 if mode == 1 else 2), range(3 if mode == 3 else 2),
                range(3), (HIGH, 65536))}


def assess(capture, protocol):
    if capture.get('schema') != 'hfinterop.signum-round-demand/1':
        raise ValueError('native demand fixture schema differs')
    rows = capture['rows']
    fields = ('mode', 'speed', 'long', 'turn', 'pattern', 'available')
    keys = [tuple(row[k] for k in fields) for row in rows]
    if len(keys) != len(set(keys)) or set(keys) != expected_rows(int(protocol[-1])):
        raise ValueError('incomplete native reader inventory')
    if any(type(row['flow']['native_arq']) is not int or
           not 0 <= row['flow']['native_arq'] <= row['available'] or
           row['flow']['admitted'] != row['available'] for row in rows):
        raise ValueError('invalid native reader measurement')
    if any(row['flow']['native_arq'] <= 0 for row in rows if row['turn'] == 0):
        raise ValueError('native packet fixture did not read host bytes')
    indexed = dict(zip(keys, rows))
    same = all(row['flow']['native_arq'] == indexed[key[:-1] + (65536,)]['flow']['native_arq']
               for key, row in indexed.items() if key[-1] == HIGH)
    return dict(maximum_bytes=max(row['flow']['native_arq'] for row in rows),
                high_matches_reference=same)


def smoke_admissions(out):
    from signum.paths import binary, descriptor, setting
    root = Path(out).resolve()
    root.mkdir(parents=True, exist_ok=False)
    admissions = {}
    for protocol in ('pactor1', 'pactor2', 'pactor3'):
        desc = descriptor(protocol)
        capture = root / (protocol + '-rounds.json')
        with (root / (protocol + '-fixtures.log')).open('xb') as log:
            subprocess.run([str(binary().parent / 'signum-fixtures'), protocol[-1], str(capture)],
                           stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
        facts = assess(json.loads(capture.read_text()), protocol)
        demand = dict(maximum_bytes=facts['maximum_bytes'], coverage='all-enabled-native-rounds/1',
                      capture=dict(path=str(capture), sha256=sha256(capture)))
        # Smoke needs measured demand, but these component fixtures cannot prove waveform fidelity.
        admissions[f'{protocol}:signum:{setting(protocol)["bandwidth_hz"]}'] = dict(
            schema='hfinterop.tx-admission/1', binding=binding(desc, setting(protocol)['bandwidth_hz'], []),
            modes=[], bursts=[], controls_mapping={},
            feeder=dict(policy='saturation-feeder/2', native_round_demand=demand),
            evidence=dict(setting_identity=desc['setting_identity'],
                          scope='native reader fixtures only; comparison remains unqualified',
                          shared_host_high=HIGH, chunk_bytes=CHUNK, **facts))
    exclusive_json(root / 'admissions.json', admissions)
    return root / 'admissions.json'


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    print(smoke_admissions(parser.parse_args().out))
