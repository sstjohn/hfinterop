# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Ideal-rig configuration at construction and TX/RX boundaries."""
import ast
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
KITS = ('ardopcf', 'ardopb', 'm0lte', 'besra', 'kestrel', 'opennms',
        'speedbird', 'xara', 'xara-streisand', 'xaranext',
        'mercury', 'freedata', 'ion', 'data2g', 'aether', 'verityrf', 'vara-by-ear', 'hf')


@pytest.mark.parametrize('kit', KITS)
def test_rig_record_is_uniform_and_independent(kit):
    import interop_kit
    assert callable(getattr(interop_kit, 'rig', None)), 'shared rig record missing'
    first = interop_kit.rig(kit)
    assert set(first) == {'settle_ms', 'tail_ms', 'recovery_ms', 'fixed'}
    assert [first[k] for k in ('settle_ms', 'tail_ms', 'recovery_ms')] == [0, 0, 0]
    assert isinstance(first['fixed'], list)
    first['fixed'].append({'name': 'mutation'})
    assert first != interop_kit.rig(kit)


@pytest.mark.parametrize(('kit', 'expected'), [
    ('aether', {'DECODE_BUDGET_S': 300, 'KEY_S': 350, 'GUARD_S': 50, 'SLACK_S': 350}),
    ('ardopcf', {'TXTAIL': 20}),
    ('data2g', {'advertised t_turn': 1000, 'implemented reply wait: t_turn + REPLY_START_S': 3500,
                'synchronous audio block pipeline': 10, '8/48 kHz FIR per direction': 4}),
    ('mercury', {'TX_HEAD_SILENCE_MS': 100, 'TX_TAIL_SILENCE_MS': 200,
                 'TAIL_TIME_US': 100, 'pattern TX wait': 10}),
    ('verityrf', {'OWN_LEAD': 50, 'OWN_GUARD': 1500}),
    ('hf', {'l1_get_current_time lead': 20, 'first call after current time': 200,
            'answer after call end': 10}),
])
def test_fixed_leads_are_recorded_without_removing_them(kit, expected):
    from interop_kit import rig
    fixed = rig(kit)['fixed']
    assert {v['name']: v['ms'] for v in fixed} == expected
    fixed[0]['ms'] = -1
    assert {v['name']: v['ms'] for v in rig(kit)['fixed']} == expected
    if kit == 'verityrf':
        assert all(v['classification'] == 'uncertain-classification' for v in fixed)


def test_kestrel_staged_clears_rig_before_first_request(monkeypatch):
    from kestrel import staged
    monkeypatch.setattr(staged, 'load_kit', lambda _: SimpleNamespace(verify_checkout=lambda: None))
    monkeypatch.setattr(staged, 'validate_kestrel_imports', lambda: None)
    class PipeOwner:
        def __init__(self):
            self.runtime = SimpleNamespace(echo_guard_samples=4800, ptt_tail_samples=96)
    def native_main(argv, owner_factory):
        owner = owner_factory()
        assert owner.runtime.echo_guard_samples == owner.runtime.ptt_tail_samples == 0
        return 0
    module = ModuleType('hfmodem.kestrel.host.staged_pipe')
    module.PipeOwner, module.main = PipeOwner, native_main
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert staged.main([]) == 0


@pytest.mark.parametrize('path', ['xara/run.py', 'interop_sessions.py'])
def test_legacy_kestrel_accepts_rx_at_exact_burst_end(path):
    tree = ast.parse((ROOT/path).read_text())
    kit = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Kestrel')
    init = next(n for n in kit.body if isinstance(n, ast.FunctionDef) and n.name == '__init__')
    transport = next(n for n in init.body if isinstance(n, ast.ClassDef) and n.name == 'Transport')
    tx = next(n for n in transport.body if isinstance(n, ast.FunctionDef) and n.name == 'tx')
    owner = SimpleNamespace(clean=True, t=SimpleNamespace(n=42, blocked_until=42))
    owner.t.emit = lambda pcm: setattr(owner.t, 'blocked_until', 42+len(pcm))
    owner.rx = SimpleNamespace(_skip_before=0, _reset_rx=lambda at: None)
    scope = dict(owner=owner, np=np, ECHO_GUARD=4800)
    exec(compile(ast.Module(body=[tx], type_ignores=[]), 'legacy-tx', 'exec'), scope)
    for count in (480, 960):
        scope['tx'](None, np.ones(count))
        assert owner.rx._skip_before == owner.t.blocked_until


