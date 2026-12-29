// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Identical test driver linked separately to ordinary and staged native RX.
mod wire;
use ion::link::{audio::Receivers, station::user_session, stream};
use std::io::Write;
const LEAD: usize = 48000;
fn main() {
    let args: Vec<_> = std::env::args().collect();
    let root = std::path::Path::new(&args[1]);
    let mut out = std::io::BufWriter::new(std::fs::File::create(&args[2]).unwrap());
    for line in std::fs::read_to_string(root.join("rx-selection.txt"))
        .unwrap()
        .lines()
    {
        let b = wire::load(&mut std::fs::File::open(root.join(format!("{line}.wire"))).unwrap());
        let raw = std::fs::read(root.join(format!("{line}.staged-cal.f32le"))).unwrap();
        let mut x: Vec<f32> = raw
            .chunks_exact(4)
            .map(|c| f32::from_le_bytes(c.try_into().unwrap()))
            .collect();
        x.resize(x.len() + 5 * 48000, 0.0);
        if b.code == stream::TONES {
            let plan = stream::tones::Plan::new(stream::plan_seed(
                user_session(b.user),
                (b.extra >> 8) as u8,
            ));
            let h = stream::tones::detect(&plan, &x, 0, 19200, stream::tones::MARK);
            assert_eq!(h.msg, stream::Msg::from_code(b.extra & 255));
            writeln!(out, "{line} {:?} {:?}", h.msg, h.score).unwrap();
        } else {
            // Receivers on air hear audio before a burst; the lifeline's
            // R1/7 front end misses one that starts at its first sample.
            x.splice(0..0, std::iter::repeat_n(0.0, LEAD));
            let mut rx = Receivers::new();
            rx.follow(Some(user_session(b.user)));
            if b.code == stream::STREAM {
                rx.stream_listen(Some(stream::Listen {
                    session: user_session(b.user),
                    id: (b.extra >> 8) as u8,
                    epoch: 0,
                    opts: vec![(b.extra & 255) as usize],
                    after_tx_s: 0.2,
                    seen: 0,
                    last_ok: false,
                }));
                rx.stream_tx_end(Some(LEAD as u64));
            }
            let mut heard = Vec::new();
            for (i, chunk) in x.chunks(480).enumerate() {
                rx.process(chunk, &mut heard);
                for inc in &heard {
                    writeln!(out, "{line} {} {inc:?}", (i + 1) * 480 - LEAD).unwrap();
                }
                if !heard.is_empty() {
                    break;
                }
            }
            assert!(!heard.is_empty(), "native RX fixture undecoded: {line}");
            assert!(
                heard.iter().any(|i| i.code == b.code),
                "native RX fixture code differs: {line}"
            );
        }
    }
}
