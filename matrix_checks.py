# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Matrix isolation, exercised coverage and complete required-cell checks."""
import numpy as np

from interop_matrix import A, B, cases, exercised, selected_evidence, selection
from interop_checks import send_sigterm


def test_peer_free_required_matrix_covers_directions_bands_controls_and_components():
    rows = list(cases([('xaranext','kestrel')], [500,2300,2750]))
    for bw in (500,2300,2750):
        for caller in ('a','b'):
            cells = [r for r in rows if r['bw']==bw and r['caller']==caller]
            assert {r['kind'] for r in cells} == {'positive','data-only','control-only','combined'}
            for control in (A,B):
                data = [r for r in cells if r['kind']=='data-only' and r['left']['control']==control]
                assert {r['component'] for r in data} == {'all','channel','turbo','hops','pilot-values','markers','psk','ofdm','whitener'}
                for cell in data:
                    assert any(p['kind']=='positive' and p['left']==p['right']==cell['right']
                               and p['level']==cell['level'] for p in cells)


def test_peer_free_ignored_data_and_unisolated_changes_cannot_qualify():
    arrays={'whitener':np.array([0,1]), '500/r00/channel':np.array([0,1])}
    selected=(arrays,dict(seed_offset=100))
    case=dict(kind='data-only',component='whitener')
    assert not selected_evidence(selected,selected,case)['valid_isolation']
    changed=dict(arrays,whitener=np.array([1,0]))
    assert selected_evidence(selected,(changed,dict(seed_offset=100)),case)['valid_isolation']
    assert not selected_evidence(selected,(changed,dict(seed_offset=200)),case)['valid_isolation']
    changed['500/r00/channel']=np.array([1,0])
    assert not selected_evidence(selected,(changed,dict(seed_offset=100)),case)['valid_isolation']


def test_peer_free_control_only_requires_identical_full_data():
    arrays={'whitener':np.array([0,1])}
    a=(arrays,dict(seed_offset=1)); b=(arrays,dict(seed_offset=2))
    assert selected_evidence(a,b,dict(kind='control-only'))['valid_isolation']
    assert not selected_evidence(a,a,dict(kind='control-only'))['valid_isolation']
    assert not selected_evidence(a,({'whitener':np.array([1,0])},b[1]),dict(kind='control-only'))['valid_isolation']


def test_peer_free_unused_record_difference_does_not_establish_exercise():
    a={'500/r00/channel':np.array([0,1]),'500/r01/channel':np.array([0,1]),
       'whitener':np.zeros(31376,dtype=int)}
    b=dict(a);b['500/r01/channel']=np.array([1,0])
    assert not exercised(a,b,500,1,'channel')
    assert exercised(a,b,500,2,'channel')


def test_peer_free_positive_fallback_cannot_satisfy_requested_family():
    from interop_matrix import requested_level_satisfied
    assert requested_level_satisfied({'a':[5,5], 'b':[5]}, 5, False)
    assert not requested_level_satisfied({'a':[5,3], 'b':[5]}, 5, False)
    assert not requested_level_satisfied({'a':[], 'b':[5]}, 5, False)
    assert requested_level_satisfied({'a':[], 'b':[5]}, 5, True)


def test_peer_free_negative_fallback_invalidates_the_experiment():
    from interop_matrix import requested_level_satisfied
    assert not requested_level_satisfied({'a': [], 'b': [5, 3]}, 5, True)
    assert not requested_level_satisfied({'a': [3], 'b': [5]}, 5, True)


def test_peer_free_full_acquisition_key_is_part_of_isolation():
    arrays = {'whitener': np.array([0, 1])}
    altered = {'whitener': np.array([1, 0])}
    left = (arrays, dict(seed_offset=100, framing_sha256='a'))
    right = (altered, dict(seed_offset=100, framing_sha256='b'))
    assert not selected_evidence(left, right, dict(kind='data-only', component='whitener'))['valid_isolation']


def test_peer_free_harness_error_cannot_be_a_matrix_success():
    from interop_matrix import matrix_counts
    counts, passed = matrix_counts([dict(status='pass'), dict(status='harness-error')])
    assert counts['harness-error'] == 1
    assert not passed


