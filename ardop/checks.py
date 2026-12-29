# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import itertools
import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_peer_free_matrix_identity_and_count():
    from ardop.contracts import matrix, KITS, BANDWIDTHS
    rows = matrix()
    assert len(rows) == 80
    assert sum(r['a'] == r['b'] for r in rows) == 32
    assert {r['bandwidth_a'] for r in rows} == {200, 500, 1000, 2000}
    assert len({r['id'] for r in rows}) == 80
    for a, b in itertools.combinations_with_replacement(KITS, 2):
        pair = [r for r in rows if (r['a'], r['b']) == (a, b)]
        assert len(pair) == 8
        assert {r['caller'] for r in pair} == {'A', 'B'}
        assert all(r['calls'] == {'A': 'N0AAA', 'B': 'N0BBB'} for r in pair)
    assert len(matrix(profile='negotiation')) == 1280
    assert len(matrix(profile='max-both')) == 80
    assert len(matrix(scenarios=('bulk-a', 'bulk-b'))) == 160


@pytest.mark.parametrize('target', [('linux', 'x86_64'), ('darwin', 'arm64')])
def test_peer_free_pair_command_success_persists_cells_and_worker_evidence(tmp_path, monkeypatch, target):
    from contextlib import ExitStack
    from types import SimpleNamespace
    import platform
    import ardop.pair as pair
    from ardop.cli import main
    # Synthetic workers need synthetic admission, independent of the native
    # platforms qualified by real setup/fidelity evidence.
    capabilities = dict(kits={kit: dict(targets=['-'.join(target)])
                              for kit in ('ardopcf', 'ardopb')})
    (tmp_path/'capabilities.json').write_text(json.dumps(capabilities))
    monkeypatch.setattr(pair, 'HERE', tmp_path)
    monkeypatch.setattr(sys, 'platform', target[0])
    monkeypatch.setattr(platform, 'machine', lambda: target[1])
    class SyntheticPair:
        def __init__(self, row, records, directory):
            self.resources = ExitStack()
            self.ends = {side: SimpleNamespace(process=SimpleNamespace(p=SimpleNamespace(returncode=0)),
                evidence=lambda: dict(cleanup_status='ok', returncode=0, live_processes=0)) for side in ('A', 'B')}
            self.measurements, self.coverage, self.at, self.phase = [], [], 48000, 'complete'
        def execute(self):
            return 'complete'
    monkeypatch.setattr(pair, 'Pair', SyntheticPair)
    monkeypatch.setattr(pair, 'validate', lambda kit: dict(kit=kit))
    out = tmp_path/'pair'
    assert main(['pair', '--kits', 'ardopcf', 'ardopb', '--bandwidths', '500',
                 '--callers', 'A', '--out', str(out)]) == 0
    report = json.loads((out/'result.json').read_text())
    assert report['summary']['successful'] and report['summary']['counts']['pass'] == 1
    row = report['results'][0]
    assert row['terminal'] == 'complete' and set(row['endpoints']) == {'A', 'B'}
    assert row['receipts'] == {'A': {'kit': 'ardopcf'}, 'B': {'kit': 'ardopb'}}
    assert row['capabilities'] == {side: capabilities['kits'][kit]
                                  for side, kit in (('A', 'ardopcf'), ('B', 'ardopb'))}
    assert all(e == dict(cleanup_status='ok', returncode=0, live_processes=0)
               for e in row['endpoints'].values())
    assert json.loads((out/'cells.json').read_text()) == [row['cell']]
    assert json.loads(next(out.glob('*/result.json')).read_text()) == row


def test_peer_free_negotiation_oracle():
    from ardop.contracts import negotiate, BANDWIDTHS
    for a, b, pa, pb in itertools.product(BANDWIDTHS, BANDWIDTHS, ('MAX', 'FORCED'), ('MAX', 'FORCED')):
        allowed_a = {w for w in BANDWIDTHS if w <= a} if pa == 'MAX' else {a}
        allowed_b = {w for w in BANDWIDTHS if w <= b} if pb == 'MAX' else {b}
        common = allowed_a & allowed_b
        assert negotiate(a, pa, b, pb) == (max(common) if common else None)
    with pytest.raises(ValueError): negotiate(2300, 'MAX', 500, 'MAX')


def test_peer_free_payload_scenarios():
    from ardop.contracts import payload, scenario
    assert payload(65536, 'A', 0) != payload(65536, 'B', 0)
    assert set(payload(65536, 'A', 0)) == set(range(256))
    assert payload(1024, 'A', 1) == payload(1024, 'A', 1)
    plan = scenario('baseline-bidi')
    assert [x['size'] for x in plan['transfers']] == [1024, 1024, 257, 257]
    assert plan['idle_samples'] == 240000
    assert scenario('bulk-b')['transfers'][0]['sender'] == 'B'
    with pytest.raises(ValueError): scenario('unknown')


def test_peer_free_host_framing():
    from ardop.host import Commands, Data, encode_data
    c = Commands()
    assert c.feed(b'MYC') == []
    assert c.feed(b'ALL N0AAA\rLISTEN TRUE\rARQ') == ['MYCALL N0AAA', 'LISTEN TRUE']
    assert c.feed(b'BW 500FORCED\r') == ['ARQBW 500FORCED']
    for direction in ('to-modem', 'from-modem'):
        blob = encode_data(bytes(range(256)), direction, tag='ARQ')
        p = Data(direction)
        values = []
        for octet in blob + blob: values += p.feed(bytes([octet]))
        assert values == [(None if direction == 'to-modem' else 'ARQ', bytes(range(256)))] * 2
    with pytest.raises(ValueError): Data('from-modem').feed(b'\x00\x02ab')
    with pytest.raises(ValueError): Commands().feed(b'bad\x00line\r')
    p = Data('to-modem'); p.feed(b'\x00\x05abc')
    with pytest.raises(ValueError): p.eof()


def test_peer_free_completion_is_consumption():
    import numpy as np
    from ardop.clock import TransmitQueue
    q = TransmitQueue(); done = []
    q.enqueue(0, np.ones(121), lambda: done.append(484))
    assert done == []
    assert q.next_completion == 484
    assert len(q.consume(0, 480)) == 120
    q.complete(480); assert done == []
    assert len(q.consume(480, 4)) == 1
    q.complete(484); assert done == [484]
    with pytest.raises(ValueError): q.consume(0, 4)


def test_peer_free_result_accounting():
    from ardop.results import summarize, result
    rows = [result('x', 'pass'), result('y', 'fail', reason='delivery deadline', terminal='administrative-deadline'),
            result('z', 'harness-error', reason='IPC'), result('u', 'not-applicable', reason='surface'),
            result('n', 'not-run', reason='preflight')]
    summary = summarize(rows)
    assert summary['counts'] == {'pass': 1, 'fail': 1, 'harness-error': 1, 'not-applicable': 1, 'not-run': 1}
    assert summary['valid_protocol_observations'] == 2
    assert not summary['complete']
    assert rows[1]['failure_class'] == 'implementation'
    assert rows[2]['failure_class'] == 'harness'
    assert rows[1]['censored']
    assert not result('t', 'fail', reason='timeout', terminal='arq-timeout')['censored']
    with pytest.raises(ValueError): result('u', 'not-applicable')
    with pytest.raises(ValueError): summarize(rows + [rows[0]])


def test_peer_free_fidelity_gate(tmp_path):
    from ardop.sources import validate_evidence
    binding = {'source': 'a' * 64, 'adapter': 'b' * 64, 'artifact': 'c' * 64, 'platform': 'test'}
    with pytest.raises(RuntimeError): validate_evidence({}, binding)
    checks = {name: {'pass': True, 'artifact': 'fixture.json', 'sha256': 'd' * 64}
              for name in ('control-pcm', 'data-pcm', 'host', 'timer', 'turnaround', 'tx-completion', 'scheduling', 'isolation', 'level')}
    evidence = {'schema': 'hfinterop.ardop-fidelity/1', 'binding': binding, 'checks': checks, 'differences': []}
    # A boolean assertion without retained, hash-checked evidence is insufficient.
    with pytest.raises(RuntimeError): validate_evidence(evidence, binding, tmp_path)


def test_peer_free_conversion_continuity_and_response():
    import numpy as np
    from scipy.signal import freqz
    from ardop.audio import Convert, COEFFICIENTS, pcm16
    rng = np.random.default_rng(42)
    x = rng.normal(0, .01, 1200)
    one = Convert().up(x)
    split = Convert(); parts = np.concatenate([split.up(x[i:i+17]) for i in range(0, len(x), 17)])
    np.testing.assert_allclose(one, parts, atol=1e-16)
    one_down = Convert().down(one)
    split = Convert(); parts = np.concatenate([split.down(one[i:i+68]) for i in range(0, len(one), 68)])
    np.testing.assert_allclose(one_down, parts, atol=1e-16)
    f, h = freqz(COEFFICIENTS, worN=65536, fs=48000)
    db = 20 * np.log10(np.maximum(abs(h), 1e-20))
    assert max(abs(db[(f >= 60) & (f <= 3150)])) < .1
    assert max(db[f >= 6000]) < -60
    q, clips = pcm16(np.array([0, .5 / 32768, 1.5 / 32768, -1.5 / 32768, 2]))
    assert q.tolist() == [0, 0, 2, -2, 32767] and clips == 1
    with pytest.raises(ValueError): pcm16(np.array([float('nan')]))


def test_adapter_ardopb_native_reference_required():
    from ardop.native import ArdopB
    assert hasattr(ArdopB, 'complete') and hasattr(ArdopB, 'host')


def test_peer_free_platform_isolation_policy(tmp_path):
    from ardop.isolation import wrap, forbidden_command
    assert forbidden_command('CAPTURE /dev/test')
    assert forbidden_command('PLAYBACK anything')
    assert forbidden_command('LOGDIR /tmp/config')
    assert not forbidden_command('MYCALL N0AAA')
    assert not forbidden_command('ARQCALL N0BBB 5')
    argv=wrap(['python','worker.py'],tmp_path,platform='darwin')
    assert argv[0]=='/usr/bin/sandbox-exec'
    policy=(tmp_path/'station.sb').read_text()
    assert '(deny network*)' in policy
    assert '(subpath "/dev")' in policy


def test_peer_free_cleanup_does_not_mask_ipc_failure(tmp_path):
    from ardop.ipc import Process
    # Keep stdin open until the complete request arrives. An immediate exit
    # races the write and can legitimately produce BrokenPipeError instead.
    script='import sys; sys.stdin.buffer.readline(); raise SystemExit(2)'
    p=Process([sys.executable,'-I','-c',script],tmp_path/'log')
    try:
        with pytest.raises(EOFError, match='station process exited') as failed:
            p.request({'op':'barrier'})
        assert failed.value.cleanup_status == 'ok'
        assert failed.value.cleanup_result == dict(error=None, live_processes=0, returncode=2)
        assert p.p.returncode == 2
    finally:
        p.close()


def test_peer_free_scenario_scope_and_required_rows():
    from ardop.contracts import scenario, matrix
    assert scenario('loss-recovery')['unavailable_reason']
    assert scenario('idle-close-reconnect')['idle_periods']==[0,5,30]
    assert scenario('negative-paths')['variants'][:3]==['wrong-target','listener-disabled','incompatible-forced']
    assert scenario('mode-coverage')['transfers']
    assert {r['scenario']['name'] for r in matrix(scenarios=('loss-recovery','host-contract'))}=={'loss-recovery','host-contract'}


def test_peer_free_unavailable_cells_have_persisted_receipts(tmp_path):
    from ardop.contracts import matrix
    from ardop.pair import run_cell
    row=matrix(kits=('ardopb',),bandwidths=(200,),callers=('A',),surface='tcp-host')[0]
    r=run_cell(row,tmp_path/'row')
    assert r['status']=='not-applicable'
    assert json.loads((tmp_path/'row/result.json').read_text())['cell_id']==row['id']


def test_peer_free_frozen_frame_calibration_and_cable_budget():
    import numpy as np
    from ardop.levels import calibration, gain_for
    from ardop.contracts import LEVEL
    from ardop.pair import Cable
    x=np.array([0.,.2,-.2,.4,-.4,0.])
    r=calibration({'control':x,'48':x/2})
    assert r['policy']==LEVEL=='fixed-tx-rms-012/1'
    assert r['frames']['control']['gain']*np.sqrt(np.mean(x[x!=0]**2))==pytest.approx(.12)
    assert gain_for(r,0x49)==gain_for(r,0x48)
    with pytest.raises(ValueError):gain_for(r,0x7a)
    cable=Cable()
    assert len(cable.pending)+2*128==2400


def test_peer_free_disconnected_arq_is_monitor(tmp_path, monkeypatch):
    from ardop.pair import Endpoint
    from types import SimpleNamespace
    monkeypatch.setattr('ardop.pair.Process', lambda *a, **k: SimpleNamespace(cleanup_result=None))
    ep=Endpoint({'launch':['unused']},'A',tmp_path)
    def handle(*events):ep.handle(dict(at=480,clips=0,events=events))
    handle('DATA ARQ '+b'monitor before connect'.hex())
    assert ep.got == b'' and ep.deliveries == []
    handle('CMD CONNECTED N0BBB 500','DATA ARQ 00ff')
    handle('DATA ARQ 01','CMD DISCONNECTED','DATA ARQ '+b'monitor after disconnect'.hex())
    assert ep.got == b'\x00\xff\x01'
    assert len(ep.deliveries)==2
    assert len(ep.evidence()['monitor_output'])==2
    handle('CMD CONNECTED N0BBB 500','DATA ARQ 02')
    assert ep.got == b'\x00\xff\x01\x02'


def test_peer_free_managed_fidelity_preserves_transition_order():
    from ardop.m0lte_reference import traces_equal
    rows=[dict(at=0,message='CMD CONNECTED N0BBB 500'),dict(at=0,message='CMD DISCONNECTED')]
    assert traces_equal(rows,list(rows))
    assert not traces_equal(rows,list(reversed(rows)))
    assert not traces_equal(rows,rows[:1])


def test_adapter_ardopb_holds_timer_during_tx(tmp_path):
    import subprocess, shutil
    from ardop.sources import cache, HERE, verify_source
    from ardop.native import ArdopB
    source=cache()/'sources/ardopb'
    if not source.exists():pytest.skip('explicit ardopb setup required')
    verify_source('ardopb',source)
    cc=shutil.which('cc')
    if not cc:pytest.skip('C compiler required')
    artifact=tmp_path/'station.so'
    src=sorted((source/'core').glob('*/*.c'))
    src += [source/'shell'/f'{n}.c' for n in ('runtime','host','telemetry','build')]
    src += [HERE/'ardopb'/f'{n}.c' for n in ('bridge','no_capture')]
    subprocess.run([cc,'-O2','-std=c11','-shared','-fPIC','-I'+str(source),'-I'+str(source/'core'),*map(str,src),'-lm','-o',str(artifact)],check=True)
    station=ArdopB(artifact)
    station.host('MYCALL N0AAA',0);station.host('ARQCALL N0BBB 2',0)
    station.output(120);station.events()
    # An expired retry must not restart an unconsumed native transmission.
    station.timer(48000*4)
    assert station.events()==[]


