# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free admission checks and explicitly installed native seam checks."""
import os
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[1]


def test_data2g_exact_release_pin():
    from data2g.build import pin
    p=pin()
    assert p['release']=='v1.0.0-beta4' and p['commit']=='ed910284f53592f286f74bbf2b9516fc6ce95e19'
    assert p['archive']==f"data2g-{p['commit']}.tar.gz"
    assert p['archive_sha256']=='79cad9ff494c6e32d2e252b53f15361ce179a8183e22092c2bb4189562b854d8'
    assert p['inventory_sha256']=='2389b6b83533eb39debb0dbb860828c2a2c0bd7b741872d403fa3c3b75512025'
    from single_impl.contracts import KITS
    assert KITS['data2g']['protocol']=='data2g/1.0' and p['commit'] in KITS['data2g']['implementation']
    for name in ('data2g/README.md','data2g/SEAMS.md','docs/KITS.md','docs/SINGLE-IMPLEMENTATION.md'):
        text=(ROOT/name).read_text()
        assert p['commit'] in text and 'v0.6.1' not in text
    # Bursts to a CAP_NOFRONT peer drop the front; the robust modes include the wide connect mode.
    assert 'b.front' in (ROOT/'data2g/native.hpp').read_text() and 'is_robust(m.name)' in (ROOT/'data2g/probe.cpp').read_text()
    from throughput_admission import CLASSES
    assert [CLASSES[(KITS['data2g']['protocol'],hz)] for hz in KITS['data2g']['settings']]==[500,1200,3000]
    assert 'qualified=False' in (ROOT/'data2g/build.py').read_text()


def test_data2g_pinned_native_contract():
    from data2g.build import source,pin
    from single_impl.sources import cache
    if not (cache()/'sources/data2g').exists() and not (cache()/'archives'/pin()['archive']).exists():
        pytest.skip('explicit cached pinned Data2G source required')
    root=source(offline=True);native=root/'native/core'
    header=(native/'arq/engine.hpp').read_text();host=(native/'host/host.hpp').read_text()
    assert 'Out step(std::span<const double> x)' in header
    assert 'bool worker = false' in header and 'dd_budget_s = DD_BUDGET_S' in header
    assert 'void data_in(arq::ByteView data)' in host and 'explicit Host(arq::Engine& engine' in host
    assert 'FS = 8000' in (native/'generated/config.hpp').read_text()
    assert 'REPLY_START_S = 2.5' in (native/'arq/session.hpp').read_text()
    assert 'Artistic License 2.0' in (root/'LICENSE').read_text() and (root/'LICENSE_exception').is_file()
    text=(ROOT/'data2g/native.hpp').read_text()
    assert 'c.ptt_delay_s=0' in text and 'c.dd_budget_s=std::nullopt' in text
    assert 'c.worker=false' in text and 'c.tx_prebuffer_s=0' in text


def test_data2g_demand_rejects_duplicates_and_short_rounds():
    from data2g.demand import assess,parse
    head='INVENTORY 4 0=500:n10-qpsk-r1/3 1=1200:n10-qpsk-r1/3 2=2300:n10-qpsk-r1/3,w48-qpsk-r1/2'
    lines=[f'{c}\t{m}\t{h}\t{d}\t200\t200\t3\t3\t2' for c,m in ((0,'n10-qpsk-r1/3'),(1,'n10-qpsk-r1/3'),(2,'n10-qpsk-r1/3'),(2,'w48-qpsk-r1/2'))
           for h in range(4) for d in range(2)]
    def errors(lines):return assess(dict(inventory=parse('\n'.join(lines).encode())[0]),parse('\n'.join(lines).encode())[1])
    assert errors([head,*lines])==(200,[])
    assert errors([head,*lines,lines[0]])[1]==['incomplete Data2G native round inventory']
    assert errors([head,*lines[:-1]])[1]==['incomplete Data2G native round inventory']
    with pytest.raises(ValueError,match='inventory'):parse('\n'.join(lines).encode())
    with pytest.raises(ValueError,match='order'):parse('\n'.join([head.replace('0=500','1=500'),*lines]).encode())
    assert parse(head.encode())[0]['bandwidths']==['500','1200','2300']
    assert parse(b'INVENTORY 4 0=500: 1=NARROW: 2=WIDE:')[0]['bandwidths']==['500','NARROW','WIDE']
    inventory,rows=parse('\n'.join([head,*lines]).encode());inventory['bandwidths'].append('5000')
    assert assess(dict(inventory=inventory),rows)[1]==['incomplete Data2G native round inventory']
    lines[0]=lines[0].replace('200\t200','100\t200')
    assert errors([head,*lines])[1]==['host-queue-round-shortened']


