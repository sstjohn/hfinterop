# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from pathlib import Path
import json
import pytest


def test_ion_complete_keydown_receipts_exist():
    assert (Path(__file__).resolve().parents[1]/'ion/tx.py').is_file(), 'Ion complete-keydown receipts missing'


def test_common_runner_selects_ion_sample_endpoint():
    from throughput_runner import endpoint_class
    assert endpoint_class(dict(worker=dict(kind='ion-sample-ipc'))).__module__=='ion.endpoint', 'Ion common sample endpoint missing'


@pytest.fixture
def native_source():
    from ion.build import source,pin
    from single_impl.sources import cache
    if not (cache()/'sources/ion').exists() and not (cache()/'archives'/pin()['archive']).exists():
        pytest.skip('offline pinned Ion fixture absent on this host')
    return source()/'crates/ion/src'


def test_ion_native_inventory_and_default_policy(native_source):
    config=(native_source/'link/station/config.rs').read_text()
    assert 'compress: false' in config and 'max_burst_s: 8.0' in config and 'max_burst_long_s: 32.0' in config
    assert 'max_level: crate::level::WIDE_LEVELS - 1' in config and 'bw500: false' in config
    level=(native_source/'level.rs').read_text()
    assert 'pub const LADDER: [Level; 29]' in level and 'pub const WIDE_LEVELS: usize = 17' in level
    stream=(native_source/'link/stream.rs').read_text()
    assert 'pub const OPTS: [Opt; 11]' in stream and 'pub const BLOCK_MAX: usize = 16384' in stream
    assert 'pub const STREAM: usize = 61' in stream and 'pub const TONES: usize = 60' in stream
    audio=(native_source/'link/audio.rs').read_text()
    assert 'pub const WIDE: bool = false' in audio
    assert 'if ease && let Some(td) = opt.td_clip.as_mut()' in audio
    assert 'if !phy::td_clip_on()' in audio
    station=(native_source/'link/station.rs').read_text()
    assert 'pub const TINY: usize = 62' in station and 'pub const CONTROL: usize = 63' in station
    for part in ('self.out.len()', 'self.inflight.values().map(Vec::len)', 'self.unsent.iter().map(Vec::len)',
                 'self.stream_tx.as_ref()', 'self.stream_prev.as_ref()'):
        assert part in station


def test_ion_native_node_and_timing_seams(native_source):
    source=(native_source/'link/node.rs').read_text()
    assert source.count('let b = self.station.poll_tx(now)?;')==1
    for text in ('if self.busy()', 'self.watch_tones(samples, now)', 'self.rx.process(samples, &mut self.bursts)',
                 'self.station.on_tx_done(now)', 'self.rx.stream_tx_end(None)', 'self.rx.skip(samples.len())'):
        assert text in source
    bridge=(Path(__file__).resolve().parents[1]/'ion/bridge.rs').read_text()
    assert 'at % 480 == 0 || o.completed' in bridge
    assert 'o.node.tx_done(now)' in bridge and 'assert_eq!(o.offset, o.tx.len())' in bridge
    assert 'o.node.push_gap(n)' in bridge


def test_ion_common_endpoint_refuses_overcredit():
    from ion.endpoint import Endpoint
    class Pipe:
        def __init__(self):self.calls=[]
        def request(self,request):
            self.calls.append(request)
            return dict(accepted=len(bytes.fromhex(request['hex'])),host_ack_sample=40,admission_sample=40),b''
    e=Endpoint.__new__(Endpoint);e.now=40;e.pipe=Pipe()
    e.snapshot=lambda at:dict(native_free=7)
    assert e.offer(b'x'*8,0,40)['accepted']==0 and not e.pipe.calls
    assert e.offer(b'x'*7,0,40)==dict(accepted=7,host_ack_sample=40,admission_sample=40)
    with pytest.raises(ValueError,match='stale'):e.offer(b'x',7,39)
    with pytest.raises(ValueError,match='size'):e.offer(b'x'*257,7,40)


def test_ion_shape_guard_rejects_unknown_geometry():
    from ion.tx import covered
    shape=dict(wave='ONormal',code=10,cue=False,ease=False,slot=0,option=0,frames=3,spans=[[0,1296]]*3)
    inventory=[shape|dict(maximum_frames=3,maximum_bits=3888,spans=[[0,1296]])]
    assert covered(shape,inventory)
    assert not covered(shape|dict(code=18),inventory)
    assert not covered(shape|dict(frames=4),inventory)
    assert not covered(shape|dict(spans=[[99,1296]]),inventory)
    assert not covered(shape|dict(slot=2),inventory)


