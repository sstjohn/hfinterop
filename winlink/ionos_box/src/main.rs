// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)

use std::collections::VecDeque;
use std::io::{self, Read, Write};

use ion_dsp::ionos::{Ionos, Mode, SIM_RATE, StreamResampler};

const RATE: u32 = 48_000;
const DELAY: usize = 64;

struct Path {
    down: StreamResampler,
    sim: Ionos,
    up: StreamResampler,
    out: VecDeque<f32>,
    noise: Option<(f32, f32)>,
}

impl Path {
    fn new(mode: Mode, paths: usize, seed: u64, noise: Option<(f32, f32)>) -> Self {
        Self {
            down: StreamResampler::new(RATE, SIM_RATE as u32),
            sim: Ionos::new(mode, paths, 3000, seed),
            up: StreamResampler::new(SIM_RATE as u32, RATE),
            out: std::iter::repeat_n(0.0, DELAY).collect(),
            noise,
        }
    }

    fn run(&mut self, x: &[f32], reply: &mut Vec<u8>) {
        let at_sim_rate = self.down.push(x);
        let heard = self.sim.process_sim(&at_sim_rate, self.noise);
        self.out.extend(self.up.push(&heard));
        for _ in x {
            let v = self.out.pop_front().expect("resampler fell behind");
            reply.extend_from_slice(&f64::from(v).to_le_bytes());
        }
    }
}

fn main() -> io::Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    assert!(args.len() == 5, "usage: ionos_box MODE PATHS SEED REFERENCE_POWER SNR_DB|none");
    let mode = *Mode::ALL.iter().find(|m| m.name() == args[0]).expect("unknown mode");
    let paths: usize = args[1].parse().expect("paths");
    let seed: u64 = args[2].parse().expect("seed");
    let power: f32 = args[3].parse().expect("reference power");
    let noise = (args[4] != "none").then(|| (power, args[4].parse().expect("SNR")));
    let mut signal = Path::new(mode, paths, seed, None);
    let mut hiss = noise.map(|n| Path::new(mode, paths, seed, Some(n)));

    let (mut stdin, mut stdout) = (io::stdin().lock(), io::stdout().lock());
    let mut head = [0u8; 4];
    loop {
        if let Err(e) = stdin.read_exact(&mut head) {
            return if e.kind() == io::ErrorKind::UnexpectedEof { Ok(()) } else { Err(e) };
        }
        let count = u32::from_le_bytes(head) as usize;
        assert!(count <= 1 << 20, "oversized block");
        let mut raw = vec![0u8; count * 8];
        stdin.read_exact(&mut raw)?;
        let x: Vec<f32> = raw.chunks_exact(8).map(|b| f64::from_le_bytes(b.try_into().unwrap()) as f32).collect();
        let mut reply = Vec::with_capacity(count * 16);
        signal.run(&x, &mut reply);
        match &mut hiss {
            Some(box_) => box_.run(&vec![0.0; count], &mut reply),
            None => reply.resize(count * 16, 0),
        }
        stdout.write_all(&reply)?;
        stdout.flush()?;
    }
}
