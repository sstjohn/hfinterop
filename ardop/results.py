# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Kit-independent observation vocabulary and result reading."""
import json
from pathlib import Path

STATUSES = ('pass', 'fail', 'harness-error', 'not-applicable', 'not-run')
TERMINALS = (None, 'complete', 'expected-rejection', 'administrative-deadline',
             'arq-timeout', 'unexpected-disconnect', 'abort', 'integrity','mode-policy','burst-not-agreed','burst-close',
             'burst-not-classic', 'identification', 'not-exercised', 'refusal', 'link-held', 'recall-unanswered', 'recall-no-data', 'recall-unreported')

def result(cell_id, status, *, reason=None, terminal=None, **fields):
    if status not in STATUSES or terminal not in TERMINALS: raise ValueError('invalid outcome')
    if status != 'pass' and not reason: raise ValueError('non-pass requires a reason')
    return dict(fields, schema='hfinterop.ardop-result/1', cell_id=cell_id, status=status, reason=reason,
                failure_class='harness' if status == 'harness-error' else 'implementation' if status == 'fail' else None,
                terminal=terminal, censored=terminal == 'administrative-deadline',
                retries=None, retries_unavailable_reason='native retry observation not supplied')

def summarize(rows):
    if len({r['cell_id'] for r in rows}) != len(rows): raise ValueError('duplicate selected observation')
    for r in rows:
        if r['status'] not in STATUSES or r.get('schema') != 'hfinterop.ardop-result/1': raise ValueError('invalid result')
        if r['status'] != 'pass' and not r.get('reason'): raise ValueError('missing outcome reason')
    counts = {s: sum(r['status'] == s for r in rows) for s in STATUSES}
    valid = counts['pass'] + counts['fail']
    return dict(schema='hfinterop.ardop-summary/1', counts=counts, requested=len(rows),
                valid_protocol_observations=valid,
                complete=bool(rows) and not (counts['harness-error'] or counts['not-run']),
                successful=bool(valid) and not (counts['fail'] or counts['harness-error'] or counts['not-run']))

def read(path):
    data = json.loads(Path(path).read_text())
    rows = data['results'] if isinstance(data, dict) and 'results' in data else [data]
    return summarize(rows)