def test_ion_tx_and_replay_reserve_only_what_they_write(tmp_path,monkeypatch):
    import shutil
    from types import SimpleNamespace
    from ion import probes
    seen=[]
    monkeypatch.setattr(shutil,'disk_usage',lambda path:seen.append(Path(path)) or SimpleNamespace(free=probes.SESSION-1))
    with pytest.raises(ValueError,match='Ion replay session needs'):probes.replay_once(tmp_path/'first',{},False)
    assert seen==[tmp_path] and not (tmp_path/'first').exists()
    assert probes.SESSION==32*(1800*48000+240000)+1024**3


# Mode, native code and stream option; the inventory names one ladder level and one stream option.
ION_MODES=(('arq-0',0,0),('stream-0',61,0),('tone-0',60,1),('tiny-2-0-0',62,0),('control-2-0',63,0))


def ion_plan(dest):
    import numpy as np
    dest.mkdir()
    (dest/'inventory.txt').write_text('1 1\n');rows=[]
    for mode,code,extra in ION_MODES:
        for seed in range(4):
            name=f'{mode}-s{seed}';rows.append(f'{name}\t{mode}\t{seed}\t{64*(code not in (60,62,63))}\t{3000+100*seed}\n')
            (dest/(name+'.wire')).write_bytes(np.array([2,code,seed,extra,0,0,255],'<u8').tobytes()+bytes([seed]*8))
    (dest/'manifest.tsv').write_text(''.join(rows))


def ion_render(out,base,first,end,dest,tone=1000):
    import json
    import numpy as np
    from ion.tx import manifest
    for row in manifest(out)[first:end]:
        code=next(c for m,c,_ in ION_MODES if m==row['mode'])
        x=(np.sin(np.arange(row['bound']-500)*2*np.pi*(tone+50*row['seed'])/48000)*.5).astype('<f4');x[-20:]=0
        y=x.astype('<f8');y=(y*(.12/np.sqrt(np.dot(y,y)/np.count_nonzero(y)))).astype('<f4')
        for prefix,pcm in (('ordinary',x),('staged',x),('ordinary-cal',y),('staged-cal',y)):pcm.tofile(dest/f"{row['id']}.{prefix}.f32le")
        data=code not in (60,62,63)
        (dest/f"{row['id']}.shape.json").write_text(json.dumps([dict(wave='OSlice',code=code,frames=int(data),cue=False,ease=False,
            slot=0,option=0,spans=[[0,100]] if data else [])]))


def ion_vectors(out,base,dest):
    from interop_kit import sha256
    text=''.join(f'{name} {sha256(out/(name+".staged-cal.f32le"))}\n' for name in (out/'rx-selection.txt').read_text().split())
    for variant in ('ordinary','staged'):(dest/f'{variant}-rx.txt').write_text(text)


