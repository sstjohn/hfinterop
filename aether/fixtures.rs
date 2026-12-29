// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
mod native;
mod wire;
use aether_link::{Container, GrantedEngine, TxFrame};
use aether_phy::{BasebandToAudio, Complex, Modem};
use aetherd::air::Air;
use serde_json::{json, Value};
use std::path::Path;

/// A round's room before its data: none, or a control frame of either family (floor or not).
const CONTROLS: [Option<bool>; 3] = [None, Some(false), Some(true)];
fn room(a: &aetherd::air::HfAir, control: Option<bool>) -> f64 {
    29.0-control.map_or(0.0,|floor| a.timing().control_frame_s_for(floor))
}
fn round(bw: usize, peer: u8, mode: usize, count: usize, retry: usize, room: f64, available: usize) -> (usize,Vec<TxFrame>,(usize,usize)) {
    let a=native::air(bw); let mut e=native::engine("N0CALL",&a,1);
    e.hfinterop_session(peer);
    // The native configured round count covers every smaller granted count too.
    e.hfinterop_limit(count);
    let (used,frames)=e.hfinterop_round(mode,available,0,retry,room);
    (used,frames,e.hfinterop_flow())
}
/// The redundancy versions a native data frame is ever sent at.
fn rvs() -> Vec<u8> {
    let mut rvs=GrantedEngine::hfinterop_rv_sequence().to_vec(); rvs.sort(); rvs.dedup(); rvs
}
/// Each air's rungs, the most data frames a round of its largest session carries, and the
/// redundancy versions and control rooms its trains are rendered at.
fn sessions() -> Value {
    json!([500,2300].map(|bw| {
        let a=native::air(bw); let (_,_,limit)=native::engine("N0CALL",&a,1).hfinterop_session(a.capabilities(0));
        json!({"bw":bw,"rungs":a.ladder().len(),"max_data":limit,"rvs":rvs(),"controls":CONTROLS.len()})
    }))
}
fn main() {
    let args:Vec<_>=std::env::args().collect();
    match args[1].as_str() {
        "sessions" => println!("{}",sessions()),
        "demand" => {
            // The n-th retransmission goes at the n-th redundancy version of the native sequence.
            let sequence=GrantedEngine::hfinterop_rv_sequence();
            let (retries,policies)=(sequence.len(),CONTROLS.len());
            let (mut sessions,mut rows)=(Vec::new(),Vec::new());
            for bw in [500,2300] {
                let a=native::air(bw); let own=a.capabilities(0);
                // A peer without the dense rungs, then one offering all this air does.
                for peer in [own & !aether_link::frames::CAP_FAST,own] {
                    let (fast,rungs,limit)=native::engine("N0CALL",&a,1).hfinterop_session(peer);
                    let session=json!({"bw":bw,"fast":fast,"rungs":rungs,"max_data":limit});
                    if sessions.contains(&session) {continue;}
                    sessions.push(session);
                    for mode in 0..rungs {for count in 1..=limit {for retry in 0..retries {for policy in 0..policies {
                        let room=room(&a,CONTROLS[policy]);
                        let (bounded,bf,_)=round(bw,peer,mode,count,retry,room,16384);
                        let (reference,rf,_)=round(bw,peer,mode,count,retry,room,65536);
                        rows.push(json!({"bw":bw,"fast":fast,"mode":mode,"count":count,"retry":retry,"policy":policy,
                            "bounded":bounded,"reference":reference,"bounded_frames":wire::pack(&bf),"reference_frames":wire::pack(&rf)}));
                    }}}}
                }
            }
            println!("{}",json!({"inventory":{"sessions":sessions,"rv_sequence":sequence,"policies":policies},"rows":rows}));
        },
        "flow" => {
            let a=native::air(2300); let mut e=native::engine("N0CALL",&a,1);
            for _ in 0..64 {e.send(&[89;256]);}
            assert_eq!(e.hfinterop_flow(),(16384,0));
            for i in 0..100 {e.tick(i as f64);assert_eq!(e.hfinterop_flow(),(16384,0));}
            let (_,_,held)=round(2300,0,a.info().rungs-1,6,0,29.0,16384);
            assert!(held.1>0 && held.0+held.1==16384);
            let (_,frames)=e.hfinterop_round(a.info().rungs-1,0,0,0,29.0);
            assert!(!frames.is_empty()); let (host,arq)=e.hfinterop_flow();
            e.send(&vec![103;16384-host]);assert_eq!(e.hfinterop_flow(),(16384,arq));
            e.send(&[1;7]);assert_eq!(e.hfinterop_flow(),(16391,arq));
            println!("{}",json!({"host_pending":16384,"native_arq":arq,"short_offer_bytes":7}));
        },
        "tx" => {
            let root=Path::new(&args[2]); std::fs::create_dir(root).unwrap(); let mut rows=Vec::new();let mut omitted=Vec::new();
            std::fs::write(root.join("catalog.json"),serde_json::to_vec(&wire::catalog()).unwrap()).unwrap();
            let sessions=sessions();
            std::fs::write(root.join("sessions.json"),serde_json::to_vec(&sessions).unwrap()).unwrap();
            for session in sessions.as_array().unwrap() {
                let bw=session["bw"].as_u64().unwrap() as usize; let limit=session["max_data"].as_u64().unwrap() as usize;
                let air=native::air(bw); let ladder=air.ladder();
                let mut modem=Modem::new(aetherd::station::params_for(bw).unwrap(),false);
                for mode in 0..ladder.len() {for rv in rvs() {for count in 1..=limit {for control in 0..CONTROLS.len() {for seed in 0..4 {
                    let mut frames=Vec::new();
                    if let Some(floor)=CONTROLS[control] {frames.push(TxFrame {level_qdb:0,relay:false,container:Container::Control,payload:vec![seed;7],mode:0,rv:0,floor,follows:0});}
                    for index in 0..count {
                        frames.push(TxFrame {level_qdb:0,relay:false,container:Container::Data,mode,rv,floor:false,
                            follows:(count-index-1).min(3) as u8,
                            payload:(0..ladder[mode].payload_bytes).map(|i| (i*73+i/251+seed as usize*41) as u8).collect()});
                    }
                    let seconds: f64=frames.iter().map(|f| air.timing().frame_s(f)).sum();
                    let id=format!("{bw}-{mode}-{rv}-{count}-{control}-{seed}");
                    if seconds>29.0 {omitted.push(id);continue;}
                    rows.push(planned(&id,bw,seed,&frames,&mut modem));
                }}}}}
                // A call's try in both families: the robust OFDM frame announcing the floor frame.
                let call=native::engine("N0CALL",&air,1);
                for seed in 0..4 {
                    let frames=[(call.robust_mode(false),1),(call.robust_mode(true),0)].map(|(mode,follows)| TxFrame {level_qdb:0,relay:false,
                        container:Container::Data,mode,rv:0,floor:false,follows,
                        payload:(0..ladder[mode].payload_bytes).map(|i| (i*73+i/251+seed as usize*41) as u8).collect()});
                    rows.push(planned(&format!("{bw}-connect-{seed}"),bw,seed,&frames,&mut modem));
                }
                for floor in [false,true] {for seed in 0..4 {
                    let frames=[TxFrame {level_qdb:0,relay:false,container:Container::Control,payload:vec![seed;7],mode:0,rv:0,floor,follows:0}];
                    rows.push(planned(&format!("{bw}-control-{floor}-{seed}"),bw,seed,&frames,&mut modem));
                }}
            }
            std::fs::write(root.join("omitted.json"),serde_json::to_vec(&omitted).unwrap()).unwrap();
            std::fs::write(root.join("manifest.json"),serde_json::to_vec(&rows).unwrap()).unwrap();
        },
        "render" => {
            // A range of the manifest into DEST, so the bench can measure and drop each batch before the next.
            let root=Path::new(&args[2]); let (first,end):(usize,usize)=(args[3].parse().unwrap(),args[4].parse().unwrap());
            let manifest:Vec<Value>=serde_json::from_slice(&std::fs::read(root.join("manifest.json")).unwrap()).unwrap();
            let root=Path::new(&args[5]);
            let mut a=native::air(500); let mut b=native::air(2300);
            for row in &manifest[first..end] {
                let id=row["id"].as_str().unwrap(); let bw=row["bw"].as_u64().unwrap() as usize;
                let air=if bw==500 {&mut a} else {&mut b};
                let x=air.render(&wire::unpack(&row["frames"]),0.0).unwrap().unwrap().audio;
                let cal=native::calibrated(x.clone());
                wire::pcm(&root.join(format!("{id}.staged.f32le")),&x);
                wire::pcm(&root.join(format!("{id}.cal.f32le")),&cal);
                if row["seed"]==0 {
                    std::fs::write(root.join(format!("{id}.rx.json")),serde_json::to_vec(&wire::receive(bw,&cal)).unwrap()).unwrap();
                }
            }
        },
        "compose" => {
            let root=Path::new(&args[2]); let mut rows=Vec::new();
            for bw in [500,2300] {
                let params=aetherd::station::params_for(bw).unwrap();
                let air=native::air(bw); let ladder=air.ladder(); let timing=air.timing();
                let call=native::engine("N0CALL",&air,1);
                let mut random=Draw(0x9e37_79b9_7f4a_7c15^bw as u64);
                for (index,(kind,spec)) in sample(&mut random,timing.floor_modes,ladder.len(),&rvs(),(call.robust_mode(false),call.robust_mode(true))).into_iter().enumerate() {
                    let mut frames: Vec<TxFrame>=spec.iter().enumerate().map(|(k,&(control,mode,rv,floor))| TxFrame {level_qdb:0,relay:false,
                        container:if control {Container::Control} else {Container::Data},mode,rv,floor,follows:0,
                        payload:(0..if control {7} else {ladder[mode].payload_bytes}).map(|i| (i*73+k*29+index*41) as u8).collect()}).collect();
                    while frames.len()>1 && frames.iter().map(|f| timing.frame_s(f)).sum::<f64>()>29.0 {frames.pop();}
                    let data=frames.iter().filter(|f| f.container==Container::Data).count();
                    for (after,f) in frames.iter_mut().filter(|f| f.container==Container::Data).enumerate() {f.follows=(data-after-1).min(3) as u8;}
                    let whole=native::air(bw).render(&frames,0.0).unwrap().unwrap().audio;
                    let mut modem=Modem::new(params,false);
                    let parts: Vec<Vec<Complex>>=frames.iter().map(|f| baseband(&mut modem,f)).collect();
                    let joined=parts.concat();
                    let mut sum=vec![0.0f64;whole.len()]; let mut at=0;
                    for part in &parts {
                        let mut alone=vec![(0.0,0.0);joined.len()]; alone[at..at+part.len()].copy_from_slice(part); at+=part.len();
                        let mut chain=BasebandToAudio::new(params); let mut x=chain.process(&alone); x.extend(chain.flush());
                        for (s,v) in sum.iter_mut().zip(x) {*s+=f64::from(v);}
                    }
                    let error=whole.iter().zip(&sum).fold(0.0f64,|a,(w,s)| a.max((f64::from(*w)-s).abs()));
                    let peak=whole.iter().fold(0.0f32,|a,v| a.max(v.abs()));
                    let id=format!("compose-{bw}-{index}");
                    wire::pcm(&root.join(format!("{id}.cal.f32le")),&native::calibrated(whole.clone()));
                    rows.push(json!({"id":id,"bw":bw,"kind":kind,"frames":wire::pack(&frames),"baseband":parts.iter().map(Vec::len).collect::<Vec<_>>(),
                        "samples":whole.len(),"max_abs_error":error,"peak":peak}));
                }
            }
            std::fs::write(root.join("compose.json"),serde_json::to_vec(&rows).unwrap()).unwrap();
        },
        _ => panic!("expected sessions, demand, flow, tx, render or compose"),
    }
}
fn baseband(modem:&mut Modem,f:&TxFrame) -> Vec<Complex> {
    match f.container {
        Container::Data => modem.rung_burst_following(&f.payload,f.mode,f.rv,f.follows).unwrap(),
        Container::Control => modem.control_burst_of(&f.payload,f.rv,f.floor).unwrap(),
    }
}
/// A fixed generator, so every qualification renders the same composition sample.
struct Draw(u64);
impl Draw {
    fn below(&mut self,n:usize) -> usize {
        self.0^=self.0<<13; self.0^=self.0>>7; self.0^=self.0<<17;
        (self.0%n as u64) as usize
    }
}
type Spec=(bool,usize,u8,bool);
/// Mixed trains as the engine sends them: a probe one rung up ahead of the burst rung, frames
/// retransmitted at their recorded rung and an rv of the native sequence, the floor family at mixed rv, and
/// the connect try.
fn sample(r:&mut Draw,floor:usize,rungs:usize,rvs:&[u8],(ofdm,tone):(usize,usize)) -> Vec<(&'static str,Vec<Spec>)> {
    let control=|r:&mut Draw| match r.below(3) {0=>None,c=>Some((true,0,0,c==2))};
    let mut trains=Vec::new();
    for _ in 0..4 {
        let mode=floor+r.below(rungs-floor-1); let mut spec: Vec<Spec>=control(r).into_iter().collect();
        spec.push((false,mode+1,0,false));
        for _ in 0..1+r.below(5) {spec.push((false,mode,0,false));}
        trains.push(("probe",spec));
    }
    for _ in 0..4 {
        let mut spec: Vec<Spec>=control(r).into_iter().collect();
        for _ in 0..2+r.below(5) {spec.push((false,floor+r.below(rungs-floor),rvs[r.below(rvs.len())],false));}
        trains.push(("retransmission",spec));
    }
    for _ in 0..2 {
        let mut spec: Vec<Spec>=vec![(true,0,0,true)];
        for _ in 0..1+r.below(3) {spec.push((false,r.below(floor),rvs[r.below(rvs.len())],false));}
        trains.push(("floor",spec));
    }
    trains.push(("connect",vec![(false,ofdm,0,false),(false,tone,0,false)]));
    trains
}
fn planned(id:&str,bw:usize,seed:u8,frames:&[TxFrame],modem:&mut Modem) -> Value {
    let lengths: Vec<usize>=frames.iter().map(|f| baseband(modem,f).len()).collect();
    json!({"id":id,"bw":bw,"seed":seed,"frames":wire::pack(frames),"baseband":lengths})
}