def test_peer_free_separate_worker_stages_and_deferred_parser_admission():
    import numpy as np
    from ardop.worker import BoundaryWorker
    class Station:
        clips=0
        def __init__(self):self.trace=[];self.available=True
        def complete(self,at):self.trace.append(('complete',at))
        def rx(self,x,at):self.trace.append(('rx',at))
        def host(self,c,at):self.trace.append(('host',at,c));self.available=False
        def data(self,x,at):self.trace.append(('data',at))
        def timer(self,at):self.trace.append(('timer',at))
        def ready(self):return self.available
        def events(self):return []
        def next_event(self):return None
        def output(self,n):return np.zeros(n)
    station=Station();w=BoundaryWorker(station,'ardopcf')
    def stage(name,at,n=0):return w.request(dict(op='stage',stage=name,at=at,n=n),np.zeros(n,dtype='<f8').tobytes())[0]
    for name in ('COMPLETE','TX-COMPLETE','RX'):stage(name,0)
    for seq,cmd in enumerate(('MYCALL N0AAA','LISTEN TRUE')):
        r,_=w.request(dict(op='host',at=0,host=[dict(at=0,seq=seq,kind='command',hex=(cmd+'\r').encode().hex())]))
        assert len(r['host_admissions'])==int(seq==0)
    stage('TIMERS',0);w.request(dict(op='sync',at=0))
    w.request(dict(op='pull',n=4))
    station.available=True
    stage('COMPLETE',4);stage('TX-COMPLETE',4);stage('RX',4,4)
    r=stage('TIMERS',4)
    assert r['host_admissions']==[dict(at=4,submitted_at=0,seq=1,kind='command',command='LISTEN TRUE')]
    assert station.trace==[('complete',0),('host',0,'MYCALL N0AAA'),('timer',0),
                           ('complete',4),('rx',4),('host',4,'LISTEN TRUE'),('timer',4)]
    with pytest.raises(ValueError,match='incomplete'):w.request(dict(op='sync',at=8))


def test_peer_free_bulk_uses_one_first_offer_deadline():
    from ardop.pair import Pair, ProtocolFailure
    from ardop.contracts import matrix, RATE, payload
    from types import SimpleNamespace
    class SlowPair(Pair):
        def __init__(self):
            self.row = matrix(kits=['ardopcf'], bandwidths=[200], callers=['A'], scenarios=['bulk-a'])[0]
            self.row['scenario']['transfers'][0]['host_chunks'] = [5000]
            self.at = 0; self.expected = {'A':bytearray(), 'B':bytearray()}; self.measurements=[]
            self.ends = {k: SimpleNamespace(connected=True, ever_connected=True, remote=self.row['calls']['B' if k=='A' else 'A'],
                bandwidth=200, admissions=[], deliveries=[], got=bytearray(), frames={}, host=lambda *args: None) for k in ('A','B')}
            self.pending=[]; self.transferred=0
            self.ends['A'].offer = self.offer
        def offer(self, kind, wire, at):
            self.pending.append((self.at+1000*RATE, len(wire)-2))
            self.ends['A'].admissions.append(dict(kind='data', at=at))
        def boundary(self): pass
        def idle(self, seconds): self.at += round(seconds*RATE)
        def submit(self, label, command):
            if command == 'DISCONNECT':
                for ep in self.ends.values(): ep.connected=False
        def step(self, limit=None):
            self.at = min(self.at+RATE, limit) if limit is not None else self.at+RATE
            for due, count in list(self.pending):
                if due <= self.at:
                    data = payload(65536, 'A', 0)
                    self.ends['B'].got.extend(data[self.transferred:self.transferred+count]); self.transferred += count
                    self.ends['B'].deliveries.append(dict(at=self.at))
                    self.pending.remove((due,count))
    pair = SlowPair()
    with pytest.raises(ProtocolFailure) as error: pair.execute()
    assert error.value.terminal == 'administrative-deadline'
    assert pair.at <= (7202*RATE)
    assert 0 < len(pair.ends['B'].got) < 65536


def test_peer_free_wait_splits_at_absolute_deadline():
    from ardop.pair import Pair, ProtocolFailure
    from types import SimpleNamespace
    from ardop.contracts import BLOCK
    import numpy as np
    p = Pair.__new__(Pair); p.at=0
    outputs=[]
    p.ends={k:SimpleNamespace(next_due=8, offers=[],output=lambda n: outputs.append(n) or np.zeros(n)) for k in ('A','B')}
    p.ab=p.ba=SimpleNamespace(exchange=lambda x:x)
    p.boundary=lambda: None
    with pytest.raises(ProtocolFailure): p.wait_until(lambda:False, 12, 'deadline')
    assert p.at==12 and outputs==[8,8,4,4]


def test_peer_free_pair_requires_explicit_kits(capsys):
    from ardop.cli import main
    with pytest.raises(SystemExit) as error: main(['pair','--list'])
    assert error.value.code==2
    assert '--kits' in capsys.readouterr().err
    assert main(['pair','--kits','ardopcf','ardopb','besra','--list'])==2
    assert 'use matrix' in capsys.readouterr().err

@pytest.mark.parametrize('passed',[True,False])
def test_peer_free_fidelity_cli_reports_assessment(tmp_path,monkeypatch,capsys,passed):
    from ardop.cli import main
    from ardop import fidelity
    monkeypatch.setattr(fidelity,'main',lambda *args:dict(host=dict(pass_check=passed),timer=dict(pass_check=True)))
    assert main(['fidelity','ardopcf','--out',str(tmp_path)])==int(not passed)
    output=capsys.readouterr().out
    assert 'passed' in output if passed else 'failed' in output and 'host' in output
    assert str(tmp_path/('fidelity.json' if passed else 'assessment.json')) in output


def test_peer_free_numeric_mismatch_names_expected_detected_and_remedy(monkeypatch):
    from ardop import runtime
    monkeypatch.setattr(runtime.importlib.metadata,'version',lambda name:'0.0.fixture')
    with pytest.raises(RuntimeError) as error:runtime.identity()
    text=str(error.value)
    assert all(word in text for word in ('numpy','scipy','expected','detected','0.0.fixture','python-lock.json',sys.executable,'install'))


def test_peer_free_missing_managed_lock_never_restores(tmp_path,monkeypatch):
    from ardop import build, runtime, staging
    import platform
    monkeypatch.setattr(build,'HERE',tmp_path)
    (tmp_path/'capabilities.json').write_text(json.dumps(dict(kits=dict(m0lte=dict(targets=[f'{sys.platform}-{platform.machine()}'])))))
    monkeypatch.setattr(build,'capabilities',lambda:json.loads((tmp_path/'capabilities.json').read_text())['kits'])
    (tmp_path/'m0lte').mkdir();(tmp_path/'m0lte/Adapter.csproj.in').write_text('fixture')
    (tmp_path/'m0lte-packages.json').write_text('{}')
    dotnet=tmp_path/'dotnet';dotnet.write_text('fixture');monkeypatch.setenv('HFINTEROP_DOTNET',str(dotnet))
    monkeypatch.setattr(build,'cache',lambda:tmp_path/'cache');monkeypatch.setattr(build,'fetch',lambda kit,sources:None)
    monkeypatch.setattr(build,'stage_source',lambda kit,directory:directory)
    monkeypatch.setattr(build,'adapter_identity',lambda:{});monkeypatch.setattr(runtime,'identity',lambda:{})
    monkeypatch.setattr(staging,'m0lte',lambda source:None)
    monkeypatch.setattr(build.subprocess,'check_output',lambda *a,**kw:build.managed_target(sys.platform)[0])
    calls=[];monkeypatch.setattr(build,'run',lambda argv,**kw:calls.append(argv))
    with pytest.raises(FileNotFoundError):build.build('m0lte')
    assert not calls
@pytest.mark.parametrize('event', ['CMD CONNECTED WRONG 500', 'CMD CONNECTED N0BBB',
    'CMD CONNECTED N0BBB 5000', 'CMD CONNECTED N0BBB 500 extra', 'CMD CONNECTED'])
def test_peer_free_ardop_all_connections_require_remote_and_width(tmp_path, monkeypatch, event):
    from types import SimpleNamespace
    import ardop.pair as pair
    monkeypatch.setattr(pair, 'Process', lambda *args, **kwargs: SimpleNamespace())
    ep = pair.Endpoint({'launch': ['unused']}, 'A', tmp_path)
    ep.expected_remote='N0BBB'; ep.expected_bandwidth=500
    with pytest.raises(ValueError, match='connected'):
        ep.handle(dict(at=0, clips=0, events=[event]))
    assert not ep.connected


def test_besra_seeded_fading_receiver():
    import subprocess
    from ardop.sources import cache
    root = cache()/'sources/besra'
    if not root.exists():
        pytest.skip('explicit Besra setup required')
    # Other tests can import installed hfmodem. Keep the native source-root
    # check intact by giving this selected snapshot its own fresh interpreter.
    subprocess.run([sys.executable, '-I', '-B', '-c',
        "import runpy,sys;sys.path.insert(0,sys.argv[1]);"
        "runpy.run_path(sys.argv[2])['_besra_seeded_fading_receiver'](sys.argv[3])",
        str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve()),
        str(root)], check=True)


def _besra_seeded_fading_receiver(root):
    """Regression: integration-033's noise must never prevent RX admission."""
    import numpy as np
    from ardop.besra import Besra
    from ardop.audio import Convert, pcm16
    from interop_channel import Channel, ChannelSpec
    caller = Besra(root)
    caller.host('MYCALL N0CALL', 0)
    caller.host('ARQBW 500FORCED', 0)
    caller.output(12000)
    caller.host('ARQCALL N1CALL 5', 48000)
    # The original run's calibrated control gain and command time, with the
    # same streaming FIR, channel key, fading/noise and receiver conversion.
    native = np.zeros(12000 * 10)
    tx = caller.output(12000 * 3) * 0.22420745085474292
    native[12000:12000 + len(tx)] = tx
    channel = Channel(ChannelSpec(model='watterson-good/1',
        root_seed_hex='00000000000000000000000020261203',
        realization_group='integration-033/1/watterson-good/1',
        receive_gain=.25, headroom_profile='fixed-rx-quarter/1',
        signal_band_hz=(1250., 1750.)))
    station = Besra(root)
    for command in ('MYCALL N1CALL', 'LISTEN TRUE', 'ARQBW 500FORCED'):
        station.host(command, 0)
    calls = []
    decode = station.modem._demod.decode
    def observed(samples, **kwargs):
        calls.append(len(samples))
        return decode(samples, **kwargs)
    station.modem._demod.decode = observed
    up, down = Convert(), Convert()
    events = []
    for i in range(0, len(native), 120):
        heard = down.down(channel.process(up.up(native[i:i+120])))
        # This noise never supplies the old gate's 100 ms quiet boundary.
        assert np.any(np.abs(pcm16(heard)[0].astype(np.int32)) > 2)
        station.output(120)
        station.complete((i+120)*4)
        station.rx(heard, (i+120)*4)
        events.extend(station.events())
        if i == 2880:
            assert calls, 'decoder starved on the first admitted 250 ms interval'
    assert len(calls) == 40
    assert max(calls) <= 12000 * 6.5 + 4800
    assert events.count('CMD TARGET N1CALL') == 1
    assert events.count('TXFAMILY ConAck500') == 1
    assert station.clips == 0


def test_peer_free_burst_matrix_counts_and_widths():
    from ardop.contracts import BURST_KITS, KITS, burst_matrix
    assert not set(BURST_KITS) & set(KITS)
    rows = burst_matrix()
    pairs = set(itertools.combinations_with_replacement(BURST_KITS, 2))
    assert len(rows) == len({r['id'] for r in rows}) == 16 * len(pairs)
    assert {(r['a'], r['b']) for r in rows} == pairs
    assert {(r['call'], r['caller'], r['expected_burst']) for r in rows} == set(itertools.product(
        ('ARQCALL', 'BURSTCALL'), ('A', 'B'), (500, 1000, 2000, 2400)))
    assert all(r['expected_bandwidth'] == min(r['expected_burst'], 2000) for r in rows)
    assert all(r['seeds']['A'] != r['seeds']['B'] for r in rows)
    mixed = burst_matrix(calls=('ARQCALL',), profile='negotiation')
    assert len(mixed) == 32 * len(pairs) and all(r['expected_burst'] == min(r['bandwidth_a'], r['bandwidth_b']) for r in mixed)
    for bad in (dict(profile='negotiation'), dict(widths=(200,)), dict(kits=('besra',)), dict(scenarios=('forced-4psk',)), dict(calls=('CQ',))):
        with pytest.raises(ValueError): burst_matrix(**bad)


def test_peer_free_burst_station_preparation():
    from ardop.burst import station_commands, unavailable
    commands = station_commands('ardop2-tnc', 'N0AAA', 2400)
    assert commands[0] == 'INITIALIZE' and 'ARQBW 2400MAX' in commands
    assert 'ARQBW 500FORCED' in station_commands('ardop2-tnc', 'N0BBB', 500, off='forced')
    kits = dict(wide=dict(burst_widths=[500, 2400]), narrow=dict(burst_widths=[500, 1000]))
    row = dict(a='wide', b='narrow', bandwidth_a=2400, bandwidth_b=2400)
    assert unavailable(row, kits) == 'narrow has no 2400 Hz Burst width'
    assert unavailable(dict(row, bandwidth_a=500, bandwidth_b=500), kits) is None


def burst_pair(reports, got=(b'', b'')):
    from types import SimpleNamespace
    from ardop.burst import BurstPair
    pair = BurstPair.__new__(BurstPair)
    pair.at, pair.marks, pair.measurements, pair.row = 0, dict(A=0, B=0), [], dict(expected_burst=2400)
    pair.ends = {label: SimpleNamespace(burst=[dict(at=0, report=r) for r in lines], got=data, connected=False)
                 for label, lines, data in zip('AB', reports, got)}
    pair.submit = lambda *_: None; pair.wait = lambda *_: None; pair.idle = lambda *_: None
    return pair


def test_peer_free_burst_close_must_account_for_every_byte():
    from ardop.burst import streams
    from ardop.pair import ProtocolFailure
    opened = ['BW 2400', 'STATUS BURST-STREAM CONNECTED S1']
    report = lambda *lines: [*opened, *lines]
    assert streams([dict(report=r) for r in report('STATUS BURST-STREAM CLOSED ACK=3 RX=2')]) == [
        dict(id='S1', width=2400, width_at=None, closed=dict(confirmed=3, received=2, note=None))]
    good = report('STATUS BURST-STREAM CLOSED ACK=3 RX=2'), report('STATUS BURST-STREAM CLOSED ACK=2 RX=3')
    burst_pair(good, (b'12', b'123')).close('A', dict(close=1))
    for bad in ((good[0], opened), (good[0], report('STATUS BURST-STREAM CLOSED ACK=1 RX=3')),
                (good[0], report('STATUS BURST-STREAM CLOSED ACK=2 RX=3 UNCONFIRMED'))):
        with pytest.raises(ProtocolFailure) as failure: burst_pair(bad, (b'12', b'123')).close('A', dict(close=1))
        assert failure.value.terminal == 'burst-close'


def test_peer_free_burst_width_must_be_reported_and_match():
    from ardop.burst import streams
    from ardop.pair import ProtocolFailure
    connected = 'STATUS BURST-STREAM CONNECTED S1'
    pair = burst_pair(([], []))
    latest = lambda *lines: streams([dict(report=r) for r in lines])[-1]
    pair.check_width(dict(A=latest('BW 2400', connected), B=latest(connected, 'BW 2400')))
    for bad in (latest(connected), latest('BW 2400', connected, 'BW 500'), latest('BW 2000', connected)):
        with pytest.raises(ProtocolFailure) as failure: pair.check_width(dict(A=latest('BW 2400', connected), B=bad))
        assert failure.value.terminal == 'burst-not-agreed'


def test_peer_free_burst_width_reported_before_the_call_is_not_agreed():
    from ardop.burst import streams
    from ardop.pair import ProtocolFailure
    connected = 'STATUS BURST-STREAM CONNECTED S1'
    found = streams([dict(at=5, report='BW 2400'), dict(at=9, report=connected), dict(at=12, report='BW 2400')])
    assert found[0]['width_at'] == 12
    def opened(width_at):
        lines = ([dict(at=width_at, report='BW 2400'), dict(at=200, report=connected)],) * 2
        pair = burst_pair(([], []))
        for end, reports in zip(pair.ends.values(), lines): end.burst = reports
        pair.at, pair.row = 100, dict(pair.row, caller='A', call='ARQCALL', calls=dict(A='N0AAA', B='N0BBB'))
        pair.sessions = 0; pair.step = lambda: None
        pair.open(dict(connect=1))
        return pair.measurements[-1]['kind']
    assert opened(150) == 'burst-agreement'
    with pytest.raises(ProtocolFailure, match='A, B: Burst width reported before the call') as failure: opened(50)
    assert failure.value.terminal == 'burst-not-agreed'


