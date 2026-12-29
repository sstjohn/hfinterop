// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
mod level;
mod wire;
use ion::level::{FrameSize, Guard, LADDER, WIDE_LEVELS, Wave};
use ion::link::{
    Node, harq,
    station::{Outgoing, Station},
    stream,
};
use std::io::Write;
fn main() {
    let args: Vec<_> = std::env::args().collect();
    if args[1] == "render" {
        return render(&args[2..]);
    }
    let root = std::path::Path::new(&args[1]);
    std::fs::create_dir(root).unwrap();
    // The admission checks the rendered shapes against the native
    // ladder and stream options, never against counts kept in Python.
    std::fs::write(
        root.join("inventory.txt"),
        format!("{WIDE_LEVELS} {}\n", stream::OPTS.len()),
    )
    .unwrap();
    let mut manifest =
        std::io::BufWriter::new(std::fs::File::create(root.join("manifest.tsv")).unwrap());
    let mut emit = |id: String, seed: u8, b: Outgoing| {
        let seconds = b.duration(&ion::link::node::NodeAir { lead_s: 0.0 });
        let bound = ((seconds + 2.0) * 48000.0).ceil() as u64;
        let name = format!("{id}-s{seed}");
        wire::write(
            &mut std::fs::File::create(root.join(format!("{name}.wire"))).unwrap(),
            &b,
        );
        let bytes = b.frames.iter().map(Vec::len).sum::<usize>();
        writeln!(manifest, "{name}\t{id}\t{seed}\t{bytes}\t{bound}").unwrap();
    };
    // The default-width node never sends the 500 Hz levels that follow.
    let wide = &LADDER[..WIDE_LEVELS];
    for (l, lv) in wide.iter().enumerate() {
        let mut held = vec![0];
        if lv.frame == FrameSize::Long {
            // Close over every enabled rate transition, including chase
            // repeats after a gear change, before the native H_MAX retirement.
            let slots: Vec<usize> = wide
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
}
// A range of the manifest into DEST, so the bench can measure and drop each batch before the next.
fn render(args: &[String]) {
    let root = std::path::Path::new(&args[0]);
    let (first, end): (usize, usize) = (args[1].parse().unwrap(), args[2].parse().unwrap());
    let dest = std::path::Path::new(&args[3]);
    let manifest = std::fs::read_to_string(root.join("manifest.tsv")).unwrap();
    for line in manifest.lines().skip(first).take(end - first) {
        let fields: Vec<_> = line.split('\t').collect();
        let (name, bound): (_, usize) = (fields[0], fields[4].parse().unwrap());
        let b = wire::load(&mut std::fs::File::open(root.join(format!("{name}.wire"))).unwrap());
        let mut cfg = Node::config("N0CALL");
        cfg.turnaround_s = 0.0;
        let mut node = Node::new(cfg, 0.0);
        let x = node.hfinterop_render(b);
        assert!(x.len() <= 120 * 48000 && x.len() <= bound);
        std::fs::write(
            dest.join(format!("{name}.shape.json")),
            ion::link::node::hfinterop_shapes(),
        )
        .unwrap();
        wire::pcm(&dest.join(format!("{name}.staged.f32le")), &x);
        wire::pcm(
            &dest.join(format!("{name}.staged-cal.f32le")),
            &level::calibrated(x),
        );
    }
}
