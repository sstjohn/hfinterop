// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
use ion::level::WIDE_LEVELS;
use ion::link::station::Station;
use ion::link::stream::OPTS;
fn main() {
    if std::env::args().nth(1).as_deref() == Some("flow") {
        Station::hfinterop_flow_probe();
        return;
    }
    // A default-width link climbs only the 2.45 kHz ladder; the 500 Hz
    // levels after it belong to links called with Config::bw500.
    println!("INVENTORY {WIDE_LEVELS} {}", OPTS.len());
    for level in 0..WIDE_LEVELS {
        for long in [false, true] {
            for cue in [false, true] {
                let (bounded, a) = Station::hfinterop_round(level, long, cue, 16384);
                let (reference, b) = Station::hfinterop_round(level, long, cue, 65536);
                assert_eq!(
                    a.frames, b.frames,
                    "host-queue-demand-exceeded: frame content"
                );
                assert_eq!(a.spans, b.spans, "host-queue-demand-exceeded: coded spans");
                assert_eq!(
                    (a.wave, a.code, a.user, a.extra, a.cue, a.slot),
                    (b.wave, b.code, b.user, b.extra, b.cue, b.slot)
                );
                println!(
                    "ARQ {level} {} {} {bounded} {reference} {} {}",
                    long as u8,
                    cue as u8,
                    a.frames.len(),
                    b.frames.len()
                );
            }
        }
    }
    for opt in 0..OPTS.len() {
        for clean in [false, true] {
            let bounded = Station::hfinterop_stream_round(opt, clean, 16384);
            let reference = Station::hfinterop_stream_round(opt, clean, 65536);
            println!("STREAM {opt} {} {bounded} {reference}", clean as u8);
        }
    }
}
