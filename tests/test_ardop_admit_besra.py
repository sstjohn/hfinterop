# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bench bounds and witness failures; native source checks live separately."""
import numpy as np
import pytest

from ardop.besra_bounds import Playback, Events
from ardop_admit.besra_storage import budget
from ardop_admit.witnesses import delayed
from test_ardop_admit_integration import flow_endpoint, manifest_inputs


def test_besra_native_isolates_shadowed_imports(tmp_path, monkeypatch):
    import importlib.util
    import sys
    from ardop.besra import Besra
    from ardop_admit.besra_native import run
    root, installed = tmp_path/'source', tmp_path/'site-packages'
    modules = {}
    for name in ('hfmodem', 'hfhost', 'creance'):
        for directory, origin in ((root/'packages'/name, 'pinned'), (installed, 'installed')):
            package = directory/name
            package.mkdir(parents=True)
            (package/'__init__.py').write_text(f'origin = {origin!r}\n')
        spec = importlib.util.spec_from_file_location(name, installed/name/'__init__.py')
        modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(modules[name])
        monkeypatch.setitem(sys.modules, name, modules[name])
    monkeypatch.syspath_prepend(str(installed))
    monkeypatch.setenv('PYTHONPATH', str(installed))
    with pytest.raises(RuntimeError, match='hfmodem imported from outside.*use a fresh worker and rerun setup'):
        Besra(root)
    script = tmp_path/'probe.py'
    script.write_text('''import importlib
from pathlib import Path
import sys
assert sys.flags.isolated and sys.dont_write_bytecode
for name in ('hfmodem', 'hfhost', 'creance'):
    module = importlib.import_module(name)
    assert module.origin == 'pinned'
    assert Path(module.__file__).is_relative_to(Path(sys.argv[1])/'packages'/name)
''')
    result = run(root, script, root)
    assert result.returncode == 0, result.stdout+result.stderr
    assert all(sys.modules[name] is module and module.origin == 'installed'
               for name, module in modules.items())
    script.write_text("raise RuntimeError('diagnostic failure')\n")
    result = run(root, script)
    assert result.returncode != 0 and 'diagnostic failure' in result.stderr


def test_besra_playback_bound_before_copy(monkeypatch):
    monkeypatch.setattr('ardop.besra_bounds.PCM_BYTES', 32)
    queue = Playback()
    queue.enqueue(0, np.arange(4))
    class NoCopy:
        def __len__(self): return 1
        def __array__(self, *a, **kw): raise AssertionError('copied rejected PCM')
    with pytest.raises(ValueError, match='playback storage'):
        queue.enqueue(0, NoCopy())
    np.testing.assert_array_equal(queue.consume(0, 16), np.arange(4))
    queue.complete(16)
    queue.enqueue(16, np.ones(4))
    with pytest.raises(ValueError, match='pull exceeds'):
        queue.consume(16, 20)


def test_besra_pending_completion_bound(monkeypatch):
    monkeypatch.setattr('ardop.besra_bounds.TX_ITEMS', 2)
    queue = Playback()
    completed = []
    for i in range(2):
        queue.enqueue(0, np.ones(1), lambda: completed.append(True))
    queue.consume(0, 8)
    assert len(queue.pending) == 2 and not queue.frames
    with pytest.raises(ValueError, match='playback storage'):
        queue.enqueue(8, np.ones(1))
    queue.complete(8)
    assert completed == [True, True]
    queue.enqueue(8, np.ones(1))


def test_besra_event_bound(monkeypatch):
    from ardop.besra import Besra
    monkeypatch.setattr('ardop.besra_bounds.RESPONSE_BYTES', 30)
    events = Events()
    events.append('𝄞')
    with pytest.raises(ValueError, match='event storage'):
        events.append('"')
    station = Besra.__new__(Besra)
    station.lines = events
    assert station.events() == ['𝄞']
    assert station.lines.charge == 2 and not station.lines
    station.lines.append('x')