def test_peer_free_burst_width_is_reported_for_every_stream():
    from ardop.burst import streams
    first = ['BW 2400', 'STATUS BURST-STREAM CONNECTED S1', 'STATUS BURST-STREAM CLOSED ACK=0 RX=0']
    found = streams([dict(report=r) for r in [*first, 'STATUS BURST-STREAM CONNECTED S2']])
    assert [s['width'] for s in found] == [2400, None]


def program_selection(files, archive=None, kit='ardop2-tnc'):
    import hashlib
    return dict(kit=kit, program='ardop2-tnc', version='test', license='', url='https://example.invalid/', platform='test', archive=archive,
                files={name: dict(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data)) for name, data in files.items()})


def test_peer_free_ardop2_program_is_taken_by_hash_from_any_container(tmp_path):
    import tarfile, zipfile
    from ardop import retrieve
    files = {'bin/ardop2-tnc': b'program', 'lib/libx.so': b'library!'}; selected = program_selection(files)
    folder = tmp_path/'copy'/'nested'; folder.mkdir(parents=True)
    (folder/'renamed').write_bytes(b'program'); (folder/'libx.so').write_bytes(b'library!'); (folder/'README').write_bytes(b'other')
    with tarfile.open(tmp_path/'a.tar.gz', 'w:gz') as archive: archive.add(folder, 'x')
    with zipfile.ZipFile(tmp_path/'a.zip', 'w') as archive:
        for path in folder.iterdir(): archive.write(path, path.name)
    for i, sources in enumerate(([tmp_path/'copy'], [tmp_path/'a.tar.gz'], [tmp_path/'a.zip'], [folder/'renamed', folder/'libx.so'])):
        dest = tmp_path/f'dest{i}'; dest.mkdir()
        retrieve.take(sources, selected, dest)
        assert set(retrieve.verify(dest, selected)) == set(files)
    dest = tmp_path/'partial'; dest.mkdir()
    with pytest.raises(RuntimeError, match='holds no copy of lib/libx.so'): retrieve.take([folder/'renamed'], selected, dest)
    (tmp_path/'dest0'/'extra').write_bytes(b'x')
    with pytest.raises(RuntimeError, match='differ from the pinned'): retrieve.verify(tmp_path/'dest0', selected)


def test_peer_free_ardop2_download_stops_when_the_site_refuses(tmp_path, monkeypatch):
    import email.message, hashlib, io, urllib.error
    from ardop import retrieve
    selected = program_selection({}, dict(name='ardop2 file.tar.gz', sha256=hashlib.sha256(b'archive').hexdigest(), bytes=7)); asked = []
    def answer(body=b'', kind='application/gzip', refuse=None, headers=()):
        message = email.message.Message(); message['Content-Type'] = kind
        for key, value in headers: message[key] = value
        class Response(io.BytesIO): headers = message
        def urlopen(request, timeout):
            asked.append(request)
            if refuse: raise urllib.error.HTTPError(request.full_url, refuse, 'no', message, None)
            return Response(body)
        monkeypatch.setattr(retrieve.urllib.request, 'urlopen', urlopen)
    answer(b'archive'); assert retrieve.download(selected, tmp_path).read_bytes() == b'archive'
    answer(refuse=403, headers=[('cf-mitigated', 'challenge')])
    with pytest.raises(RuntimeError, match='refused the download with a browser check.*\n.*--from FILE'): retrieve.download(selected, tmp_path)
    answer(b'<html>', 'text/html; charset=utf-8')
    with pytest.raises(RuntimeError, match='web page instead of the file'): retrieve.download(selected, tmp_path)
    answer(b'changed')
    with pytest.raises(RuntimeError, match='published file has changed'): retrieve.download(selected, tmp_path)
    answer(b'archive' * 1000)
    with pytest.raises(RuntimeError, match='larger than the pinned 7 bytes'): retrieve.download(selected, tmp_path)
    assert len(asked) == 5 and all(r.full_url == 'https://example.invalid/ardop2%20file.tar.gz' for r in asked)
    assert all(r.headers == {'User-agent': 'hfinterop'} for r in asked)


def test_peer_free_every_ardop2_platform_of_every_release_can_be_fetched():
    from ardop import retrieve
    from ardop.contracts import ARDOP2_KITS, BURST_KITS, PREPARED, capabilities
    assert ARDOP2_KITS == ('ardop2-tnc', 'ardop2-tnc-alpha2') and set(ARDOP2_KITS) <= set(BURST_KITS) & set(PREPARED)
    versions = {kit: retrieve.pins()['kits'][kit]['version'] for kit in ARDOP2_KITS}
    assert versions == {'ardop2-tnc': '2.0.0-field-test.623', 'ardop2-tnc-alpha2': '2.0.0-alpha.2'}
    archives = set()
    own = json.loads((retrieve.HERE / 'capabilities.json').read_text())['kits']
    for kit in ARDOP2_KITS:
        assert own[kit] == capabilities()[kit] and own[kit]['protocol'] == 'ARDOP Burst'
        assert set(capabilities()[kit]['targets']) <= set(retrieve.pins()['kits'][kit]['platforms'])
        for name in retrieve.pins()['kits'][kit]['platforms']:
            selected = retrieve.pin(kit, name)
            assert selected['kit'] == kit and selected['version'] in selected['archive']['name']
            assert selected['url'] == 'https://downloads.winlink.org/User%20Programs/ARDOP/'
            assert 'bin/ardop2-tnc' in selected['files'] and len(selected['files']) == 2
            assert all(len(f['sha256']) == 64 and f['bytes'] > 0 for f in [selected['archive'], *selected['files'].values()])
            archives.add(selected['archive']['sha256'])
    assert len(archives) == 4
    assert retrieve.pin('ardop2-tnc-alpha2', 'linux-x86_64')['archive'] == dict(
        name='ardop2-hf-2.0.0-alpha.2-Linux-x86_64.tar.gz', sha256='58797242be330003bf8d66a1324d40d42444960cad983c2cd4a119f68ff3f0b7', bytes=1853844)
    with pytest.raises(RuntimeError, match='ardop2-tnc-alpha2: no build is registered for elsewhere'): retrieve.pin('ardop2-tnc-alpha2', 'elsewhere')


def test_peer_free_two_ardop2_releases_prepare_side_by_side(tmp_path, monkeypatch):
    from ardop import retrieve
    builds = {'ardop2-tnc': b'program 623', 'ardop2-tnc-alpha2': b'program alpha 2'}
    monkeypatch.setattr(retrieve, 'pin', lambda kit: program_selection({'bin/ardop2-tnc': builds[kit]}, kit=kit))
    copies = {}
    for kit, data in builds.items():
        (tmp_path/kit).mkdir(); (tmp_path/kit/'ardop2-tnc').write_bytes(data)
        copies[kit] = retrieve.fetch(tmp_path/'cache', kit, [tmp_path/kit])
    assert {kit: path.relative_to(tmp_path/'cache').as_posix() for kit, path in copies.items()} == {
        'ardop2-tnc': 'sources/ardop2-tnc', 'ardop2-tnc-alpha2': 'sources/ardop2-tnc-alpha2'}
    for kit, data in builds.items():
        assert retrieve.fetch(tmp_path/'cache', kit) == copies[kit] and (copies[kit]/'bin/ardop2-tnc').read_bytes() == data
    with pytest.raises(RuntimeError, match='ardop2-tnc-alpha2: .* holds no copy of bin/ardop2-tnc'):
        retrieve.fetch(tmp_path/'other', 'ardop2-tnc-alpha2', [tmp_path/'ardop2-tnc'])


def test_peer_free_ardop2_fetch_downloads_once_and_reuses_the_cache(tmp_path, monkeypatch):
    import hashlib, io, tarfile
    from ardop import retrieve
    files = {'bin/ardop2-tnc': b'program', 'lib/libx.so.1': b'library!'}; blob = io.BytesIO()
    with tarfile.open(fileobj=blob, mode='w:gz') as archive:
        for name, data in {'top/bin/ardop2-tnc': b'program', 'top/lib/libx.so.1.0.0': b'library!'}.items():
            member = tarfile.TarInfo(name); member.size = len(data); archive.addfile(member, io.BytesIO(data))
        link = tarfile.TarInfo('top/lib/libx.so.1'); link.type = tarfile.SYMTYPE; link.linkname = 'libx.so.1.0.0'; archive.addfile(link)
    selected = program_selection(files, dict(name='a.tar.gz', sha256=hashlib.sha256(blob.getvalue()).hexdigest(), bytes=len(blob.getvalue())))
    asked = []
    class Response(io.BytesIO):
        class headers:
            get_content_type = staticmethod(lambda: 'application/x-gzip')
    monkeypatch.setattr(retrieve, 'pin', lambda kit: selected)
    monkeypatch.setattr(retrieve.urllib.request, 'urlopen', lambda request, timeout: asked.append(request) or Response(blob.getvalue()))
    first = retrieve.fetch(tmp_path, 'ardop2-tnc')
    assert {p.relative_to(first).as_posix(): p.read_bytes() for p in first.rglob('*') if p.is_file()} == files
    assert retrieve.fetch(tmp_path, 'ardop2-tnc') == first and len(asked) == 1



def test_peer_free_ardop2_pin_change_replaces_the_cached_copy(tmp_path, monkeypatch):
    import hashlib, io
    from ardop import retrieve
    def folder(name, data):
        (tmp_path/name).mkdir(); (tmp_path/name/'ardop2-tnc').write_bytes(data); return tmp_path/name
    monkeypatch.setattr(retrieve, 'pin', lambda kit: program_selection({'bin/ardop2-tnc': b'old program'}))
    stale = retrieve.fetch(tmp_path, 'ardop2-tnc', [folder('old', b'old program')])
    new = b'new program!'
    second = program_selection({'bin/ardop2-tnc': new}, dict(name='ardop2-tnc', sha256=hashlib.sha256(new).hexdigest(), bytes=len(new)))
    monkeypatch.setattr(retrieve, 'pin', lambda kit: second)
    with pytest.raises(RuntimeError, match='holds no copy of bin/ardop2-tnc with the pinned'):
        retrieve.fetch(tmp_path, 'ardop2-tnc', [folder('wrong', b'not the program')])
    assert (stale/'bin/ardop2-tnc').read_bytes() == b'old program'
    class Response(io.BytesIO):
        class headers:
            get_content_type = staticmethod(lambda: 'application/octet-stream')
    monkeypatch.setattr(retrieve.urllib.request, 'urlopen', lambda request, timeout: Response(new))
    assert retrieve.fetch(tmp_path, 'ardop2-tnc') == stale and (stale/'bin/ardop2-tnc').read_bytes() == new
    assert [p.name for p in stale.parent.iterdir()] == [stale.name]


def test_peer_free_ardop2_record_names_files_as_setup_lays_them_out(tmp_path):
    import hashlib, io, tarfile
    from ardop import retrieve
    path = tmp_path/'build.tar.gz'
    with tarfile.open(path, 'w:gz') as archive:
        for name, data in {'top/bin/ardop2-tnc': b'program', 'top/lib/libardop2_x.so.1.0.0': b'library!', 'top/README': b'r'}.items():
            member = tarfile.TarInfo(name); member.size = len(data); archive.addfile(member, io.BytesIO(data))
        link = tarfile.TarInfo('top/lib/libardop2_x.so.1'); link.type = tarfile.SYMTYPE; link.linkname = 'libardop2_x.so.1.0.0'; archive.addfile(link)
    found = retrieve.record(path)
    assert found['archive'] == dict(name='build.tar.gz', sha256=hashlib.sha256(path.read_bytes()).hexdigest(), bytes=path.stat().st_size)
    assert found['files'] == {'bin/ardop2-tnc': dict(sha256=hashlib.sha256(b'program').hexdigest(), bytes=7),
                              'lib/libardop2_x.so.1': dict(sha256=hashlib.sha256(b'library!').hexdigest(), bytes=8)}


def test_peer_free_ardop2_station_edges_and_level():
    import numpy as np
    from ardop.audio import Delay
    from ardop.levels import peak_calibration
    edge = Delay(); wave = np.arange(1., 1001.)
    out = np.concatenate([edge.up(wave[i:i + 37]) for i in range(0, 1000, 37)])
    shift = int(np.flatnonzero(out)[0])
    assert shift == 128 and np.array_equal(out[shift:], wave[:1000 - shift])
    level = peak_calibration({'a': 9011, 'b': 5000}, {'a': 'x', 'b': 'y'})
    assert level['gain'] * 9011 / 32768 == pytest.approx(.19)
    with pytest.raises(ValueError): peak_calibration({}, {})


def test_peer_free_burst_switches_follow_the_capability_table(monkeypatch):
    from ardop import burst
    kits = dict(plain=dict(), switched=dict(burst_switch='SWITCH', burst_off=['host', 'start']))
    monkeypatch.setattr(burst, 'capabilities', lambda: kits)
    assert burst.switches('plain') == ('forced',) and burst.switches('switched') == ('forced', 'host', 'start')
    on, host, start = (burst.station_commands('switched', 'N0AAA', 1000, off=off) for off in (None, 'host', 'start'))
    assert 'SWITCH TRUE' in on and 'SWITCH FALSE' in host and not any('SWITCH' in c for c in start)
    assert 'ARQBW 1000FORCED' in burst.station_commands('switched', 'N0AAA', 1000, off='forced')
    assert on[-1] == 'LISTEN TRUE' and not any('SWITCH' in c for c in burst.station_commands('plain', 'N0AAA', 1000))


def test_peer_free_kits_beside_the_package_join_the_tables(tmp_path, monkeypatch):
    from ardop import contracts
    (tmp_path/'ardop').mkdir(); (tmp_path/'other').mkdir()
    (tmp_path/'ardop'/'capabilities.json').write_text(json.dumps(dict(kits=dict(closed=dict(protocol='ARDOP Burst')))))
    (tmp_path/'other'/'ardop-kit.json').write_text(json.dumps(dict(pin=dict(commit=None), capabilities=dict(protocol='ARDOP Burst'))))
    (tmp_path/'other'/'station.py').write_text('NAME = "other"\n')
    monkeypatch.setattr(contracts, 'HERE', tmp_path/'ardop')
    assert set(contracts.local_kits()) == {'other'}
    assert set(contracts.capabilities(tmp_path/'ardop'/'capabilities.json')) == {'closed', 'other'}
    assert contracts.local_module('other', 'station').NAME == 'other'


def test_peer_free_unpinned_kit_takes_the_selected_commit(tmp_path, monkeypatch):
    import shutil
    import subprocess
    import interop_kit
    from ardop import sources
    tree = tmp_path/'hfmodem'
    git = lambda *a: subprocess.run(['git', '-C', str(tree), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *a],
                                    check=True, capture_output=True, text=True).stdout.strip()
    for name in ('hfmodem/hfmodem', 'hfmodem/hfmodem/tests', 'hfhost/hfhost', 'creance/creance'):
        (tree/'packages'/name).mkdir(parents=True, exist_ok=True); (tree/'packages'/name/'__init__.py').write_text(name)
    git('init', '-q'); git('add', '.'); git('commit', '-qm', 'one'); commit = git('rev-parse', 'HEAD')
    monkeypatch.setenv('HFINTEROP_ARDOP_CACHE', str(tmp_path/'cache'))
    monkeypatch.setattr(interop_kit, 'ROOT', tree)
    monkeypatch.setattr(sources, 'ROOT', tree)
    monkeypatch.setattr(sources, 'local_kits', lambda: dict(dev=dict(pin=dict(commit=None, url='x'))))
    monkeypatch.delenv('HFMODEM_COMMIT', raising=False)
    with pytest.raises(RuntimeError, match='no release is pinned'): sources.pin('dev')
    monkeypatch.setenv('HFMODEM_COMMIT', commit)
    assert sources.pin('dev')['inventory_sha256'] is None
    root = sources.fetch('dev')
    assert (root/'packages/hfhost/hfhost/__init__.py').is_file() and not (root/'packages/hfmodem/hfmodem/tests').exists()
    selected = sources.pin('dev')
    assert selected['commit'] == commit and selected['file_count'] == 3
    assert sources.fetch('dev') == root
    shutil.rmtree(root)
    assert sources.fetch('dev') == root and sources.pin('dev')['file_count'] == 3
    (tree/'packages/hfhost/hfhost/__init__.py').write_text('changed')
    with pytest.raises(RuntimeError, match='dirty'): sources.pin('dev')
    git('commit', '-qam', 'two')
    monkeypatch.setenv('HFMODEM_COMMIT', git('rev-parse', 'HEAD'))
    assert sources.pin('dev')['inventory_sha256'] is None
    with pytest.raises(RuntimeError, match='run hfinterop --kit ardop setup dev'): sources.verify_source('dev', root)



