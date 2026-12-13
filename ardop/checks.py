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
    (tmp_path/'m0lte').mkdir();(tmp_path/'m0lte/Adapter.csproj.in').write_text('fixture')
    (tmp_path/'m0lte-packages.json').write_text('{}')
    dotnet=tmp_path/'dotnet';dotnet.write_text('fixture');monkeypatch.setenv('HFINTEROP_DOTNET',str(dotnet))
    monkeypatch.setattr(build,'cache',lambda:tmp_path/'cache');monkeypatch.setattr(build,'fetch',lambda kit:None)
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