def test_besra_emit_preflights_gain_allocation(monkeypatch):
    from ardop.besra import Besra
    monkeypatch.setattr('ardop.besra_bounds.PCM_BYTES', 8)
    station = Besra.__new__(Besra)
    station.tx = Playback()
    class NoCopy:
        def __len__(self): return 2
        def __array__(self, *a, **kw): raise AssertionError('copied rejected PCM')
    with pytest.raises(ValueError, match='playback storage'):
        station.emit(NoCopy())


def test_besra_storage_budget():
    audit = dict(native_capacity=65536, maximum_encoded_frame=1562,
                 maximum_pcm_samples=(1562*4+256)*240, native_enforcement='native queue_data')
    result = budget(audit)
    assert result['native_capacity'] == result['host_capacity'] == 65536
    assert 'bench_capacity' not in result
    assert result['fixed_copy_bound'] == sum(t['bytes'] for t in result['terms'])
    assert all(t['bytes'] > 0 and t['enforced_by'] for t in result['terms'])
    assert result['native_storage_bound'] >= 65536
    with pytest.raises(ValueError, match='storage geometry'):
        budget(audit | dict(maximum_pcm_samples=1))


@pytest.mark.parametrize('failure', [None, 'inline', 'early', 'timestamp', 'sequence', 'reservation'])
def test_besra_fragmented_delay(flow_endpoint, failure):
    endpoint, worker = flow_endpoint
    endpoint.cell['resolved']['endpoints'][0]['source_receipt'] = dict(kit='besra')
    request = endpoint.request
    def corrupt(req, *args, **kwargs):
        reply, raw = request(req, *args, **kwargs)
        if req['op'] == 'host':
            if failure == 'inline' and req['at'] == 0: reply['flow']['admitted'] += 255
            if failure == 'timestamp' and reply['host_admissions']: reply['host_admissions'][0]['at'] = 0
            if failure == 'sequence' and reply['host_admissions']: reply['host_admissions'][0]['seq'] -= 1
            if failure == 'reservation' and req['at'] == 4: reply['flow']['host_reserved'] = 1
        if failure == 'early' and req['op'] == 'flow' and req['at'] == 4:
            reply['flow']['admitted'] += 255
        return reply, raw
    endpoint.request = corrupt
    if failure:
        with pytest.raises(ValueError, match='admission|admitted'):
            delayed(endpoint, lambda event: None, 65536)
    else:
        result = delayed(endpoint, lambda event: None, 65536)
        assert result['held']['host_reserved'] == 255
        assert result['released']['admitted'] == 256
        assert result['released_at'] == 4
        assert result['admissions'] == [dict(at=4, submitted_at=4, seq=1, kind='data', bytes=256)]


@pytest.mark.parametrize('bad', [None, 'host_capacity', 'native_capacity', 'capacity_enforced_by'])
def test_besra_manifest_records_finite_native_capacity(manifest_inputs, bad):
    from ardop_admit.manifest import assemble
    for name in ('fixtures', 'demand', 'witnesses'):
        manifest_inputs[name]['kit'] = 'besra'
    manifest_inputs['fixtures']['native_capacity'] = 65536
    manifest_inputs['storage'].update(native_capacity=65536, host_capacity=65536,
                                      capacity_enforced_by='native queue_data')
    if bad:
        manifest_inputs['storage'][bad] = '' if bad == 'capacity_enforced_by' else 65535
        with pytest.raises(ValueError, match='finite native capacity'):
            assemble(**manifest_inputs)
    else:
        feeder = assemble(**manifest_inputs)['feeder']
        assert feeder['native_capacity'] == feeder['host_capacity'] == 65536
        assert 'bench_capacity' not in feeder