def source_archive(tmp_path, commit=None):
    import io, tarfile
    path = tmp_path/'source.tar.gz'
    with tarfile.open(path, 'w:gz', format=tarfile.PAX_FORMAT, pax_headers={'comment': commit} if commit else {}) as tar:
        for name, text in (('hfmodem/packages/hfmodem/hfmodem/__init__.py', b'one'), ('hfmodem/README.md', b'two')):
            info = tarfile.TarInfo(name); info.size = len(text); tar.addfile(info, io.BytesIO(text))
    return path


def test_peer_free_tag_pin_refuses_until_published_then_records_what_it_resolved(tmp_path, monkeypatch):
    import shutil
    import urllib.error
    from ardop import sources
    from interop_kit import sha256
    commit = 'a'*40
    archive = source_archive(tmp_path, commit)
    tag = dict(url='https://github.com/sstjohn/hfmodem', tag='v9.9.9', commit=None, archive_url=archive.as_uri(),
               archive_sha256=None, inventory_sha256=None, file_count=None)
    monkeypatch.setenv('HFINTEROP_ARDOP_CACHE', str(tmp_path/'cache'))
    monkeypatch.delenv('HFMODEM_COMMIT', raising=False)
    monkeypatch.setattr(sources, 'pins', lambda: dict(dev=tag))
    real = sources.urllib.request.urlopen
    def missing(url, timeout): raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
    monkeypatch.setattr(sources.urllib.request, 'urlopen', missing)
    with pytest.raises(RuntimeError, match='hfmodem v9.9.9 is not published yet'): sources.fetch('dev')
    assert sources.pin('dev') == tag
    monkeypatch.setattr(sources.urllib.request, 'urlopen', real)
    root = sources.fetch('dev')
    selected = sources.pin('dev')
    assert selected['commit'] == commit and selected['archive_sha256'] == sha256(archive) and selected['file_count'] == 2
    assert selected['inventory_sha256'] == sources.digest(sources.inventory(root))
    assert sources.fetch('dev') == root
    shutil.rmtree(root)
    assert sources.fetch('dev') == root and sources.pin('dev') == selected
    (root/'README.md').write_text('changed')
    with pytest.raises(RuntimeError, match='source inventory differs'): sources.fetch('dev')


def test_peer_free_tag_archive_must_name_its_commit(tmp_path, monkeypatch):
    from ardop import sources
    monkeypatch.setenv('HFINTEROP_ARDOP_CACHE', str(tmp_path/'cache'))
    monkeypatch.delenv('HFMODEM_COMMIT', raising=False)
    monkeypatch.setattr(sources, 'pins', lambda: dict(dev=dict(url='x', tag='v1', commit=None, archive_url=source_archive(tmp_path).as_uri(),
                                                               archive_sha256=None, inventory_sha256=None, file_count=None)))
    with pytest.raises(RuntimeError, match='archive names no commit'): sources.fetch('dev')


def test_peer_free_filled_pin_is_verified_exactly(tmp_path, monkeypatch):
    import shutil
    from ardop import sources
    from interop_kit import sha256
    archive = source_archive(tmp_path, 'b'*40)
    root = sources.unpack(archive, tmp_path)
    filled = dict(url='x', tag='v1', commit='b'*40, archive_url=archive.as_uri(), archive_sha256=sha256(archive),
                  inventory_sha256=sources.digest(sources.inventory(root)), file_count=2)
    monkeypatch.setenv('HFINTEROP_ARDOP_CACHE', str(tmp_path/'cache'))
    monkeypatch.setattr(sources, 'pins', lambda: dict(dev=filled))
    monkeypatch.setenv('HFMODEM_COMMIT', 'c'*40)
    assert sources.pin('dev') == filled
    sources.fetch('dev')
    for key, value in (('archive_sha256', '0'*64), ('inventory_sha256', '0'*64)):
        shutil.rmtree(tmp_path/'cache')
        monkeypatch.setattr(sources, 'pins', lambda: dict(dev=filled | {key: value}))
        with pytest.raises(RuntimeError, match='expected SHA-256' if key == 'archive_sha256' else 'source inventory differs'):
            sources.fetch('dev')


def scenario_plan(**case):
    return dict(schema='hfinterop.ardop-burst-scenarios/2', seed_hex='0'*31+'1', channel=dict(snr_db=20),
                kits=['ardop2-tnc', 'ardop2-tnc-alpha2'], case=[dict(name='one', kind='burst', **case)])


def test_peer_free_scenario_plans_run_each_case_for_each_pair_both_ways():
    from ardop.scenarios import sessions
    rows = sessions(scenario_plan(width=1000, channel=dict(snr_db=12)))
    assert [(r['a'], r['b'], r['caller']) for r in rows] == [(a, b, c) for a, b in (
        ('ardop2-tnc', 'ardop2-tnc'), ('ardop2-tnc-alpha2', 'ardop2-tnc-alpha2'), ('ardop2-tnc', 'ardop2-tnc-alpha2'),
        ('ardop2-tnc-alpha2', 'ardop2-tnc')) for c in 'AB']
    assert len({r['id'] for r in rows}) == 8 and rows[0]['seeds'] == rows[2]['seeds'] == rows[4]['seeds'] == rows[6]['seeds']
    assert rows[0]['channel'] == dict(snr_db=12) and rows[0]['root_seed_hex'] == '0'*31+'1'
    assert rows[0]['seeds'] != rows[1]['seeds'] and rows[0]['seeds']['A'] != rows[0]['seeds']['B']
    assert rows[0]['expected_burst'] == 1000 and rows[0]['protocol'] == 'ardop-burst'
    classic = sessions(dict(scenario_plan(), case=[dict(name='c', kind='classic', peers=['ardopcf'], off=['forced', ''], suffix=['/P', ''])]))
    assert [(r['a'], r['b']) for r in classic[::2]] == [('ardop2-tnc', 'ardopcf'), ('ardop2-tnc-alpha2', 'ardopcf')]
    assert classic[0]['calls'] == dict(A='N0AAA/P', B='N0BBB') and classic[0]['protocol'] == 'ardop1'
    assert classic[0]['off'] == dict(A='forced', B='') and classic[0]['expected_bandwidth'] == 2000
    assert sessions(dict(scenario_plan(), case=[dict(name='r', kind='recall', channel=dict(snr_db=179))]))
    switched = sessions(dict(scenario_plan(), kits=['ardop2-tnc', 'besra-burst'], case=[dict(name='h', kind='classic', off=['', 'host'])]))
    assert {(r['a'], r['b']) for r in switched} == {('besra-burst', 'besra-burst'), ('ardop2-tnc', 'besra-burst')}
    assert sessions(dict(scenario_plan(), case=[dict(name='h', kind='classic', off=['', 'host'])])) == []
    for bad in (dict(scenario_plan(), schema='other'), scenario_plan(off=['forced', '']),
                dict(scenario_plan(), case=[dict(name='x', kind='classic', off=['', 'hots'])]),
                dict(scenario_plan(), case=[dict(name='x', kind='burst', peers=['ardopcf'])]),
                dict(scenario_plan(), case=[dict(name='x', kind='classic', call='BURSTCALL')]),
                dict(scenario_plan(), kits=['ardop2-tnc']), dict(scenario_plan(), kits=['ardop2-tnc', 'ardop2-tnc']),
                dict(scenario_plan(), kits=['ardop2-tnc', 'ardopcf']),
                dict(scenario_plan(), case=[dict(name='x', kind='early-close', command='CLOSE')]),
                dict(scenario_plan(), case=[dict(name='x', kind='recall', channel=dict(noise_enabled=False))]),
                dict(scenario_plan(), case=[dict(name='x', kind='recall', channel=dict(snr_db=180))]),
                dict(scenario_plan(), channel=dict(model='identity/1'), case=[dict(name='x', kind='recall')]),
                dict(scenario_plan(), case=[dict(name='x', kind='other')])):
        with pytest.raises(ValueError): sessions(bad)


def test_peer_free_scenario_predicates():
    from ardop.scenarios import connect_to_data, findings, heard_identity, id_keyings, longest_unidentified, summary
    events = [dict(at=10, message='TXFAMILY IDFrame'), dict(at=20, message='TXFAMILY 4PSK.500.100.E'),
              dict(at=30, message='DATA IDF ' + b' N0BBB/P:[NO-GS] '.hex()), dict(at=40, message='CMD FAULT BURST DIGEST MISMATCH')]
    assert id_keyings(events) == [10]
    assert heard_identity(events, 'N0BBB/P') and not heard_identity(events, 'N0BBB') and not heard_identity(events, 'N0AAA')
    assert findings(events) == [dict(at=40, line='CMD FAULT BURST DIGEST MISMATCH')]
    assert longest_unidentified([], 0, 100) == 100 and longest_unidentified([30, 60, 500], 0, 100) == 40
    assert connect_to_data([dict(kind='connect', end=48000), dict(kind='delivery', first_byte_delivered=96000)]) == 1
    assert connect_to_data([dict(kind='connect', end=0)]) is None
    row = dict(case=dict(name='one', kind='burst'), a='x', b='y', caller='B', root_seed_hex='0'*32, seeds=dict(A=1, B=2))
    passed = dict(status='pass', notes=dict(connect_to_data_s=2.5, findings=dict(A=[], B=[])))
    assert summary(row, passed, 'dir')['outcome'] == 'pass' and summary(row, passed, 'dir')['caller'] == 'B'
    assert summary(row, passed, 'dir')['pair'] == 'x+y'
    faulted = dict(passed, notes=dict(findings=dict(A=findings(events), B=[])))
    entry = summary(row, faulted, 'dir')
    assert entry['outcome'] == 'fail' and entry['reason'] == 'CMD FAULT BURST DIGEST MISMATCH'


ARDOP = Path(__file__).resolve().parent
KITS2 = ('ardop2-tnc', 'besra-burst')
SELF_AND_CROSS = {('ardop2-tnc', 'ardop2-tnc'), ('besra-burst', 'besra-burst'), ('ardop2-tnc', 'besra-burst'), ('besra-burst', 'ardop2-tnc')}


def burst_scenarios():
    import tomllib
    return tomllib.loads((ARDOP / 'burst-scenarios.toml').read_text())


def burst_contacts():
    import tomllib
    return tomllib.loads((ARDOP / 'burst-contacts.toml').read_text())


def test_peer_free_burst_scenario_plan_runs_every_case_for_each_pair_both_ways():
    from ardop.scenarios import sessions
    rows = sessions(burst_scenarios())
    names = {r['case']['name'] for r in rows}
    assert len(rows) == 192 and len(names) == 28
    by = {}
    for r in rows: by.setdefault(r['case']['name'], set()).add((r['a'], r['b'], r['caller']))
    assert all({c for *_, c in found} == {'A', 'B'} for found in by.values())
    assert {r['case']['kind'] for r in rows} == {'burst', 'classic', 'refused-call', 'robust-word-loss', 'identify', 'receive-only-id', 'early-close', 'recall'}
    for name in ('robust-word-loss', 'identify-while-receiving', 'receive-only-id', 'arqcall-500', 'burstcall-2400',
                 'early-close-abort', 'early-close-disconnect', 'recall', 'off-forced-a', 'off-forced-b', 'suffix-a', 'suffix-b', 'suffix-both'):
        assert {(a, b) for a, b, _ in by[name]} == SELF_AND_CROSS
    for kit in ('ardopcf', 'ardopb', 'm0lte', 'besra'):
        assert {(a, b) for a, b, _ in by[f'ardop1-{kit}']} == {('ardop2-tnc', kit), ('besra-burst', kit)}
    assert {(a, b) for a, b, _ in by['off-host']} == {('besra-burst', 'besra-burst'), ('ardop2-tnc', 'besra-burst')}
    assert {r['case']['name'] for r in rows if r['case']['duplex'] == 'full'} == {
        f'off-{s}-full' for s in ('forced-a', 'forced-b', 'host', 'start')}
    assert {r['case']['command'] for r in rows if r['case']['kind'] == 'early-close'} == {'ABORT', 'DISCONNECT'}
    start = [r for r in rows if r['off']['B'] == 'start']
    assert start and all(r['environment'] == {'B': {'HFINTEROP_BURST': 'off'}} for r in start)
    assert not any('scored' in r or 'subject' in r for r in rows)


def test_peer_free_every_scenario_failure_is_recorded():
    import re
    from ardop.results import result
    raised = set(re.findall(r"ProtocolFailure\([^\n]*'([a-z-]+)'\)", (ARDOP / 'scenarios.py').read_text()))
    assert {'identification', 'not-exercised', 'burst-not-classic', 'refusal'} <= raised
    for terminal in raised:
        assert result('cell', 'fail', reason='r', terminal=terminal)['terminal'] == terminal


def test_peer_free_pairs_of_a_case_share_channel_and_seeds():
    from ardop.scenarios import sessions
    rows = sessions(burst_scenarios())
    groups = {}
    for r in rows: groups.setdefault((r['realization'], r['caller']), []).append(r)
    for (realization, _), group in groups.items():
        assert len({json_of(r['seeds']) for r in group}) == 1 and len({json_of(r['channel']) for r in group}) == 1
        assert len({json_of(r['calls']) for r in group}) == 1
    by = {(r['case']['name'], r['a'], r['b'], r['caller']): r for r in rows}
    for r in rows:
        if source := r['case'].get('seeds_from'):
            assert r['seeds'] == by[(source, r['a'], r['b'], r['caller'])]['seeds']
    assert {r['case']['name'] for r in rows if r['case'].get('seeds_from')} == {
        'identify-while-receiving-cwid', 'receive-only-id-cwid', 'early-close-disconnect', *(f'off-{s}-full' for s in ('forced-a', 'forced-b', 'host', 'start'))}


def json_of(value):
    return json.dumps(value, sort_keys=True)


def test_peer_free_contact_matrix_runs_both_self_pairs_and_the_cross_pair_both_ways_round():
    from ardop.contacts import contacts
    from ardop.scenarios import HORIZON
    from interop_channel import ChannelSpec
    rows = contacts(burst_contacts())
    cells = {r['case']['name'] for r in rows}
    assert len(rows) == 8 * len(cells) == 8 * 2 * 4 * 3 * 11 == 2112
    x, y = KITS2
    for cell in cells:
        group = [r for r in rows if r['case']['name'] == cell]
        assert sorted((r['pair'], r['a'], r['b'], r['caller']) for r in group) == sorted([
            (f'{x}>{x}', x, x, 'A'), (f'{x}>{x}', x, x, 'B'), (f'{y}>{y}', y, y, 'A'), (f'{y}>{y}', y, y, 'B'),
            (f'{x}>{y}', x, y, 'A'), (f'{y}>{x}', x, y, 'B'), (f'{y}>{x}', y, x, 'A'), (f'{x}>{y}', y, x, 'B')])
        for caller in 'AB':
            same = [r for r in group if r['caller'] == caller]
            assert len({json_of(r['channel']) for r in same}) == 1 and len({json_of(r['seeds']) for r in same}) == 1
            assert {r['realization'] for r in same} == {cell}
    for r in rows:
        width = r['case']['width']
        ChannelSpec(**{'root_seed_hex': r['root_seed_hex'], 'realization_group': 'x', 'horizon_samples': HORIZON,
                       'signal_band_hz': (1500 - width / 2, 1500 + width / 2), **r['channel']}).validate()
    for bad in (dict(kits=[x, x]), dict(kits=[x, 'ardopcf']), dict(kits=[x])):
        with pytest.raises(ValueError): contacts(burst_contacts() | bad)


