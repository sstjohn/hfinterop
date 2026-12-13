// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
mod level;
mod wire;
use ion::level::{FrameSize, Guard, LADDER, Wave};
use ion::link::{
    Node, harq,
    station::{Outgoing, Station},
    stream,
};
use std::io::Write;
fn main() {
    let args: Vec<_> = std::env::args().collect();
    let root = std::path::Path::new(&args[1]);
    let planning = args.get(2).map(String::as_str) == Some("--plan");
    if !planning {
        std::fs::create_dir(root).unwrap();
    }
    let mut count = 0usize;
    let mut reservation = 0u64;
    let mut manifest: Box<dyn Write> = if planning {
        Box::new(std::io::sink())
    } else {
        Box::new(std::io::BufWriter::new(
            std::fs::File::create(root.join("manifest.tsv")).unwrap(),
        ))
    };
    let mut emit = |id: String, seed: u8, b: Outgoing| {
        count += 1;
        let seconds = b.duration(&ion::link::node::NodeAir { lead_s: 0.0 });
        let bound = ((seconds + 2.0) * 48000.0).ceil() as u64;
        reservation += bound * 16 + 65536;
        if planning {
            return;
        }
        let name = format!("{id}-s{seed}");
        wire::write(
            &mut std::fs::File::create(root.join(format!("{name}.wire"))).unwrap(),
            &b,
        );
        let bytes = b.frames.iter().map(Vec::len).sum::<usize>();
        let mut cfg = Node::config("N0CALL");
        cfg.turnaround_s = 0.0;
        let mut node = Node::new(cfg, 0.0);
        let x = node.hfinterop_render(b);
        assert!(x.len() <= 120 * 48000 && x.len() as u64 <= bound);
        let shapes = ion::link::node::hfinterop_shapes();
        wire::pcm(&root.join(format!("{name}.staged.f32le")), &x);
        wire::pcm(
            &root.join(format!("{name}.staged-cal.f32le")),
            &level::calibrated(x),
        );
        writeln!(manifest, "{name}\t{id}\t{seed}\t{bytes}\t{shapes}").unwrap();
    };
    for (l, lv) in LADDER.iter().enumerate() {
        let mut held = vec![0];
        if lv.frame == FrameSize::Long {
            // Close over every enabled rate transition, including chase
            // repeats after a gear change, before the native H_MAX retirement.
            let slots: Vec<usize> = LADDER
                .iter()
                .filter(|v| v.frame == FrameSize::Long)
                .map(|v| v.coded_bits())
                .collect();
            let mut reachable: std::collections::BTreeSet<usize> = slots.iter().copied().collect();
            loop {
                let before = reachable.len();
                for h in reachable.clone() {
                    for &slot in &slots {
                        let next = h + harq::increment(h, slot);
                        if next < harq::H_MAX {
                            reachable.insert(next);
                        }
                    }
                }
                if before == reachable.len() {
                    break;
                }
            }
            held.extend(reachable);
            held.sort();
            held.dedup();
        }
        for long in [false, true] {
            for cue in [false, true] {
                for slot in 0..if lv.wave == Wave::Ofdm(Guard::Slice) {
                    3
                } else {
                    1
                } {
                    for &h in &held {
                        for mixed in [false, true] {
                            if h == 0 && mixed {
                                continue;
                            }
                            for seed in 0..4 {
                                let b = Station::hfinterop_fixture(
                                    l, long, cue, slot, false, h, mixed, seed,
                                );
                                emit(
                                    format!(
                                        "arq-{l}-{}-{}-{slot}-{h}-{}",
                                        long as u8, cue as u8, mixed as u8
                                    ),
                                    seed,
                                    b,
                                );
                            }
                        }
                    }
                }
            }
        }
    }
    for opt in 0..stream::OPTS.len() {
        for seed in 0..4 {
            emit(
                format!("stream-{opt}"),
                seed,
                Station::hfinterop_period(opt, seed),
            );
        }
    }
    for seed in 0..4 {
        for (id, b) in Station::hfinterop_controls(seed) {
            emit(id, seed, b);
        }
        for m in 0..stream::Msg::ALL.len() {
            emit(format!("tone-{m}"), seed, Station::hfinterop_tone(m, seed));
        }
    }
    drop(emit);
    if planning {
        println!("{count} {reservation}");
    }
}
