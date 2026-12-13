// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Linked only against the unchanged ordinary crates. No staged constructors.
mod level;
mod wire;
use ion::link::{audio, stream::TONES};
fn main() {
    let args: Vec<_> = std::env::args().collect();
    let root = std::path::Path::new(&args[1]);
    let manifest = std::fs::read_to_string(root.join("manifest.tsv")).unwrap();
    for line in manifest.lines() {
        let id = line.split('\t').next().unwrap();
        let b = wire::load(&mut std::fs::File::open(root.join(format!("{id}.wire"))).unwrap());
        let mut x = Vec::new();
        if b.code == TONES {
            x.extend(audio::transmit_tones(&b, 0.0));
        } else {
            x.extend(audio::transmit_with(&b, 1.0));
        }
        wire::pcm(&root.join(format!("{id}.ordinary.f32le")), &x);
        wire::pcm(
            &root.join(format!("{id}.ordinary-cal.f32le")),
            &level::calibrated(x),
        );
    }
}
