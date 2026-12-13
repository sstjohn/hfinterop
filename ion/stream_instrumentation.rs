// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
impl Station {
    pub(super) fn hfinterop_start_option(&mut self, now: f64, opt: usize) -> Option<Outgoing> {
        self.stream_start_at(now, Some(opt))
    }
}

impl Station {
    pub fn hfinterop_period(opt: usize, seed: u8) -> Outgoing {
        let mut s = Station::new(
            super::Config {
                turnaround_s: 0.0,
                ..super::Config::new("N0CALL")
            },
            std::sync::Arc::new(crate::link::node::NodeAir { lead_s: 0.0 }),
        );
        s.state = State::Connected;
        s.role = super::Role::Sender;
        s.agreed = true;
        s.caps = s.own_caps();
        s.session = seed;
        s.aim_db = Some(-20.0);
        s.arq_time = 100.0;
        s.arq_bytes = 100;
        s.run_from = Some(0.0);
        s.send(
            &(0..16384)
                .map(|i| ((i * 73 + seed as usize * 41) & 255) as u8)
                .collect::<Vec<_>>(),
        );
        s.stream_start_at(100.0, Some(opt)).unwrap();
        s.stream_tx.as_mut().unwrap().phase = TxPhase::Running { t0: 100.0 };
        s.stream_poll(100.0).unwrap()
    }
    pub fn hfinterop_tone(message: usize, seed: u8) -> Outgoing {
        let mut b = Self::hfinterop_period(0, seed);
        b.code = stream::TONES;
        b.wave = crate::level::FLOOR_WAVE;
        b.extra = stream::Msg::ALL[message].code();
        b.frames.clear();
        b.spans.clear();
        b.cue = false;
        b.slot = None;
        b
    }
}