def test_peer_free_awgn_ladders_hold_the_in_band_snr():
    from ardop.contacts import channels, ladder
    plan = burst_contacts()
    assert {w: ladder(plan, w) for w in (500, 1000, 2000, 2400)} == {
        500: [13, 3, -2, -5], 1000: [16, 6, 1, -2], 2000: [19, 9, 4, 1], 2400: [20, 10, 5, 2]}
    found = {name: spec for name, spec, _ in channels(plan, 500)}
    assert found['awgn+2'] == dict(model='awgn/1', snr_db=-5, headroom_profile='fixed-rx-quarter/1', receive_gain=.25)
    assert found['slow-fading'] == dict(model='watterson-good/1', snr_db=13) and found['clean']['noise_enabled'] is False
    assert {name for name, _, impairment in channels(plan, 500) if impairment} == {'clock', 'lost-bursts', 'cut-off'}


def test_peer_free_short_set_touches_every_dimension_and_pair_in_four_shards():
    from ardop.contacts import shards
    plan = burst_contacts()
    found = shards(plan, ARDOP)
    short = [i for name, b in found.items() if name.startswith('short-') for i in b]
    assert len([n for n in found if n.startswith('short-')]) == 4
    contact = [i['row'] for i in short if i['kind'] == 'contact']
    assert len(contact) == 80
    assert {(r['a'], r['b']) for r in contact} == SELF_AND_CROSS
    assert {r['case']['call'] for r in contact} == {'ARQCALL', 'BURSTCALL'} and {r['case']['width'] for r in contact} == {500, 1000, 2000, 2400}
    assert {r['case']['traffic'] for r in contact} == {'one-way', 'both-ways', 'turns'}
    assert {r['case']['channel_name'].partition('+')[0] for r in contact} == set(plan['channels'])
    sessions = [i['row'] for i in short if i['kind'] == 'scenario']
    assert len(sessions) == 48
    for name in ('off-forced-a', 'off-forced-b', 'suffix-a', 'suffix-b', 'suffix-both'):
        assert {(r['a'], r['b']) for r in sessions if r['case']['name'] == name} == SELF_AND_CROSS
    assert {r['caller'] for r in sessions if r['case']['name'].startswith('off-')} == {'A'}
    assert {r['caller'] for r in sessions if r['case']['name'].startswith('suffix-')} == {'A', 'B'}


def test_peer_free_full_set_runs_everything_once_in_bounded_shards():
    from ardop.contacts import items, shards, size
    plan = burst_contacts()
    found = shards(plan, ARDOP)
    full = {n: b for n, b in found.items() if n.startswith('full-')}
    ids = [i['row']['id'] for b in full.values() for i in b]
    assert len(ids) == len(set(ids)) == len(items(plan, ARDOP)) == 2112 + 192 and len(full) >= 8
    assert all(sum(i['seconds'] for i in b) <= plan['shard_hours'] * 3600 for b in full.values())
    totals = size(found, 'full', 8)
    assert totals['contacts'] == 2112 and totals['wall_h'] < size(found, 'full', 4)['wall_h']


def test_peer_free_wall_time_follows_the_slower_kit_of_a_pair():
    from ardop.contacts import contacts, sized
    plan = dict(burst_contacts(), estimate=dict(burst_contacts()['estimate'], wall_per_second={'ardop2-tnc': .25, 'besra-burst': 1.}))
    rows = {(r['a'], r['b']): r for r in contacts(plan)}
    rate = {pair: next(i['seconds'] / i['simulated'] for i in sized(plan, [dict(row=row, kind='contact')])) for pair, row in rows.items()}
    assert rate == {('ardop2-tnc', 'ardop2-tnc'): .25, ('besra-burst', 'besra-burst'): 1., ('ardop2-tnc', 'besra-burst'): 1.,
                    ('besra-burst', 'ardop2-tnc'): 1.}
    with pytest.raises(ValueError): sized(plan, [dict(row=dict(rows[('ardop2-tnc', 'ardop2-tnc')], a='ardopcf', b='m0lte'), kind='scenario')])


def test_peer_free_releases_set_pairs_the_ardop2_releases_on_the_short_cells_and_every_scenario():
    import tomllib
    from ardop.contacts import shards
    plan = burst_contacts()
    found = shards(plan, ARDOP)
    rows = [i['row'] for name, b in found.items() if name.startswith('releases-') for i in b]
    assert len([n for n in found if n.startswith('releases-')]) == plan['releases']['shards'] == 4
    kits = ('ardop2-tnc-alpha2', 'ardop2-tnc')
    contact = [r for r in rows if 'pair' in r]
    assert len(contact) == 80 and {r['case']['name'] for r in contact} == set(plan['short']['contacts'])
    assert {(r['a'], r['b']) for r in contact} == {(k, k) for k in kits} | {kits, kits[::-1]}
    scenario = [r for r in rows if 'pair' not in r]
    names = {c['name'] for c in tomllib.loads((ARDOP / plan['scenarios']).read_text())['case']}
    assert {r['case']['name'] for r in scenario} == names - {'off-host', 'off-start', 'off-host-full', 'off-start-full'}
    assert len(scenario) == 176 and all({r['a'], r['b']} <= set(kits) or r['protocol'] == 'ardop1' for r in scenario)


def test_peer_free_extra_cells_change_one_field_on_the_seeds_of_the_cell_they_change():
    from ardop.contacts import contacts, extras, shards
    plan = burst_contacts()
    rows = extras(plan)
    cells = {r['case']['name'] for r in rows}
    assert len(cells) == len(plan['extra']['contacts']) and len(rows) == 8 * len(cells) - 2
    assert len([n for n in shards(plan, ARDOP) if n.startswith('extra-')]) == plan['extra']['shards']
    base = {(r['case']['name'], r['a'], r['b'], r['caller']): r for r in contacts(plan)}
    for r in rows:
        source = r['case'].get('seeds_from', r['case']['name'])
        assert r['realization'] == source == r['case']['name'].partition(' ')[0]
        twin = base[(source, r['a'], r['b'], r['caller'])]
        assert r['seeds'] == twin['seeds'] and r['channel'] == twin['channel'] and (r['id'] == twin['id']) == (source == r['case']['name'])
    mail = [r for r in rows if r['case']['name'] == 'ARQCALL/2400/one-way/clean bytes=32768']
    assert {r['case']['bytes'] for r in mail} == {32768} and not any(r['environment'] for r in mail)
    keyed = {(r['a'], r['b']): r['environment'] for r in rows if r['case']['name'].endswith('max_key_s=42') and r['caller'] == 'A'}
    limit = {'HFINTEROP_MAX_KEY_S': '42'}
    assert keyed == {('besra-burst', 'besra-burst'): {'A': limit, 'B': limit},
                     ('ardop2-tnc', 'besra-burst'): {'B': limit}, ('besra-burst', 'ardop2-tnc'): {'A': limit}}
    with pytest.raises(ValueError): extras(plan | dict(extra=dict(contacts=[{'contact': 'ARQCALL/500/one-way/clean', 'width': 1000}])))


def test_peer_free_turns_alternate_from_the_caller():
    from ardop.contacts import plan_turns
    case = dict(bytes=600, turns=6)
    assert plan_turns(dict(case, traffic='one-way'), 'B') == [{'B': 600}]
    assert plan_turns(dict(case, traffic='both-ways'), 'A') == [{'A': 600, 'B': 600}]
    assert plan_turns(dict(case, traffic='turns'), 'B') == [{'B': 100}, {'A': 100}] * 3


def contact_row(cell='ARQCALL/500/one-way/clean', pair='ardop2-tnc>besra-burst'):
    from ardop.contacts import contacts
    return next(r for r in contacts(burst_contacts()) if r['case']['name'] == cell and r['pair'] == pair)


def contact_end(got, ack, rx, *, lines=(), width=500, wall=.01, closed=True, streamed=True, width_at=None):
    reports = [dict(at=width_at, report=f'BW {width}')] if width_at is not None else [dict(report=f'BW {width}')]
    if streamed: reports.append(dict(report='STATUS BURST-STREAM CONNECTED 2302257B-E81A-9121-DBD0-88C0E556E0C6'))
    if streamed and closed: reports.append(dict(report=f'STATUS BURST-STREAM CLOSED ACK={ack} RX={rx}'))
    events = [dict(at=0, message=m) for m in ('CMD BW 500', *lines)]
    return dict(received_hex='00' * got, burst_reports=reports, events=events, connected=True,
                data_deliveries=[dict(at=96000 + 4800 * n) for n in range(1 if got else 0)], wall=dict(longest_s=wall))


def contact_value(a, b, *, sent=(100, 0), close='clean', status='pass', reason=None, scripts=None, called=None):
    notes = dict(sent=dict(A=sent[0], B=sent[1]), close=close, traffic_start=48000, scripts=scripts or {}, findings={})
    return dict(status=status, reason=reason, terminal='complete' if status == 'pass' else None, endpoints=dict(A=a, B=b),
                measurements=[dict(kind='connect', end=48000)], notes=notes | ({} if called is None else dict(called=called)))


def test_peer_free_contact_outcomes():
    from ardop.contacts import record
    row = contact_row(); end, value = contact_end, contact_value
    good = record(row, value(end(0, 100, 0), end(100, 0, 100)))
    assert (good['outcome'], good['close'], good['violations']) == ('complete', 'clean', [])
    assert (good['a'], good['b']) == ('ardop2-tnc', 'besra-burst')
    assert good['ends']['A']['sent'] == 100 and good['ends']['A']['confirmed'] == 100 and good['ends']['B']['delivered'] == 100
    assert good['first_data_s'] == 1 and good['throughput_bps'] == 800
    over = record(row, value(end(0, 120, 0), end(100, 0, 100), close='timeout'))
    assert over['outcome'] == 'violation' and 'A: confirmed 120 bytes, B delivered 100' in over['violations']
    short = record(row, value(end(0, 40, 0), end(60, 0, 60), close='timeout'))
    assert (short['outcome'], short['close'], short['violations']) == ('incomplete', 'timeout', [])
    classic = record(row, value(end(0, 0, 0, streamed=False), end(100, 0, 0, streamed=False)))
    lone = record(row, value(end(0, 100, 0), end(100, 0, 0, streamed=False)))
    assert (lone['outcome'], lone['burst'], lone['violations']) == ('violation', False, ['burst-not-agreed: only A reports a Burst stream'])
    assert (classic['outcome'], classic['burst'], classic['violations']) == ('stayed-classic', False, [])
    unreported = record(row, value(end(0, 100, 0), end(100, 0, 90)))
    assert unreported['outcome'] == 'violation'
    widthless = end(0, 100, 0); widthless['burst_reports'] = widthless['burst_reports'][1:]
    assert record(row, value(widthless, end(100, 0, 100)))['outcome'] == 'violation'
    early = record(row, value(end(0, 100, 0, width_at=10), end(100, 0, 100, width_at=200), called=100))
    assert early['outcome'] == 'violation' and early['violations'] == ['A: Burst width reported before the call']
    faulted = record(row, value(end(0, 40, 0, lines=('CMD FAULT something',)), end(40, 0, 40), close='lost'))
    assert faulted['close'] == 'fault' and faulted['ends']['A']['faults'] == ['CMD FAULT something']


def test_peer_free_starved_contacts_are_set_aside():
    from ardop.contacts import record, starved
    row = contact_row(); end, value = contact_end, contact_value
    assert starved(dict(status='harness-error', reason='TimeoutError: IPC read stall')) is not None
    assert starved(dict(status='harness-error', reason='EOFError: station process exited'),
                   logs='TimeoutError: ARDOP 2 program did not reach the sample boundary') is not None
    assert starved(dict(status='harness-error', reason='EOFError: station process exited')) is None
    slow = record(row, value(end(0, 120, 0, wall=25.), end(100, 0, 100)))
    assert slow['outcome'] == 'starved' and slow['starved'].startswith('A:')
    assert record(row, value(end(0, 100, 0, wall=19.), end(100, 0, 100)))['outcome'] == 'complete'


def test_peer_free_unapplied_impairment_is_not_exercised():
    from ardop.contacts import record
    row = contact_row('ARQCALL/500/one-way/lost-bursts'); end, value = contact_end, contact_value
    idle = dict(ab=dict(lost=[], cut=[]), ba=dict(lost=[], cut=[]))
    assert record(row, value(end(0, 100, 0), end(100, 0, 100), scripts=idle))['outcome'] == 'not-exercised'
    hit = dict(idle, ab=dict(lost=[dict(start=1, end=2)], cut=[]))
    assert record(row, value(end(0, 100, 0), end(100, 0, 100), scripts=hit))['outcome'] == 'complete'


def test_peer_free_merge_sets_each_cross_contact_beside_both_self_pairs(tmp_path):
    from ardop.contacts import merge, record, table
    end, value = contact_end, contact_value
    hl = 'CMD STATUS HL PREFERENCE ACTIVE=FALSE'
    cross = dict(record(contact_row(), value(end(0, 100, 0), end(100, 0, 100))), kind='contact')
    tnc = dict(record(contact_row(pair='ardop2-tnc>ardop2-tnc'), value(end(0, 100, 0, lines=(hl,)), end(100, 0, 100))), kind='contact')
    besra = dict(record(contact_row(pair='besra-burst>besra-burst'), value(end(0, 40, 0), end(60, 0, 60), close='timeout')), kind='contact')
    starved = dict(record(contact_row(pair='besra-burst>ardop2-tnc'), value(end(0, 100, 0, wall=30.), end(100, 0, 100))), kind='contact')
    for n, entries in enumerate(([cross, starved], [tnc, besra])):
        (tmp_path / f'full-{n}').mkdir(); (tmp_path / f'full-{n}' / 'table.json').write_text(json.dumps(entries))
    merged = merge(tmp_path)
    assert len(merged['comparisons']) == 2
    first = next(c for c in merged['comparisons'] if c['caller'] == 'A')
    assert first['against']['A']['kit'] == 'ardop2-tnc' and first['against']['A']['verdict'] == 'same'
    assert first['against']['A']['lines'] == ['-STATUS HL PREFERENCE ACTIVE=FALSE'] and first['against']['A']['throughput_ratio'] == 1
    assert first['against']['B']['kit'] == 'besra-burst' and first['against']['B']['verdict'] == 'differs'
    assert first['against']['B']['outcome'] == 'incomplete' and first['against']['B']['lines'] == []
    other = next(c for c in merged['comparisons'] if c['caller'] == 'B')
    assert {s['verdict'] for s in other['against'].values()} == {'no self-pair'}
    text = table(merged)
    assert 'ardop2-tnc>besra-burst (A)' in text and '-STATUS HL PREFERENCE ACTIVE=FALSE' in text and '100/100/0' in text
    assert 'differs: 1' in text and 'same: 1' in text
    for word in ('subject', 'baseline', 'reference', 'better', 'worse'): assert word not in text