def test_kestrel_data_only_self_pair_acquires_and_holds_payload_level(tmp_path):
    from interop_matrix import run_cell
    cell = next(c for c in cases([('kestrel', 'kestrel')], [500])
                if c['kind'] == 'data-only' and c['component'] == 'channel')
    result = run_cell(cell, tmp_path)
    assert result['acquisition'], result.get('error')
    assert result['status'] == 'pass', result.get('error')
    assert {v for values in result['actual_tx_levels'].values() for v in values} == {cell['level']}
    assert result['selection']['left']['control'] == result['selection']['right']['control']
    assert result['application_bytes'] == [0, 0]
    assert result['live_processes'] == 0


def test_peer_free_whitening_exception_applies_only_to_changed_endpoint():
    from interop_matrix import whitening_unavailable
    for peer in ('xaranext', 'xara-streisand'):
        rows = [c for c in cases([('kestrel', peer)], [500,2300,2750]) if c['component']=='whitener']
        applicable = [c for c in rows if not whitening_unavailable(c)]
        assert len(applicable) == 36
        assert all(c['kind']=='data-only' and c['left']['family']=='whitener'
                   and c['right']['family']=='none' for c in applicable)
    rows = [c for c in cases([('kestrel','kestrel')], [500]) if c['component']=='whitener']
    assert all(not whitening_unavailable(c) for c in rows)


def test_peer_free_verityrf_matrix_separates_baselines_pins_and_unavailable_banks():
    rows = list(cases([('verityrf','kestrel'), ('verityrf','speedbird'),
                       ('verityrf','vara-by-ear')], [500,2300,2750]))
    baseline = [r for r in rows if r['b']=='kestrel' and not r.get('unavailable')]
    assert len(baseline) == 24
    assert {r['level'] for r in baseline} == {0,3,4,5,10,12}
    assert all(r['left']==r['right']==selection('builtin','builtin') for r in baseline)
    assert all(r.get('unavailable') for r in rows if r['b']=='vara-by-ear')
    assert all(r.get('unavailable') for r in rows if r['b']=='speedbird' and r['level'])


def test_verityrf_bw500_fsk_pin_delivers_both_calling_directions(tmp_path):
    from interop_matrix import run_cell
    for cell in cases([('verityrf', 'verityrf')], [500]):
        if cell['level'] != 3:
            continue
        directory = tmp_path / cell['caller']
        directory.mkdir()
        result = run_cell(cell, directory, 45, 90)
        assert result['status'] == 'pass', result.get('error')
        assert result['application_bytes'] == [64, 64]
        assert all(values and set(values) == {3} for values in result['actual_tx_levels'].values())
        assert result['orderly_close'] and result['live_processes'] == 0


import pytest


def synthetic_matrix(monkeypatch, report):
    """Exercise the real matrix oracle with a synthetic private-pipe transport."""
    import interop_sessions as sessions
    import interop_matrix as matrix
    from types import SimpleNamespace
    peers = []
    active = {}
    def init(self, *args, **kwargs):
        self.got = bytearray(); self.messages = []
        self.process = SimpleNamespace(returncode=None)
        self.cleanup_status = 'unknown'; self.cleanup_result = None
        peers.append(self)
    def request(self, line, samples=None):
        if line == 'CONNECT':
            caller, answerer = ('W9AAA', 'W9BBB') if active['caller'] == 'a' else ('W9BBB', 'W9AAA')
            event = report.format(caller=caller, answerer=answerer, bw=active['bw'])
            for peer in peers: peer.event(event)
        elif line.startswith('SEND '):
            peers[1-peers.index(self)].got.extend(bytes.fromhex(line[5:]))
        elif line in ('DISCONNECT', 'ABORT'):
            for peer in peers: peer.event('DISCONNECTED')
        return np.zeros(len(samples)) if samples is not None else None
    def close(self):
        self.process.returncode = 0
        self.cleanup_status = 'ok'; self.cleanup_result = dict(error=None, live_processes=0)
    monkeypatch.setattr(sessions.Pipe, '__init__', init)
    monkeypatch.setattr(sessions.Pipe, 'request', request)
    monkeypatch.setattr(sessions.Pipe, 'close', close)
    monkeypatch.setattr(matrix, 'load_kit', lambda _: SimpleNamespace(validate=lambda: None, validate_probe=lambda: None, PROBE='fake', selection=lambda: {}))
    def run(directory, caller='a', bw=500):
        peers.clear(); active.update(caller=caller, bw=bw)
        case = dict(a='xaranext', b='xaranext', bw=bw, caller=caller, level=0, kind='positive', builtin=True,
                    left=dict(data='builtin', control='builtin', family='all', donor='builtin'),
                    right=dict(data='builtin', control='builtin', family='all', donor='builtin'))
        return matrix.run_cell(case, directory)
    return run