def test_freedata_modulator_caches_zero_before_rf_construction(monkeypatch, tmp_path):
    from freedata.native import Native
    source = tmp_path/'source/freedata_server'
    source.mkdir(parents=True)
    (source/'config.ini.example').write_text('')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, 'sounddevice', ModuleType('sounddevice'))
    monkeypatch.setenv('FREEDATA_CONFIG', '')
    monkeypatch.setenv('FREEDATA_DATABASE', '')
    monkeypatch.syspath_prepend(str(tmp_path))
    seen = []
    cfg = {k: {} for k in ('STATION', 'MODEM', 'SOCKET_INTERFACE', 'MESSAGES', 'EXP')}
    cfg['MODEM']['tx_delay'] = 50
    def module(name, **values):
        result = ModuleType(name)
        result.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, result)
        return result
    codec = SimpleNamespace(resampler=lambda: object())
    package = module('freedata_server', constants=object(), codec2=codec)
    package.__path__ = []
    module('structlog', configure=lambda **kw: None, PrintLoggerFactory=lambda **kw: None)
    module('freedata_server.config', CONFIG=lambda *a: SimpleNamespace(config=cfg, read=lambda: None))
    module('freedata_server.state_manager', StateManager=lambda *a: object())
    module('freedata_server.event_manager', EventManager=lambda *a: object())
    def rf(ctx):
        seen.append(ctx.config_manager.config['MODEM']['tx_delay'])
        return SimpleNamespace(demodulator=SimpleNamespace(start=lambda stream: None))
    module('freedata_server.modem', RF=rf)
    module('freedata_server.frame_dispatcher', DISPATCHER=lambda ctx: SimpleNamespace(worker_receive=lambda: None))
    Native(source.parent, None, 'N0CALL', 500)
    assert seen == [0]


def test_mercury_init_passes_zero_delay_to_engine(tmp_path):
    import shutil
    cc = shutil.which('cc')
    assert cc, 'C compiler required'
    (tmp_path/'mercury_host.h').write_text('void mercury_request_shutdown(void); void mercury_shutdown(void);\n')
    (tmp_path/'mercury_engine.h').write_text('''
#include <stdbool.h>
typedef struct { bool ui_enabled,waterfall_enabled,store_enabled; int tx_delay_ms; } mercury_config;
int mercury_engine_init(mercury_config *,const char *,void *,bool,int,int);
''')
    (tmp_path/'cfg_utils.h').write_text('void cfg_set_defaults(mercury_config *);\n')
    (tmp_path/'arq.h').write_text('int arq_submit_tcp_payload(const uint8_t *,size_t); int arq_is_link_connected(void);\n')
    (tmp_path/'freedv_api.h').write_text('#define FREEDV_MODE_DATAC3 1\n')
    probe = tmp_path/'probe.c'
    probe.write_text('''
#include <stddef.h>
#include <stdint.h>
#include "mercury_engine.h"
void cfg_set_defaults(mercury_config *cfg) { cfg->tx_delay_ms=10; }
int mercury_engine_init(mercury_config *cfg,const char *p,void *v,bool b,int m,int n) { return cfg->tx_delay_ms; }
void mercury_request_shutdown(void) {} void mercury_shutdown(void) {}
int arq_submit_tcp_payload(const uint8_t *p,size_t n) { return 0; }
int arq_is_link_connected(void) { return 0; }
int hfi_init(void);
int main(void) { return hfi_init(); }
''')
    output = tmp_path/'probe'
    subprocess.run([cc, '-std=c11', '-I'+str(tmp_path), str(ROOT/'mercury/bridge.c'),
                    str(probe), '-o', str(output)], check=True, capture_output=True)
    assert subprocess.run([str(output)], timeout=10).returncode == 0


@pytest.mark.parametrize('kit', KITS)
def test_deferred_descriptor_still_records_rig(kit):
    from interop_kit import rig
    from sweep_backends import resolve
    from single_impl.contracts import KITS as singles
    protocol = singles[kit]['protocol'] if kit in singles else 'ardop1' if kit in ('ardopcf','ardopb','m0lte','besra') else 'vara'
    assert resolve(protocol, kit, 'unexposed-surface')['rig'] == rig(kit)