def test_peer_free_merge_meets_each_cross_station_with_the_same_station_of_its_kits_self_pair(tmp_path):
    from ardop.contacts import merge, pairs, table
    def entry(pair, a, b, caller):
        # Each station's host lines name its kit, caller and station, so only the matching self-pair station agrees.
        return dict(kind='contact', cell='c', caller=caller, a=a, b=b, pair=pair, outcome='complete', throughput_bps=1, first_data_s=1,
                    lines={label: [f'{kit} {caller} {label}'] for label, kit in zip('AB', (a, b))})
    (tmp_path / 'full-1').mkdir()
    (tmp_path / 'full-1' / 'table.json').write_text(json.dumps([entry(*p) for p in pairs(burst_contacts())]))
    found = merge(tmp_path)['comparisons']
    assert sorted((c['pair'], c['caller']) for c in found) == [
        ('ardop2-tnc>besra-burst', 'A'), ('ardop2-tnc>besra-burst', 'B'), ('besra-burst>ardop2-tnc', 'A'), ('besra-burst>ardop2-tnc', 'B')]
    assert all(s['verdict'] == 'same' and s['lines'] == [] for c in found for s in c['against'].values())
    assert {(label, s['kit'], c['caller']) for c in found for label, s in c['against'].items()} == {
        (label, kit, caller) for label in 'AB' for kit in KITS2 for caller in 'AB'}
    assert 'same: 8' in table(dict(entries=[], comparisons=found))


def test_peer_free_contacts_diff_sets_each_entry_beside_the_other_runs_and_lists_what_differs(tmp_path, capsys):
    import re
    from ardop.cli import main
    from ardop.contacts import diff, diff_table, record
    end, value = contact_end, contact_value
    hl = 'CMD STATUS HL PREFERENCE ACTIVE=FALSE'
    def write(path, entries): path.mkdir(parents=True); (path / 'table.json').write_text(json.dumps(entries))
    def contact(row, *ends, **kw): return dict(record(row, value(*ends, **kw)), kind='contact')
    def kit(row, name): return row | {s: name for s in 'ab' if row[s] == 'ardop2-tnc'} | dict(pair=row['pair'].replace('ardop2-tnc', name))
    def scenario(a, outcome, findings=()):
        return dict(kind='refused-call', case='suffix-a', a=a, b='besra-burst', pair=f'{a}+besra-burst', caller='A', outcome=outcome,
                    terminal=None, findings=[dict(line=f, station=station) for station, f in findings], ids=dict(A=[], B=[]), connect_to_data_s=None)
    cross, alone, other_cell = contact_row(), contact_row(pair='ardop2-tnc>ardop2-tnc'), contact_row('ARQCALL/1000/one-way/clean')
    write(tmp_path / 'one' / 'short-1', [contact(cross, end(0, 100, 0, lines=(hl,)), end(100, 0, 100)), contact(alone, end(0, 100, 0), end(100, 0, 100)),
                                         dict(scenario('ardop2-tnc', 'pass'), kind='scenario', cell='suffix-a')])
    other = 'ardop2-tnc-alpha2'
    write(tmp_path / 'two' / 'short-1', [contact(kit(cross, other), end(0, 120, 0), end(100, 0, 100), close='timeout'),
                                         contact(kit(alone, other), end(0, 100, 0), end(100, 0, 100)),
                                         contact(kit(other_cell, other), end(0, 100, 0), end(100, 0, 100))])
    write(tmp_path / 'two' / 'scenarios', [scenario(other, 'fail', [('B', 'FAULT BURST DIGEST MISMATCH')])])
    one, two = tmp_path / 'one', tmp_path / 'two'
    assert diff(one, two)['matched'] == 0
    found = diff(one, two, [('ardop2-tnc', other)])
    assert (found['matched'], found['differing'], len(found['only'][0]), len(found['only'][1])) == (3, 2, 0, 1)
    rows = {(r['kind'], r['station'], r['field']): r for r in found['rows']}
    assert rows['contact', None, 'outcome']['values'] == ('complete', 'violation') and rows['contact', None, 'close']['values'] == ('clean', 'timeout')
    assert rows['contact', 'A', 'violation']['values'] == (None, 'A: confirmed 120 bytes, B delivered 100')
    assert rows['contact', 'A', 'confirmed']['delta'] == 20 and rows['contact', 'A', 'host lines']['lines'] == ['-STATUS HL PREFERENCE ACTIVE=FALSE']
    assert rows['contact', None, 'outcome']['pairs'] == ('ardop2-tnc>besra-burst', 'ardop2-tnc-alpha2>besra-burst')
    assert rows['scenario', None, 'outcome']['values'] == ('pass', 'fail')
    assert rows['scenario', 'B', 'finding']['values'] == (None, 'FAULT BURST DIGEST MISMATCH')
    assert {r['station'] for r in found['rows'] if r['kind'] == 'contact'} == {None, 'A'}
    text = diff_table(found)
    assert 'ardop2-tnc in one as ardop2-tnc-alpha2 in two' in text and '3 entries in both: 1 same, 2 differ; 0 only in one, 1 only in two' in text
    assert 'STATUS HL PREFERENCE ACTIVE=FALSE' in text
    assert not {'regression', 'baseline', 'reference', 'better', 'worse', 'subject', 'improved'} & set(re.findall(r'\w+', text.lower()))
    for bad in ([('ardop2-tnc', 'ardopcf')], [('ardop2-tnc', other), ('besra-burst', other)], [('ardop2-tnc', other), ('ardop2-tnc', 'besra-burst')]):
        with pytest.raises(ValueError): diff(one, two, bad)
    assert main(['contacts-diff', str(one), str(one)]) == 0 and '3 entries in both: 3 same, 0 differ' in capsys.readouterr().out
    assert main(['contacts-diff', '--as', f'ardop2-tnc={other}', str(one), str(two), '--json']) == 1
    assert json.loads(capsys.readouterr().out)['differing'] == 2
    assert main(['contacts-diff', str(one), str(two), '--as', 'ardop2-tnc']) == 2
    (tmp_path / 'broken' / 'x').mkdir(parents=True); (tmp_path / 'broken' / 'x' / 'table.json').write_text('{"not": "a table"')
    assert main(['contacts-diff', str(one), str(tmp_path / 'broken')]) == 2 and 'not a contacts or scenarios table' in capsys.readouterr().err


def test_peer_free_entries_run_twice_changed_cells_seeds_and_unscored_entries(tmp_path):
    from ardop.contacts import diff, extras, merge, record, table
    end, value = contact_end, contact_value
    def write(path, entries): path.mkdir(parents=True); (path / 'table.json').write_text(json.dumps(entries))
    def contact(row, *ends, **kw): return dict(record(row, value(*ends, **kw)), kind='contact')
    row = contact_row('ARQCALL/2400/one-way/clean')
    changed = next(r for r in extras(burst_contacts()) if r['case']['name'] == 'ARQCALL/2400/one-way/clean bytes=32768'
                   and r['pair'] == row['pair'] and r['a'] == row['a'] and r['caller'] == row['caller'])
    good = contact(row, end(0, 100, 0), end(100, 0, 100))
    # The same item in two shards: once alike apart from where and how fast it ran, once with another result.
    write(tmp_path / 'one' / 'short-1', [dict(good, directory='s', estimate_s=1)])
    write(tmp_path / 'one' / 'full-1', [dict(good, directory='f', estimate_s=2, ends={l: dict(e, wall=dict(longest_s=9)) for l, e in good['ends'].items()}),
                                        contact(changed, end(0, 100, 0), end(100, 0, 100))])
    write(tmp_path / 'two' / 'short-1', [good, contact(row, end(0, 40, 0), end(40, 0, 40), close='timeout')])
    merged = merge(tmp_path / 'one')
    assert len(merged['entries']) == 2 and merged['twice'] == []
    [variant] = merged['variants']
    assert (variant['cell'], variant['base'], variant['verdict']) == ('ARQCALL/2400/one-way/clean bytes=32768', 'ARQCALL/2400/one-way/clean', 'same')
    assert 'ARQCALL/2400/one-way/clean bytes=32768' in table(merged)
    assert len(merge(tmp_path / 'two')['twice']) == 1 and 'run twice' in table(merge(tmp_path / 'two'))
    found = diff(tmp_path / 'one', tmp_path / 'two')
    assert found['matched'] == 2 and found['only'] == ([], [])
    # The changed cell has no entry in the second run, so it is set beside the cell it changes, on the same seeds.
    assert [r['field'] for r in found['rows']] == ['twice in one run']
    write(tmp_path / 'three' / 'short-1', [dict(good, seeds=dict(good['seeds'], stations=dict(A=1, B=2)))])
    assert [r['field'] for r in diff(tmp_path / 'one', tmp_path / 'three')['rows']] == ['seeds'] * 2
    starved = dict(contact(row, end(0, 100, 0, wall=30.), end(100, 0, 100)), lines=dict(A=['X'], B=[]))
    write(tmp_path / 'four' / 'short-1', [starved])
    assert {r['field'] for r in diff(tmp_path / 'one', tmp_path / 'four')['rows'] if r['cells'][0] == r['cells'][1]} == {'outcome'}


def test_peer_free_merge_sets_scenario_cross_pairs_beside_their_self_pairs(tmp_path):
    from ardop.contacts import merge
    def entry(a, b, outcome, cell='suffix-a'):
        return dict(kind='scenario', cell=cell, a=a, b=b, pair=f'{a}+{b}', caller='A', outcome=outcome)
    entries = [entry('ardop2-tnc', 'besra-burst', 'fail'), entry('ardop2-tnc', 'ardop2-tnc', 'pass'),
               entry('besra-burst', 'besra-burst', 'fail'), entry('besra-burst', 'ardopcf', 'pass', 'ardop1-ardopcf')]
    (tmp_path / 'full-1').mkdir(); (tmp_path / 'full-1' / 'table.json').write_text(json.dumps(entries))
    [found] = merge(tmp_path)['comparisons']
    assert {label: s['verdict'] for label, s in found['against'].items()} == dict(A='differs', B='same')


class Station:
    def __init__(self, inputs=(), events=(), active=0):
        self.inputs = [dict(kind='command', hex=(c + '\r').encode().hex(), at=at) for c, at in inputs]
        self.events = [dict(at=at, message=m) for m, at in events]
        self.active, self.frames = active, {}


def scenario_pair(ends, **row):
    from ardop.scenarios import ScenarioPair
    pair = ScenarioPair.__new__(ScenarioPair)
    pair.row, pair.ends, pair.notes = row, ends, {}
    pair.submit = pair.idle = lambda *a: None
    return pair


def test_peer_free_refusal_is_one_rule_at_every_station():
    from ardop.pair import ProtocolFailure
    from ardop.scenarios import refusal
    assert refusal('CMD FAULT Syntax Err: MYCALL N0BBB/P', 'MYCALL N0BBB/P')
    assert refusal('CMD FAULT SYNTAX ERR:MYCALL N0BBB/P N0BBB/P', 'MYCALL N0BBB/P')
    assert not refusal('CMD FAULT Syntax Err: ARQCALL N0BBB/P', 'MYCALL N0BBB/P')
    assert not refusal('CMD ERROR MYCALL', 'MYCALL N0BBB/P') and not refusal('CMD MYCALL FAULT', 'MYCALL N0BBB/P')
    row = dict(caller='B', call='ARQCALL', calls=dict(A='N0AAA', B='N0BBB/P'), case=dict(seconds=1))
    refused = dict(A=Station(), B=Station([('MYCALL N0BBB/P', 0)], [('CMD FAULT Syntax Err: MYCALL N0BBB/P', 0)]))
    pair = scenario_pair(refused, **row)
    assert pair.refused_call() == 'expected-rejection' and pair.notes['keyed'] == []
    assert pair.notes['refusals']['B'] == [dict(command='MYCALL N0BBB/P', at=0, lines=['CMD FAULT Syntax Err: MYCALL N0BBB/P'])]
    keyed = dict(A=dict(refused, A=Station(active=48000)),
                 B=dict(refused, B=Station([('MYCALL N0BBB/P', 0)], [('CMD FAULT Syntax Err: MYCALL N0BBB/P', 0)], active=48000)))
    for label, ends in keyed.items():
        with pytest.raises(ProtocolFailure, match=f'{label} keyed although a callsign was refused') as failure:
            scenario_pair(ends, **row).refused_call()
        assert failure.value.terminal == 'refusal'
    for events in ([('CMD MYCALL NOW', 0), ('CMD FAULT late', 96000)], [('CMD FAULT Syntax Err: ARQCALL', 0)]):
        silent = dict(refused, B=Station([('MYCALL N0BBB/P', 0)], events))
        with pytest.raises(ProtocolFailure, match='B: MYCALL N0BBB/P not refused at once'): scenario_pair(silent, **row).refused_call()


def test_peer_free_identification_is_scored_at_both_stations():
    from ardop.pair import ProtocolFailure
    pair = scenario_pair({})
    pair.judge(dict(A=dict(problem=None, ids_s=[100.]), B=dict(problem=None, ids_s=[90.])))
    assert pair.notes['identification']['B'] == dict(problem=None, ids_s=[90.])
    for label in 'AB':
        checks = dict(A=dict(problem=None), B=dict(problem=None)) | {label: dict(problem=f'{label} never identified')}
        with pytest.raises(ProtocolFailure, match=f'{label} never identified'): scenario_pair({}).judge(checks)


CALLS = dict(A='N0AAA', B='N0BBB')