@pytest.mark.parametrize('when', ['cleanup', 'evidence', 'publication'])
def test_peer_free_matrix_sigterm_finalization_publishes(tmp_path, monkeypatch, when, send_sigterm):
    import json, signal
    import interop_matrix as matrix
    import interop_sessions as sessions
    run = synthetic_matrix(monkeypatch, 'CONNECTED {caller} {answerer} {bw}')
    close, evidence, write = sessions.Pipe.close, matrix.worker_evidence, matrix.write_json
    sent = False
    def terminate():
        nonlocal sent
        if not sent:
            sent = True
            send_sigterm()
    def cleanup(endpoint):
        if when == 'cleanup': terminate()
        return close(endpoint)
    def worker(endpoint):
        if when == 'evidence': terminate()
        return evidence(endpoint)
    def publish(path, value):
        if when == 'publication' and path.name == 'result.json': terminate()
        return write(path, value)
    monkeypatch.setattr(sessions.Pipe, 'close', cleanup)
    monkeypatch.setattr(matrix, 'worker_evidence', worker)
    monkeypatch.setattr(matrix, 'write_json', publish)
    previous = signal.getsignal(signal.SIGTERM)
    row = run(tmp_path)
    assert sent and row['ok'] and row['cancelled_during_finalization']
    assert row == json.loads((tmp_path/'result.json').read_text())
    assert all(w['cleanup_status'] == 'ok' for w in row['endpoint_workers'])
    assert signal.getsignal(signal.SIGTERM) == previous


@pytest.mark.parametrize('caller', ['a', 'b'])
@pytest.mark.parametrize('report,ok', [
    ('CONNECTED {caller} {answerer} {bw}', True),
    ('Host(Connected {{{{ caller: "{caller}", answerer: "{answerer}", vias: [], bw: Hf(Hz{bw}) }}}})', True),
    ('CONNECTED WRONG OTHER 5000', False),
    ('CONNECTED {caller} {answerer} 5000', False),
    ('CONNECTED {answerer} {caller} {bw}', False),
    ('CONNECTED {caller} {answerer}', False),
    ('CONNECTED {caller} {answerer} {bw} extra', False),
    ('Host(Connected {{{{ peer: "{answerer}" }}}})', False),
])
def test_peer_free_matrix_connection_identity(tmp_path, monkeypatch, caller, report, ok):
    report = report.replace('{{{{', '{{').replace('}}}}', '}}')
    row = synthetic_matrix(monkeypatch, report)(tmp_path, caller)
    assert row['ok'] == ok, row
    if ok: assert row['connection'][0]['reports'][0]['bandwidth_hz'] == 500

@pytest.mark.parametrize('caller', ['a', 'b'])
@pytest.mark.parametrize('late', ['disconnect', 'ping', 'drain'])
def test_peer_free_matrix_checks_delivery_through_close(monkeypatch, tmp_path, caller, late):
    import interop_sessions as sessions
    import interop_pair
    import interop_matrix as matrix
    from types import SimpleNamespace
    peers = []
    payload = bytes((i*37+11)%256 for i in range(64))
    class FakePeer:
        def __init__(self, *args, **kwargs):
            self.got = bytearray(); self.messages = []; self.closing = False
            self.cleanup_status = "ok"; self.cleanup_result = dict(error=None, live_processes=0)
            self.process = SimpleNamespace(poll=lambda: None, returncode=0)
            peers.append(self)
        def command(self, command):
            if command == 'CONNECT':
                for peer in peers: peer.messages.append('CONNECTED W9AAA W9BBB 500' if caller == 'a' else 'CONNECTED W9BBB W9AAA 500')
            if command.startswith('SEND '):
                peers[1-peers.index(self)].got.extend(bytes.fromhex(command[5:]))
            if command == 'DISCONNECT':
                self.closing = True; self.messages.append('DISCONNECTED')
                if late == 'disconnect': self.got.extend(b'x')
            if command == 'PING' and self.closing and late == 'ping': self.got.extend(b'x')
        def exchange(self, heard, now):
            if self.closing and late == 'drain' and self.got == payload: self.got.extend(b'x')
            return np.zeros(sessions.BLOCK)
        def connected(self): return any(m.startswith('CONNECTED ') for m in self.messages)
        def disconnected(self): return 'DISCONNECTED' in self.messages
        def event(self, event): pass
        def close(self): self.process.poll = lambda: 0
    monkeypatch.setattr(sessions.Pipe, '__init__', FakePeer.__init__)
    monkeypatch.setattr(interop_pair, 'Xara', FakePeer)
    monkeypatch.setattr(matrix, 'load_kit', lambda label: SimpleNamespace(validate=lambda: None, validate_probe=lambda: None, PROBE='fake', selection=lambda: {}))
    case = dict(a='xaranext', b='xaranext', bw=500, caller=caller, level=0, kind='positive', builtin=True,
                left=dict(data='builtin', control='builtin', family='all', donor='builtin'),
                right=dict(data='builtin', control='builtin', family='all', donor='builtin'))
    row = matrix.run_cell(case, tmp_path)
    assert not row['ok'], row
    assert row['status'] == 'fail', row
    assert 'delivery' in row['error']

