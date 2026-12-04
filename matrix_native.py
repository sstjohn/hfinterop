# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Reproducible matrix-only hooks in a disposable copy of verified peer sources.

Original source inventories stay unchanged. Hooks select acquisition tables,
refresh cached demodulators at the explicit payload boundary, and pin payload
packet construction. Coding, modulation, decoding and protocol timers stay native.
"""
import shutil
import tempfile
from pathlib import Path

from interop_kit import sha256


def replace(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise RuntimeError(f'matrix hook anchor differs: {path.name}: {old!r}')
    path.write_text(text.replace(old, new))


def prepare(root, cache, kit=None):
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix='matrix-source-', dir=cache))
    try:
        return prepare_copy(Path(root), dest, kit)
    except BaseException:
        shutil.rmtree(dest)
        raise


def prepare_copy(root, dest, kit):
    shutil.copytree(root, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns('.git', 'target'))
    if kit == 'verityrf':
        prepare_verityrf(dest)
        return dest
    phy = dest / 'crates/xara-phy/src'
    hf = phy / 'hf/mod.rs'
    text = hf.read_text()
    for name, args, field in [('tables', 'bw: Bandwidth', 'tables[bw as usize]'),
                              ('psk_phasors', '', 'psk'), ('ofdm_phasors', '', 'ofdm')]:
        if name != 'tables' and f'pub fn {name}(bw: Bandwidth)' in text: args = 'bw: Bandwidth'
        signature = f'pub fn {name}({args})'
        start = text.index('{', text.index(signature)) + 1
        text = text[:start] + f'\n    if let Some(c) = matrix_control() {{ return &c.{field}; }}\n' + text[start:]
    text += '''
struct MatrixAcquisition {
    tables: Vec<Vec<RecordTables>>, psk: Phasors, ofdm: Phasors,
}
static MATRIX_ACQUISITION: OnceLock<MatrixAcquisition> = OnceLock::new();
static MATRIX_PAYLOAD: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
fn matrix_control() -> Option<&'static MatrixAcquisition> {
    if MATRIX_PAYLOAD.load(std::sync::atomic::Ordering::SeqCst) { None } else { MATRIX_ACQUISITION.get() }
}
pub fn matrix_acquisition(tables: Vec<Vec<RecordTables>>, psk: Phasors, ofdm: Phasors) {
    assert!(MATRIX_ACQUISITION.set(MatrixAcquisition { tables, psk, ofdm }).is_ok());
}
pub fn matrix_payload() { MATRIX_PAYLOAD.store(true, std::sync::atomic::Ordering::SeqCst); }
'''
    hf.write_text(text)
    rx = phy / 'hf/rx/receiver.rs'
    replace(rx, 'impl Receiver {', '''impl Receiver {
    pub fn matrix_reload(&mut self) {
        let records: Vec<_> = self.engines.keys().copied().collect();
        self.engines.clear();
        self.dec = FrameDecoder::new(self.bw);
        self.expect(&records, None);
    }
''')
    arq = dest / 'crates/xara-arq/src/hf/session.rs'
    replace(arq, '    fn transmit(&mut self) {', '''    fn transmit(&mut self) {
        if let Some(level) = self.matrix_pin() { self.level = level; }
''')
    replace(arq, '    fn expected_levels(&self) -> Vec<Record> {', '''    fn expected_levels(&self) -> Vec<Record> {
        if let Some(level) = self.matrix_pin() { return vec![level]; }
''')
    # Environment is set only by the adapter's PAYLOAD command, after acquisition.
    replace(arq, 'impl Session {', '''impl Session {
    fn matrix_pin(&self) -> Option<Record> {
        std::env::var("HFINTEROP_MATRIX_LEVEL").ok().and_then(|s| s.parse().ok()).and_then(Record::new)
    }
    pub fn matrix_payload(&mut self) {
        if let Some(level) = self.matrix_pin() {
            self.level = level; self.prev_level = level; self.next_tx_level = level;
            self.carry.rx_level = level; self.carry.offered = level;
            self.cfg.offer_level = Some(level);
        }
        self.announce();
    }
''')
    station = dest / 'crates/xara/src/station/hf.rs'
    replace(station, 'impl Station {', '''impl Station {
    pub fn matrix_payload(&mut self) {
        xara_phy::hf::matrix_payload();
        self.modm = Modulator::new(self.c.session.bandwidth());
        self.rx.matrix_reload();
        self.c.session.matrix_payload();
        self.drain();
    }
''')
    prepare_staged_xara(dest)
    return dest


def identity(root):
    return {str(p.relative_to(root)): sha256(p) for p in sorted(Path(root).rglob('*')) if p.is_file()}


def prepare_verityrf(dest):
    """Pin native packet construction only after the adapter's PAYLOAD boundary."""
    caller = dest / 'crates/verityrf-modem/src/link_sm.rs'
    with caller.open('a') as out:
        out.write('\nstatic MATRIX_LEVEL: std::sync::atomic::AtomicI32 = std::sync::atomic::AtomicI32::new(0);\npub fn matrix_level(level: i32) { MATRIX_LEVEL.store(level, std::sync::atomic::Ordering::SeqCst); }\npub fn matrix_pin() -> Option<i32> {\n    let n = MATRIX_LEVEL.load(std::sync::atomic::Ordering::SeqCst);\n    (n > 0).then_some(n)\n}\n')
    replace(caller, '    pub fn next(&mut self) -> Option<Send> {', '    pub fn next(&mut self) -> Option<Send> {\n        if let Some(n) = matrix_pin() {\n            self.level = n; self.min_level = n; self.max_level = n;\n            self.expect = Some(n); self.hold_level = Some(n);\n        }\n')
    listener = dest / 'crates/verityrf-modem/src/listen_sm.rs'
    replace(listener, '    pub fn expected_level(&self) -> i32 {', '    pub fn expected_level(&self) -> i32 {\n        if let Some(n) = crate::link_sm::matrix_pin() { return n; }\n')