def test_data2g_replay_rejects_missing_inventory(tmp_path):
    from data2g.qualification import verify_replay
    (tmp_path/'replay-twice.json').write_text('[]')
    with pytest.raises(ValueError,match='inventory'):verify_replay(tmp_path,{})


def test_data2g_shape_guard_fails_closed():
    from data2g.tx import covered
    shape=dict(mode='n10-qpsk-r1/3',cap=0,nod=False,slots=3,rv=0)
    inventory=[shape|dict(maximum_slots=3,maximum_rv=1)]
    assert covered(shape,inventory)
    assert not covered(shape|dict(slots=4),inventory)
    assert not covered(shape|dict(cap=2),inventory)
    assert not covered(shape|dict(nod=True),inventory)
    assert not covered(shape|dict(rv=2),inventory)


def test_data2g_nod_coverage_ignores_reply_submode():
    from data2g.tx import covered
    nod=dict(mode='fsk16r25-r1/3',cap=0,nod=True,slots=1,rv=0)
    inventory=[nod|dict(maximum_slots=1,maximum_rv=0)]
    assert covered(nod|dict(mode='fsk8r50-r1/3'),inventory)
    assert not covered(nod|dict(mode='fsk8r50-r1/3',cap=1),inventory)
    assert not covered(nod|dict(mode='fsk8r50-r1/3',nod=False),inventory)


def test_data2g_common_runner_dispatch():
    from throughput_runner import endpoint_class
    from single_impl.contracts import KITS,applicability
    assert endpoint_class(dict(worker=dict(kind='data2g-sample-ipc'))).__module__=='data2g.endpoint'
    assert KITS['data2g']['settings']==[500,1200,2300]
    assert applicability('data2g','data2g')['interop_denominator']==0
    with pytest.raises(ValueError,match='cross-protocol'):applicability('data2g','ion')


