// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
//! Sample-clock driver for the native renderer, hearing and link runners.
use std::collections::VecDeque;
use std::io::{self, BufRead, Read, Write};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use verityrf_audio::InputCore;
use verityrf_host::hearing::Ear;
use verityrf_host::iface::*;
use verityrf_host::modem_dsp::ModemDsp;
use verityrf_host::runner::{Caller, Listener};

#[derive(Default)]
struct State {
    n: usize, parked: bool, commands: VecDeque<String>, events: Vec<String>,
    audio: Vec<(usize, Vec<f32>)>, due: Vec<(usize, String)>, idle: bool,
}
struct Shared { state: Mutex<State>, cv: Condvar, core: Mutex<InputCore> }
impl Shared {
    fn lock(&self) -> MutexGuard<'_, State> { self.state.lock().unwrap() }
    fn now(&self) -> f64 { self.lock().n as f64 / 48000.0 }
    fn event(&self, s: String) { self.lock().events.push(s); }
    fn pending(&self) -> bool { !self.lock().commands.is_empty() }
    fn wait_until(&self, n: usize, interrupt: bool) {
        let mut s = self.lock();
        while s.n < n && !(interrupt && !s.commands.is_empty()) {
            s.parked = true;
            self.cv.notify_all();
            s = self.cv.wait(s).unwrap();
        }
    }
}
impl Ear for Shared {
    type Core<'a> = MutexGuard<'a, InputCore>;
    fn core(&self) -> Self::Core<'_> { self.core.lock().unwrap() }
    fn now(&self) -> f64 { self.now() }
    fn wait(&self, n: i64, timeout: f64) -> bool {
        let until = n.max(0).min(((self.now()+timeout)*48000.0).ceil() as i64) as usize;
        self.wait_until(until, true);
        self.lock().n >= n.max(0) as usize
    }
    fn limits(&self) -> bool { false }
}
struct Clock;
impl StreamClock for Clock {
    fn time_of(&self, n: i64) -> f64 { n as f64 / 48000.0 }
    fn sample_at(&self, t: f64) -> i64 { (t*48000.0).round() as i64 }
}
fn hex(bytes: &[u8]) -> String { bytes.iter().map(|b| format!("{b:02x}")).collect() }
fn unhex(s: &str) -> Vec<u8> {
    assert!(s.len()%2==0);
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i+2],16).unwrap()).collect()
}
fn params(bw: u32, call: &str, remote: &str, comp: &str) -> LinkParams {
    LinkParams { mycalls: vec![call.into()], src: call.into(), dst: remote.into(), bw,
        compression: match comp { "OFF"=>Compression::Off, "TEXT"=>Compression::Text,
            "FILES"=>Compression::Files, _=>panic!("bad compression") },
        cwid: false, two_rounds: false, cw_id_any: false, chat: false, tries: 3,
        request_extra: 0.0, turnaround: verityrf_host::protocol::LISTENER_TURNAROUND, steer: None }
}
fn machine(p: &LinkParams, caller: bool) -> Box<dyn LinkMachine> {
    if caller { Caller::machine(p.clone(), Arc::new(Clock)) }
    else { Listener::machine(p.clone(), Arc::new(Clock)) }
}
fn driver(s: Arc<Shared>, p: LinkParams) {
    let mut dsp = ModemDsp::default();
    dsp.warm = false;
    dsp.set_mode(p.bw);
    let mut m = machine(&p, false);
    let mut actions: VecDeque<_> = m.on_event(LinkEvent::Start, s.now()).into();
    let mut pending = Vec::new();
    let mut held = Vec::new();
    loop {
        let command = s.lock().commands.pop_front();
        if let Some(cmd) = command {
            let mut words = cmd.split_whitespace();
            let ev = match words.next().unwrap() {
                "CONNECT" => {
                    dsp.link(&LinkSetup { caller:p.src.clone(),listener:p.dst.clone(),bw:p.bw,we_call:true,others:vec![] });
                    m = machine(&p, true);
                    actions.clear(); pending.clear(); held.clear();
                    s.lock().idle = false;
                    Some(LinkEvent::Start)
                },
                "SEND" => Some(LinkEvent::HostData(unhex(words.next().unwrap()))),
                "DISCONNECT" => Some(LinkEvent::HostDisconnect),
                "ABORT" => Some(LinkEvent::HostAbort),
                "PAYLOAD" => {
                    let level: i32 = words.next().unwrap_or("0").parse().unwrap();
                    verityrf_modem::link_sm::matrix_level(level);
                    s.event(format!("PIN:{level}")); None
                },
                "PING" => None,
                _ => panic!("unsupported adapter command"),
            };
            if let Some(ev) = ev {
                let new = m.on_event(ev, s.now());
                if !new.is_empty() { actions.clear(); actions.extend(new); }
            }
        }
        let Some(action) = actions.pop_front() else {
            let next = s.lock().n + 480;
            s.wait_until(next, true);
            continue;
        };
        let event = match action {
            LinkAction::Setup(setup) => { dsp.link(&setup); None },
            LinkAction::Lines(lines) => { for line in lines { s.event(line); } None },
            LinkAction::Pending { lines, front } => {
                if front { let mut l=lines; l.append(&mut pending); pending=l; }
                else { pending.extend(lines); } None
            },
            LinkAction::FlushPending => { for line in pending.drain(..) { s.event(line); } None },
            LinkAction::Linked => { s.lock().idle=false; None },
            LinkAction::Deliver { data, delay } => {
                let at = ((s.now()+delay)*48000.0).ceil() as usize;
                s.lock().due.push((at, format!("DATA:{}",hex(&data)))); None
            },
            LinkAction::DeliverAtPtt(data) => { held.extend(data); None },
            LinkAction::Transmit { burst, after_end, lines } => {
                let rendered = dsp.render(&burst, 0.5);
                assert!(!rendered.audio.is_empty(), "native renderer produced empty audio");
                let start = ((after_end.unwrap_or(s.now()).max(s.now())+p.turnaround)*48000.0).ceil() as usize;
                let end = start + rendered.audio.len();
                let mut st=s.lock();
                for line in pending.drain(..).chain(lines) { st.due.push((start,line)); }
                if !held.is_empty() { st.due.push((start,format!("DATA:{}",hex(&held)))); held.clear(); }
                st.due.push((start,"PTT ON".into())); st.due.push((end,"PTT OFF".into()));
                if let BurstSpec::Frame { level, .. } = burst {
                    st.due.push((start,format!("FRAME:{{\"packet_kind\":\"data\",\"speed_level\":{level}}}")));
                }
                for (offset,line) in rendered.marks { st.due.push((start+offset,line)); }
                st.audio.push((start,rendered.audio)); drop(st);
                s.core.lock().unwrap().mark_own(start as i64,end as i64);
                s.wait_until(end, false);
                Some(LinkEvent::Sent { start:start as f64/48000.0, end:end as f64/48000.0 })
            },
            LinkAction::Listen(mut req) => {
                if req.frames { if let Some(n)=verityrf_modem::link_sm::matrix_pin() { req.levels=vec![n]; req.prefer=Some(n); } }
                if s.pending() { actions.push_front(LinkAction::Listen(req)); continue; }
                let got=dsp.hearing.hear(s.as_ref(), &req, &|| s.pending());
                if s.pending() { actions.push_front(LinkAction::Listen(req)); continue; }
                if let Some(ref h)=got { s.event(format!("HEARD:{h:?}")); }
                Some(LinkEvent::Heard(got))
            },
            LinkAction::Wait { until } => {
                s.wait_until((until*48000.0).ceil() as usize,true);
                if s.pending() { actions.push_front(LinkAction::Wait {until}); continue; }
                Some(LinkEvent::Waited)
            },
            LinkAction::Ask(q) => {
                let answer=match q {
                    DspQuery::RequestReading { name,start } => DspAnswer::Reading(dsp.hearing.request_reading(s.as_ref(),&name,start)),
                    DspQuery::NameSpan { a,b } => DspAnswer::Named(dsp.hearing.name_span(s.as_ref(),a,b,4)),
                    DspQuery::LastLoud { a,b } => DspAnswer::Sample(dsp.hearing.last_loud(s.as_ref(),a,b)),
                    DspQuery::LoudFrac { a,b } => DspAnswer::Frac(dsp.hearing.loud_frac(s.as_ref(),a,b)),
                    DspQuery::QuietFrom { from } => DspAnswer::Sample(dsp.hearing.quiet_from(s.as_ref(),from)),
                }; Some(LinkEvent::Answer(answer))
            },
            LinkAction::End {tell,..} => { if tell { s.event("DISCONNECTED".into()); } s.lock().idle=true; None },
            LinkAction::Dropped {..} => { s.event("DISCONNECTED".into()); s.lock().idle=true; None },
            LinkAction::Note(note) => { s.event(format!("NOTE:{note:?}")); None },
            LinkAction::BusyAfterId {..} => None,
        };
        if let Some(ev)=event { actions.extend(m.on_event(ev,s.now())); }
    }
}
fn noise(seed: &mut u32) -> f32 {
    *seed=seed.wrapping_mul(1664525).wrapping_add(1013904223);
    (*seed as f64/u32::MAX as f64-0.5) as f32 * 0.0004
}
fn main() {
    // Set before any worker or numerical pool exists.
    unsafe { std::env::set_var("RAYON_NUM_THREADS", "1"); }
    let args: Vec<_> = std::env::args().collect();
    assert_eq!(args.len(),7);
    assert_eq!(args[1],"station");
    // This driver has no device, host-socket or radio-control interface.
    std::env::set_current_dir(std::env::temp_dir()).unwrap();
    // Use a deterministic -79 dBFS RMS noise floor before and during reception.
    // The stationary cable uses percentile-floor input mode.
    let mut seed=0x12345678u32;
    let mut core=InputCore::new(verityrf_audio::input::LINK_ON_RMS, verityrf_audio::input::LINK_FACTOR);
    for i in 0..300 {
        let floor:Vec<_>=(0..480).map(|_|noise(&mut seed)).collect();
        core.push_block(&floor,(i+1) as f64*0.01);
    }
    let s=Arc::new(Shared { state:Mutex::new(State {n:144000,idle:true,..Default::default()}), cv:Condvar::new(), core:Mutex::new(core) });
    let worker=s.clone(); let p=params(args[2].parse().unwrap(),&args[3],&args[4],&args[6]);
    std::thread::spawn(move || driver(worker,p));
    let mut input=io::stdin().lock(); let mut output=io::stdout().lock();
    loop {
        let mut line=String::new(); if input.read_line(&mut line).unwrap()==0 {break;}
        let mut st=s.lock(); while !st.parked {st=s.cv.wait(st).unwrap();}
        let mut pcm=Vec::new();
        if line.starts_with("STEP ") {
            let n:usize=line.trim()[5..].parse().unwrap(); assert_eq!(n,480);
            let mut b=vec![0;n*8]; input.read_exact(&mut b).unwrap();
            let samples:Vec<f32>=b.chunks_exact(8).map(|v|f64::from_le_bytes(v.try_into().unwrap()) as f32+noise(&mut seed)).collect();
            let at=st.n; st.n+=n;
            s.core.lock().unwrap().push_block(&samples,st.n as f64/48000.0);
            for i in at..at+n {
                let value:f32=st.audio.iter().filter_map(|(start,a)|i.checked_sub(*start).and_then(|j|a.get(j))).copied().sum();
                pcm.extend((value as f64).to_le_bytes());
            }
            st.audio.retain(|(start,a)|start+a.len()>at+n);
        } else { st.commands.push_back(line.trim().into()); }
        st.parked=false; s.cv.notify_all();
        while !st.parked {st=s.cv.wait(st).unwrap();}
        let now=st.n; let mut future=Vec::new();
        let due=std::mem::take(&mut st.due);
        for (at,event) in due {if at<=now {st.events.push(event);} else {future.push((at,event));}}
        st.due=future;
        let text=format!("STATE:idle={}\n{}\n",st.idle,st.events.join("\n")); st.events.clear(); drop(st);
        output.write_all(&(text.len() as u32).to_le_bytes()).unwrap();
        output.write_all(text.as_bytes()).unwrap(); output.write_all(&pcm).unwrap(); output.flush().unwrap();
    }
}