def test_ion_admission_plans_renders_and_measures_every_fixture_again(tmp_path,monkeypatch):
    import portable
    import numpy as np
    from ion import qualification as q,tx
    from interop_kit import sha256
    out=tmp_path/'tx-fixtures';base=dict(binding='b'*64)
    for name,value in (('validate',lambda:base),('plan',lambda base,dest:ion_plan(dest)),('render',ion_render),
                       ('vectors',ion_vectors),('BATCH',3)):monkeypatch.setattr(tx,name,value)
    import shutil
    from types import SimpleNamespace
    usage=shutil.disk_usage;need=4*3000*5+16*(3100+3200+3300)+tx.MARGIN
    monkeypatch.setattr(shutil,'disk_usage',lambda path:SimpleNamespace(free=need-1))
    with pytest.raises(ValueError,match='Ion TX reservation for 20 fixtures needs'):tx.run(out)
    shutil.rmtree(out);monkeypatch.setattr(shutil,'disk_usage',lambda path:SimpleNamespace(free=need))
    result=tx.run(out);monkeypatch.setattr(shutil,'disk_usage',usage)
    kept=[f'{mode}-s0' for mode,_,_ in ION_MODES]
    assert sorted(p.name for p in out.glob('*.f32le'))==sorted(name+'.staged-cal.f32le' for name in kept)
    assert (out/'rx-selection.txt').read_text().split()==kept
    assert [(b['mode'],b['fixture_seed']) for b in result['bursts'] if 'capture' in b]==[(m,0) for m,_,_ in ION_MODES]
    check=lambda:tx.inspect(out,base)
    assert json.loads(json.dumps(check()))==json.loads((out/'tx.json').read_text())
    (tmp_path/'.ion-tx-killed').mkdir();(tmp_path/'.ion-tx-killed/x.f32le').write_bytes(b'0'*8);check()
    assert [p.name for p in tmp_path.iterdir()]==['tx-fixtures']
    journal=(out/'measured.jsonl').read_text()
    def forge(change):
        edited=[json.loads(line) for line in journal.splitlines()];change(edited)
        (out/'measured.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in edited))
    forge(lambda r:r[1]['measured'].update(upper_hz=1.,width_hz=.5))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    forge(lambda r:r[2]['shape'].update(frames=9))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    kept0=out/'arq-0-s0.staged-cal.f32le';original=kept0.read_bytes()
    x=np.frombuffer(original,'<f4').astype('<f8');y=np.random.default_rng(1).standard_normal(len(x));y[x==0]=0
    y=(y*.12/np.sqrt(np.dot(y,y)/np.count_nonzero(y))).astype('<f4');y.tofile(kept0)
    forge(lambda r:None)
    with pytest.raises(ValueError,match='kept capture differs'):check()
    from throughput_admission import burst_measurement
    forge(lambda r:r[0].update(capture=dict(r[0]['capture'],sha256=sha256(kept0)),measured=json.loads(json.dumps(burst_measurement(y.astype('<f8'))))))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    kept0.write_bytes(original);forge(lambda r:None);check()
    rx=(out/'staged-rx.txt').read_text();(out/'staged-rx.txt').write_text(rx.replace('arq-0-s0','arq-0-s1'))
    with pytest.raises(ValueError,match='kept RX differs'):check()
    (out/'staged-rx.txt').write_text(rx);selected=(out/'rx-selection.txt').read_text()
    (out/'rx-selection.txt').write_text(selected.replace('arq-0-s0','arq-0-s1'))
    with pytest.raises(ValueError,match='RX selection differs'):check()
    (out/'rx-selection.txt').write_text(selected)
    receipt=(out/'rx.json').read_text();(out/'rx.json').write_text(receipt.replace('"vectors": 5','"vectors": 34'))
    with pytest.raises(ValueError,match='RX receipt differs'):check()
    (out/'rx.json').write_text(receipt)
    wire=(out/'arq-0-s0.wire').read_bytes();(out/'arq-0-s0.wire').write_bytes(wire[:8])
    with pytest.raises(ValueError,match='TX plan differs: arq-0-s0.wire'):check()
    (out/'arq-0-s0.wire').unlink()
    with pytest.raises(ValueError,match='TX plan differs: arq-0-s0.wire'):check()
    (out/'arq-0-s0.wire').write_bytes(wire);check()
    manifest=(out/'manifest.tsv').read_text()
    (out/'manifest.tsv').write_text(''.join(manifest.splitlines(keepends=True)[:-1]));(out/'control-2-0-s3.wire').unlink()
    forge(lambda r:r.pop())
    with pytest.raises(ValueError,match='TX plan differs'):check()
    fresh=tmp_path/'plan';ion_plan(fresh)
    for path in fresh.iterdir():path.replace(out/path.name)
    forge(lambda r:None);check()
    monkeypatch.setattr(tx,'render',lambda *args:ion_render(*args,tone=1010))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    def scaled(out,base,first,end,dest):
        ion_render(out,base,first,end,dest)
        for name in ('arq-0-s1.staged-cal.f32le','arq-0-s1.ordinary-cal.f32le'):
            (np.fromfile(dest/name,'<f4')*np.float32(1.01)).tofile(dest/name)
    monkeypatch.setattr(tx,'render',scaled)
    with pytest.raises(ValueError,match='scalar differs'):check()
    def unequal(out,base,first,end,dest):
        ion_render(out,base,first,end,dest);(dest/'arq-0-s0.ordinary.f32le').write_bytes(b'\0'*8)
    monkeypatch.setattr(tx,'render',unequal)
    with pytest.raises(ValueError,match='renderer differs'):check()
    (out/'measured.jsonl').unlink()
    with pytest.raises(ValueError,match='no measurement journal'):check()
    assert sorted(p.name for p in tmp_path.iterdir())==['plan','tx-fixtures']
    monkeypatch.setattr(q,'admitted',lambda out:'admitted')
    with (tmp_path/'.run.lock').open('a') as held:
        portable.try_lock(held)
        with pytest.raises(ValueError,match='active admission'):q.admit(tmp_path)
    assert q.admit(tmp_path)=='admitted'


def test_ion_rx_coverage_counts_the_planned_vectors(tmp_path):
    import numpy as np
    from ion.qualification import rx_coverage
    for n in (33,34):
        out=tmp_path/str(n);out.mkdir()
        (out/'manifest.tsv').write_text(''.join(f'{i}\tm{i}\t0\t0\t100\n' for i in range(n)))
        for i in range(n):(out/f'{i}.wire').write_bytes(np.array([2,i,0,0,0,0,255],'<u8').tobytes())
    with pytest.raises(ValueError,match='RX vector coverage'):rx_coverage(tmp_path/'33')
    rx_coverage(tmp_path/'34')


def test_ion_rx_vectors_follow_the_rendered_shapes(tmp_path):
    from ion import tx
    ion_plan(tmp_path/'p');rows=tx.manifest(tmp_path/'p')
    shape=lambda code,option=0:dict(wave='OSlice',code=code,frames=0,cue=False,ease=False,slot=0,option=option,spans=[])
    measured=dict(level_db=0.,samples=48000)
    records=[dict(shape=shape(c),measured=measured) for _,c,_ in ION_MODES for _ in range(4)]
    records[4]=dict(records[4],shape=shape(0))
    with pytest.raises(ValueError,match='RX vectors differ from the rendered shapes'):tx.summarize(tmp_path/'p',dict(binding=''),rows,records)


def test_ion_receipt_requires_executed_tests(tmp_path):
    from ion.qualification import passed
    path=tmp_path/'test.xml'
    for child in ('<skipped/>','<failure/>','<error/>'):
        path.write_text(f'<testsuite><testcase name="required">{child}</testcase></testsuite>')
        with pytest.raises(ValueError,match='executed'):passed(path,['required'])
    path.write_text('<testsuite><testcase name="required"/></testsuite>')
    passed(path,['required'])
    with pytest.raises(ValueError,match='executed'):passed(path,['missing'])


def test_ion_replay_rejects_missing_inventory(tmp_path):
    from ion.qualification import verify_replay
    (tmp_path/'replay-twice.json').write_text('[]')
    with pytest.raises(ValueError,match='inventory'):verify_replay(tmp_path,{})


def test_ion_feeder_preserves_framed_frontier_on_stream_fallback():
    from throughput_workload import NativeCredit
    credit=NativeCredit()
    assert credit.observe(dict(admitted=16384,host_pending=16384,native_arq=0))['host_pending']==16384
    assert credit.observe(dict(admitted=16384,host_pending=0,native_arq=16384))['native_arq']==16384
    # Returning an unconfirmed native stream to its queue grants no new HOST credit.
    state=credit.observe(dict(admitted=16384,host_pending=16384,native_arq=0))
    assert (state['host_pending'],state['native_arq'])==(0,16384)
    state=credit.observe(dict(admitted=32768,host_pending=32768,native_arq=0))
    assert (state['host_pending'],state['native_arq'])==(16384,16384)


def test_ion_demand_rejects_duplicates_and_shortened_rounds():
    from ion.demand import assess,parse
    lines=['INVENTORY 17 11']+[f'ARQ {level} {long} {cue} 100 100 2 2' for level in range(17)
           for long in range(2) for cue in range(2)]
    lines += [f'STREAM {opt} {clean} 1024 1024' for opt in range(11) for clean in range(2)]
    inventory,rows=parse(('\n'.join(lines)+'\n').encode())
    assert inventory==dict(levels=17,options=11) and len(rows)==90
    assert assess(dict(inventory=inventory),rows)==(1024,[])
    duplicate=lines.copy();duplicate[-1]=duplicate[-2]
    assert assess(dict(inventory=inventory),parse(('\n'.join(duplicate)).encode())[1])[1]==['incomplete Ion native round inventory']
    with pytest.raises(ValueError,match='inventory'):parse(('\n'.join(lines[1:])).encode())
    lines[1]='ARQ 0 0 0 100 101 2 3'
    assert assess(dict(inventory=inventory),parse(('\n'.join(lines)).encode())[1])[1]==['host-queue-round-shortened']


def test_missing_ion_qualification_keeps_throughput_exclusion(tmp_path,monkeypatch):
    import collections
    from single_impl.contracts import KITS
    from sweep_backends import resolve,saturation_capability
    import single_impl.sources as sources
    import ion.qualification as q
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(q,'validate_base',lambda:collections.defaultdict(str,binding='candidate',native_heap_bound=1))
    d=resolve(KITS['ion']['protocol'],'ion','adapter-default')
    capability=saturation_capability(KITS['ion']['protocol'],'ion',d)
    assert (capability['status'],capability['reason_code'])==('not-applicable','native-qualification-required')


def test_stale_ion_qualification_fails_instead_of_falling_back(tmp_path,monkeypatch):
    import collections
    import single_impl.sources as sources
    import ion.qualification as q
    from single_impl.contracts import KITS
    from sweep_backends import resolve,saturation_capability
    (tmp_path/'ion').mkdir();(tmp_path/'ion/throughput-qualified.json').write_text('{}')
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(q,'validate_base',lambda:collections.defaultdict(str,binding='candidate',native_heap_bound=1))
    def stale():raise ValueError('stale evidence')
    monkeypatch.setattr(q,'validate',stale)
    d=resolve(KITS['ion']['protocol'],'ion','adapter-default')
    with pytest.raises(ValueError,match='stale evidence'):saturation_capability(KITS['ion']['protocol'],'ion',d)


def test_an_enabled_ion_setup_needs_its_qualification(tmp_path,monkeypatch):
    import single_impl.sources as sources
    import ion.build as build
    import ion.qualification as q
    monkeypatch.setattr(build,'validate',lambda:dict(binding='candidate'))
    def missing():raise FileNotFoundError('throughput-qualified.json')
    monkeypatch.setattr(q,'validate',missing)
    assert sources.validate('ion',enabled=False)==dict(binding='candidate')
    with pytest.raises(FileNotFoundError):sources.validate('ion')


def test_ion_rx_driver_hears_the_lifeline_probe(native_source,tmp_path):
    import os
    import shutil
    import subprocess
    from ion.build import HERE,instrument
    from ion.tx import RX_LEAD_S
    if not shutil.which('rustc'):pytest.skip('Rust compiler absent on this host')
    tree=tmp_path/'tree';shutil.copytree(native_source.parents[2],tree);instrument(tree)
    flags=['nice','-n','19','rustc','--edition=2024','-Awarnings','-C','opt-level=2','-C','panic=abort','-L',f'dependency={tmp_path}']
    for name in ('ion_dsp','ion'):
        subprocess.run([*flags,'--crate-type=rlib','--crate-name',name,str(tree/f'crates/{name.replace("_","-")}/src/lib.rs'),
                        '--extern',f'ion_dsp={tmp_path}/libion_dsp.rlib','-o',str(tmp_path/f'lib{name}.rlib')],
                       env=os.environ|{'CARGO_PKG_VERSION':'0.1.0'},check=True)
    for name in ('fixtures','rx'):
        subprocess.run([*flags,str(HERE/(name+'.rs')),'--extern',f'ion={tmp_path}/libion.rlib','-o',str(tmp_path/name)],check=True)
    out=tmp_path/'plan';subprocess.run([tmp_path/'fixtures',out],check=True)
    # Life::Probe { snr_db: None }: an R1/7 burst whose rendered audio starts at its first sample.
    first=[line.split('\t')[0] for line in (out/'manifest.tsv').read_text().splitlines()].index('life-0-s0')
    subprocess.run([tmp_path/'fixtures','render',out,str(first),str(first+1),out],check=True)
    (out/'rx-selection.txt').write_text('life-0-s0\n')
    ran=subprocess.run([tmp_path/'rx',out,tmp_path/'rx.txt'],capture_output=True,text=True)
    assert ran.returncode==0,ran.stderr
    name,at,heard=(tmp_path/'rx.txt').read_text().split(' ',2)
    assert 'wave: Lifeline' in heard and 0<int(at)<=(out/'life-0-s0.staged-cal.f32le').stat().st_size//4+5*48000
    assert f'const LEAD: usize = {round(RX_LEAD_S*48000)};' in (HERE/'rx.rs').read_text()
