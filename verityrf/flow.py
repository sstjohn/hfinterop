# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Read-only native queue observations in the disposable, receipted bench copy."""
from matrix_native import replace


def prepare(source):
    host = source / 'crates/verityrf-host/src'
    commands = host / 'commands.rs'
    replace(commands, 'pub struct QueueView {', '''pub struct QueueView {
    /// Bench-only (unframed host bytes, retained ARQ prefix, allocated byte storage).
    pub bench_flow: (usize, usize, usize),
''')
    with commands.open('a') as out:
        out.write('''
// Read-only: the native runners publish this with their existing QueueView.
pub fn bench_flow(sm: &verityrf_modem::link_sm::CallerSM) -> (usize, usize, usize) {
    use verityrf_modem::link_sm::Send;
    fn end(frame: &Send) -> usize {
        if !frame.is_frame() { return 0; }
        (frame.pos + frame.used()).max(frame.second.as_deref().map(end).unwrap_or(0))
    }
    fn storage(frame: &Send) -> usize {
        frame.payload.capacity() + frame.second.as_deref().map(storage).unwrap_or(0)
    }
    let pos = sm.pos.min(sm.payload.len());
    // A poll retains last_frame. A partially acknowledged pair retains its hole
    // until the earlier frame is acknowledged. Neither consumes host credit.
    let framed = sm.current.as_ref().map(end).unwrap_or(0)
        .max(sm.last_frame.as_ref().map(end).unwrap_or(0))
        .max(sm.hole.map(|(_, b)| b).unwrap_or(0)).max(pos).min(sm.payload.len());
    (sm.payload.len() - framed, framed - pos,
     sm.payload.capacity() + sm.current.as_ref().map(storage).unwrap_or(0)
        + sm.last_frame.as_ref().map(storage).unwrap_or(0))
}
''')
    replace(host / 'runner/caller.rs', '            stream: self.sm.payload.len(),',
            '            bench_flow: crate::commands::bench_flow(&self.sm),\n'
            '            stream: self.sm.payload.len(),')
    replace(host / 'runner/listener.rs', '            listener_link: lis,',
            '''            bench_flow: self.txsm.as_ref().map(crate::commands::bench_flow)
                .unwrap_or((self.txq.len(), 0, self.txq.capacity())),
            listener_link: lis,''')
