<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Aether source ledger

These locations refer to tag `v0.3.0-beta.24`, commit
`f1ab937bb2ac8e2d41f19d13f979dbaf892494c9`. [source-audit.json](source-audit.json)
holds each file's hash at the pin; [pin.json](pin.json) binds the release
archive and its extracted file inventory.

| Upstream file | Lines and relied-on interface |
| --- | --- |
| `core/aether-link/Cargo.toml:2` | Package identity; dependency declaration at 14. |
| `core/aether-phy/Cargo.toml:2` | Package identity; dependencies at 14, build dependencies at 18. |
| `core/aether-fec/Cargo.toml:2` | Package identity and generated-table build dependency. |
| `core/aetherd/Cargo.toml:2` | Package identity; platform and library dependencies at 14. |
| `core/aether-link/src/lib.rs:15` | Public frame, engine and PHY modules; re-exports at 23, 29 and 33. |
| `core/aetherd/src/lib.rs:14` | Public air module; NullPtt re-export at 63-64 and Station/StationConfig at 66. |
| `core/Cargo.toml` | 1 `[workspace]`; 6 `version =`; 7 `edition =`; 9 `license =` |
| `core/Cargo.lock` | 19 `name = "aether-fec"`; 26 `name = "aether-link"`; 41 `name = "aether-phy"`; 60 `name = "aetherd"`; package versions follow each name. Setup appends only its own path package and builds with `--locked`. |
| `core/aether-link/src/granted.rs` | 83 `pub enum Action`; 70 `pub enum State`; 172 `pub const DECODE_BUDGET_S`; 176 `pub const KEY_S`; 178 `pub const GUARD_S`; 180 `pub const SLACK_S`; 528 `impl Default for GrantConfig`; 1031 `pub struct GrantedEngine`; 1137 `tx_queue:`; 1140 `records:`; 1051 `now` clock field; 1893 `next_deadline`; 1366 `pub fn new(`; 1594 `pub const fn state(`; 1898 `pub fn drain(`; 1962 `pub fn connect(`; 2142 `pub fn disconnect(`; 2228 `pub fn send(`; 2269 `pub fn pin_mode(`; 2596 `pub fn on_tx_done(`; 2644 `pub fn on_tx_dropped(`; 2666 `pub fn on_tx_delayed(`; 2679 `pub fn tick(`; 2696 `pub fn on_preamble(`; 2716 `pub fn on_frame`; 246 `const RV_SEQUENCE`, the only redundancy versions a data frame is sent at (5557 `let rv = RV_SEQUENCE[`); 5324 `fn data_frames(` |
| `core/aether-link/src/phy.rs` | 25 `pub struct TxFrame`; 52 `pub trait SoftFrame`; 100 `pub struct PhyTiming` |
| `core/aether-link/src/frames.rs` | 44 `pub const CONTROL_BYTES`; 457 `pub const fn with_bandwidth`; 309 `pub fn decode_data(` |
| `core/aetherd/src/air/mod.rs` | 73 `pub struct HeardFrame`; 53 `pub enum Listening`; 162 `pub trait FrameDecoder`; 176 `pub trait ChannelSense`; 201 `pub trait Air` |
| `core/aetherd/src/air/hf.rs` | 60 `pub fn new(`; 149 `info`; 158 `timing`; 162 `ladder`; 255 `decoder`; 299 `sense`; 303 `sense_mut`; 181 `fn take_block(`; 219 `fn listen_next(`; 259 `fn render(`; 375 `impl FrameDecoder`; 448 `pub fn phy_timing(` |
| `core/aetherd/src/station.rs` | 192 `impl Default for StationConfig`; 514 `fn burst_limit_s(`; 723 `pub fn trusted_measurement`; 1456 `pub fn new(`; 1664 `pub fn device_played(`; 1690 `pub fn device_drains_at(`; 1784 `pub fn queued_bytes(`; 1845 `pub fn take_received(`; 1850 `pub fn take_events(`; 2143 `pub fn connect(`; 2319 `pub fn send(`; 2447 `pub fn disconnect(`; 2663 `pub fn quiescent(`; 3749 `pub fn capture(`; 3900 `pub fn playback(`; 3947 `let asked = std::time::Instant`; 4189 `fn finish_transmission(`; 4521 `fn absorb(`; 6303 `fn heed_preambles(`; 7564 `fn starts_an_exchange(`; 8301 `pub(crate) fn run(` |
| `core/aetherd/src/station/bandwidth.rs` | 129 `pub fn params_for(` |
| `core/aetherd/src/host/mod.rs:1` | Native command host and socket-server distinction; frontend deferred. |
| `core/aetherd/src/kiss/mod.rs:1` | Native KISS datagram semantics; frontend deferred. |
| `core/aetherd/src/config.rs` | 93 `lead_ms: u32`; 103 `default_host_lead`; 2092 `lead_ms = 150` |
| `core/aetherd/src/channel_link.rs` | 14 `//! The wire`; 53 `pub struct ChannelLink` |
| `core/aetherd/src/ptt.rs` | 1175 `pub struct NullPtt`; 1180 `impl Ptt for NullPtt` |
| `core/aether-phy/src/modes.rs` | 600 `pub fn n_rungs(`; 570 `pub fn ladder(` |
| `core/aether-phy/src/modem.rs` | 440 `pub fn rung_burst_following(`; 473 `pub fn control_burst_of(` |
| `core/aether-phy/src/stream.rs` | 78 `pub const TRUSTED_CONFIDENCE` used by the bridge's preamble gate. |
| `core/aetherd/tests/two_daemons.rs` | 1 `//! Two real` |
| `tools/channel_server.py:1` | Native lockstep channel harness reference. |
| `tools/session_matrix.py:1` | Native scenario and lifecycle reference. |