@pytest.fixture
def fake_besra_runtime(tmp_path, monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace
    monkeypatch.setattr(sys, 'path', list(sys.path))
    for name in ('hfmodem', 'hfhost', 'creance'):
        path = tmp_path/'packages'/name/name/'__init__.py'
        path.parent.mkdir(parents=True)
        path.write_text('')
        module = ModuleType(name)
        module.__file__ = str(path)
        monkeypatch.setitem(sys.modules, name, module)
    class Legacy:
        def __init__(self, threaded=False):
            self._start_threaded = threaded
            self._cwid = 'FALSE'
            self._leader_ms, self._trailer_ms, self._drivelevel = 240, 20, 100
            self._session, self._demod = SimpleNamespace(), object()
        def _emit_samples(self, samples, *, label=''): pass
        def start(self, host, threaded=False): pass
    class OptionalBurst(Legacy):
        def __init__(self, threaded=False, burst=True):  # hfmodem 0.9.2 starts Burst on
            super().__init__(threaded)
            self.burst, self._burst, self.burst_peer_signal = burst, None, None
            self._session.burst = None
    module = SimpleNamespace(BesraModem=Legacy)
    monkeypatch.setitem(sys.modules, 'hfmodem.besra.arq.modem', module)
    monkeypatch.setitem(sys.modules, 'hfmodem.besra.host.server',
                        SimpleNamespace(HostServer=lambda *a, **kw: SimpleNamespace()))
    monkeypatch.setitem(sys.modules, 'hfmodem.besra.frame.frame', SimpleNamespace(FRAMES={}))
    monkeypatch.setitem(sys.modules, 'hfmodem.besra.radio',
                        SimpleNamespace(RollingDecoder=lambda *a, **kw: SimpleNamespace()))
    return tmp_path, module, Legacy, OptionalBurst


@pytest.mark.parametrize('optional', [False, True])
def test_besra_accepts_legacy_and_disabled_burst(fake_besra_runtime, optional):
    from ardop.besra import Besra
    from ardop_admit.besra import defaults
    root, module, legacy, burst = fake_besra_runtime
    module.BesraModem = burst if optional else legacy
    result = defaults(Besra(root))
    assert result['burst'] is False and result['threaded'] is False
    assert result['burst_basis'] == ('native option and hooks verified off' if optional
                                    else 'pinned constructor has no burst option')


@pytest.mark.parametrize('hook', ['burst', '_burst', 'session', 'burst_peer_signal'])
@pytest.mark.parametrize('when', ['constructor', 'start', 'defaults'])
def test_besra_rejects_each_live_burst_hook(fake_besra_runtime, hook, when):
    from ardop.besra import Besra
    from ardop_admit.besra import defaults
    root, module, _, burst = fake_besra_runtime
    def enable(modem):
        if hook == 'session': modem._session.burst = object()
        else: setattr(modem, hook, True if hook == 'burst' else object())
    class Enabled(burst):
        def __init__(self, threaded=False, burst=False):
            super().__init__(threaded, burst)
            if when == 'constructor': enable(self)
        def start(self, host, threaded=False):
            if when == 'start': enable(self)
    module.BesraModem = Enabled
    with pytest.raises(ValueError, match='burst must remain off'):
        station = Besra(root)
        assert when == 'defaults'
        enable(station.modem)
        defaults(station)


@pytest.mark.parametrize('details', [{}, dict(payload_bytes=3, attempt=1, position=0, identifies='N0CALL')])
def test_besra_observes_emit_and_passes_its_details(fake_besra_runtime, details):
    from ardop.besra import Besra
    root, module, legacy, _ = fake_besra_runtime
    class Current(legacy):  # hfmodem 0.10.0 passes these details with each frame
        def _emit_samples(self, samples, *, label='', payload_bytes=None, attempt=None, position=None,
                          identifies=None):
            self.sent = (label, payload_bytes, attempt, position, identifies)
            return 1.5
    module.BesraModem = Current
    station = Besra(root)
    assert station.modem._emit_samples(np.zeros(4, dtype='<i2'), label='ConReq500', **details) == 1.5
    assert station.modem.sent == ('ConReq500', *(details.get(k) for k in
                                  ('payload_bytes', 'attempt', 'position', 'identifies')))
    assert station.events() == ['TXFAMILY ConReq500']
