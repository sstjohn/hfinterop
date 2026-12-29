// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
use aether_link::{GrantedEngine, GrantConfig, SoftFrame, HarqBuffer, Container};
use aetherd::air::{Air, HfAir, HeardFrame, FrameDecoder};
use std::{rc::Rc, cell::RefCell};

pub fn air(bw: usize) -> HfAir {
    HfAir::new(aetherd::station::params_for(bw).expect("unsupported air"), Default::default())
}

pub fn engine(call: &str, a: &HfAir, seed: u64) -> GrantedEngine {
    let mut timing = a.timing();
    timing.turnaround_s = 0.0;
    timing.tx_latency_s = 0.0;
    GrantedEngine::new(call, timing, GrantConfig {
        max_mode: a.info().rungs - 1,
        capabilities: a.capabilities(0),
        max_burst_s: Some(29.0),
        turnaround_s: 0.0,
        ..Default::default()
    }, seed)
}

pub struct Frame {
    pub heard: HeardFrame,
    pub decoder: Rc<RefCell<dyn FrameDecoder>>,
}
impl SoftFrame for Frame {
    fn container(&self) -> Container { if self.heard.control {Container::Control} else {Container::Data} }
    fn mode(&self) -> usize { self.heard.rung.unwrap_or(0) }
    fn floor(&self) -> bool { self.heard.floor }
    fn rv(&self) -> u8 { self.heard.rv }
    fn snr_db(&self) -> f64 { self.heard.snr_3k_db }
    fn trusted(&self) -> bool {
        aetherd::station::trusted_measurement(self.heard.mode_confidence, self.heard.detect_confidence)
    }
    fn follows(&self) -> Option<u8> {self.heard.follows}
    fn echo(&self) -> Option<f64> {self.heard.echo}
    fn t_start(&self) -> f64 {self.heard.start_s}
    fn t_end(&self) -> f64 {self.heard.start_s + self.heard.length_s}
    fn decode(&self, buffer: Option<&HarqBuffer>) -> (Option<Vec<u8>>, HarqBuffer) {
        self.decoder.borrow_mut().decode(self.heard.soft.as_ref(), buffer)
    }
}

pub fn calibrated(mut x: Vec<f32>) -> Vec<f32> {
    let active = x.iter().filter(|&&v| v != 0.0).count();
    assert!(active > 0 && x.iter().all(|v| v.is_finite()));
    let gain = 0.12 / (x.iter().map(|&v| (v as f64).powi(2)).sum::<f64>() / active as f64).sqrt();
    for v in &mut x { *v = (*v as f64 * gain) as f32; assert!(v.abs() < 1.0); }
    x
}