@pytest.mark.parametrize('name', ['bridge.rs', 'fixtures.rs', 'fixture_station.rs',
                                 'instrumentation.rs', 'stream_instrumentation.rs'])
def test_ion_fixture_and_session_rig_budgets_match(name):
    text = (ROOT/'ion'/name).read_text()
    assert 'turnaround_s: 0.0' in text or 'turnaround_s = 0.0' in text
    assert 'DEFAULT_LEAD_S' not in text and 'lead_s: 0.2' not in text


def test_ion_independent_reference_has_no_rig_prefix():
    text = (ROOT/'ion/reference.rs').read_text()
    assert 'DEFAULT_LEAD_S' not in text
    assert 'vec![0.;' not in text


@pytest.mark.parametrize('kit', ['kestrel', 'opennms', 'speedbird', 'xara',
                                 'xara-streisand', 'xaranext', 'verityrf'])
def test_ready_descriptor_records_rig(monkeypatch, kit):
    from interop_kit import rig
    import sweep_backends
    native = SimpleNamespace(validate=lambda: None, validate_probe=lambda: None,
                             selection=lambda: dict(probe_path='/probe'), RECEIPT='/receipt',
                             station_argv=lambda *args: ['/worker', *args])
    monkeypatch.setattr(sweep_backends, 'load_kit', lambda name: native)
    result = sweep_backends.resolve('vara', kit, 'adapter-default')
    assert result['status'] == 'ready'
    assert result['rig'] == rig(kit)


@pytest.mark.parametrize('kit', ['mercury', 'freedata', 'ion', 'data2g', 'aether'])
def test_qualified_descriptor_records_rig(kit):
    from importlib import import_module
    from interop_kit import rig
    base = dict(python='/python', artifact='/artifact')
    candidate = dict(artifact='/staged', artifact_sha256='0'*64, storage=dict(static_bytes=1))
    args = (base, candidate) if kit == 'mercury' else (base,)
    assert import_module(kit+'.qualification').descriptor(*args)['rig'] == rig(kit)


@pytest.mark.skipif(not os.environ.get('HFINTEROP_TEST_IDEAL_RIGS_NATIVE'),
                    reason='explicit fresh Linux ARM64 builds required')
def test_native_ideal_rig_freedata_reference_matches_staged(tmp_path):
    from ardop.sources import environment
    from freedata.probes import worker
    from single_impl.ipc import Process
    from single_impl.sources import validate
    from interop_kit import rig
    base = validate('freedata')
    assert base['rig'] == rig('freedata')
    ordinary_root = tmp_path/'ordinary'
    ordinary_root.mkdir()
    ordinary = Process([*base['launch'], 'N0CALL', '500'], ordinary_root/'adapter.log',
                       env=environment(ordinary_root), cwd=ordinary_root, timeout=90)
    staged = None
    try:
        ready, _ = ordinary.read()
        assert ready['ready']
        staged = worker(base, tmp_path/'staged', 'A', 500)
        reference, _ = ordinary.request(dict(op='vectors'))
        actual, _ = staged.request(dict(op='vectors'))
        assert actual == reference
        assert actual['pcm'] and all(row['pcm_equal'] for row in actual['pcm'])
    finally:
        cleanups = [pipe.close() for pipe in (ordinary, staged) if pipe is not None]
        assert all(row['returncode'] == 0 and not row.get('error') for row in cleanups)


@pytest.mark.skipif(not os.environ.get('HFINTEROP_TEST_IDEAL_RIGS_NATIVE'),
                    reason='explicit fresh Linux ARM64 builds required')
def test_native_ideal_rig_ion_reference_matches_staged(tmp_path):
    from interop_kit import rig
    from ion.build import validate
    from ion.probes import replay_once
    base = validate()
    assert base['rig'] == rig('ion')
    actual = replay_once(tmp_path/'staged', base, calibrated=False, size=519)
    reference = replay_once(tmp_path/'ordinary', base, calibrated=False, ordinary=True, size=519)
    for key in ('bytes', 'connected_samples', 'retired_sample', 'disconnected_samples', 'tail_end_sample'):
        assert actual[key] == reference[key]
    for name in ('tx-a', 'tx-b', 'rx-a', 'rx-b'):
        assert actual['artifacts'][name+'.f64le'] == reference['artifacts'][name+'.f64le']
