// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
mod native;
use aether_link::{GrantedEngine, Action, TxFrame, State, Container};
use aetherd::air::{Air, HfAir, Listening};
use serde_json::{Value, json};
use std::{collections::VecDeque, ffi::{c_char, CStr}, slice};

struct Burst {frames: Vec<TxFrame>, earliest: Option<f64>, latest: Option<f64>, listen: bool, lead: f64}
struct Owner {
    engine: GrantedEngine, air: HfAir, sample: u64, stage: i32, pulled: usize,
    interval: usize, deaf: bool, tx: Vec<f32>, offset: usize, end: Option<u64>,
    pending: VecDeque<Burst>, events: Vec<Value>, admitted: u64, calibrated: bool, held_since: Option<u64>,
}
#[repr(C)]
pub struct Flow {sample: u64, host_pending: u64, native_arq: u64, admitted: u64,
    state: u64, next_sample: u64, tx_samples: u64}
impl Owner {
    fn drain(&mut self) {
        for action in self.engine.drain() {
            match action {
                Action::Transmit {frames, not_before, not_after, identifier_s, listen_first, lead_s, ..} => {
                    assert_eq!(identifier_s, 0.0);
                    self.pending.push_back(Burst {frames, earliest: not_before, latest: not_after, listen: listen_first, lead: lead_s});
                }
                Action::Deliver(data) => self.events.push(json!({"sample":self.sample,"data_hex":hex(&data)})),
                Action::Event {name, detail} => {
                    let state = match name {"connected"=>Some(3), "disconnected"=>Some(5), _=>None};
                    let mut event = json!({"event":"NATIVE-JOURNAL","sample":self.sample,"name":name,"detail":detail});
                    if let Some(s) = state {event["state"] = json!(s);}
                    self.events.push(event);
                }
            }
        }
        assert!(self.pending.len() <= 16 && self.events.len() <= 128);
        let (host, held) = self.engine.hfinterop_flow();
        assert!(host + held <= 65536);
    }
    fn start(&mut self) {
        let now = self.sample as f64 / 48000.0;
        while self.end.is_none() && !self.pending.is_empty() {
            let b = self.pending.front().unwrap();
            if b.earliest.is_some_and(|t| now + 1e-12 < t) {break;}
            if b.latest.is_some_and(|t| now > t + 1e-6) {
                self.pending.pop_front(); self.engine.on_tx_dropped(now); self.drain(); continue;
            }
            let own_start = b.frames.iter().any(|f| f.container == Container::Data
                && aether_link::frames::decode_data(&f.payload).ok().is_some_and(|(h, _)|
                    matches!(h.kind, aether_link::frames::DataKind::ConnectReq | aether_link::frames::DataKind::Probe)));
            if (b.listen || own_start) && (!self.air.sense().settled() || self.air.sense().busy(now)) {
                if let Some(last)=self.held_since {self.engine.on_tx_delayed((self.sample-last) as f64/48000.0);}
                self.held_since=Some(self.sample); break;
            }
            if let Some(last)=self.held_since.take() {
                self.engine.on_tx_delayed((self.sample-last) as f64/48000.0);
            }
            let b = self.pending.pop_front().unwrap();
            assert!(!b.frames.is_empty());
            let shapes: Vec<_> = b.frames.iter().map(|f| json!({"control":f.container==Container::Control,
                "mode":f.mode,"rv":f.rv,"floor":f.floor,"follows":f.follows,"bytes":f.payload.len()})).collect();
            let x = self.air.render(&b.frames, b.lead).unwrap().unwrap().audio;
            assert!(!x.is_empty() && x.len() <= 30*48000);
            self.events.push(json!({"event":"NATIVE-TX-SHAPE","sample":self.sample,"frames":shapes,"samples":x.len()}));
            self.tx = if self.calibrated {native::calibrated(x)} else {x}; self.offset = 0;
            self.end = Some(self.sample + self.tx.len() as u64);
        }
    }
    fn next(&self) -> u64 {
        let mut next = (self.sample/480+1)*480;
        if let Some(t)=self.engine.next_deadline() {
            let at=(t*48000.0).ceil() as u64;
            next=next.min(at.max(self.sample));
        }
        if let Some(end) = self.end {next=next.min(end);}
        if let Some(b) = self.pending.front() {
            if let Some(t) = b.earliest {let at=(t*48000.0).ceil() as u64; if at>self.sample {next=next.min(at);}}
        }
        next
    }
}
fn hex(data: &[u8]) -> String {data.iter().map(|b| format!("{b:02x}")).collect()}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn aether_new(call: *const c_char, bw: usize, gain: i32) -> *mut std::ffi::c_void {
    let call=unsafe {CStr::from_ptr(call)}.to_str().unwrap(); let air=native::air(bw);
    let engine=native::engine(call, &air, if call=="N0CALL" {1} else {2});
    Box::into_raw(Box::new(Owner {engine,air,sample:0,stage:-1,pulled:0,interval:0,deaf:false,
        tx:Vec::new(),offset:0,end:None,pending:VecDeque::new(),events:Vec::new(),admitted:0,calibrated:gain!=0,held_since:None})) as *mut _
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn aether_stage(ptr: *mut std::ffi::c_void, step: i32, at: u64, pcm: *const f32, n: usize) {
    let o=unsafe {&mut *(ptr as *mut Owner)}; assert!(n<=480);
    if step==0 {
        assert!((o.stage==-1 || o.stage==4) && at==o.sample+o.pulled as u64);
        o.deaf=o.end.is_some(); o.interval=o.pulled; o.sample=at; o.pulled=0; o.stage=-1;
        o.engine.hfinterop_at(at as f64/48000.0);
    }
    assert_eq!(at,o.sample); assert_eq!(step,o.stage+1); o.stage=step;
    let now=at as f64/48000.0;
    match step {
        1 => if o.end==Some(at) {
            assert_eq!(o.offset,o.tx.len());
            o.engine.on_tx_done(now,Some(now)); o.end=None; o.tx.clear(); o.offset=0;
        },
        2 => {
            assert_eq!(n,o.interval);
            let samples=if n==0 {&[]} else {unsafe {slice::from_raw_parts(pcm,n)}};
            let how=if o.deaf {Listening::Transmitting {past:0,playback_empty:false}} else {Listening::Hearing {sense:true}};
            o.air.take_block(samples,how,now);
            let heard=o.air.listen_next();
            for frame in heard.frames {
                if !frame.control && frame.rung.is_none() {continue;}
                o.air.sense_mut().explain(frame.start_s,frame.start_s+frame.length_s);
                if frame.ok() {o.air.sense_mut().mark_frame(now,frame.detect_confidence);}
                let f=native::Frame {heard:frame,decoder:o.air.decoder()}; o.engine.on_frame(&f,now);
            }
            for a in heard.arrivals {
                if a.floor || a.detect_confidence>=aether_phy::stream::TRUSTED_CONFIDENCE {
                    o.engine.on_preamble(a.start_s,now,Some(a.length_s));
                }
            }
        },
        4 => {
            for pass in 0..1024 {
                assert!(pass<1023,"native timer quiescence bound");
                o.engine.tick(now); o.drain(); o.start();
                if o.engine.next_deadline().is_none_or(|t| t>now+1e-9) {break;}
            }
        },
        _ => (),
    }
    o.drain();
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn aether_command(ptr: *mut std::ffi::c_void, cmd: i32, remote: *const c_char) {
    let o=unsafe {&mut *(ptr as *mut Owner)}; assert_eq!(o.stage,2);
    if cmd==0 {o.engine.connect(unsafe {CStr::from_ptr(remote)}.to_str().unwrap(),None).unwrap();}
    else {assert_eq!(cmd,1); o.engine.disconnect();} o.drain();
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn aether_offer(ptr: *mut std::ffi::c_void, data: *const u8, n: usize) -> usize {
    let o=unsafe {&mut *(ptr as *mut Owner)}; assert_eq!(o.stage,2); assert!(n>0 && n<=256);
    let (host,held)=o.engine.hfinterop_flow();
    if host+n>16384 || host+held+n>65536 {return 0;}
    o.engine.send(unsafe {slice::from_raw_parts(data,n)}); o.admitted+=n as u64; o.drain(); n
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn aether_flow(ptr: *mut std::ffi::c_void, flow: *mut Flow) {
    let o=unsafe {&mut *(ptr as *mut Owner)}; let (host,held)=o.engine.hfinterop_flow();
    let state=match o.engine.state() {State::Idle=>0, State::Connecting=>2, State::Connected=>3, State::Disconnecting=>4};
    unsafe {*flow=Flow {sample:o.sample,host_pending:host as u64,native_arq:held as u64,admitted:o.admitted,
        state,next_sample:o.next(),tx_samples:o.tx.len().saturating_sub(o.offset) as u64};}
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn aether_pull(ptr: *mut std::ffi::c_void, out: *mut f32, n: usize) {
    let o=unsafe {&mut *(ptr as *mut Owner)}; assert!(n>0 && n<=480 && o.stage==4 && o.pulled==0);
    assert!(o.sample+n as u64<=o.next()); let x=unsafe {slice::from_raw_parts_mut(out,n)};
    if o.end.is_some() {assert!(o.offset+n<=o.tx.len()); x.copy_from_slice(&o.tx[o.offset..o.offset+n]); o.offset+=n;}
    else {x.fill(0.0);} o.pulled=n;
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn aether_events(ptr: *mut std::ffi::c_void, out: *mut u8, cap: usize) -> usize {
    let o=unsafe {&mut *(ptr as *mut Owner)}; let raw=serde_json::to_vec(&std::mem::take(&mut o.events)).unwrap();
    assert!(raw.len()<=cap); unsafe {std::ptr::copy_nonoverlapping(raw.as_ptr(),out,raw.len());} raw.len()
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn aether_free(ptr: *mut std::ffi::c_void) {drop(unsafe {Box::from_raw(ptr as *mut Owner)});}