@pytest.mark.parametrize('failure', [None, 'producer', 'worker', 'disagree', 'cleanup', 'binding', 'missing', 'unresolved'])
def test_peer_free_requested_analyzers_gate_matrix(monkeypatch, tmp_path, failure):
    import interop_matrix as matrix
    import interop_receipts
    import receipt_producers
    case = dict(a='xaranext', b='xaranext', kind='positive', component='all', bw=500,
                level=0, builtin=True, left=dict(family='none'), right=dict(family='none'))
    monkeypatch.setattr(matrix, 'cases', lambda *args: iter([case]))
    def worker(argv, target, **kwargs):
        matrix.write_json(target/'result.json', dict(case, status='pass', ok=True, live_processes=0))
        return dict(returncode=0, error=None, live_processes=0)
    monkeypatch.setattr(matrix, 'run_process', worker)
    monkeypatch.setattr(receipt_producers, 'PRODUCERS', ['fixture'])
    def produce(*args, **kwargs):
        if failure == 'producer': raise RuntimeError('producer failed')
    monkeypatch.setattr(receipt_producers, 'produce', produce)
    def recover(*args, **kwargs):
        score = dict(
            error='worker failed' if failure == 'worker' else None,
            worker=dict(returncode=0, error=None, live_processes=int(failure == 'cleanup')),
            complete_key_pass=failure is None,
            tables=dict(table=dict(status='agree' if failure is None else 'disagree' if failure == 'disagree' else 'unresolved')))
        return dict(receipt=dict(binding_ok=failure != 'binding'), cells={name:score for name in (['hfmodem'] if failure == 'missing' else ['hfmodem','vara-by-ear'])})
    monkeypatch.setattr(interop_receipts, 'recover', recover)
    out = tmp_path/'matrix'
    assert matrix.main(['--out', str(out), '--analyzers']) == (0 if failure in (None, 'unresolved') else 1)
    import json
    report = json.loads((out/'result.json').read_text())
    assert report['complete_matrix_pass'] == (failure in (None, 'unresolved'))
    assert report['subset_pass'] == (failure in (None, 'unresolved'))
    assert len(report['analyzer_inventory']) == 2
    assert sum(report['analyzer_counts'].values()) == 4
    assert report['live_processes'] == (4 if failure == 'cleanup' else 0)


def test_peer_free_failed_staging_preserves_active_source(tmp_path):
    from matrix_native import prepare
    active=tmp_path/'cache'/'matrix-source'; active.mkdir(parents=True)
    (active/'evidence').write_text('active')
    source=tmp_path/'new-source'; source.mkdir()
    with pytest.raises(FileNotFoundError): prepare(source,tmp_path/'cache')
    assert (active/'evidence').read_text()=='active'


def test_peer_free_successful_staging_uses_distinct_trees(tmp_path,monkeypatch):
    import matrix_native
    source=tmp_path/'source';source.mkdir();(source/'input').write_text('first')
    monkeypatch.setattr(matrix_native,'prepare_verityrf',lambda root:None)
    first=matrix_native.prepare(source,tmp_path/'cache','verityrf')
    (source/'input').write_text('second')
    second=matrix_native.prepare(source,tmp_path/'cache','verityrf')
    assert first!=second
    assert (first/'input').read_text()=='first'
    assert (second/'input').read_text()=='second'
