# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Repeat representative native bursts through the installed PEP worker."""
import argparse
import json
from pathlib import Path

import numpy as np
from ardop.audio import COEFFICIENTS
from ardop.contracts import BLOCK
from ardop.pair import Endpoint
from interop_kit import sha256, write_receipt
from interop_sweep import harness_identity
from throughput_fixtures import payload


def run(out, fixtures_path):
    from ardop.sources import validate
    fixtures = json.loads(Path(fixtures_path).read_text())
    record = validate(fixtures['kit'])
    if fixtures['binding'] != record['binding'] or fixtures['kit'] not in ('ardopcf', 'm0lte', 'besra'):
        raise ValueError('worker gain source/kit differs')
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    seed0 = [f for f in fixtures['fixtures'] if f['fixture_seed'] == 0]
    # The loudest data frame sets the PEP ceiling, so it is the one the installed gain must reproduce.
    selected = [next(f for f in seed0 if f['mode'] == '0x23'),
                max((f for f in seed0 if f['payload_bytes']), key=lambda f: f['peak'])]
    rows = []
    result = dict(binding=record['binding'], harness=harness_identity(), setting_hz=fixtures['setting_hz'],
                  fixtures=dict(path=str(Path(fixtures_path).resolve()), sha256=sha256(fixtures_path)),
                  gain=fixtures['calibration']['gain'], cases=rows, passed=False)
    try:
        for row in selected:
            root = out/row['mode']
            root.mkdir()
            endpoint = Endpoint(record, 'A', root, calibration=fixtures['calibration'])
            try:
                if fixtures['kit'] in ('m0lte', 'besra'):
                    reply, _ = endpoint.process.request(dict(op='fixture', frame=int(row['mode'], 16),
                        hex=payload(0, row['payload_bytes']).hex() if row['payload_bytes'] else ''))
                    endpoint.handle(reply)
                else:
                    command = ('TXFRAME BREAK' if row['mode'] == '0x23' else
                               f"TXFRAME {fixtures['geometry'][row['mode']]['name']} {payload(0, row['payload_bytes']).hex()}")
                    endpoint.host('MYCALL N0AAA', 0)
                    endpoint.host(command, 0)
                    endpoint.barrier(0, np.empty(0))
                count = row['native_samples'] * 4 + len(COEFFICIENTS) - 1
                blocks, at = [], 0
                while at < count:
                    n = min(BLOCK, count-at)
                    blocks.append(endpoint.output(n))
                    at += n
                    endpoint.barrier(at, np.zeros(n))
                actual = np.concatenate(blocks)
                expected = np.fromfile(row['path'], '<f8')
                if not np.allclose(actual, expected, rtol=0, atol=1e-15):
                    raise ValueError('installed worker setting gain differs from retained fixture')
                path = root/'worker.f64le'
                path.write_bytes(actual.astype('<f8').tobytes())
                rows.append(dict(mode=row['mode'], samples=len(actual), path=str(path), sha256=sha256(path),
                                 maximum_absolute_error=float(np.max(np.abs(actual-expected)))))
            finally:
                endpoint.process.close_checked()
        result['passed'] = True
    except Exception as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
        raise
    finally:
        write_receipt(out/'assessment.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('fixtures', type=Path)
    args = parser.parse_args()
    run(args.out, args.fixtures)


if __name__ == '__main__':
    main()
