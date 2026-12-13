// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Appended inside the pinned station module. Read-only flow observations and
// isolated diagnostic constructors; the normal protocol methods are unchanged.
impl Station {
    pub fn hfinterop_flow(&self) -> (usize, usize) {
        assert!(!self.cfg.compress && self.tx_codec.is_none());
        let host = self.out.len() + self.unsent.iter().map(Vec::len).sum::<usize>();
        (host, self.pending() - host)
    }

    pub fn hfinterop_round(
        level: usize,
        long: bool,
        cue: bool,
        available: usize,
    ) -> (usize, Outgoing) {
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
        s.level = level;
        s.aim_db = Some(if cue { -20.0 } else { 60.0 });
        s.burst_s = if long {
            s.cfg.max_burst_long_s
        } else {
            s.cfg.max_burst_s
        };
        s.send(&vec![0x59; available]);
        let before = s.out.len();
        let burst = s.data_burst();
        (before - s.out.len(), burst)
    }

    // Fixtures set protocol state only in this diagnostic entry, never in a
    // running self-pair. Execute the real stream_start round at every option.
    pub fn hfinterop_stream_round(opt: usize, clean: bool, available: usize) -> usize {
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
        s.aim_db = Some(-20.0);
        s.arq_time = 100.0;
        s.arq_bytes = 100;
        s.run_from = Some(0.0);
        s.stream_eff = if clean { 1.0 } else { 0.0 };
        s.send(&vec![0x59; available]);
        let before = s.out.len();
        assert!(s.hfinterop_start_option(100.0, opt).is_some());
        before - s.out.len()
    }
}

impl Station {
    pub fn hfinterop_flow_probe() {
        let mut s = Station::new(
            Config {
                turnaround_s: 0.0,
                ..Config::new("N0CALL")
            },
            Arc::new(super::node::NodeAir { lead_s: 0.0 }),
        );
        // An unconnected native queue holds the full common HIGH indefinitely.
        for _ in 0..64 {
            s.send(&[0x59; 256]);
        }
        assert_eq!(s.hfinterop_flow(), (16384, 0));
        for t in 0..100 {
            assert!(s.poll_tx(t as f64).is_none());
        }
        assert_eq!(s.hfinterop_flow(), (16384, 0));
        s.state = State::Connected;
        s.role = Role::Sender;
        s.agreed = true;
        s.caps = s.own_caps();
        s.level = LADDER.len() - 1;
        s.burst_s = s.cfg.max_burst_long_s;
        s.data_burst();
        let (host, arq) = s.hfinterop_flow();
        assert!(arq > 0 && host + arq == 16384);
        s.send(&vec![0x67; 16384 - host]);
        assert_eq!(s.hfinterop_flow(), (16384, arq));
        // An explicit short final offer is native input, not fabricated credit.
        s.send(&[1; 7]);
        assert_eq!(s.hfinterop_flow(), (16391, arq));
        println!("FLOW 16384 {arq} 7");
    }
}
