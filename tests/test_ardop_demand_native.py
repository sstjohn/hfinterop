# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Acceptance targets; explicitly opt in to prepared builds and real-kit runs."""
import json
import os
from pathlib import Path

import pytest

from ardop.contracts import BANDWIDTHS, KITS

pytestmark = pytest.mark.skipif(os.environ.get('HFINTEROP_TEST_NATIVE_DEMAND') != '1',
                                reason='requires native builds and prepared real kits')


@pytest.fixture(scope='module', params=[(kit, bw) for kit in KITS for bw in BANDWIDTHS], ids=lambda v: f'{v[0]}-{v[1]}')
def native_capture(request, tmp_path_factory):
    from ardop.round_demand import probe
    kit, bandwidth = request.param
    result = probe(kit, bandwidth, tmp_path_factory.mktemp(f'demand-{kit}-{bandwidth}')/'demand')
    return kit, bandwidth, result


def test_all_native_modes_states_replay_and_observation_neutrality(native_capture):
    from ardop.demand_capture import COVERAGE, assess, read_capture, STATES
    kit, bandwidth, result = native_capture
    assert 'error' not in result, result
    header, rows = read_capture(result['capture']['path'])
    assert result['capture']['sha256'] == result['replay']['sha256']
    if kit not in ('ardopcf', 'besra', 'm0lte'):
        assert {r['case']['state'] for r in rows} == set(STATES), result
    elif kit == 'ardopcf':
        from ardop.demand_matrix import declaration
        assert len(rows) == len(declaration(kit, header['modes'])['cases'])
        assert all(r['trace_version'] == 2 for r in rows)
        assert any(r['case']['entry'] == 'nak-up' for r in rows)
        assert any(r['case']['entry'] == 'idle-id' and r['tx_count'] == 2 for r in rows)
        from ardop.demand_audit import audit_complete
        assert audit_complete(header['source_audit'])
        assert len(header['controls']) == 85
        final = [r for r in rows if r['case']['entry'] == 'completion']
        assert len(final) == 2*sum(m['kind'] == 'data' for m in header['modes'])
        assert all(r['case']['window'] == 'final' and r['reads'] == 0 and r['final_state'] == 'IDLE'
                   and r['events'][-1]['usable'] and r['events'][-1]['queue'] == 0
                   and not any(e.get('added', 0) for e in r['events']) for r in final)
        assert result['high_reference_self_comparisons'] == [r['case'] for r in final]
    elif kit == 'm0lte':
        from ardop.m0lte_demand_support import audit_complete, declaration, ENTRIES
        assert audit_complete(header['source_audit'])
        assert len(header['controls']) == 85 and header['reference_bytes'] == 65535
        assert len(rows) == len(declaration(header['modes'], 65535)['cases'])
        assert {r['case']['entry'] for r in rows} == set(ENTRIES)-{'ack-down','turn-init'}
        assert all(r['native_capacity'] == 65536 and r['native_host_free'] > 0 for r in rows)
        assert all(r['reads'] == 0 for r in rows if r['case']['entry'] in ('retry-timer', 'retry-nak'))
        assert any(r['tx_count'] == 2 for r in rows if r['case']['entry'] == 'idle-id')
        final = [r for r in rows if r['case']['entry'] == 'completion']
        assert all(r['final_state'] == 'IDLE' and r['final_queue'] == 0 and r['reads'] == 0 for r in final)
        assert result['high_reference_self_comparisons'] == [r['case'] for r in final]
    else:
        from ardop.besra_demand_support import audit_complete, declaration
        assert audit_complete(header['source_audit'])
        assert len(header['controls']) == 82
        assert len(rows) == len(declaration(header['modes'], header['reference_bytes'])['cases'])
        assert all(r['trace_version'] == 2 and r['native_host_free'] > 0 for r in rows)
        assert all(r['native_capacity'] == 65536 for r in rows)
        assert any(r['case']['entry'] == 'retry-timer' and r['reads'] and
                   r['consumed_original'] == 0 for r in rows)
        assert any(r['case']['entry'] == 'host-id' and r['tx_count'] == 2 for r in rows)
        final = [r for r in rows if r['case']['window'] == 'final']
        assert all(not r['reads'] and not r['events'][-1]['queue'] and
                   r['final_state'] == ('IDLE' if r['case']['entry'] == 'completion' else 'DISC')
                   for r in final)
        assert result['high_reference_self_comparisons'] == [r['case'] for r in final]
    assert assess(header, rows)['coverage'] == COVERAGE, result
    assert result['coverage'] == COVERAGE and result['reason_code'] is None, result
    assert result['maximum_bytes'] <= 16384
    if kit == 'ardopcf':
        assert all(r['waits'] > 0 for r in rows if r['case']['entry'] == 'turn')


def test_clean_selfpair_accepts_generated_demand(native_capture, tmp_path):
    from ardop.demand_capture import COVERAGE, read_capture
    from throughput_plan import build_plans
    from throughput_runner import observe
    from channel_validation import require_validation
    kit, bandwidth, evidence = native_capture
    assert evidence['coverage'] == COVERAGE, evidence
    path = os.environ.get('HFINTEROP_TEST_CHANNEL_VALIDATION')
    assert path, 'set HFINTEROP_TEST_CHANNEL_VALIDATION to a fresh channel validation receipt'
    validation = require_validation(Path(path), True)
    header, _ = read_capture(evidence['capture']['path'])
    admission = dict(modes=header['modes'], feeder=dict(native_round_demand=evidence))
    plans = build_plans('throughput-hf/1', [dict(protocol='ardop1', stations=[kit], pairs=[[kit, kit]],
                                               bandwidths_hz=[bandwidth])], full=True, smoke=True, smoke_cells=1,
                        disk_budget=70000000000, root_seed='0'*32,
                        admissions={f'ardop1:{kit}:{bandwidth}': admission})
    cell = next(c for c in plans['plans'][0]['cells'] if c['channel']['model'] == 'identity/1')
    directory = tmp_path/'selfpair'
    directory.mkdir()
    result = observe(cell, directory, validation)
    (tmp_path/'selfpair-result.json').write_text(json.dumps(result, sort_keys=True))
    assert result['infrastructure_status'] == 'ok', result
    assert result['valid_protocol_observation'], result
