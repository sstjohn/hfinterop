// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Read-only renderer notifications; a diagnostic entry uses the real Node poll.
thread_local! {
    static HF_SHAPES: std::cell::RefCell<Vec<String>> = const { std::cell::RefCell::new(Vec::new()) };
}
pub fn hfinterop_note(b: &super::station::Outgoing) {
    let spans = b
        .spans
        .iter()
        .map(|(a, n)| format!("[{a},{n}]"))
        .collect::<Vec<_>>()
        .join(",");
    let wave = match b.wave {
        Wave::Mfsk(m) => format!("M{m:?}"),
        Wave::Ofdm(g) => format!("O{g:?}"),
        Wave::Lifeline => "Life".into(),
        Wave::Mfsk500 => "M500".into(),
    };
    let value = format!(
        "{{\"wave\":\"{wave}\",\"code\":{},\"frames\":{},\"cue\":{},\"ease\":{},\"slot\":{},\"option\":{},\"spans\":[{spans}]}}",
        b.code,
        b.frames.len(),
        b.cue,
        b.td_ease,
        b.slot.unwrap_or(0),
        if b.code == STREAM || b.code == TONES {
            b.extra & 255
        } else {
            0
        }
    );
    HF_SHAPES.with(|s| {
        let mut s = s.borrow_mut();
        assert!(s.len() < 4);
        s.push(value);
    });
}
pub fn hfinterop_shapes() -> String {
    HF_SHAPES.with(|s| format!("[{}]", std::mem::take(&mut *s.borrow_mut()).join(",")))
}
impl Node {
    pub fn hfinterop_assert_tx_end(&self, at: u64) {
        assert_eq!(self.rx.hfinterop_tx_end(), (at, Some(at)));
    }
    pub fn hfinterop_render(&mut self, b: super::station::Outgoing) -> Vec<f32> {
        self.station.hfinterop_reply(b);
        self.poll(0.0).unwrap()
    }
}
