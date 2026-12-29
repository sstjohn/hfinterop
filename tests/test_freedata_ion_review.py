# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Review regressions via unittest; tiny Rust seams require no modem build."""
import json
from pathlib import Path
import tempfile
import tarfile
import hashlib
import ast
import subprocess
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class ReviewFixes(unittest.TestCase):
    def test_f1_ion_playback_clock_before_callback(self, native_note=None):
        # Compile only the real stage entry point against a clock-only Node.
        # This is a tiny seam check, with no modem/DSP/native dependency build.
        source = (ROOT/'ion/bridge.rs').read_text()
        start = source.index('#[unsafe(no_mangle)]\npub unsafe extern "C" fn ion_stage(')
        end = source.index('#[unsafe(no_mangle)]', start+10)
        stage = source[start:end]
        fields = source[source.index('struct Owner {'):source.index('#[repr(C)]')]
        harness = r'''
use std::slice;
#[derive(Default)]
struct Node { clock:u64, anchor:u64, air:bool }
impl Node {
 fn on_air(&self)->bool { self.air }
 fn push_gap(&mut self,n:usize) { self.clock+=n as u64; }
 fn push_audio(&mut self,x:&[f32],_:f64) { self.clock+=x.len() as u64; }
 fn tx_done(&mut self,_:f64) { self.anchor=self.clock;self.air=false; }
 fn hfinterop_assert_tx_end(&self,at:u64) { assert_eq!((self.clock,self.anchor),(at,at)); }
 fn poll(&mut self,_:f64)->Option<Vec<f32>> { None }
 fn take_journal(&mut self)->Vec<String> { Vec::new() }
 fn take_plots(&mut self) {}
}
fn queues(_: &Node)->(usize,usize) { (0,0) }
fn calibrated(x:Vec<f32>)->Vec<f32> { x }
fn main() {
 for total in [480usize,997] {
  for part in [1usize,480] {
   let mut o:Owner=OWNER_INIT;
   o.node=Node{clock:0,anchor:0,air:true};
   o.tx=vec![0.0;total];o.offset=0;o.end=Some(total as u64);
   o.stage=4;o.sample=0;
   while o.sample<total as u64 {
    let n=part.min(total-o.sample as usize);
    o.pulled=n;o.offset+=n;
    let at=o.sample+n as u64;
    let pcm=vec![0.0;n];
    unsafe {
     ion_stage(&mut o as *mut _ as *mut _,0,at,std::ptr::null(),0);
     ion_stage(&mut o as *mut _ as *mut _,1,at,std::ptr::null(),0);
     ion_stage(&mut o as *mut _ as *mut _,2,at,pcm.as_ptr(),n);
     ion_stage(&mut o as *mut _ as *mut _,3,at,std::ptr::null(),0);
     ion_stage(&mut o as *mut _ as *mut _,4,at,std::ptr::null(),0);
    }
    assert_eq!(o.node.clock,at);
   }
   assert_eq!(o.node.anchor,total as u64,"Go-end anchor is behind playback");
  }
 }
}
'''
        # Generate a safe initializer from the bridge's current Owner fields.
        values = dict(node='Node::default()',sample='0',stage='-1',tx='Vec::new()',offset='0',end='None',
                      deaf='false',pulled='0',admitted='0',calibrated='false',completed='false',journal='Vec::new()',interval='0')
        names=[line.strip().split(':')[0] for line in fields.splitlines()[1:] if ':' in line]
        init='Owner {'+','.join(name+':'+values[name] for name in names)+'}'
        harness=harness.replace('OWNER_INIT',init)
        if native_note is not None:
            native = r'''
const FS:f64=48000.0;
struct Listen { after_tx_s:f64 }
struct Cur { searched:bool }
#[derive(Default)]
struct Track { seeded:f64 }
impl Track {
 fn anchors(&self)->usize { 0 }
 fn seed(&mut self,_:f64,at:f64) { self.seeded=at; }
}
struct Acq { clock:u64,last_tx_end:Option<u64>,listen:Option<Listen>,k:u32,track:Track,cur:Option<Cur> }
impl Acq { NATIVE_NOTE }
'''.replace('NATIVE_NOTE',native_note)
            harness=native+harness.replace('self.anchor=self.clock;self.air=false;',
                'let mut acq=Acq { clock:self.clock,last_tx_end:None,listen:Some(Listen{after_tx_s:0.125}),k:0,track:Track::default(),cur:None };'
                'acq.note_tx_end(None);self.anchor=acq.last_tx_end.unwrap();'
                'assert_eq!(acq.track.seeded,self.anchor as f64+6000.0);self.air=false;')
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/'clock.rs';exe=Path(tmp)/'clock'
            src.write_text(fields+stage+harness)
            built=subprocess.run(['rustc','--edition=2024','-Awarnings',str(src),'-o',str(exe)],capture_output=True,text=True)
            self.assertEqual(built.returncode,0,built.stderr)
            ran=subprocess.run([str(exe)],capture_output=True,text=True)
            self.assertEqual(ran.returncode,0,ran.stderr)
        self.assertIn('hfinterop_assert_tx_end(at)',source)

    def test_f1_pinned_native_go_end_anchor(self):
        from single_impl.sources import cache
        from ion.build import pin
        p=pin();archive=cache()/'archives'/p['archive']
        if not archive.is_file():self.skipTest('offline pinned Ion archive absent')
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),p['archive_sha256'])
        with tarfile.open(archive) as tar:
            source=tar.extractfile('crates/ion/src/link/stream/acq.rs').read().decode()
        start=source.index('    pub fn note_tx_end(');brace=source.index('{',start);depth=1;end=brace+1
        while depth:
            depth += (source[end]=='{')-(source[end]=='}');end+=1
        self.test_f1_ion_playback_clock_before_callback(source[start:end])

    def test_f2_setting_inventory_and_aggregation(self):
        from freedata.qualification import setting_inventory
        from throughput_admission import occupied_bandwidth
        modes = [dict(id=str(i), kind='control' if i<2 else 'data',
                      bandwidth_hz=0 if i<2 else (250,500,1700,2438)[i-2]) for i in range(6)]
        bursts = [dict(mode=str(i), width_hz=w) for i,w in enumerate((700,600,300,800,1800,2500))]
        for bw, ids, width in ((250,['0','1','2'],700), (500,['0','1','2','3'],800),
                               (1700,['0','1','2','3','4'],1800), (2438,[str(i) for i in range(6)],2500)):
            enabled, captures = setting_inventory(dict(modes=modes,bursts=bursts), bw)
            self.assertEqual([m['id'] for m in enabled], ids)
            self.assertEqual(occupied_bandwidth([dict(bursts=captures)]*2)['occupied_bandwidth_hz'], width)

    def test_f2_pinned_negotiation_inventory(self):
        from single_impl.sources import cache
        from freedata.tx import native_inventory
        source=cache()/'sources/freedata/freedata_server'
        if not source.is_dir():self.skipTest('offline pinned FreeDATA source absent')
        # Execute just the pinned enum and speed table, avoiding native imports.
        from enum import Enum
        tree=ast.parse((source/'codec2.py').read_text())
        context=dict(Enum=Enum)
        enums=[n for n in tree.body if isinstance(n,ast.ClassDef) and n.name in ('FREEDV_MODE','FREEDV_MODE_USED_SLOTS')]
        exec(compile(ast.Module(body=enums,type_ignores=[]),'<pinned modes>','exec'),context)
        cls=next(n for n in ast.parse((source/'arq_session.py').read_text()).body if isinstance(n,ast.ClassDef) and n.name=='ARQSession')
        table=next(n for n in cls.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='SPEED_LEVEL_DICT' for t in n.targets))
        exec(compile(ast.Module(body=[table],type_ignores=[]),'<pinned speed table>','exec'),context)
        rows=native_inventory(NS(FREEDV_MODE=context['FREEDV_MODE']),NS(SPEED_LEVEL_DICT=context['SPEED_LEVEL_DICT']))
        self.assertEqual([(r['mode'].value,r['kind'],r['bandwidth_hz']) for r in rows],
                         [(19,'control',0),(20,'control',0),(18,'data',250),(21500,'data',500),(10,'data',1700),(2124381,'data',2438)])
        for bw,count in ((250,3),(500,4),(1700,5),(2438,6)):
            self.assertEqual(sum(r['kind']=='control' or r['bandwidth_hz']<=bw for r in rows),count)

    def test_f3_idle_gap_does_not_latch_pair_closure(self):
        from freedata.endpoint import Endpoint
        states = {s:dict(sample=100,host_pending=0,native_arq=0,drained=True) for s in 'AB'}
        states['A']['host_pending']=512; states['A']['drained']=False
        class Pipe:
            def request(self, request, *args):
                return (states['B'] if request['op']=='flow' else []), b''
        receiver=Endpoint.__new__(Endpoint);receiver.pipe=Pipe();receiver.draining=True
        receiver.disconnected_sample=None;receiver.events=lambda rows:None
        sender=NS(disconnected_sample=None,terminal_type=None)
        receiver.terminal_type=None
        receiver.stage('TIMERS',100)
        self.assertIsNone(receiver.disconnected_sample)
        from throughput_runner import finish_message_drain
        ends=dict(A=sender,B=receiver)
        self.assertFalse(finish_message_drain(ends,states,100))
        # Queued next message has entered backoff, then incoming IRS is active;
        # retirement continues on the far side of the close deadline.
        for at, remaining, active in ((580,256,True),(1060,128,False),(1540,0,True)):
            states['A'].update(sample=at,host_pending=remaining,drained=remaining==0)
            states['B'].update(sample=at,drained=not active)
            self.assertFalse(finish_message_drain(ends,states,at))
            self.assertTrue(all(e.disconnected_sample is None for e in ends.values()))
        states['B'].update(sample=2020,drained=True);states['A']['sample']=2020
        self.assertTrue(finish_message_drain(ends,states,2020))
        self.assertEqual([e.disconnected_sample for e in ends.values()],[2020,2020])

    def test_f3_runner_drains_reserved_messages_across_close_deadline(self):
        import numpy as np
        import throughput_runner as runner
        from interop_sweep import expand
        from single_impl.contracts import KITS
        from throughput_plan import profile
        d=dict(status='ready',reason=None,surface=KITS['freedata']['surface'],source_receipt={},calibration={},
               bandwidths_hz=[250],worker=dict(kind='freedata-sample-ipc',clock_contract='staged-sample/1',host_stage=True))
        spec=dict(schema='hfinterop.sweep/1',protocol=KITS['freedata']['protocol'],stations=['freedata'],pairs=[['freedata','freedata']],callers=['A'],
                  bandwidths_hz=[250],bandwidth_policy='forced-both',scenarios=['smoke-bidi'],root_seed_hex='12'*16,
                  replicates=1,realization_group='review',disk_budget_bytes=10**12,channel=dict(conditions=[dict(model='identity/1',noise_enabled=False)]))
        endpoints={};close_request=[]
        class Endpoint:
            sample_quantum=1;host_pipe=False;message_sessions=True
            cleanup_status='ok';terminal_type=None;disconnected_sample=None;next_event=None
            connected_sample=48000;pending=admitted=0
            def __init__(endpoint,descriptor,cell,side,root,emit):
                endpoint.side=side;endpoint.got=bytearray();endpoint.descriptor=descriptor;endpoints[side]=endpoint
            def stage(endpoint,*args):pass
            def command(endpoint,command,at):
                if command=='DRAIN' and not close_request:close_request.append(at)
            def barrier(endpoint,at):pass
            def pull_tx(endpoint,count,at):return np.zeros(count)
            def close(endpoint):pass
            def snapshot(endpoint,at):
                pending=endpoint.pending
                if endpoint.side=='A' and at>=96000:
                    pending=512 if not close_request or at<=close_request[0]+480 else 256
                    if close_request and at>=close_request[0]+7200:pending=0
                # Receiver is idle during queued/backoff gaps. It later handles
                # another incoming session before both sides finally drain.
                active=bool(endpoint.side=='B' and close_request and 480<at-close_request[0]<7200)
                return dict(sample=at,host_pending=pending,native_arq=0,native_free=16384-pending,
                            admitted=endpoint.admitted,drained=not pending and not active)
            def offer(endpoint,data,offset,at):
                endpoint.pending+=len(data);endpoint.admitted+=len(data)
                return dict(accepted=len(data),host_ack_sample=at,admission_sample=at)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            admission=dict(feeder=dict(native_round_demand=dict(maximum_bytes=256)))
            with patch('sweep_backends.resolve',return_value=d):cell=expand(spec,operation='throughput')['cells'][0]
            r=cell['resolved'];r.update(directions=['A->B'],workload=profile('smoke')|dict(post_close_seconds=.1),
                observation_samples=96000,capture_samples=144000,throughput_admissions=[admission]*2,
                comparison=dict(blocked_reasons=[]),deadlines=dict(connect_seconds=.5,close_seconds=.1,wall_seconds=60,cleanup_seconds=1))
            with (patch.object(runner,'endpoint_class',return_value=Endpoint),patch.object(runner,'revalidate'),
                  patch.object(runner,'demand_defect',return_value=None)):
                row=runner.observe(cell,root,{})
            self.assertEqual(row['infrastructure_status'],'ok',row.get('reason'))
            self.assertEqual(row['close_status'],'draining-at-cutoff')
            self.assertEqual(row['close_deadline_status'],'administrative-deadline')
            self.assertTrue(row['close']['late_completion'])
            self.assertEqual(set(row['close']['disconnected_samples'].values()),{103201})
            self.assertEqual(row['close']['queues_at_wait_end']['A']['host_pending'],256)
            offers=[json.loads(line)['sample'] for line in (root/'events.jsonl').read_text().splitlines()
                    if json.loads(line)['event']=='HOST-OFFER']
            self.assertLess(max(offers),96000)

    def test_f4_qualified_ordinary_dispatch_is_explicitly_excluded(self):
        from single_impl.contracts import KITS
        from interop_sweep import expand
        from sweep_runner import execute_observation
        from contextlib import ExitStack
        for kit in ('freedata','ion'):
            d=dict(status='ready',reason=None,surface=KITS[kit]['surface'],source_receipt={},calibration={},bandwidths_hz=KITS[kit]['settings'],worker=dict(kind=kit+'-sample-ipc',clock_contract='staged-sample/1'))
            spec=dict(schema='hfinterop.sweep/1',protocol=KITS[kit]['protocol'],stations=[kit],pairs=[[kit,kit]],callers=['A'],
                      bandwidths_hz=[KITS[kit]['settings'][0]],bandwidth_policy='forced-both',scenarios=['smoke-bidi'],
                      root_seed_hex='12'*16,replicates=1,realization_group='review',disk_budget_bytes=10**12,channel=dict(conditions=[dict(model='identity/1',noise_enabled=False)]))
            # FreeDATA serves throughput only; an Ion contact cell waits on a current qualification instead.
            with patch('sweep_backends.resolve',return_value=d),patch('sweep_backends.contact_unqualified',return_value=kit=='ion'):
                cell=expand(spec)['cells'][0]
                with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack, patch('sweep_runner.revalidate'), patch('sweep_runner.ProcessEndpoint',side_effect=AssertionError('incompatible dispatch')):
                    row=execute_observation(cell,Path(tmp),{},stack)
            self.assertEqual(cell['capability']['reason_code'],'throughput-only' if kit=='freedata' else 'native-qualification-required')
            self.assertEqual(row['infrastructure_status'],'not-applicable')
            self.assertIn('throughput' if kit=='freedata' else 'qualification',row['reason'])
            with patch('sweep_backends.resolve',return_value=d):
                self.assertEqual(expand(spec,operation='throughput')['cells'][0]['capability']['status'],'ready')

    def test_f5_clock_change_invalidates_existing_receipt(self):
        import single_impl.sources as sources
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'single_impl').mkdir();(root/'freedata').mkdir()
            for name in sources.adapter_identity('freedata'):
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('before')
            # Add clock even on the old implementation, where it isn't bound.
            (root/'sweep_runner.py').write_text('before')
            with patch.object(sources,'ROOT',root):
                identity=sources.adapter_identity('freedata')
                self.assertIn('sweep_runner.py',identity,'shared sample clock is not bound')
                record=dict(platform='review',adapter=identity)
                receipt_root=root/'cache';(receipt_root/'freedata').mkdir(parents=True)
                (receipt_root/'freedata/build.json').write_text(json.dumps(record))
                (receipt_root/'freedata/throughput-qualified.json').write_text('{}')
                (root/'sweep_runner.py').write_text('changed clock stage ordering')
                with patch.object(sources,'cache',return_value=receipt_root), patch.object(sources.platform,'system',return_value='Linux'), patch.object(sources.platform,'platform',return_value='review'):
                    import freedata.qualification as qualification
                    with patch.object(qualification,'validate_base',side_effect=sources.validate):
                        with self.assertRaisesRegex(RuntimeError,'adapter receipt differs'):
                            qualification.validate()

    def test_shared_feeder_tops_up_after_inline_framing(self):
        from throughput_workload import Feeder,Payload,HIGH
        class Endpoint:
            pending=arq=admitted=0
            def snapshot(self,at):
                return dict(sample=at,host_pending=self.pending,native_arq=self.arq,admitted=self.admitted,native_free=65536-self.pending-self.arq)
            def offer(self,data,offset,at):
                self.admitted+=len(data)
                if not self.arq:self.arq+=len(data)
                else:self.pending+=len(data)
                return dict(accepted=len(data),host_ack_sample=at,admission_sample=at)
        endpoint=Endpoint();feeder=Feeder(Payload('A',100000),endpoint,lambda e:None,native_bound=65536)
        for _ in range(3):
            feeder.stage(0,deadline=480)
            self.assertEqual(endpoint.pending,HIGH,'HOST round did not top up to HIGH')
            endpoint.arq+=256;endpoint.pending-=256

    def test_shared_host_rounds_at_same_sample_refill_before_each_round(self):
        import numpy as np
        from sweep_runner import SampleClock
        from throughput_workload import Feeder,Payload,HIGH
        class Endpoint:
            sample_quantum=1
            descriptor=dict(worker=dict(host_stage=True))
            next_event=None
            pending=arq=admitted=0
            def stage(endpoint,stage,at,samples=None):
                if stage=='HOST':
                    self.assertEqual(endpoint.pending,HIGH)
                    endpoint.pending-=256;endpoint.arq+=256
            def barrier(endpoint,at):pass
            def snapshot(endpoint,at):
                return dict(sample=at,host_pending=endpoint.pending,native_arq=endpoint.arq,
                            native_free=65536-endpoint.pending-endpoint.arq,admitted=endpoint.admitted)
            def offer(endpoint,data,offset,at):
                endpoint.pending+=len(data);endpoint.admitted+=len(data)
                return dict(accepted=len(data),host_ack_sample=at,admission_sample=at)
        endpoint=Endpoint();peer=NS(stage=lambda *args:None,barrier=lambda at:None,next_event=None)
        clock=SampleClock(dict(A=endpoint,B=peer),NS(ab=NS(clock_enabled=False)))
        feeder=Feeder(Payload('A',100000),endpoint,lambda event:None,native_bound=65536)
        clock.before_host=lambda:feeder.stage(clock.now,deadline=480)
        clock.after_host=lambda:feeder.settle(clock.now)
        for _ in range(3):
            # A staged driver may schedule another native HOST round without
            # moving audio time. Every dispatched round must receive a top-up.
            clock.finished=False
            clock.finish()
        self.assertEqual((endpoint.arq,feeder.offered),(768,HIGH+512))
        # Finish is idempotent; a completed barrier cannot dispatch extra work.
        clock.finish();self.assertEqual(endpoint.arq,768)


if __name__=='__main__': unittest.main()