def prepare_staged_xara(dest):
    """Expose native RX/timer/TX seams without changing modem algorithms.

    Only the disposable, receipted adapter copy is extended. Legacy process()
    remains intact. TX completion is dispatched after its last sample is consumed.
    """
    station = dest / 'crates/xara/src/station/hf.rs'
    replace(station, 'pub struct Station {', '''pub struct Station {
    sweep_muted: Vec<bool>,
    sweep_done: Vec<(Kind, Time, Time)>,
''')
    replace(station, '            un: Unproto::new(cfg.seed),',
            '            sweep_muted: Vec::new(), sweep_done: Vec::new(),\n            un: Unproto::new(cfg.seed),')
    text = station.read_text()
    start = text.index('        self.c.busy.set_bw', text.index('    fn process('))
    end = text.index('        if self.c.session.next_deadline()', start)
    rx = text[start:end]
    replace(station, 'impl Station {', '''impl Station {
    pub fn sweep_complete(&mut self, at: Time) { self.c.now = at; }
    pub fn sweep_tx_complete(&mut self) {
        for (kind, start, end) in std::mem::take(&mut self.sweep_done) {
            self.burst_done(kind, start, end);
        }
        self.c.tx.sweep_unkey(self.c.now, &mut self.c.reports);
    }
    pub fn sweep_rx(&mut self, input: &[f64]) {
        assert_eq!(input.len(), self.sweep_muted.len());
        let fed: Vec<f64> = input.iter().zip(self.sweep_muted.drain(..))
            .map(|(&x, muted)| if muted { 0.0 } else { x }).collect();
''' + rx + '''    }
    pub fn sweep_timers(&mut self) {
        if self.c.session.next_deadline().is_some_and(|d| d <= self.c.now) {
            self.c.session.poll(self.c.now);
        }
        self.drain();
        self.poll_unproto();
    }
    pub fn sweep_next(&self) -> Option<Time> {
        self.c.session.next_deadline().into_iter()
            .chain(self.c.tx.sweep_next(self.c.now))
            .filter(|&d| d > self.c.now).min()
    }
    pub fn sweep_tx(&mut self, n: usize) -> Vec<f64> {
        assert!(self.sweep_muted.is_empty());
        (0..n).map(|i| {
            use super::scheduler::Next;
            let next = self.c.tx.next(self.c.now + i as Time, &mut self.c.reports);
            self.sweep_muted.push(!matches!(next, Next::Idle));
            match next {
                Next::Idle => 0.0,
                Next::Sample(v) => v,
                Next::Last { sample, kind, start, end } => {
                    assert_eq!(i + 1, n, "TX completion must be a boundary");
                    self.sweep_done.push((kind, start, end));
                    sample
                }
            }
        }).collect()
    }
''')
    # Retain every framed byte until the native queue actually removes it.
    # Current inflight/resend sizes can shrink on retry without an ACK.
    arq = dest / 'crates/xara-arq/src/hf/session.rs'
    replace(arq, 'struct TxBuf {', 'struct TxBuf {\n    sweep_arq: usize,')
    replace(arq, '        self.buf.drain(..n.min(self.buf.len()));',
            '        self.sweep_arq = self.sweep_arq.saturating_sub(n.min(self.buf.len()));\n'
            '        self.buf.drain(..n.min(self.buf.len()));')
    replace(arq, '            self.buf.drain(a..a + b);',
            '            self.sweep_arq -= b.min(self.sweep_arq.saturating_sub(a));\n'
            '            self.buf.drain(a..a + b);')
    replace(arq, '            self.tx.inflight.push(take);',
            '            self.tx.inflight.push(take);\n'
            '            self.tx.sweep_arq = self.tx.sweep_arq.max(self.tx.inflight.iter().sum());')
    replace(arq, '                self.link.turn_quit(&mut self.tx.buf);',
            '                self.link.turn_quit(&mut self.tx.buf);\n'
            '                self.tx.sweep_arq = self.tx.sweep_arq.min(self.tx.buf.len());')
    replace(arq, 'impl Session {', """impl Session {
    pub fn sweep_flow(&self) -> (usize, usize, usize) {
        let total = self.buffered();
        let arq = self.tx.sweep_arq.min(self.tx.buf.len());
        // Native VecDeque is growable; the adapter imposes a fixed allowance.
        (total - arq, arq, 65536usize.saturating_sub(total))
    }
""")
    replace(station, 'impl Station {', """impl Station {
    pub fn sweep_flow(&self) -> (Time, usize, usize, usize, usize) {
        let (pending, arq, _) = self.c.session.sweep_flow();
        let pending = pending + self.c.pending.len();
        let free = super::TX_RING_BYTES.saturating_sub(pending + arq).min(65536usize.saturating_sub(pending + arq));
        (self.c.now, pending, arq, free, self.c.tx.sweep_storage())
    }
""")
    scheduler = dest / 'crates/xara/src/station/scheduler.rs'
    replace(scheduler, 'impl TxScheduler {', '''impl TxScheduler {
    pub fn sweep_storage(&self) -> usize {
        self.bursts.iter().map(|b| b.samples.capacity() * std::mem::size_of::<f64>()).sum()
    }
    pub fn sweep_unkey(&mut self, now: Time, reports: &mut VecDeque<Report>) {
        if let Some(u) = self.unkey.filter(|u| now >= u.at) {
            self.unkey = None;
            self.ptt = false;
            reports.insert(u.ready, Report::Ptt(false));
        }
    }
    pub fn sweep_next(&self, now: Time) -> Option<Time> {
        let burst = self.bursts.front().map(|b| {
            if b.pos == 0 && b.earliest > now { b.earliest }
            else { now + (b.samples.len() + b.tail - b.pos) as Time }
        });
        burst.into_iter().chain(self.unkey.map(|u| u.at)).filter(|&d| d > now).min()
    }
''')


