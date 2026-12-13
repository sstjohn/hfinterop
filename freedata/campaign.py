# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Initial self-pair cells, repeated exactly, exported by the common reporter."""
from pathlib import Path
import shutil
import sys

from channel_validation import require_validation
from interop_kit import write_receipt
from interop_sweep import RunStore
from single_impl.campaign import require_observations, compare_observation
from single_impl.contracts import KITS
from throughput_execution import execute_plans
from throughput_plan import build_plans
from throughput_report import export
from freedata.qualification import validate, SETTINGS


def run(directory, validation_path):
    out=Path(directory);out.mkdir(parents=True,exist_ok=False)
    _,qualification=validate()
    validation=require_validation(validation_path,True)
    protocol=KITS['freedata']['protocol']
    admissions={f'{protocol}:freedata:{bw}':qualification['admissions'][str(bw)] for bw in SETTINGS}
    # One independent seed per condition. Repeats witness determinism and never
    # inflate n. All observation/feeder/channel/metrics code is the common path.
    disk=240*1024**3
    bundle=build_plans('initial-single/1',[
        dict(protocol=protocol,stations=['freedata'],pairs=[['freedata','freedata']],bandwidths_hz=list(SETTINGS))],
        disk_budget=disk,root_seed='00000000000000000000000020261204',admissions=admissions)
    if bundle['blocked_reasons']:raise ValueError('; '.join(bundle['blocked_reasons']))
    reservation=2*sum(p['estimated_audio_bytes'] for p in bundle['plans'])
    if reservation>disk or reservation>shutil.disk_usage(out).free:
        raise ValueError(f'repeated campaign requires {reservation} free reserved bytes')
    write_receipt(out/'campaign-plan.json',bundle|dict(repeats=2,independent_replicates=1,
        caller='A',direction='A->B',reservation_bytes=reservation))
    stores=[]
    for repetition in ('first','second'):
        current=[RunStore(out/f'{repetition}-{i}',p) for i,p in enumerate(bundle['plans'])]
        execute_plans(current,validation,workers=1,
            wall_budget=sum(c['resolved']['deadlines']['wall_seconds'] for p in bundle['plans'] for c in p['cells'])+1800)
        stores.append(current)
        rows=[s.row(c) for s in current for c in s.plan['cells']]
        export(out/f'report-{repetition}',rows)
        for s in current:s.export()
        require_observations(rows,repetition)
    compared=[]
    for first,second in zip(*stores):
        for cell in first.plan['cells']:
            compared.append(compare_observation(first,second,cell))
    write_receipt(out/'repeatability.json',dict(cells=compared,repeated_identically=True,independent_replicates=1))
    # Report only the first realization, in the common format. The second pass
    # is retained evidence, not an independent throughput measurement.
    print((out/'report-first/summary.txt').read_text(),end='',flush=True)


if __name__=='__main__':
    if len(sys.argv)!=3:raise SystemExit('usage: python -m freedata.campaign OUTPUT CHANNEL-VALIDATION')
    run(*sys.argv[1:])
