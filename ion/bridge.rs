// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
//! The native Node (including stream tone watch and carrier sense) on samples.
use ion::link::{Node, State};
use std::ffi::{CStr, c_char};
use std::slice;

struct Owner {
    node: Node,
    sample: u64,
    stage: i32,
    tx: Vec<f32>,
    offset: usize,
    end: Option<u64>,
    deaf: bool,
    pulled: usize,
    interval: usize,
    admitted: u64,
    calibrated: bool,
    completed: bool,
    journal: Vec<String>,
}

#[repr(C)]
pub struct Flow {
    sample: u64,
    host_pending: u64,
    native_arq: u64,
    admitted: u64,
    state: u64,
    next_sample: u64,
    tx_samples: u64,
}

fn state(s: State) -> u64 {
    match s {
        State::Idle => 0,
        State::Listening => 1,
        State::Connecting => 2,
        State::Connected => 3,
        State::Disconnecting => 4,
        State::Disconnected => 5,
        State::Failed => 6,
    }
}

mod level;
use level::calibrated;
fn queues(node: &Node) -> (usize, usize) {
    #[cfg(ordinary)]
    {
        (node.station().pending(), 0)
    }
    #[cfg(not(ordinary))]
    {
        node.station().hfinterop_flow()
    }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_shapes(out: *mut u8, cap: usize) -> usize {
    #[cfg(ordinary)]
    let text = "[]".to_string();
    #[cfg(not(ordinary))]
    let text = ion::link::node::hfinterop_shapes();
    assert!(text.len() <= cap);
    unsafe {
        std::ptr::copy_nonoverlapping(text.as_ptr(), out, text.len());
    }
    text.len()
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_new(call: *const c_char, gain: i32) -> *mut std::ffi::c_void {
    let call = unsafe { CStr::from_ptr(call) }.to_str().unwrap();
    let mut cfg = Node::config(call);
    cfg.turnaround_s = 0.0;
    let mut node = Node::new(cfg, 0.0);
    assert!(!node.station().config().compress);
    node.station_mut().listen();
    Box::into_raw(Box::new(Owner {
        node,
        sample: 0,
        stage: -1,
        tx: Vec::new(),
        offset: 0,
        end: None,
        deaf: false,
        pulled: 0,
        interval: 0,
        admitted: 0,
        calibrated: gain != 0,
        completed: false,
        journal: Vec::new(),
    })) as *mut _
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_stage(
    ptr: *mut std::ffi::c_void,
    step: i32,
    at: u64,
    pcm: *const f32,
    n: usize,
) {
    let o = unsafe { &mut *(ptr as *mut Owner) };
    assert!(n <= 480);
    if step == 0 {
        assert!((o.stage == -1 || o.stage == 4) && at == o.sample + o.pulled as u64);
        o.deaf = o.node.on_air();
        o.interval = o.pulled;
        o.completed = false;
        o.sample = at;
        o.stage = -1;
        o.pulled = 0;
    }
    assert_eq!(at, o.sample);
    assert_eq!(step, o.stage + 1);
    o.stage = step;
    let now = at as f64 / 48000.0;
    match step {
        1 => {
            if o.end == Some(at) {
                assert_eq!(o.offset, o.tx.len());
                // TX-COMPLETE has no PCM argument. Count the just-played
                // interval before native stream_tx_end(None) reads its clock.
                assert!(o.deaf);
                o.node.push_gap(o.interval);
                o.node.tx_done(now);
                #[cfg(not(ordinary))]
                o.node.hfinterop_assert_tx_end(at);
                o.completed = true;
                o.end = None;
                o.tx.clear();
                o.offset = 0;
            }
        }
        2 => {
            if o.deaf {
                assert_eq!(n, o.interval);
                if !o.completed {
                    o.node.push_gap(n);
                }
            } else if n > 0 {
                o.node
                    .push_audio(unsafe { slice::from_raw_parts(pcm, n) }, now);
            }
        }
        4 => {
            if (at % 480 == 0 || o.completed)
                && let Some(pcm) = o.node.poll(now)
            {
                assert!(o.end.is_none() && !pcm.is_empty() && pcm.len() <= 48000 * 120);
                o.tx = if o.calibrated { calibrated(pcm) } else { pcm };
                o.offset = 0;
                o.end = Some(at + o.tx.len() as u64);
            }
            // Drain native operator observations at every timer barrier.
            for note in o.node.take_journal() {
                o.journal.push(format!("{note:?}"));
            }
            assert!(o.journal.len() <= 64);
            o.node.take_plots();
        }
        _ => (),
    }
    let (host, arq) = queues(&o.node);
    assert!(host + arq <= 65536);
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_command(ptr: *mut std::ffi::c_void, cmd: i32, remote: *const c_char) {
    let o = unsafe { &mut *(ptr as *mut Owner) };
    assert_eq!(o.stage, 2);
    if cmd == 0 {
        let peer = unsafe { CStr::from_ptr(remote) }.to_str().unwrap();
        o.node
            .station_mut()
            .connect(peer, o.sample as f64 / 48000.0);
    } else if cmd == 1 {
        o.node
            .station_mut()
            .disconnect_when_sent(o.sample as f64 / 48000.0, 60.0);
    } else {
        panic!("unsupported Ion command");
    }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_offer(ptr: *mut std::ffi::c_void, data: *const u8, n: usize) -> usize {
    let o = unsafe { &mut *(ptr as *mut Owner) };
    assert_eq!(o.stage, 2);
    assert!(n > 0 && n <= 256);
    if o.node.station().pending() + n > 65536 {
        return 0;
    }
    o.node
        .station_mut()
        .send(unsafe { slice::from_raw_parts(data, n) });
    o.admitted += n as u64;
    n
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_flow(ptr: *mut std::ffi::c_void, flow: *mut Flow) {
    let o = unsafe { &mut *(ptr as *mut Owner) };
    let (host, arq) = queues(&o.node);
    // The application event loop polls on a 10 ms timer. TX completion splits
    // that cadence at its exact sample and calls the unchanged native callback.
    let next = ((o.sample / 480) + 1) * 480;
    unsafe {
        *flow = Flow {
            sample: o.sample,
            host_pending: host as u64,
            native_arq: arq as u64,
            admitted: o.admitted,
            state: state(o.node.station().state()),
            next_sample: o.end.map_or(next, |x| x.min(next)),
            tx_samples: o.tx.len().saturating_sub(o.offset) as u64,
        };
    }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_pull(ptr: *mut std::ffi::c_void, out: *mut f32, n: usize) {
    let o = unsafe { &mut *(ptr as *mut Owner) };
    assert!(n > 0 && n <= 480 && o.stage == 4 && o.pulled == 0);
    let samples = unsafe { slice::from_raw_parts_mut(out, n) };
    if o.end.is_some() {
        assert!(o.offset + n <= o.tx.len());
        samples.copy_from_slice(&o.tx[o.offset..o.offset + n]);
        o.offset += n;
    } else {
        samples.fill(0.0);
    }
    o.pulled = n;
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_received(
    ptr: *mut std::ffi::c_void,
    out: *mut u8,
    capacity: usize,
) -> usize {
    let o = unsafe { &mut *(ptr as *mut Owner) };
    let data = o.node.station_mut().take_received();
    assert!(data.len() <= capacity);
    unsafe {
        std::ptr::copy_nonoverlapping(data.as_ptr(), out, data.len());
    }
    data.len()
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_free(ptr: *mut std::ffi::c_void) {
    drop(unsafe { Box::from_raw(ptr as *mut Owner) });
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn ion_journal(
    ptr: *mut std::ffi::c_void,
    out: *mut u8,
    cap: usize,
) -> usize {
    let o = unsafe { &mut *(ptr as *mut Owner) };
    let text = std::mem::take(&mut o.journal).join("\n");
    assert!(text.len() <= cap);
    unsafe {
        std::ptr::copy_nonoverlapping(text.as_ptr(), out, text.len());
    }
    text.len()
}