@pytest.mark.parametrize('kit',['ion','data2g','aether'])
def test_candidate_serves_contact_cells_through_its_qualification(tmp_path,monkeypatch,kit):
    import collections
    import importlib
    import single_impl.sources as sources
    from unittest.mock import patch
    from interop_sweep import expand
    from single_impl.contracts import KITS
    from sweep_backends import resolve,saturation_capability
    from sweep_runner import endpoint_type
    from test_staged_contact import ADMITTED,World
    qualification=importlib.import_module(kit+'.qualification')
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(qualification,'validate_base',lambda:collections.defaultdict(str,binding='candidate',native_heap_bound=1))
    protocol=KITS[kit]['protocol'];d=resolve(protocol,kit,'adapter-default')
    assert d['status']=='ready' and d['worker']['kind']==kit+'-sample-ipc'
    spec=dict(schema='hfinterop.sweep/1',protocol=protocol,stations=[kit],pairs=[[kit,kit]],callers=['A'],
              bandwidths_hz=[KITS[kit]['settings'][0]],bandwidth_policy='forced-both',scenarios=['smoke-bidi'],
              root_seed_hex='12'*16,replicates=1,realization_group='review',disk_budget_bytes=10**12,
              channel=dict(conditions=[dict(model='identity/1',noise_enabled=False)]))
    def contact():
        with patch('sweep_backends.resolve',return_value=d):return expand(spec)['cells'][0]
    assert (contact()['capability']['status'],contact()['capability']['reason_code'])==('not-applicable','native-qualification-required')
    missing=saturation_capability(protocol,kit,d)
    assert (missing['status'],missing['reason_code'])==('not-applicable','native-qualification-required')
    (tmp_path/kit).mkdir();(tmp_path/kit/'throughput-qualified.json').write_text('{}')
    admitted=ADMITTED.get(kit,dict(evidence=dict(tx_shapes=[])))
    monkeypatch.setattr(qualification,'validate',lambda:(d,dict(admissions={str(bw):admitted for bw in KITS[kit]['settings']})))
    assert saturation_capability(protocol,kit,d)['status']=='ready'
    cell=contact();assert cell['capability']['status']=='ready'
    world=World(kit,cell['bandwidth_hz'])
    monkeypatch.setattr(importlib.import_module(kit+'.endpoint'),'Process',world.process)
    endpoint=endpoint_type(d)(d,cell,'A',tmp_path,lambda event:None)
    assert isinstance(endpoint,importlib.import_module(kit+'.endpoint').Endpoint)
    assert endpoint.close()['returncode']==0 and world.pipes['A'].closed
    def stale():raise ValueError('stale throughput evidence')
    monkeypatch.setattr(qualification,'validate',stale)
    with pytest.raises(ValueError,match='stale throughput evidence'):saturation_capability(protocol,kit,d)


@pytest.mark.parametrize('kit',['ion','data2g','aether'])
def test_staged_endpoint_ignores_throughput_qualification(tmp_path,monkeypatch,kit):
    import importlib
    import single_impl.sources as sources
    from single_impl.contracts import KITS
    from sweep_backends import resolve
    from interop_kit import rig
    qualification=importlib.import_module(kit+'.qualification')
    (tmp_path/kit).mkdir();(tmp_path/kit/'throughput-qualified.json').write_text('{}')
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    d=dict(status='ready',worker=dict(kind=kit+'-sample-ipc',clock_contract='staged-sample/1'))
    monkeypatch.setattr(qualification,'endpoint',lambda:d)
    def stale():raise ValueError('stale throughput evidence')
    monkeypatch.setattr(qualification,'validate',stale)
    assert resolve(KITS[kit]['protocol'],kit,'adapter-default')==dict(d,rig=rig(kit))


@pytest.mark.skipif(not os.environ.get('HFINTEROP_TEST_DATA2G_NATIVE'),reason='explicit Linux ARM64 candidate required')
def test_data2g_native_ownership():
    from data2g.build import validate
    from data2g.worker import Native
    from data2g.owner import Owner
    import numpy as np
    native=Native(validate()['artifact'],'N0CALL',2300)
    try:
        owner=Owner(native)
        for stage in ('COMPLETE','TX-COMPLETE','RX'):owner.stage(stage,0,np.empty(0))
        for _ in range(64):assert owner.offer(b'x'*256,0)['accepted']==256
        assert owner.offer(b'x',0)['accepted']==0
        assert owner.flow()['host_pending']==16384 and owner.flow()['admitted']==16384
    finally:native.lib.d2_free(native.ptr)


def test_data2g_qualification_requires_executed_tests(tmp_path):
    from data2g.qualification import passed
    xml=tmp_path/'tests.xml'
    for child in ('<skipped/>','<failure/>','<error/>'):
        xml.write_text(f'<testsuite><testcase name="native">{child}</testcase></testsuite>')
        with pytest.raises(ValueError,match='executed'):passed(xml,['native'])
    xml.write_text('<testsuite><testcase name="native"/></testsuite>');passed(xml,['native'])
    with pytest.raises(ValueError,match='executed'):passed(xml,['missing'])


