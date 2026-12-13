// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Diagnostic constructors only. Never called by the session owner.
impl Station {
    pub fn hfinterop_reply(&mut self, b: Outgoing) {
        self.state = State::Connected;
        self.reply = Some(b);
        self.tx_at = 0.0;
    }

    pub fn hfinterop_fixture(
        level: usize,
        long: bool,
        cue: bool,
        slot: u8,
        ease: bool,
        held: usize,
        mixed: bool,
        seed: u8,
    ) -> Outgoing {
        let mut s = Station::new(
            Config {
                turnaround_s: 0.0,
                ..Config::new("N0CALL")
            },
            Arc::new(super::node::NodeAir { lead_s: 0.0 }),
        );
        s.state = State::Connected;
        s.role = Role::Sender;
        s.agreed = true;
        s.caps = s.own_caps();
        s.session = seed;
        s.level = level;
        s.peer_wave = LADDER[level].wave;
        s.peer_slot = slot;
        s.sent_slot = slot;
        s.peer_doppler_hz = if ease { 3.0 } else { 0.0 };
        s.aim_db = Some(if cue { -20.0 } else { 60.0 });
        s.burst_s = if long {
            s.cfg.max_burst_long_s
        } else {
            s.cfg.max_burst_s
        };
        let data: Vec<u8> = (0..65536)
            .map(|i| ((i * 73 + i / 251 + seed as usize * 41) & 255) as u8)
            .collect();
        s.send(&data);
        if held > 0 {
            s.data_burst();
            let n = if mixed {
                (s.inflight.len() / 2).max(1)
            } else {
                s.inflight.len()
            };
            s.at_peer = s.inflight.keys().take(n).map(|&off| (off, held)).collect();
        }
        let b = s.data_burst();
        s.note_tx(b)
    }

    pub fn hfinterop_controls(seed: u8) -> Vec<(String, Outgoing)> {
        use crate::level::Guard;
        use crate::link::frame::Life;
        use crate::link::report::ChanClass;
        use crate::phy_mfsk::MfskMode;
        let mut s = Station::new(
            Config {
                turnaround_s: 0.0,
                ..Config::new("N0CALL")
            },
            Arc::new(super::node::NodeAir { lead_s: 0.0 }),
        );
        s.session = seed;
        let mut out = Vec::new();
        let waves = [
            Wave::Mfsk(MfskMode::R0),
            Wave::Mfsk(MfskMode::R1),
            Wave::Ofdm(Guard::Slice),
            Wave::Ofdm(Guard::Long),
            Wave::Ofdm(Guard::Normal),
        ];
        for (w, wave) in waves.into_iter().enumerate() {
            for slot in 0..if wave == Wave::Ofdm(Guard::Slice) {
                3
            } else {
                1
            } {
                let tiny = [
                    Tiny::Poll,
                    Tiny::Turn { snr_db: Some(6.0) },
                    Tiny::Idle,
                    Tiny::DiscReq,
                    Tiny::DiscAck,
                    Tiny::ConnAck {
                        snr_db: 6.0,
                        compress: false,
                        class: ChanClass::default(),
                        slot,
                        caps: s.own_caps(),
                    },
                    Tiny::Ack {
                        burst: seed & 3,
                        bitmap: 63,
                        snr_db: 6.0,
                        want_turn: true,
                        want_disc: true,
                        stored: true,
                        class: ChanClass::default(),
                        slot,
                    },
                ];
                for (i, t) in tiny.into_iter().enumerate() {
                    let mut b = s.tiny(t, wave);
                    b.slot = Some(slot);
                    out.push((format!("tiny-{w}-{slot}-{i}"), b));
                }
                // Full control frame at the native maximum, covering all control
                // payload encodings without choosing a smaller convenient frame.
                let mut f = Frame::new(Kind::ConnReq, 0);
                f.payload = (0..Frame::max_payload(CONTROL_BYTES))
                    .map(|i| (i as u8).wrapping_add(seed))
                    .collect();
                let mut b = s.control(f, wave);
                b.slot = Some(slot);
                out.push((format!("control-{w}-{slot}"), b));
            }
        }
        for (i, m) in [
            Life::Probe { snr_db: None },
            Life::Probe {
                snr_db: Some(-20.0),
            },
            Life::Report { snr_db: -20.0 },
            Life::Bye { weak: false },
            Life::Bye { weak: true },
            Life::ByeAck,
        ]
        .into_iter()
        .enumerate()
        {
            out.push((format!("life-{i}"), s.life(m)));
        }
        out
    }
}