def driven_pair(world, caller, **case):
    """A scenario pair of real Endpoints and the real boundary, whose stations are played by world(pair): called
    once a block with the pair at the block's end, it queues host lines and returns the stations keyed in the
    block. A station's queued bytes reach its peer as DATA ARQ lines while it holds the link and its own
    transmitter is not in an outage."""
    import time
    import numpy as np
    from ardop.contracts import BLOCK
    from ardop.pair import Endpoint
    from ardop.scenarios import ScenarioPair, other
    from interop_channel import Script
    from types import SimpleNamespace
    class Played(Endpoint):
        def __init__(self, label):
            self.__dict__.update(label=label, events=[], got=bytearray(), connected=True, ever_connected=True, remote=CALLS[other(label)],
                                 bandwidth=1000, expected_remote=CALLS[other(label)], expected_bandwidth=1000, sequence=0, offers=[],
                                 inputs=[], admissions=[], deliveries=[], monitor=[], frames={}, burst=[], state=None, buffer=None,
                                 clips=0, lines=[], queue=bytearray())
        def barrier(self, at, heard): self.handle(dict(at=at, clips=0, events=self.lines)); self.lines = []
        def data(self, blob, at): self.queue.extend(blob)
    pair = ScenarioPair.__new__(ScenarioPair)
    pair.row = dict(caller=caller, call='BURSTCALL', calls=CALLS, case=case, scenario=dict(bounds_seconds=dict(wall=600)))
    pair.notes, pair.at, pair.phase, pair.wall_start = {}, 0, 'setup', time.monotonic()
    pair.expected, pair.heard = dict(A=bytearray(), B=bytearray()), dict(A=None, B=None)
    pair.ab, pair.ba = SimpleNamespace(script=Script()), SimpleNamespace(script=Script())
    pair.ends = dict(A=Played('A'), B=Played('B'))
    def step(deadline=None):
        pair.at += BLOCK; keyed = world(pair)
        for label, link in (('A', pair.ab), ('B', pair.ba)):
            link.script.process(np.full(BLOCK, .1 if label in keyed else 0.))
            sender, receiver, fades = pair.ends[label], pair.ends[other(label)], link.script.fades
            if sender.queue and sender.connected and not (fades and fades[-1][1] < 0):
                receiver.lines.append('DATA ARQ ' + bytes(sender.queue[:512]).hex()); del sender.queue[:512]
        pair.boundary()
    pair.step = step
    pair.idle = lambda seconds: [step() for _ in range(int(seconds * 48000) // BLOCK)]
    return pair


def say(pair, label, line): pair.ends[label].lines.append(line)


def after(pair, seconds, label=None):
    """Whether the pair is at least seconds past the last command, or the last one sent to label."""
    sent = [i['at'] for who, end in pair.ends.items() if label in (None, who) for i in end.inputs]
    return bool(sent) and pair.at >= max(sent) + seconds * 48000


@pytest.mark.parametrize('command', ['ABORT', 'DISCONNECT'])
def test_peer_free_early_close_records_each_station_after_the_close(command):
    from ardop.pair import ProtocolFailure
    def world(pair, caller_ends=True):
        if after(pair, 0) and pair.ends['A'].connected: say(pair, 'A', 'CMD DISCONNECTED')
        if caller_ends and after(pair, 5) and pair.ends['B'].connected: say(pair, 'B', 'CMD DISCONNECTED')
        return {'B'} if after(pair, 1) and not after(pair, 2) else set()
    pair = driven_pair(world, 'B', command=command, seconds=10)
    assert pair.early_close() == 'complete'
    assert [bytes.fromhex(i['hex']).decode() for i in pair.ends['A'].inputs] == [command + '\r'] and not pair.ends['B'].inputs
    found = pair.notes['early_close']
    assert (found['command'], found['closer'], found['A']['ended_s'], found['B']['ended_s']) == (command, 'A', 0, 5)
    assert found['A']['keyings'] == [] and found['B']['keyings'] == [[.99, 1]]
    assert found['B']['host'] == [[5, 'CMD DISCONNECTED']] and found['A']['host'] == [[0, 'CMD DISCONNECTED']]
    held = driven_pair(lambda pair: world(pair, caller_ends=False), 'B', command=command, seconds=10)
    with pytest.raises(ProtocolFailure, match=f'B: link not reported down 10 s after {command}') as failure: held.early_close()
    assert failure.value.terminal == 'link-held' and held.notes['early_close']['B']['ended_s'] is None


@pytest.mark.parametrize('kind', ['early-close', 'recall', 'answer'])
def test_peer_free_early_close_recall_and_answer_end_the_session_themselves(kind):
    from types import SimpleNamespace
    from ardop.scenarios import ScenarioPair
    pair = ScenarioPair.__new__(ScenarioPair)
    pair.row = dict(case=dict(kind=kind), scenario=dict(bounds_seconds={}))
    pair.ends = dict(A=SimpleNamespace(host=lambda *a: None, events=[]), B=SimpleNamespace(host=lambda *a: None, events=[]))
    pair.ab = pair.ba = SimpleNamespace(script=SimpleNamespace(receipt=dict))
    pair.notes, pair.measurements, pair.prepare = {}, [], lambda label: ['INITIALIZE']
    pair.boundary = pair.idle = pair.open = lambda *a: None
    pair.early_close = lambda: 'complete'; pair.recall = pair.answer = lambda bounds: 'complete'
    if kind == 'answer': pair.open = lambda *a: pytest.fail('opened before the answer was recorded')
    pair.close = lambda *a: pytest.fail('closed again')
    assert pair.execute() == 'complete'


def test_peer_free_a_recalled_station_may_report_a_new_link_over_the_old():
    from ardop.pair import Endpoint
    end = Endpoint.__new__(Endpoint)
    end.__dict__.update(events=[], admissions=[], connected=False, remote=None, bandwidth=None)
    def report(remote): end.handle(dict(at=0, clips=0, events=[f'CMD CONNECTED {remote} 1000']))
    report('N0BBB')
    with pytest.raises(ValueError, match='duplicate'): report('N0BBB')
    end.recall = True; report('N0BBB')
    assert end.connected and end.remote == 'N0BBB' and len(end.events) == 3
    with pytest.raises(ValueError, match='duplicate'): report('N0BBB')
    end.recall = True
    with pytest.raises(ValueError, match='duplicate'): report('N0CCC')
    end.recall, end.expected_bandwidth = True, 500
    with pytest.raises(ValueError, match='bandwidth mismatch'): report('N0BBB')


def test_peer_free_bytes_after_a_restore_sort_into_old_and_new_runs():
    from ardop.scenarios import sort_out
    old, new = bytes(range(200)), bytes(range(255, 55, -1))
    assert sort_out(old[50:80] + new[:10] + old[80:83] + old[120:128] + new[10:20], old, new, 40) == [
        ('old', 0, 30, 50), ('new', 30, 10, 0), ('old', 40, 3, 80), ('old', 43, 8, 120), ('new', 51, 10, 10)]
    assert sort_out(old[37:40] + new[:4], old, new, 40) == [('old', 0, 3, 37), ('new', 3, 4, 0)]
    assert sort_out(old[40:41], old, new, 40) is None and sort_out(old[40:47], old, new, 40) is None
    assert sort_out(old[40:50] + new[:4] + old[50:53], old, new, 40) == [('old', 0, 10, 40), ('new', 10, 4, 0), ('old', 14, 3, 50)]
    assert sort_out(old[37:40] + new[:2] + old[40:42], old, new, 40) is None
    assert sort_out(old[40:48] + new[:2] + old[48:49] + new[2:4] + old[49:50], old, new, 40) == [
        ('old', 0, 8, 40), ('new', 8, 2, 0), ('old', 10, 1, 48), ('new', 11, 2, 2), ('old', 13, 1, 49)]
    twice = bytes(range(100)) * 2
    assert sort_out(twice[140:150] + new[:4] + twice[150:153], twice, new, 140) == [('old', 0, 10, 140), ('new', 10, 4, 0), ('old', 14, 3, 150)]
    assert sort_out(b'', old, new, 0) == [] and sort_out(new[:5] + new[:5], old, new, 0) is None
    assert sort_out(old[60:67], old, new, 0) is None
    both = new[:3] + old
    assert sort_out(new[:10], both, new, 0) == [('new', 0, 10, 0)] and sort_out(both[:20], both, new, 0) == [('old', 0, 20, 0)]


def recall_world(*, gives_up=5, callee_ends=6, answers='both', purges=True, garbles=False):
    """B calls A. Once the outage starts B gives up after gives_up s, dropping its queue if it purges, and A ends
    the old session after callee_ends s unless the recall is 2 s old. 2 s after the recall B reports the new link,
    and A too with answers='both'; with garbles A then reports bytes of neither session."""
    def world(pair):
        cut = pair.ba.script.fades[0][0] if pair.ba.script.fades else None
        a, b = pair.ends['A'], pair.ends['B']
        if cut is not None and gives_up is not None and pair.at >= cut + gives_up * 48000 and b.connected and not b.inputs:
            say(pair, 'B', f'CMD BUFFER {len(b.queue)}'); say(pair, 'B', 'CMD DISCONNECTED')
            if purges: b.queue.clear()
        if cut is not None and callee_ends is not None and pair.at >= cut + callee_ends * 48000 and a.connected and not after(pair, 2):
            say(pair, 'A', 'CMD DISCONNECTED')
        if answers and after(pair, 2) and not b.connected:
            say(pair, 'B', 'CMD CONNECTED N0AAA 1000'); say(pair, 'B', 'CMD BUFFER 0')
            if answers == 'both': say(pair, 'A', 'CMD CONNECTED N0BBB 1000')
        if garbles and b.queue and after(pair, 2) and len(a.got) == 2048: say(pair, 'A', 'DATA ARQ ' + bytes(range(7, 47)).hex())
        return {'B'} if b.queue and b.connected else set()
    return world


RECALL = dict(outage_after_bytes=2048, seconds=30, bytes=2048)
RECALL_BOUNDS = dict(delivery=60, connect=10)


def test_peer_free_recall_records_both_sessions():
    pair = driven_pair(recall_world(), 'B', **RECALL)
    assert pair.recall(RECALL_BOUNDS) == 'complete'
    found = pair.notes['recall']; cut, called = found['cut_s'], found['called_s']
    assert (found['restored_s'], found['callee_held_old'], found['old_ended_s']) == (cut + 5, True, dict(A=cut + 6, B=cut + 5))
    assert found['connected_s'] == dict(A=called + 2, B=called + 2) and found['new_bytes'] == 2048 and found['first_new_s'] > called + 2
    assert [line for _, line in found['host']['A']] == ['CMD DISCONNECTED', 'CMD CONNECTED N0BBB 1000', *['DATA ARQ 512 bytes'] * 4]
    assert found['caller_buffer'] == dict(bytes=len(pair.stream['old']) - 2048, at_s=cut + 5)
    assert found['old_after_restore'] == [] and found['keyings']['A'] == [] and found['keyings']['B'][0][0] >= called + 2
    ended = driven_pair(recall_world(callee_ends=1), 'B', **RECALL); ended.recall(RECALL_BOUNDS)
    assert ended.notes['recall']['callee_held_old'] is False and ended.notes['recall']['old_ended_s']['A'] == ended.notes['recall']['cut_s'] + 1


def test_peer_free_the_callee_is_held_or_not_as_of_the_boundary_that_admits_the_call():
    held = recall_world(callee_ends=None)
    def world(pair):
        if [i['at'] for i in pair.ends['B'].inputs] == [pair.at]: say(pair, 'A', 'CMD DISCONNECTED')
        return held(pair)
    pair = driven_pair(world, 'B', **RECALL)
    assert pair.recall(RECALL_BOUNDS) == 'complete'
    found = pair.notes['recall']
    assert found['callee_held_old'] is False and found['old_ended_s']['A'] == found['called_s']
    bad = recall_world(answers=None)
    def malformed(pair):
        if not pair.ends['B'].events: say(pair, 'B', 'CMD BUFFER many')
        return bad(pair)
    from ardop.pair import ProtocolFailure
    with pytest.raises(ProtocolFailure, match='no new link reported at B'): driven_pair(malformed, 'B', **RECALL).recall(RECALL_BOUNDS)


def test_peer_free_a_held_callee_may_answer_over_the_old_session():
    from ardop.pair import ProtocolFailure
    pair = driven_pair(recall_world(callee_ends=None), 'B', **RECALL)
    assert pair.recall(RECALL_BOUNDS) == 'complete'
    found = pair.notes['recall']
    assert found['old_ended_s']['A'] is None and found['connected_s']['A'] == found['called_s'] + 2 and found['new_bytes'] == 2048
    # An end reported after the new link belongs to it, not to the old session.
    answered = recall_world(callee_ends=None)
    def world(pair):
        keyed, end = answered(pair), pair.ends['A']
        if end.connected and end.events and end.events[-1]['message'].startswith('CMD CONNECTED'): say(pair, 'A', 'CMD DISCONNECTED')
        return keyed
    dropped = driven_pair(world, 'B', **RECALL)
    with pytest.raises(ProtocolFailure, match='0 of 2048'): dropped.recall(RECALL_BOUNDS)
    assert dropped.notes['recall']['old_ended_s']['A'] is None and dropped.notes['recall']['connected_s']['A'] is not None


def test_peer_free_old_bytes_after_the_restore_are_recorded_beside_the_new_stream():
    pair = driven_pair(recall_world(purges=False), 'B', **RECALL)
    assert pair.recall(RECALL_BOUNDS) == 'complete'
    found = pair.notes['recall']; old = found['old_after_restore']
    assert [(r['bytes'], r['old_offset']) for r in old] == [(len(pair.stream['old']) - 2048, 2048)]
    assert found['new_bytes'] == 2048 and found['called_s'] + 2 < old[0]['at_s'] < found['first_new_s']


def test_peer_free_recall_failures_are_recorded():
    from ardop.pair import ProtocolFailure
    for world, terminal, reason in ((recall_world(gives_up=None), 'not-exercised', 'B still held the link 30 s into the outage'),
                                    (recall_world(answers=None), 'recall-unanswered', 'no new link reported at B'),
                                    (recall_world(answers='caller'), 'recall-unreported', 'A reported no new link; 2048 bytes arrived without one'),
                                    (recall_world(answers='caller', callee_ends=None), 'recall-unreported', 'A reported no new link; 2048 bytes'),
                                    (recall_world(garbles=True), 'integrity', 'application byte integrity')):
        pair = driven_pair(world, 'B', **RECALL)
        with pytest.raises(ProtocolFailure, match=reason) as failure: pair.recall(RECALL_BOUNDS)
        found = pair.notes['recall']
        assert failure.value.terminal == terminal and found['cut_s'] is not None and 'old_ended_s' in found
        if terminal == 'not-exercised': assert found['restored_s'] is None and found['old_ended_s'] == dict(A=found['cut_s'] + 6, B=None)
        if terminal == 'recall-unreported':
            assert found['connected_s']['A'] is None and found['new_bytes'] + found['unlinked_bytes'] == 2048
        if terminal == 'recall-unanswered': assert found['connected_s'] == dict(A=None, B=None) and found['keyings']['B'] == []
    stray = recall_world(answers='caller', callee_ends=1)
    def world(pair):
        if pair.ba.script.fades and pair.at == pair.ba.script.fades[0][0] + 2 * 48000: say(pair, 'A', 'DATA ARQ ' + 'ff' * 5)
        return stray(pair)
    pair = driven_pair(world, 'B', **RECALL)
    with pytest.raises(ProtocolFailure, match='2048 bytes arrived without one'): pair.recall(RECALL_BOUNDS)
    assert pair.notes['recall']['unlinked_bytes'] == 2048 and len(pair.ends['A'].monitor) > 1
    early = driven_pair(lambda pair: say(pair, 'B', 'CMD DISCONNECTED') or set(), 'B', **RECALL)
    with pytest.raises(ProtocolFailure, match='B: terminal disconnect'): early.recall(RECALL_BOUNDS)
    assert early.notes['recall']['cut_s'] is None and early.notes['recall']['old_ended_s'] == dict(A=None, B=0.01)


def test_peer_free_half_duplex_stations_hear_nothing_while_keyed():
    import numpy as np
    from interop_channel import Keyed
    from ardop.scenarios import ScenarioPair
    class Echo:
        def exchange(self, samples, deaf=None):
            heard = np.ones(len(samples)); return heard if deaf is None else np.where(deaf, 0., heard)
    pair = ScenarioPair.__new__(ScenarioPair)
    pair.ab, pair.ba, pair.keyed = Echo(), Echo(), dict(A=Keyed(), B=Keyed())
    tx = dict(A=np.r_[np.zeros(100), np.full(100, .1), np.zeros(280)], B=np.zeros(480))
    heard = pair.hear(tx)
    assert heard['B'].all() and not heard['A'][100:].any() and heard['A'][:100].all()
    pair.keyed = None
    assert pair.hear(tx)['A'].all()


def test_peer_free_a_close_waits_for_both_stations():
    from types import SimpleNamespace
    from ardop.contacts import ContactPair
    from ardop.contracts import BLOCK
    def run(a_at, b_at, close_s=60):
        pair = ContactPair.__new__(ContactPair)
        ends = dict(A=SimpleNamespace(connected=True, ever_connected=True, events=[]),
                    B=SimpleNamespace(connected=True, ever_connected=True, events=[]))
        pair.row, pair.ends, pair.at, pair.connected_at = dict(caller='B'), ends, 0, 0
        pair.notes, pair.measurements, pair.sent_commands = dict(close=None), [], []
        pair.submit = lambda label, command: pair.sent_commands.append((label, command))
        pair.idle = lambda seconds: None
        def step():
            pair.at += BLOCK
            for label, at in (('A', a_at), ('B', b_at)):
                if at is not None and pair.at >= at * BLOCK: ends[label].connected = False
        pair.step = step
        pair.finish(dict(close=close_s))
        return pair.notes['close'], pair.sent_commands
    assert run(5, 6) == ('clean', [('B', 'DISCONNECT')])
    assert run(5, None, close_s=1) == ('lost', [('B', 'DISCONNECT'), ('B', 'ABORT')])


def test_peer_free_host_lines_compare_in_order_at_both_stations():
    from ardop.contacts import compare, differences
    assert differences(['A', 'B', 'C'], ['B', 'A', 'C']) == ['+B', '-B']
    def entry(a, b, kits=('x', 'y')):
        return dict(kind='contact', cell='c', pair='x>y', a=kits[0], b=kits[1], caller='A', outcome='complete',
                    throughput_bps=1, first_data_s=1, lines=dict(A=a, B=b))
    cross = entry(['BW <n>', 'CONNECTED'], ['PENDING', 'BUSY TRUE'])
    found = compare(cross, dict(A=entry(['CONNECTED', 'BW <n>'], [], ('x', 'x')), B=entry([], ['PENDING'], ('y', 'y'))))['against']
    assert (found['A']['lines'], found['B']['lines']) == (['+BW <n>', '-BW <n>'], ['+BUSY TRUE'])
    same = compare(entry(['X'], ['Y']), dict(A=entry(['X'], [], ('x', 'x')), B=entry([], ['Y'], ('y', 'y'))))['against']
    assert same['A']['lines'] == same['B']['lines'] == []


def test_peer_free_seeds_set_runs_each_named_contact_on_new_seeds_eight_ways():
    from ardop.contacts import shards
    plan = burst_contacts()
    found = shards(plan, ARDOP)
    rows = [i['row'] for name, b in found.items() if name.startswith('seeds-') for i in b]
    assert len([n for n in found if n.startswith('seeds-')]) == plan['seeds']['shards']
    assert len(rows) == len(plan['seeds']['contacts']) * plan['seeds']['count'] * 8 == len({r['id'] for r in rows}) == 96
    assert {(r['a'], r['b']) for r in rows} == SELF_AND_CROSS
    short = {(i['row']['case']['name'], i['row']['pair'], i['row']['caller']): i['row'] for b in found.values() for i in b
             if i['kind'] == 'contact' and 'seed' not in i['row']['case']}
    for r in rows:
        assert r['realization'] == f"{r['case']['name']}#{r['case']['seed']}"
        assert r['seeds'] != short[(r['case']['name'], r['pair'], r['caller'])]['seeds']
    same = {}
    for r in rows: same.setdefault((r['case']['name'], r['case']['seed'], r['caller']), set()).add(tuple(r['seeds'].values()))
    assert all(len(s) == 1 for s in same.values())


def test_peer_free_air_lists_each_stations_keyings():
    from ardop.contacts import air
    s = 48000
    value = dict(notes=dict(traffic_start=s, traffic_end=20 * s, scripts=dict(ab=dict(spans=[(0, 100), (2 * s, 4 * s), (6 * s, 8 * s)]),
                                                                                 ba=dict(spans=[(4 * s + 4800, 5 * s), (9 * s, 10 * s)]))),
                 endpoints=dict(A=dict(events=[dict(at=2 * s, message='TXFAMILY BURST 18'), dict(at=6 * s, message='TXFAMILY BURST 18')],
                                       data_deliveries=[]),
                                B=dict(events=[dict(at=5 * s, message='TXFAMILY BURST-STREAM-316-3')],
                                       data_deliveries=[dict(at=4 * s + 100, bytes=300)])))
    found = air(value)
    assert [f['family'] for f in found['A']] == ['BURST 18', 'BURST 18'] and [f['progress'] for f in found['A']] == [300, 0]
    assert found['A'][1]['silence_s'] == 1 and found['A'][1]['heard_before'] == 'BURST-STREAM-316-3'
    assert found['B'][0]['silence_s'] == .1 and found['B'][0]['heard_before'] == 'BURST 18' and found['B'][1]['family'] == '?'
    assert air(dict(notes=dict(traffic_start=None))) is None


def test_peer_free_keyings_are_kept_with_their_spans():
    import numpy as np
    from interop_channel import Script
    script = Script(gap=10)
    script.process(np.r_[np.zeros(5), np.ones(20), np.zeros(30), np.ones(5)])
    assert script.receipt()['spans'] == [(5, 24), (55, 59)] and script.receipt()['keyings'] == 2


def test_peer_free_arqbw_sets_each_station_and_callers_name_who_calls():
    from ardop.scenarios import ScenarioPair, sessions
    case = dict(name='a', kind='answer', call='BURSTCALL', width=2000, peers=['ardop2-tnc'], callers=['A'], arqbw=['', '2000FORCED'])
    rows = sessions(dict(scenario_plan(), kits=list(KITS2), case=[case]))
    assert [(r['a'], r['b'], r['caller']) for r in rows] == [('ardop2-tnc', 'ardop2-tnc', 'A'), ('besra-burst', 'ardop2-tnc', 'A')]
    assert [rows[1][k] for k in ('bandwidth_a', 'policy_a', 'bandwidth_b', 'policy_b')] == [2000, 'MAX', 2000, 'FORCED']
    pair = ScenarioPair.__new__(ScenarioPair); pair.row = rows[1]
    assert 'ARQBW 2000MAX' in pair.prepare('A') and 'ARQBW 2000FORCED' in pair.prepare('B')
    wide = sessions(dict(scenario_plan(), kits=list(KITS2), case=[dict(case, arqbw=['', '2400MAX'])]))[1]
    assert (wide['bandwidth_b'], wide['policy_b'], wide['expected_burst']) == (2400, 'MAX', 2000)
    plain = sessions(scenario_plan(width=500))[0]
    assert [plain[k] for k in ('bandwidth_a', 'policy_a', 'bandwidth_b', 'policy_b')] == [500, 'MAX', 500, 'MAX']
    classic = dict(name='c', kind='classic', peers=['ardopcf'], arqbw=['', '2000FORCED'])
    for bad in (dict(case, arqbw=['', '2000']), dict(case, arqbw=['WIDE', '']), dict(case, arqbw=['', '1500MAX']),
                dict(case, callers=['C']), dict(case, callers=[]), classic):
        with pytest.raises(ValueError): sessions(dict(scenario_plan(), kits=list(KITS2), case=[bad]))
    assert sessions(dict(scenario_plan(), kits=list(KITS2), case=[dict(classic, arqbw=['', '200MAX'])]))


@pytest.mark.parametrize('answers', [True, False])
def test_peer_free_answer_records_whether_each_station_came_up_its_first_width_and_later_reports(answers):
    from types import SimpleNamespace
    from ardop.contracts import BLOCK
    from ardop.scenarios import summary
    ends = {label: SimpleNamespace(connected=False, ever_connected=False, events=[]) for label in 'AB'}
    ends['B'].events.append(dict(at=0, message='CMD CONNECTED N0AAA 2400'))
    pair = scenario_pair(ends, caller='A', call='BURSTCALL', calls=CALLS, case=dict(kind='answer'))
    sent = []; pair.at = 0
    def submit(label, line):
        sent.append((label, line))
        if line == 'ABORT': ends[label].ever_connected = True
    lines = {3: 'CMD CONNECTED N0BBB 500', 4: 'CMD BW 1000', 5: 'CMD DISCONNECTED', 6: 'CMD BW 2000', 7: 'CMD CONNECTED N0BBB 2000'}
    def step():
        pair.at += 48000; second = pair.at // 48000
        if answers and second in lines: ends['A'].events.append(dict(at=pair.at, message=lines[second]))
        if answers and second == 3: ends['A'].__dict__.update(connected=True, ever_connected=True)
        if second == 5: ends['A'].connected = False
    pair.submit, pair.step, pair.idle = submit, step, lambda seconds: [step() for _ in range(seconds)]
    assert pair.answer(dict(connect=10)) == 'complete'
    reports = [[round((at * 48000 - BLOCK) / 48000, 3), lines[at][4:]] for at in (4, 6)] if answers else []
    assert pair.notes == dict(answered=dict(A=answers, B=False), widths=dict(A=500 if answers else None, B=None),
                              late_connect=dict(A=None, B=None), width_reports=dict(A=reports, B=[]))
    assert pair.at == 15 * 48000 and sent == [('A', 'BURSTCALL N0BBB 5'), ('A', 'ABORT'), ('B', 'ABORT')]
    row = dict(case=dict(name='a', kind='answer'), a='x', b='y', caller='A', root_seed_hex='0'*32, seeds=dict(A=1, B=2))
    entry = summary(row, dict(status='pass', notes=pair.notes | dict(findings=dict(A=[], B=[]))), 'dir')
    assert entry['observations'] == pair.notes


# Host lines of the five answer cases of Besra (A, BURSTCALL) into ARDOP 2 field test 623 (B), as sample, line.
ANSWER_HOST_LINES = {
    '2000 into 2000FORCED': (dict(A=[(2265120, 'CMD STATUS CONNECT TO N0BBB FAILED!')],
                                  B=[(210720, 'CMD BUSY TRUE'), (1320960, 'CMD BUSY FALSE'), (1349760, 'CMD BUSY TRUE')]), None),
    '2000 into 2000MAX': (dict(A=[(340800, 'CMD CONNECTED N0BBB 2000'), (340800, 'CMD BW 2000'), (341280, 'CMD DISCONNECTED')],
                               B=[(210720, 'CMD BUSY TRUE'), (218880, 'CMD CONNECTED N0AAA 2000'), (341280, 'CMD DISCONNECTED')]), 2000),
    '2000 into 2400MAX': (dict(A=[(340800, 'CMD CONNECTED N0BBB 2000'), (340800, 'CMD BW 2000'), (341280, 'CMD DISCONNECTED')],
                               B=[(210720, 'CMD BUSY TRUE'), (218880, 'CMD CONNECTED N0AAA 2000'), (341280, 'CMD DISCONNECTED')]), 2000),
    '2000 into 500MAX': (dict(A=[(2265120, 'CMD STATUS CONNECT TO N0BBB FAILED!')],
                              B=[(210720, 'CMD BUSY TRUE'), (1320960, 'CMD BUSY FALSE'), (1349760, 'CMD BUSY TRUE')]), None),
    '500 into 2000MAX': (dict(A=[(2402880, 'CMD STATUS CONNECT TO N0BBB FAILED!')], B=[(190560, 'CMD BUSY TRUE')]), None),
}


@pytest.mark.parametrize('name', ANSWER_HOST_LINES)
def test_peer_free_answer_reads_each_station_from_its_host_lines(name):
    from types import SimpleNamespace
    from ardop.contracts import BLOCK
    script, width = ANSWER_HOST_LINES[name]
    ends = {label: SimpleNamespace(connected=False, ever_connected=False, events=[]) for label in 'AB'}
    pair = scenario_pair(ends, caller='A', call='BURSTCALL', calls=CALLS, case=dict(kind='answer'))
    pair.at = 3 * 48000; pair.submit = lambda label, line: None
    def step():
        pair.at += 4800
        for label, lines in script.items():
            for at, line in lines:
                if pair.at - 4800 < at <= pair.at:
                    ends[label].events.append(dict(at=at, message=line))
                    if line.startswith('CMD CONNECTED '): ends[label].__dict__.update(connected=True, ever_connected=True)
                    if line == 'CMD DISCONNECTED': ends[label].connected = False
    pair.step, pair.idle = step, lambda seconds: [step() for _ in range(10 * seconds)]
    assert pair.answer(dict(connect=60)) == 'complete'
    up = width is not None
    reports = [[round((340800 - 3 * 48000 - BLOCK) / 48000, 3), 'BW 2000']] if up else []
    assert pair.notes == dict(answered=dict(A=up, B=up), widths=dict(A=width, B=width), late_connect=dict(A=None, B=None),
                              width_reports=dict(A=reports, B=[]))


# Seconds into the run of each CONNECTED at B: the call goes out one block after 3 s, the connect bound ends at 10 s.
@pytest.mark.parametrize('seconds, answered, late', [
    ([2], False, None), ([9], True, None), ([10], True, None), ([10.1], False, dict(at_s=7.09, width=500)),
    ([9, 11], True, None)])
def test_peer_free_answer_counts_only_a_connected_from_the_call_to_the_connect_bound(seconds, answered, late):
    from types import SimpleNamespace
    from ardop.contracts import BLOCK
    ends = {label: SimpleNamespace(connected=False, ever_connected=False, events=[]) for label in 'AB'}
    pair = scenario_pair(ends, caller='A', call='BURSTCALL', calls=CALLS, case=dict(kind='answer'))
    pair.at = 3 * 48000; pair.submit = lambda label, line: None
    script = [round(t * 48000) for t in seconds]
    ends['B'].events.extend(dict(at=at, message='CMD CONNECTED N0AAA 500') for at in script if at < pair.at)
    def step():
        pair.at += 4800
        ends['B'].events.extend(dict(at=at, message='CMD CONNECTED N0AAA 500') for at in script if pair.at - 4800 < at <= pair.at)
    pair.step, pair.idle = step, lambda seconds: [step() for _ in range(10 * seconds)]
    assert pair.answer(dict(connect=7)) == 'complete'
    assert pair.notes['answered'] == dict(A=False, B=answered)
    assert pair.notes['widths'] == dict(A=None, B=500 if answered else None)
    assert pair.notes['late_connect'] == dict(A=None, B=late)

@pytest.mark.parametrize('kind', ['answer', 'burst'])
def test_peer_free_only_an_answer_records_a_link_narrower_than_the_call(kind, tmp_path, monkeypatch):
    from contextlib import ExitStack
    from ardop import pair as pairs
    from ardop.scenarios import ScenarioPair, sessions
    def stub(self, row, records, directory):
        self.resources, self.ends = ExitStack(), {}
        for label in 'AB':
            end = self.ends[label] = pairs.Endpoint.__new__(pairs.Endpoint)
            end.__dict__.update(clips=0, admissions=[], events=[], recall=False, connected=False, ever_connected=False, state=None,
                                frames={}, burst=[], remote=None, bandwidth=None, expected_remote=CALLS[other_label(label)],
                                expected_bandwidth=row['expected_bandwidth'])
    monkeypatch.setattr(pairs.Pair, '__init__', stub)
    row = sessions(dict(scenario_plan(), kits=list(KITS2), case=[dict(name='a', kind=kind, call='BURSTCALL', width=2000,
                                                                       arqbw=['', '500MAX'], callers=['A'])]))[0]
    pair = ScenarioPair(row, None, tmp_path)
    reply = lambda label: dict(at=0, clips=0, events=[f'CMD CONNECTED {CALLS[other_label(label)]} 500'])
    if kind == 'burst':
        with pytest.raises(ValueError, match='calls/bandwidth mismatch'): pair.ends['A'].handle(reply('A'))
        pair.ends['B'].__dict__.update(connected=True, bandwidth=2000)
        with pytest.raises(ValueError, match='contradictory ARDOP bandwidth report'): pair.ends['B'].handle(dict(at=1, clips=0, events=['BW 1000']))
        return
    for label, end in pair.ends.items(): end.handle(reply(label))
    assert all(end.ever_connected and end.bandwidth == 500 for end in pair.ends.values())
    pair.ends['A'].handle(dict(at=1, clips=0, events=['BW 1000']))
    pair.ends['A'].handle(dict(at=2, clips=0, events=['CMD DISCONNECTED', 'BW 2000']))
    assert pair.ends['A'].bandwidth_changes == [dict(at=1, report='BW 1000')] and pair.ends['A'].bandwidth == 2000
    stranger = pairs.Endpoint.__new__(pairs.Endpoint); stranger.__dict__.update(pair.ends['B'].__dict__, connected=False)
    with pytest.raises(ValueError, match='calls/bandwidth mismatch'): stranger.handle(dict(at=1, clips=0, events=['CMD CONNECTED N0CCC 500']))


def other_label(label): return 'B' if label == 'A' else 'A'


def test_peer_free_optional_self_pairs_leave_the_whole_plan_for_their_own_set():
    from ardop.contacts import shards
    plan = burst_contacts()
    before, after = shards(plan, ARDOP), shards(plan | dict(optional=dict(kits=['ardop2-tnc'], shards=2)), ARDOP)
    def ids(found, prefix): return sorted(i['row']['id'] for n, b in found.items() if n.startswith(prefix + '-') for i in b)
    spare = [i['row'] for n, b in after.items() if n.startswith('optional-') for i in b]
    assert len([n for n in after if n.startswith('optional-')]) == 2 and {(r['a'], r['b']) for r in spare} == {('ardop2-tnc', 'ardop2-tnc')}
    alone = {i['row']['id'] for n, b in before.items() for i in b if i['row']['a'] == i['row']['b'] == 'ardop2-tnc'}
    assert sorted(ids(after, 'full') + ids(after, 'optional')) == ids(before, 'full')
    assert ids(after, 'short') == sorted(set(ids(before, 'short')) - alone) != ids(before, 'short')
    assert all(ids(after, prefix) == ids(before, prefix) for prefix in ('seeds', 'releases', 'extra'))
    for optional in (dict(kits=['ardop2-tnc']), dict(kits=['ardopcf'], shards=2), dict(kits=['ardop2-tnc'], shards=0)):
        with pytest.raises(ValueError, match='optional set'): shards(plan | dict(optional=optional), ARDOP)