def test_data2g_offline_archive_digest_is_enforced(tmp_path,monkeypatch):
    import data2g.build as build
    monkeypatch.setattr(build,'cache',lambda:tmp_path)
    (tmp_path/'archives').mkdir()
    (tmp_path/'archives'/build.pin()['archive']).write_bytes(b'changed archive')
    with pytest.raises(ValueError,match='archive differs'):build.source(offline=True)


def test_data2g_changed_retained_evidence_fails_preflight(tmp_path,monkeypatch):
    import json
    import data2g.qualification as q
    from single_impl.sources import digest
    from interop_kit import sha256
    base=dict(python='/python',artifact='/artifact',binding='candidate')
    monkeypatch.setattr(q,'validate_base',lambda:base);monkeypatch.setattr(q,'cache',lambda:tmp_path)
    (tmp_path/'data2g').mkdir();capture=tmp_path/'native.txt';capture.write_text('original')
    r=dict(schema='hfinterop.data2g-throughput-qualified/1',candidate_binding='candidate',
        descriptor_sha256=digest(q.descriptor(base)),admissions={str(bw):{} for bw in q.SETTINGS},
        evidence=[dict(path=str(capture),sha256=sha256(capture))])
    r['sha256']=digest(r)
    (tmp_path/'data2g/throughput-qualified.json').write_text(json.dumps(r));capture.write_text('changed')
    with pytest.raises(ValueError,match='evidence differs'):q.validate()


def test_data2g_repeated_validation_hashes_each_evidence_file_once(tmp_path,monkeypatch):
    # Plan expansion and per-cell revalidation call validate() once per endpoint resolution;
    # each call re-reading every TX fixture made Data2G planning unbounded.
    import json
    import os
    import time
    import interop_kit
    import data2g.qualification as q
    from single_impl.sources import digest
    from interop_kit import sha256
    base=dict(python='/python',artifact='/artifact',binding='candidate')
    monkeypatch.setattr(q,'validate_base',lambda:base);monkeypatch.setattr(q,'cache',lambda:tmp_path)
    monkeypatch.setattr(q,'qualified',lambda *a:{})
    (tmp_path/'data2g').mkdir();captures=[tmp_path/f'{i}.bus.f64le' for i in range(3)]
    for c in captures:c.write_bytes(bytes(64));os.utime(c,(1,1))
    now=time.time_ns;monkeypatch.setattr(time,'time_ns',lambda:now()+10**10)
    r=dict(schema='hfinterop.data2g-throughput-qualified/1',candidate_binding='candidate',
        descriptor_sha256=digest(q.descriptor(base)),admissions={str(bw):{} for bw in q.SETTINGS},
        evidence=[dict(path=str(c),sha256=sha256(c)) for c in captures])
    r['sha256']=digest(r);(tmp_path/'data2g/throughput-qualified.json').write_text(json.dumps(r))
    hashed=[];counted=lambda path:hashed.append(str(path)) or sha256(path)
    monkeypatch.setattr(interop_kit,'sha256',counted);monkeypatch.setattr(q,'sha256',counted)
    for _ in range(5):q.validate()
    assert sorted(hashed)==sorted(map(str,captures))


def tx_plan(dest):
    import json
    dest.mkdir(exist_ok=True)
    shape=dict(mode='fixture',cap=0,nod=False,slots=1,rv=0,rate_ceiling_bps=1,prefix_id=False)
    rows=[(i,0,'fixture',0,0,int(i==4),seed,0,0 if i==4 else 10,800+100*i) for i,seed in enumerate((0,1,2,3,0))]
    (dest/'manifest.tsv').write_text(''.join('\t'.join(map(str,r[:9]))+'\t'+json.dumps(shape)+f'\t{r[9]}\n' for r in rows))
    for r in rows:(dest/f'{r[0]}.wire').write_text(f'wire {r[0]}\n')


