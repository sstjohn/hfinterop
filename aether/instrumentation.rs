// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
impl GrantedEngine {
    // HOST methods have no time argument; advance their clock without expiring
    // timers before RX and HOST have run at this boundary.
    pub fn hfinterop_at(&mut self, now: f64) {
        assert!(now >= self.now);
        self.now = now;
    }

    pub fn hfinterop_flow(&self) -> (usize, usize) {
        (self.tx_queue.len(), self.records.values().map(|r| r.body.len()).sum())
    }

    // Diagnostics call the native round constructor with ample and bounded input.
    // These constructors are never used by a session endpoint.
    pub fn hfinterop_round(&mut self, mode: usize, available: usize, seed: u8,
                           retry: usize, room_s: f64) -> (usize, Vec<TxFrame>) {
        self.state = State::Connected;
        self.pin_mode(Some(mode), None).unwrap();
        self.send(&(0..available).map(|i| (i * 73 + i / 251 + seed as usize * 41) as u8).collect::<Vec<_>>());
        for _ in 0..retry {
            self.data_frames(room_s);
            self.now += 60.0;
        }
        let before = self.tx_queue.len();
        let frames = self.data_frames(room_s);
        (before - self.tx_queue.len(), frames)
    }
}
impl GrantedEngine {
    pub fn hfinterop_limit(&mut self, count: usize) {self.config.max_data_frames=count;}

    // The redundancy version of each successive retransmission.
    pub fn hfinterop_rv_sequence() -> &'static [u8] {&RV_SEQUENCE}

    // A session with a peer offering `peer`: whether it is fast, its rungs and its data frame limit.
    pub fn hfinterop_session(&mut self, peer: u8) -> (bool, usize, usize) {
        self.peer_capabilities = peer;
        (self.fast(), self.session_rungs(), self.config.max_data_frames.min(self.max_data()))
    }
}