def prepare_staged_opennms(root, cache):
    """Add HF-only stage entry points to an inventoried disposable source copy."""
    dest = Path(cache)/'staged-source'
    if dest.exists(): shutil.rmtree(dest)
    shutil.copytree(root, dest, ignore=shutil.ignore_patterns('.git', 'build'))
    station = dest/'mainmodem/station.c'
    text = station.read_text()
    start = text.index('        opennmsmodem_busy_set_bw', text.index('void opennmsmodem_station_process('))
    end = text.index('        opennmsmodem_time d =', start)
    rx = text[start:end]
    timers = text[end:text.index('        return;', end)]
    replace(station, 'struct opennmsmodem_station {', '''struct opennmsmodem_station {
    bool sweep_mask[480], sweep_pending;
    next_t sweep_done;
''')
    with station.open('a') as out:
        out.write('''
// Harness stage mapping. Native process() remains available to legacy runs.
void hfinterop_stage(opennmsmodem_station *s, int stage, opennmsmodem_time at,
                     const double *input, size_t n) {
    if (s->fm || n > 480) abort();
    if (stage == 0) { s->now = at; return; }
    if (stage == 1) {
        if (s->sweep_pending) {
            next_t x = s->sweep_done;
            s->sweep_pending = false;
            burst_done(s, x.kind, x.last, x.start, x.end);
        }
        if (s->tx.has_unkey && at >= s->tx.unkey_at) {
            s->tx.has_unkey = false; s->tx.ptt = false;
            opennmsmodem_report p = rep_make(OPENNMSMODEM_REP_PTT);
            p.on = false;
            rep_insert(&s->reps, s->tx.unkey_ready, p);
        }
        return;
    }
    if (stage == 2) {
        opennmsmodem_vec_resize(&s->fed, n);
        for (size_t i = 0; i < n; i++) s->fed.v[i] = s->sweep_mask[i] ? 0.0 : input[i];
        opennmsmodem_vec_resize(&s->edges, 2*n+1);
        bool *edges = s->edges.v;
''' + rx + '''
        return;
    }
    if (stage == 3) {
''' + timers + '''
        return;
    }
    abort();
}
void hfinterop_tx(opennmsmodem_station *s, double *output, size_t n) {
    if (n > 480 || s->sweep_pending) abort();
    s->tx.air_block = false;
    s->block_serial++;
    for (size_t i = 0; i < n; i++) {
        next_t x = sched_next(&s->tx, s->now + (opennmsmodem_time)i, &s->reps);
        s->sweep_mask[i] = x.k != NX_IDLE;
        output[i] = x.k == NX_IDLE ? 0.0 : x.sample;
        if (x.k == NX_LAST) {
            if (i+1 != n) abort();
            s->sweep_done = x; s->sweep_pending = true;
        }
    }
}
opennmsmodem_time hfinterop_next(opennmsmodem_station *s) {
    opennmsmodem_time next = opennmsmodem_hf_session_next_deadline(s->hs);
    if (next <= s->now) next = OPENNMSMODEM_NO_TIME;
    if (s->tx.has_unkey && s->tx.unkey_at > s->now &&
            (next == OPENNMSMODEM_NO_TIME || s->tx.unkey_at < next)) next = s->tx.unkey_at;
    if (s->tx.bursts.n) {
        burst *b = &s->tx.bursts.v[0];
        opennmsmodem_time start = b->earliest;
        if (s->tx.in_stream && !s->tx.air) start = OPENNMSMODEM_MAX(start, s->tx.rekey_at);
        opennmsmodem_time due = b->pos == 0 && start > s->now ? start :
            s->now + (opennmsmodem_time)(b->samples.n + b->tail - b->pos);
        if (next == OPENNMSMODEM_NO_TIME || due < next) next = due;
    }
    return next;
}
''')
    tnc = dest/'mainmodem/tnc.c'
    text = tnc.read_text()
    start = text.index('    opennmsmodem_time now =', text.index('void opennmsmodem_tnc_process('))
    end = text.index('\n}', start)
    with tnc.open('a') as out:
        out.write('''
extern void hfinterop_stage(opennmsmodem_station *, int, opennmsmodem_time, const double *, size_t);
extern void hfinterop_tx(opennmsmodem_station *, double *, size_t);
extern opennmsmodem_time hfinterop_next(opennmsmodem_station *);
void hfinterop_tnc_stage(opennmsmodem_tnc *t, int stage, opennmsmodem_time at, const double *input, size_t n) {
    hfinterop_stage(t->station, stage, at, input, n);
    if (stage == 3) {
''' + text[start:end] + '''
    }
    flush(t);
}
void hfinterop_tnc_tx(opennmsmodem_tnc *t, double *output, size_t n) {
    hfinterop_tx(t->station, output, n);
    flush(t);
}
opennmsmodem_time hfinterop_tnc_next(opennmsmodem_tnc *t) {
    opennmsmodem_time next = hfinterop_next(t->station), now = opennmsmodem_station_now(t->station);
    opennmsmodem_time due[] = {t->alive_at, t->registered_at, t->tune_by_host ? t->tune_until : OPENNMSMODEM_NO_TIME};
    for (size_t i = 0; i < 3; i++)
        if (due[i] != OPENNMSMODEM_NO_TIME && due[i] > now && (next == OPENNMSMODEM_NO_TIME || due[i] < next)) next = due[i];
    return next;
}
''')
    # Read-only aggregate seams reuse clear_tx's native outstanding-prefix
    # calculation. They neither dequeue ARQ data nor infer remote delivery.
    with (dest/'src/libmodemhf/hf_arq.c').open('a') as out:
        out.write(r"""
size_t hfinterop_hf_arq(const opennmsmodem_hf_session *s) {
    size_t keep=s->tx.owed, sent=0;
    if(s->tx.has_resend) keep=OPENNMSMODEM_MAX(keep,s->tx.resend);
    for(size_t i=0;i<s->tx.inflight.n;i++) sent+=s->tx.inflight.v[i];
    return OPENNMSMODEM_MIN(s->tx.buf.n,OPENNMSMODEM_MAX(keep,sent));
}
""")
    with station.open('a') as out:
        out.write(r"""
extern size_t hfinterop_hf_arq(const opennmsmodem_hf_session *);
void hfinterop_flow(opennmsmodem_station *s, size_t *pending, size_t *arq, size_t *free, size_t *encoded) {
    size_t total=opennmsmodem_station_buffered(s);
    *arq=hfinterop_hf_arq(s->hs); *pending=total-*arq;
    *free=total<OPENNMSMODEM_TX_RING_BYTES ? OPENNMSMODEM_TX_RING_BYTES-total : 0;
    *encoded=0;
    for(size_t i=0;i<s->tx.bursts.n;i++) *encoded+=s->tx.bursts.v[i].samples.n*sizeof(double);
    if(total>65536 || *encoded>67108864) abort();
}
""")
    replace(tnc, 'struct opennmsmodem_tnc {', 'struct opennmsmodem_tnc {\n    size_t throughput_admitted;')
    replace(tnc, 'opennmsmodem_station_send(t->station, in.data.v, in.data.n);',
            '{ size_t before = opennmsmodem_station_buffered(t->station);\n'
            '                opennmsmodem_station_send(t->station, in.data.v, in.data.n);\n'
            '                t->throughput_admitted += opennmsmodem_station_buffered(t->station)-before; }')
    with tnc.open('a') as out:
        out.write(r"""
extern void hfinterop_flow(opennmsmodem_station *, size_t *, size_t *, size_t *, size_t *);
opennmsmodem_time hfinterop_tnc_now(opennmsmodem_tnc *t) { return opennmsmodem_station_now(t->station); }
void hfinterop_tnc_flow(opennmsmodem_tnc *t, size_t *pending, size_t *arq, size_t *free, size_t *admitted, size_t *encoded) {
    hfinterop_flow(t->station,pending,arq,free,encoded); *admitted=t->throughput_admitted;
}
""")
    return dest