def tx_render(out,base,first,end,dest,tone=1000):
    import numpy as np
    from data2g.tx import parse_manifest
    for row in parse_manifest(out)[first:end]:
        x=np.sin(np.arange(row['samples']-row['seed'])*2*np.pi*(tone+100*row['seed'])/8000)*.4
        x.tofile(dest/(row['name']+'.f64le'));x.tofile(dest/(row['name']+'.ordinary.f64le'))


def test_data2g_admission_renders_and_measures_every_fixture_again(tmp_path,monkeypatch):
    import portable
    import json
    from data2g import qualification as q,tx
    out=tmp_path/'tx-fixtures'
    monkeypatch.setattr(tx,'validate',lambda:dict(binding='b'*64));monkeypatch.setattr(tx,'BATCH',2)
    monkeypatch.setattr(tx,'plan',lambda base,dest:tx_plan(dest));monkeypatch.setattr(tx,'render',tx_render)
    result=tx.run(out)
    assert sorted(p.name for p in out.iterdir() if not p.name.endswith('.wire'))==['manifest.tsv','measured.jsonl','tx.json']
    assert [b['fixture_seed'] for b in result['bursts']['500']]==[0,1,2,3,0] and not any('capture' in b for b in result['bursts']['500'])
    check=lambda:tx.inspect(out,dict(binding='b'*64))
    assert json.loads(json.dumps(check()))==json.loads((out/'tx.json').read_text())
    (tmp_path/'.data2g-tx-killed').mkdir();(tmp_path/'.data2g-tx-killed/0.f64le').write_bytes(b'0'*8);check()
    assert [p.name for p in tmp_path.iterdir()]==['tx-fixtures']
    journal=(out/'measured.jsonl').read_text();records=[json.loads(line) for line in journal.splitlines()]
    def forge(change):
        edited=[json.loads(line) for line in journal.splitlines()];change(edited)
        (out/'measured.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in edited))
    forge(lambda r:r[1]['measured'].update(upper_hz=1.,width_hz=.5))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    forge(lambda r:r[2].update(gain=r[2]['gain']*1.01))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    forge(lambda r:r[0].update(capture=dict(path=str(out/'0.wire'),sha256='0'*64)))
    with pytest.raises(ValueError,match='kept capture inventory differs'):check()
    forge(lambda r:None);check()
    manifest=(out/'manifest.tsv').read_text()
    (out/'manifest.tsv').write_text(''.join(manifest.splitlines(keepends=True)[:-1]));(out/'4.wire').unlink()
    forge(lambda r:r.pop())
    with pytest.raises(ValueError,match='TX plan differs'):check()
    (out/'manifest.tsv').write_text(manifest);tx_plan(out);forge(lambda r:None)
    (out/'1.wire').write_text('wire 9\n')
    with pytest.raises(ValueError,match='plan differs: 1.wire'):check()
    tx_plan(out);check()
    monkeypatch.setattr(tx,'render',lambda *args:tx_render(*args,tone=1010))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    def unequal(out,base,first,end,dest):
        tx_render(out,base,first,end,dest);(dest/'0.ordinary.f64le').write_bytes(b'\0'*8)
    monkeypatch.setattr(tx,'render',unequal)
    with pytest.raises(ValueError,match='renderer differs'):check()
    (out/'measured.jsonl').unlink()
    with pytest.raises(ValueError,match='no measurement journal'):check()
    assert [p.name for p in tmp_path.iterdir()]==['tx-fixtures']
    monkeypatch.setattr(q,'admitted',lambda out:'admitted')
    with (tmp_path/'.run.lock').open('a') as held:
        portable.try_lock(held)
        with pytest.raises(ValueError,match='active admission'):q.admit(tmp_path)
    assert q.admit(tmp_path)=='admitted'


def test_data2g_tx_reservation_is_one_batch_of_native_durations(monkeypatch):
    from data2g import tx
    monkeypatch.setattr(tx,'BATCH',2)
    rows=[dict(samples=n) for n in (100,300,40,500,10)]
    assert tx.working(rows)==16*540
    rows[0]['samples']=1000
    assert tx.working(rows)==16*1300


# data2g/tx.py's citations, as the tokens that open each cited line.
TX_CITATIONS = [('native/core/arq/phy.cpp', 249, 'if (burst.nod) {'),
                ('native/core/arq/phy.cpp', 250, 'const auto& [meaning, key] = *burst.nod;'),
                ('native/core/arq/phy.cpp', 251, 'return nod::waveform('),
                ('native/core/arq/link.cpp', 745, 'std::optional<std::pair<int, nod::FamilyKey>> Station::nod_of(')]


def cited_line_errors(root, citations):
    """Citations whose token is not on the cited line as a whole token."""
    import re
    def edge(c):
        return r'\b' if c.isalnum() or c == '_' else ''
    errors = []
    for path, line, text in citations:
        lines = (root/path).read_text().splitlines()
        pattern = edge(text[0])+re.escape(text)+edge(text[-1])
        if not (0 < line <= len(lines) and re.search(pattern, lines[line-1])):
            errors.append((path, line, text))
    return errors


def test_peer_free_data2g_citation_matching_is_exact(tmp_path):
    (tmp_path/'native/core/arq').mkdir(parents=True)
    lines = ['']*760
    lines[744] = '// a node calls nod_of here'
    (tmp_path/'native/core/arq/link.cpp').write_text('\n'.join(lines))
    assert cited_line_errors(tmp_path, TX_CITATIONS[3:]) == TX_CITATIONS[3:]


def test_data2g_cited_lines_match_the_cached_release_tree():
    from single_impl.sources import cache
    root = cache()/'sources/data2g'
    if not root.is_dir():
        pytest.skip(f'needs the extracted release tree at {root}; run hfinterop --kit data2g setup')
    assert cited_line_errors(root, TX_CITATIONS) == []
    text = (ROOT/'data2g/tx.py').read_text()
    assert 'phy.cpp:249-251' in text and 'link.cpp:745' in text


def test_data2g_cached_archive_and_tree_match_the_pin():
    from data2g.build import pin
    from interop_kit import sha256
    from single_impl.sources import cache, digest, inventory
    p = pin()
    archive, root = cache()/'archives'/p['archive'], cache()/'sources/data2g'
    if not archive.is_file() and not root.is_dir():
        pytest.skip(f'needs {archive} or {root}')
    if archive.is_file():
        assert sha256(archive) == p['archive_sha256']
    if root.is_dir():
        assert digest(inventory(root)) == p['inventory_sha256']


def test_data2g_docs_name_its_python_package_plainly():
    for name in ('data2g/README.md', 'data2g/SEAMS.md'):
        text = (ROOT/name).read_text()
        assert 'Python reference' not in text and 'not an observed rate' not in text


def test_ion_wording_and_admission_stay_light():
    import sys
    from single_impl.contracts import admission, capability
    assert capability('ion')['reason'].startswith('Ion throughput cells require')
    sys.modules.pop('ion.qualification', None)
    assert admission('ion')['deferred_surfaces'] == {}
    assert 'ion.qualification' not in sys.modules


def test_a_shortened_native_round_still_writes_the_data2g_qualification(tmp_path,monkeypatch):
    import json
    from data2g import qualification as q
    from interop_kit import sha256
    from throughput_demand import COVERAGE,defect,produced,write_capture
    base=dict(binding='b'*64,python='/python',artifact='/artifact');out=tmp_path/'out'
    for name in ('native-demand','native-flow','tx-fixtures'):(out/name).mkdir(parents=True)
    (tmp_path/'cache/data2g').mkdir(parents=True)
    monkeypatch.setattr(q,'validate_base',lambda:base);monkeypatch.setattr(q,'cache',lambda:tmp_path/'cache')
    monkeypatch.setattr(q,'passed',lambda *args:None);monkeypatch.setattr(q,'verify_replay',lambda *args:None)
    rows=[dict(cap=cap,mode='n10',hint=0,duplicate=dup,bounded=200,reference=200,bounded_slots=3,reference_slots=3,rv_cycle=1)
          for cap in range(3) for dup in (False,True)]
    rows[0]['bounded']=199
    header=dict(kit='data2g',implementation=base['binding'],inventory=dict(hints=1,bandwidths=['500','1200','2300'],
                modes={str(cap):['n10'] for cap in range(3)}))
    for name in ('capture','replay'):write_capture(out/f'native-demand/{name}.jsonl',header,rows)
    demand=produced('data2g',out/'native-demand/capture.jsonl',out/'native-demand/replay.jsonl',200,COVERAGE)
    (out/'native-demand/round-demand.json').write_text(json.dumps(demand))
    captures=[]
    for k in range(2):
        path=out/f'native-flow/{k}.txt';path.write_text('FLOW 16384 4096 7\n');captures.append(dict(path=str(path),sha256=sha256(path)))
    (out/'native-flow/flow.json').write_text(json.dumps(dict(candidate_binding=base['binding'],host_pending=16384,
        native_arq=4096,short_offer_bytes=7,captures=captures)))
    manifest=[]
    def line(cap,hint,dup,control,seed,rv,prefix):
        manifest.append('\t'.join(map(str,(len(manifest),cap,'n10',hint,dup,int(control),seed,rv,64,json.dumps(dict(prefix_id=prefix)),800))))
    for r in rows:
        for prefix in (False,True):
            for control in (False,True):
                for seed in range(1 if control else 4):line(r['cap'],0,int(r['duplicate']),control,seed,0,prefix)
    for cap in range(3):
        for k in range(2):line(cap,-1,0,True,k,0,False)
        for k in range(20*2*8*8):line(cap,-2,0,True,k,0,False)
    (out/'tx-fixtures/manifest.tsv').write_text('\n'.join(manifest)+'\n')
    tx=dict(modes={str(bw):[dict(id='n10/0/0/0/0/0',kind='data',rate_ceiling_bps=100)] for bw in q.SETTINGS},
            bursts={str(bw):[dict(mode='n10/0/0/0/0/0',payload_bytes=64),dict(mode='n10/0/1/0/0/0',payload_bytes=80)] for bw in q.SETTINGS},
            shapes={str(bw):[] for bw in q.SETTINGS})
    monkeypatch.setattr(q,'inspect',lambda *args:tx);(out/'tx-fixtures/tx.json').write_text(json.dumps(tx))
    monkeypatch.setattr(q,'validate_admission',lambda r,d,bw,demand=True:
        __import__('throughput_admission').validate_demand(r,d,bw) if demand else [])
    r=q.admit(out)
    assert (tmp_path/'cache/data2g/throughput-qualified.json').exists()
    assert all(not e['path'].endswith('.run.lock') for e in r['evidence'])
    admission=r['admissions']['500'];d=q.descriptor(base)
    assert admission['feeder']['largest_burst_bytes']==80 and admission['feeder']['native_round_demand']==demand
    assert defect([admission,admission],[d,d],500)[0]=='native-round-demand-unverified'
    assert 'host-queue-round-shortened' in defect([admission,admission],[d,d],500)[1]


def test_data2g_replay_reserves_each_session_before_it_writes(tmp_path,monkeypatch):
    import shutil
    from pathlib import Path
    from types import SimpleNamespace
    from data2g import probes
    seen=[]
    monkeypatch.setattr(shutil,'disk_usage',lambda path:seen.append(Path(path)) or SimpleNamespace(free=probes.SESSION-1))
    with pytest.raises(ValueError,match='Data2G replay session needs'):probes.replay_once(tmp_path/'first',{},False)
    assert seen==[tmp_path] and not (tmp_path/'first').exists()
    assert probes.SESSION==3_754_400_000+1024**3