The release speaks link protocol 13. Its workspace includes the
`aether-phy-fm`, `aether-packet` and `aether-chat` members, and `aetherd` has a
git dependency on RadioPost. `Air::render` takes the engine's lead
(`Action::Transmit::lead_s`; zero on HF), and `TxFrame` carries `level_qdb` and
`relay`. The 2,300 Hz air states `CAP_FAST`: a session both ends offer it
to adds dense rungs 20 to 25 after the existing ladder and allows 12 data
frames in a transmission, where other sessions allow 6. `GrantConfig`'s default
`max_data_frames` is 22, clamped to the session's limit. The bridge renders
with the engine's lead, fills the new frame fields with their HF values, and
offers the capabilities its air states, as Station does.

The Rust callers (`bridge.rs`, `native.rs`, `instrumentation.rs`, `fixtures.rs`,
`wire.rs`, `reference.rs`, and `session.rs`) use these interfaces:
action/state variants and TX gates; sample-clock, deadline and queue fields;
SoftFrame/HARQ decoding; muted RX and trusted preambles; renderer/ladder fields;
and Station configuration, playback-clock reports, delivery and close methods.
Additional private diagnostic fields are `granted.rs:354` (`max_data_frames`),
653/655 (`TxRecord`/`body`); Station's `connected` is at 1646 and the native
in-memory two-station audio loop is at 8301.

The runtime uses the public engine and HF air interfaces above. Only the staged
copy appends a clock-field setter, read-only queue accessors and diagnostic round constructors to
`granted.rs`; production methods remain unchanged. The ordinary reference
compiles from a separate source copy without those additions. The independent
Station session driver follows the native in-memory audio harness. It retains
the PTT `Instant` residual and station policies, so fidelity compares exact
application bytes and orderly close there. PCM and receive vectors compare
the separately linked native HF air implementations at identical inputs.

The staged transport is private IPC. The channel protocol belongs to the
native harness. The bridge does not enable network hosts, KISS, devices or
`sim.rs`. Compilation, native-reference fidelity, replay, flow, spectrum and
throughput qualification run on Linux ARM64.
