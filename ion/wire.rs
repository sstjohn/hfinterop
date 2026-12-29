// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// A bounded fixture record, shared by the separate ordinary renderer process.
use ion::level::{Guard, Wave};
use ion::link::station::Outgoing;
use ion::phy_mfsk::MfskMode;
use std::io::{Read, Write};
fn number(w: &mut impl Write, n: usize) {
    w.write_all(&(n as u64).to_le_bytes()).unwrap();
}
fn read(r: &mut impl Read) -> usize {
    let mut x = [0; 8];
    r.read_exact(&mut x).unwrap();
    u64::from_le_bytes(x) as usize
}
pub fn write(w: &mut impl Write, b: &Outgoing) {
    let wave = match b.wave {
        Wave::Mfsk(MfskMode::R0) => 0,
        Wave::Mfsk(MfskMode::R1) => 1,
        Wave::Ofdm(Guard::Slice) => 2,
        Wave::Ofdm(Guard::Long) => 3,
        Wave::Ofdm(Guard::Normal) => 4,
        Wave::Lifeline => 5,
        Wave::Mfsk500 => 6,
        Wave::Ofdm(Guard::Narrow) => 7,
    };
    for n in [
        wave,
        b.code,
        b.user as usize,
        b.extra as usize,
        b.cue as usize,
        b.td_ease as usize,
        b.slot.map_or(255, |s| s as usize),
        b.frames.len(),
    ] {
        number(w, n);
    }
    for f in &b.frames {
        number(w, f.len());
        w.write_all(f).unwrap();
    }
    number(w, b.spans.len());
    for (a, n) in &b.spans {
        number(w, *a);
        number(w, *n);
    }
}
pub fn load(r: &mut impl Read) -> Outgoing {
    let wave = match read(r) {
        0 => Wave::Mfsk(MfskMode::R0),
        1 => Wave::Mfsk(MfskMode::R1),
        2 => Wave::Ofdm(Guard::Slice),
        3 => Wave::Ofdm(Guard::Long),
        4 => Wave::Ofdm(Guard::Normal),
        5 => Wave::Lifeline,
        6 => Wave::Mfsk500,
        7 => Wave::Ofdm(Guard::Narrow),
        _ => panic!("wave"),
    };
    let code = read(r);
    let user = read(r) as u16;
    let extra = read(r) as u16;
    let cue = read(r) != 0;
    let td_ease = read(r) != 0;
    let slot = match read(r) {
        255 => None,
        x => Some(x as u8),
    };
    let nf = read(r);
    assert!(nf <= 64);
    let mut frames = Vec::new();
    for _ in 0..nf {
        let n = read(r);
        assert!(n <= 65536);
        let mut f = vec![0; n];
        r.read_exact(&mut f).unwrap();
        frames.push(f);
    }
    let ns = read(r);
    assert!(ns <= 64);
    let spans = (0..ns).map(|_| (read(r), read(r))).collect();
    Outgoing {
        wave,
        code,
        user,
        extra,
        frames,
        spans,
        cue,
        td_ease,
        slot,
    }
}
pub fn pcm(path: &std::path::Path, x: &[f32]) {
    let mut out = std::io::BufWriter::new(std::fs::File::create(path).unwrap());
    for v in x {
        out.write_all(&v.to_le_bytes()).unwrap();
    }
}
