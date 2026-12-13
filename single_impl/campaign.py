# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Common observation gates and repeatability evidence for native self-pairs."""
from interop_ipc import worker_ok
from interop_kit import sha256
from throughput_report import observation_blocked_reasons


def require_observations(rows,repetition):
    for row in rows:
        reasons=observation_blocked_reasons(row)
        channels=row.get('channels',{})
        exclusion=(reasons==['infrastructure_status=invalid-channel','valid_protocol_observation=False']
                   and set(channels)=={'A->B','B->A'}
                   and any(c.get('linear_valid') is False for c in channels.values())
                   and row.get('protocol_outcome') and row.get('termination')
                   and row.get('reason') in (None,'clipping or nonfinite samples')
                   and not row.get('reason_code')
                   and row.get('close_status')!='infrastructure-failure')
        if ((reasons and not exclusion) or any(not worker_ok(w) for w in row.get('workers',{}).values())
                or any(a.get('status')!='ok' for a in row.get('attempt_cleanup',[]))):
            raise ValueError(f'{repetition}: missing or invalid common throughput observation; inspect report')


def compare_observation(first,second,cell):
    a,b=first.row(cell),second.row(cell)
    keys=('useful_bits','connected','connected_samples','protocol_outcome','termination','terminal_sample',
          'transfers','feeder','close','close_status','simulated_samples','sample_counts','channels',
          'infrastructure_status','cleanup_status','valid_protocol_observation','reason','reason_code')
    if {k:a.get(k) for k in keys}!={k:b.get(k) for k in keys}:
        raise ValueError('same-seed common observation differs: '+cell['cell_id'])
    pa=first.root/'attempts'/cell['cell_id']/a['attempt_id']
    pb=second.root/'attempts'/cell['cell_id']/b['attempt_id']
    hashes={}
    for name in ('events.jsonl','tx-a.f64le','tx-b.f64le','rx-a.f64le','rx-b.f64le'):
        hashes[name]=sha256(pa/name)
        if hashes[name]!=sha256(pb/name):raise ValueError('same-seed common PCM/transcript differs: '+cell['cell_id'])
    return dict(cell_id=cell['cell_id'],sha256=hashes,excluded_reasons=observation_blocked_reasons(a))
