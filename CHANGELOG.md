<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Changelog

## 0.3.11

- The release workflow gives the wheel selftest jobs 45 minutes.

## 0.3.10

- The speedbird kit pins SPEEDBIRD `0.1.19+20261206.125453`.

## 0.3.9

- `monitor` scores receive-only monitors on a third station's recording of
  finished sweep contacts. It mixes an attempt's retained transmit audio to a
  station M over paths of its own (`monitor/1` keys, per-path SNR and model),
  writes the recording from the start or from the first data keying, and
  scores each monitor's JSON rows against the bench's record: frames found
  with and without integrity, by sender and by frame type where a bench-owned
  ARDOP bridge reports it, sender, frame type and session ID correct, wrong or
  not given, duplicates, false frames, time error, payload located in each
  direction's stream, and opening, turns and close recognized. Keyings cut by a
  late join are counted apart. Payload is searched in the transfers offered
  before the keying, and the ARDOP 1 session ID is computed from both calls. A
  malformed monitor row is a `monitor-error`. `summary.txt` gives the share
  recovered by SNR. Contacts without retained audio and `hfinterop.channel/2`
  cells are not applicable. See
  [Monitor conformance](CHANNELS.md#monitor-conformance).
- ARDOP Burst scenarios `early-close` and `recall`. In `early-close` the callee
  sends `ABORT` or `DISCONNECT` as soon as the link is up, and the result
  records each station's host lines, keyings and session end for `seconds`
  after. In `recall` a caller-to-callee outage runs until the caller reports the
  link down, and the caller calls again at once; the result records when each
  station ended the old session, whether the recall was answered and went on
  the air, the new stream and any old-session bytes that arrived after the
  restore.
- Aether's TX composition sample draws retransmission and floor redundancy
  versions from the pinned engine's `RV_SEQUENCE` (0, 2, 3), as the fixture
  inventory does; it drew rv 1, which Aether never sends, and failed
  qualification. The TX inventory check reads `RV_SEQUENCE` from the pinned
  source and refuses an inventory that leaves out any of its versions.
- `voice` scores digital voice through the channel with a speech recognizer:
  Piper reads a fixed script, each pair's transmitter, the channel and receiver
  carry it, and whisper.cpp transcribes it. Results give word error rate,
  callsign and signal-report errors, the callsign decoded from RADE V2's text
  channel and time to sync, beside the recognizer's floor on the clean speech
  and the spread across voices and channel realizations. FreeDV 3.0.0 RADE V2
  and SSB, at equal peak power, are declared; another implementation plugs in
  as a TOML endpoint. Setup pins every component by version and SHA-256.
- A sweep blackout over the closer's peer's last keying before its session end
  exercises the lost-close path. `lost_close` records the masked confirmation,
  the closer's later keyings, any answer, both session ends and their gap, and
  whether each side's close was orderly; the close, `goodbye_acked` included, is
  `one-sided` when either was not. Blackout entries over the confirmation or a
  re-close carry `masked_close`. A masked close request the peer never answered
  is `request-lost` and leaves coverage as it was; a close the bench cannot
  attribute is `unidentified` with the reason. A close keying counts as masked
  when a blackout covers its whole main path, after the channel delay, and as
  heard when none touches it; a partly masked one leaves the close
  `unidentified` ("keying partly masked"). Throughput and Winlink cells take
  no blackouts and do not record it.
- Sweep condition `close_event = "drop-confirmation"` zeroes the peer's first
  keying toward the closer after the closer's close keying ends, PTT on to PTT
  off, before it enters the channel, and records the blanked span on the TX and
  bus timelines in `close_event` and the channel receipt. PACTOR results say
  `reply-after-close-lost`. It is refused for `bench-fixture` and
  throughput plans, and reports keep its cells out of the condition summary.
- `voice` declares SSB, processed (`ssb-processed`): compression, then envelope
  clipping and a splatter filter, three passes, after the SSB transmit filter;
  settings read from its own declaration through `{endpoint}` and recorded in the
  result. Levels are set and measured on the
  envelope, the magnitude of the analytic signal. The table gives each pair's
  envelope peak-to-average ratio and inserted words, and states that its SNR is
  a peak-power SNR.
- Sweep and throughput transfers and Winlink calls record a `delivery_diagnosis`
  when bytes fall short: `corrupted`, `misdelivered`, `truncated-then-closed`
  or `incomplete-open`, with offsets, the last delivery sample and the delivery
  gaps; null after a bench fault or clipping. Summaries count them; verdicts are
  unchanged.
- `audio-mer` measures an audio path, simulated rigs or a WAV capture, with a known
  16QAM signal and reports fixed-gain MER, EVM, correlated and uncorrelated error,
  and outer-ring compression.
- Kit `hfmodem-ion` pairs hfmodem's Ion HF staged-pipe seam with Ion HF; Ion HF contact cells, self-pairs
  included, run on its staged endpoint and need a current qualification; sweep scenario `bulk-10k` sends
  10,000 bytes each way.
- Mercury TX fixtures and admissions cover every ladder level a session can select
  at each bandwidth, including the 64-QAM top rung (QAM64C2 at 2300 Hz, QAM64C2W
  at 2750 Hz).
- Sweeps and `selftest` run on Windows. Process groups are Job Objects,
  SIGTERM is a console break, locks are `msvcrt` byte locks and directories
  are flushed through backup-semantics handles. Adapter file-size limits are
  not enforced there, and `process.json` says so.
- Windows pipe replies are read by a thread per pipe rather than a 1 ms peek
  loop, so a reply wait ends at its deadline and a retired stream's reader stops.
- The channel filter and the Winlink passband ship as fixed coefficients
  (`channel_filters.hex`, `winlink/channel.hex`, hashes checked at load), so
  plans expand to the same filter receipts on macOS, Linux and Windows. A run
  refuses a plan that records other coefficients; Linux plans made before this
  record them.
- Plans no longer depend on how the host rounds floating point, so a
  declaration gives the same `plan_sha256` and `cell_id` on macOS, Linux and
  Windows. Both filters ship their band integrals, and the `short+long/1` echo
  power ratio and the sequential test's log boundaries are correctly rounded in
  Decimal. A channel-access plan names its noise generator; the noise bytes'
  hashes and the sources' passband and active fractions go to
  `sources/sources.json` and to each scenario result. This holds for sweep,
  channel-access and Winlink plans. Throughput plans embed host-measured
  admissions and are refused on another host with "stale admission binding";
  run admission again there.
- Every sweep, throughput, Winlink and channel-access plan hash and cell id
  changes with this release on every platform, because the plans hash the
  channel code. A stored plan is refused ("harness changed after expansion;
  create a new plan", "hfinterop changed since this plan was written; start a
  new run", or "channel_access.py changed since this plan was written; plan
  again"). Finish runs in progress on the version that planned them.
- Channel receipts sum level energy with `math.fsum`, not BLAS `np.dot`, so
  `levels` energies and checkpoint hashes no longer depend on the BLAS build or
  CPU, and differ in the last bit from earlier receipts.
- Channel receipt `environment` adds the machine, the SIMD features numpy
  enabled and numpy's BLAS; simulator validation files must be regenerated.
- Winlink plans no longer record the host platform. Each trial result records
  the numeric environment, and the report's System line lists it; reports of
  older runs show the planning host's platform.
- Sweep and throughput event journals no longer record the per-quantum
  `STAGE-ACK` and `BARRIER-ACK` replies; the runner still checks each one. A
  sweep cell's journal bound, enforced and reserved, is 2 KiB per endpoint and
  10 ms quantum plus hex room for host input and for delivered data up to the
  2 MiB delivery refusal, which is reported ahead of any journal overflow.
- A watchdog records `host-suspended` instead of `ipc-watchdog` when an IPC
  wait's deadline passed more than 10 s before the runner ran again, or the wall
  clock moved more than 10 s apart from the monotonic clock during the wait or,
  for a wall-time watchdog, its last step. Sweeps, throughput sessions and
  workers, multi-station runs and hfmodem demand probes record it.
- Sweep scenario `bulk-30k-a` sends 30,000 bytes A→B with a 1,800 s transfer deadline.
- `hfinterop --kit aether tx` renders and measures its fixtures in batches and keeps
  only the captures the receiver decodes, so it reserves those and one batch from
  the native durations instead of 30 s for every fixture.
- `hfinterop --kit data2g tx` renders and measures its fixtures in batches and keeps
  none of their audio, so it reserves one batch instead of every native, ordinary
  and converted capture.
- `hfinterop --kit ion tx` renders and measures its fixtures in batches and keeps
  only the RX vectors' captures, so it reserves those and one batch instead of
  four renders of every fixture.
- `hfinterop --kit ion tx` no longer holds 100 GiB for the replay and campaign, and the
  Aether, Data2G and Ion `replay` steps check room for each session's full horizon before it runs.
- Sweep `retention` now deletes audio: `failures-and-controls` keeps attempt
  PCM only for failed and self-pair cells, and the new `summaries` keeps none.
  Plans reserve only the audio a policy keeps plus one running cell.
- Mercury contacts hash each source tree behind the staged build (the pinned
  source, the build and reference trees, the staged source and the TX reference
  source) once per run instead of at every endpoint start. Receipts, runtime
  files, built artifacts and probes, and fidelity and qualification evidence
  are still hashed at every start.
- `selftest` run from a checkout no longer imports a sibling directory, such as
  an `hfmodem` clone beside it, in place of the installed package.
- Add `hfinterop weak-signal` for FT8 and WSPR. Setup builds ft8_lib 2.0 and
  WSJT-X 3.0.2's `wsprsim` and `wsprd`. A run checks each encoder's message
  bits, channel symbols, tone spacing, symbol length, start and occupied
  bandwidth against the written descriptions, feeds every encoder's WAV file to
  every decoder, and measures the 50% decode SNR in 2500 Hz under time and
  frequency offsets, drift and crowded slots, with false decodes on noise
  alone. Other implementations join through a TOML declaration. See
  [FT8 and WSPR](docs/WEAK-SIGNAL.md).
- Add `hfinterop contact-steps plan` and `run`. A connected-mode contact
  (connect, data each way compared byte for byte, close) runs as a control
  and with one step: a keyed transmission lost, chosen by station and ordinal
  or by phase (connect, data, ACK, close); a bandwidth command sent to one
  station (`BW` for opennms and speedbird, `ARQBW` for the ARDOP kits); or the
  SNR stepped down or up. Speed steps fire at B's second delivery of A's data,
  so the rate before covers the first two. A bandwidth report that follows
  the bench's own command is recorded; any other still ends the contact. Each
  row records the lost span and the keyings that followed, host speed lines
  verbatim, bit rates before and after a step, and how the contact ended. Kits
  without a bandwidth command read not applicable with the reason. See
  [Contact steps](docs/CONTACT-STEPS.md).
- `hfinterop modem-report` adds a contact-steps section per protocol, with a
  table of contacts and a timeline of keyings, lost spans and speed reports.
- The Mercury kit pins release v1.9.28.
- The Ion HF kit and the IONOS channel port pin release v0.1.0-beta.1. Ion
  checks cover its 2.45 kHz ladder, not the new 500 Hz levels.
- Add the Data2G and Aether HF self-pair kits for Linux ARM64: staged
  sample-clock PCM endpoints with native-reference replay and explicit flow,
  level and occupied-bandwidth admission. Data2G pins v1.0.0-beta4 and Aether HF
  pins v0.3.0-beta.24.
- The m0lte kit builds on macOS with .NET SDK 11.0.101.
- The throughput summary lists every unmeasured occupied class, 1200 Hz
  included.
- Single-implementation protocols are identified by their declared version:
  `mercury/1.9.28-rev0`, `data2g/1.0` and `aether/link-13`. Two kits with the
  same identity pair in sweeps and throughput plans; other pairs are refused
  with `protocol-differs` or `version-differs`. Each kit's `implementation` and
  receipts name the source it runs. A cell one endpoint cannot run names that
  endpoint, its reason and its reason code.
- Add the `osprey`, `hobby` and `hfmodem-aether` kits, hfmodem's Mercury,
  Data2G and Aether HF implementations. `HFMODEM_TREE` and
  `HFMODEM_COMMIT` select a local commit instead of the pinned tag, labelled
  `hfmodem own commit COMMIT`. Sweeps run the selected commit's staged pipe
  module, and throughput cells run where that pipe answered setup's `FLOW`
  request. Transmit PCM goes out at a fixed gain per width that setup measures
  from a clean self-pair contact: 0.12 over the median active RMS of its bursts.
  Sweep and throughput rows record each burst's native peak and active RMS, the
  active RMS sent and its effective SNR; native PCM at or above full scale is a
  transmit finding.
- Add multi-station channels. A `Network` gives every ordered pair of
  stations its own seeded path, or none, and each station the sum of the
  stations it hears plus one receiver noise, with each path's SNR held against
  it. `hfinterop multi-station plan` and `run` put stations A to J on one
  sample clock with their sessions and a path matrix, and record each
  station's keyings and deliveries and where transmissions overlapped as
  heard. `channel-access plan --occupant PROTOCOL:KIT` adds `live` scenarios
  with that kit's pair occupying the channel. See
  [Multi-station channels](CHANNELS.md#multi-station-channels).
- `hfinterop modem-report` adds a rig front-end section, delivery and time to
  deliver with itself through `ideal/1`, `data-wide/1` and `ssb-narrow/1` on
  the clean channel and `watterson-moderate/1` at 20 dB SNR, and a channel-access
  section per protocol `channel-access` accepts the implementation on. Calls on
  an occupied channel carry the tool's verdicts; each scenario has a timeline
  of occupancy, keyings and busy reports. `plan --interferer-source` is also
  the channel-access capture.
- Add `hfinterop channel-access plan` and `run`. A self-paired station is
  called with CW, band-limited noise bursts or a `--capture` transmit
  recording keyed on the channel from before the call, or the interferer
  starts in an idle gap of a live link, at several SIRs, beside clear-channel
  controls. Each row records first key-up times, keyed intervals, overlap with
  the interferer and the host status lines verbatim. Calls are judged against
  the Winlink HF Modem Acceptance Standard's busy-channel requirement; the
  rest are measured. Every kit a sweep can call on the staged sample clock
  applies; kits with no host interface are judged on keying alone. See
  [Channel access](docs/CHANNEL-ACCESS.md).
- Add declared rig front ends at the station seams: a Chebyshev IF filter on
  TX and RX, TX ALC, RX AGC, an optional key-up lead, and half-duplex receive
  with a T/R turnaround when `turnaround_ms` is declared. TX output is zero
  outside keyings. Channel conditions take `front_end` per station and
  `hfinterop throughput` takes `--front-end`. Profiles are `ideal/1`,
  `data-wide/1` and `ssb-narrow/1`; the plan records every parameter,
  comparison and summary groups key on the declaration, and an all-ideal
  declaration leaves the plan unchanged. `channel-validate` measures each
  profile's ripple, edges, group delay, ALC and AGC step responses alone and
  after the filter, lead and turnaround timing, and the station clocks'
  realised ratio. See [Rig front ends](docs/FRONT-END.md).
- `hfinterop modem-report plan --interferer-source PATH` declares a keyed-audio
  source, recorded in the plan with its SHA-256. The interference section then
  adds co-channel keyed audio from that file at the CW condition's SIR; without
  it that condition reads not testable. `run` refuses a source that changed
  since planning.
- Add the remaining ITU-R F.1487 Annex 3 conditions as channel presets:
  `watterson-lowlat-quiet/1`, `watterson-lowlat-disturbed/1`,
  `watterson-midlat-nvis/1`, `watterson-highlat-moderate/1` and
  `watterson-highlat-disturbed/1`. High-latitude quiet is
  `watterson-moderate/1`'s tuple. Add `watterson-2ms-0.5hz/1`,
  `watterson-2ms-5hz/1`, `watterson-5ms-1hz/1` and `watterson-5ms-5hz/1` for
  MIL-STD-188-110C Table XVI, so every row of that table now has a bench
  channel and a verdict. Existing presets keep their samples and receipts, and
  the named throughput plans keep their six-model grid.
  `channel-validate --extended` sounds each new preset from emitted PCM and
  checks its Doppler spread, centroid and path independence; every preset's
  delay is checked by impulse.
- Add opt-in real-time measurement for staged sessions: CPU per second of audio
  for each endpoint's process tree, per-block CPU and wall-service p50/p95/p99,
  sampled peak memory and `ru_maxrss`, and an optional host CPU kernel for
  normalised figures. Paced mode runs against the wall clock at a declared block
  size, replaces each late TX block with silence and drops a capture block when
  a station falls more than a block behind, recording misses, lateness and
  overruns. Paced rows are not repeatable and need one throughput worker.
  Sweeps declare `realtime`; throughput plans take `--realtime-block-ms`,
  `--paced` and `--cpu-kernel`.
- Add declared, seeded audio faults at the station seams: dropouts, sample
  slips and underrun bursts, realized to exact samples in the plan. Sweep
  conditions take `faults`; throughput plans take `--faults`. See
  [Real-time behaviour](docs/REALTIME.md).
- Sweeps take `keyed-audio/1` interferers. `source` names a 48 kHz float64
  PCM file, such as a run's `tx-a.f64le` capture, relative to the
  specification's directory; the plan records its path and SHA-256, and each
  cell whose file has since changed or gone records `preflight-mismatch`.
  Keyed audio meets `sir_db` over the source's active frames, those within
  20 dB of its strongest, and starts at a seeded active sample; a source under
  1% active is refused. See
  [Impulsive noise and interferers](CHANNELS.md#impulsive-noise-and-interferers).
- Add `hfinterop modem-report`. `plan` resolves one named implementation and
  each peer as the tools will and writes the applicable sections with fixed
  seeds; `run` runs them, resumes unfinished sweeps and refuses a changed plan;
  `render` writes `report.html` and `report.json` (schema
  `hfinterop.modem-report/1`) from the result files. The report gives
  conformance per written standard and clause, differences against each peer
  by calling side with each implementation's failures with itself apart,
  completion and throughput against SNR, emission spectra against their masks,
  host interface outcomes, delivery times, every peer's pins and the plan hash.
- `hfinterop emissions` keeps the mask profile of each implementation's
  least-margin burst: level and limit against offset from the centre.
- `hfinterop emissions --passband [LABEL=]LOW:HIGH` judges each burst's 99%
  occupied band against declared edges, and `--passband-width [LABEL=]HZ`
  against a declared width. Each burst records its edges, width, centroid and
  power outside the band judged. `--sweep-run` measures a sweep run's transmit
  audio grouped by bandwidth setting. Every burst's 99% edges count, short
  bursts included. `hfinterop modem-report` plans a short clean-channel
  transfer per bandwidth setting, reports each setting's 99% occupied band, and
  judges it against a passband or width declared with `plan --passband` or
  `--passband-width`.
- `hfinterop modem-report` adds three sections. MIL-STD-188-110 serial-tone
  stations get a pattern BER run per row of the serial-tone performance table,
  with the named implementation's own verdict per row and a log-scale chart per
  mode of each row's BER and one-sided bounds. Each sweep protocol gets real-time figures for the implementation with
  itself, unpaced and paced against the wall clock, and delivery under
  co-channel CW at 10 dB SIR, Class A impulsive noise and a declared audio fault
  set beside the same 15 dB SNR without them, marked measured. A section with
  planned items that have no result reads incomplete.
- Add impulsive noise and interferers to the common channel, off by default:
  Middleton Class A receiver noise at the same mean power as AWGN at `snr_db`,
  and CW, swept-carrier and keyed-audio interferers with their own `sir_db`.
  Plans take `channel.impulsive`, `channel.interferers` and a `channel.sir_db`
  axis; keyed audio takes caller PCM through `Channel` and `Duplex`. Draws use
  the indexed Philox streams, and simulator validation checks Class A
  statistics and interferer power, frequency and keying.
- Add physical-layer bit error rate runs. `hfinterop --kit willt125 ber` sends an
  O.150 PN9, PN15 or PN23 pattern through every pair of stations, self-pairs
  included, and counts flipped, lost and unsynced bits, inserted bits, losses of
  sync and slips, resynchronising after each slip. A trial that never finds the
  pattern is `not-acquired` and is counted apart from the BER.
  Each pair reports its BER with an exact interval and one widened for clustered
  errors. `--requirement` runs a row of the serial-tone performance table of
  MIL-STD-188-110C on its bench channel and SNR, for the bits its declared test
  needs and at least 100 interleaver spans and fade periods, and gives each pair
  `meets`, `does-not-meet` or `inconclusive`; rows without a bench channel get no
  verdict. `requirements` prints the table, its bench channels and the bits each
  verdict needs. A willt125 setup from an earlier version is stale; run setup
  again.
- Add `hfinterop fuzz host`, a seeded robustness suite for the VARA, ARDOP and
  PTC (JHOST4) host interfaces. It starts a kit endpoint per case through the
  kit's own launch path, starts an implementation's own TCP host server per case
  with `--launch`, or reaches listening host ports with `--connect`. Cases send
  oversize and unterminated lines, split and pipelined writes, input interleaved
  across the command and data ports, binary in text, unknown verbs, invalid
  arguments, out-of-state commands, host reconnects and JHOST4 framing faults.
  Each case is classified as accepted, refused, ignored, closed, hung, crashed or
  wrong state by a follow-up probe, checked against the written interface
  description with its source where that states the effect, and replayable by
  id from the recorded root seed or from its recorded case. Each result names
  its seam; framing cases do not run where the seam frames the input itself.
  Calling cases need `--allow-calls` on TCP targets. Exit 3 marks a crashed or
  hung implementation.
- The Winlink screening record attributes each white-noise trial refused for
  receive SNR: the keying station's offset from its calibrated level, the noise
  power's offset from calibration, and calibration's own error.
- `hfinterop --kit ion tx` refuses an existing output directory and, when space
  is short, states what it needs against what the filesystem holding the
  fixtures has free.
- Add supplementary verdict statistics; verdicts and counts do not use them.
  Sweep summaries give the SNR at 50% and 90% delivery on each SNR ladder, with
  profile-likelihood intervals, or a bound when no curve fits. A sweep may
  declare a sequential delivery test in its plan; each stream then ends
  `conforms`, `does-not-conform` or `inconclusive`, and the streams' exact
  p-values carry Holm and Benjamini-Hochberg adjustment. The Winlink record adds
  exact lower bounds on each complete point's delivery probability and each
  profile's delivery thresholds.
- ARDOP:
  - Add ARDOP Burst pairs, matrix cells and channel sweeps with
    `--protocol ardop-burst`. A pass requires the same Burst stream at both
    stations, a width reported after the call, every payload byte, and close
    reports that match the bytes delivered.
  - Add the ARDOP 2 TNC kits for Linux, one per pinned release: `ardop2-tnc`
    (2.0.0 field test 623) and `ardop2-tnc-alpha2` (2.0.0-alpha.2). The program
    is closed source and hfinterop never redistributes it: setup fetches each
    user's copy and checks it against pinned hashes, or takes a copy that the
    user downloaded. The ARDOP 1 kits, matrix and defaults are unchanged.
  - Add the `besra-burst` kit, hfmodem's Besra with ARDOP Burst.
  - Add `hfinterop --kit ardop scenarios`, `contacts` and `contacts-table`.
    Their plans compare two Burst kits as peers: every cell and Burst case runs both
    self-pairs and the cross pair on the same channel and station seeds, scores
    each check at both stations, and sets each cross result beside each kit's
    self-pair. The shipped plans pair `ardop2-tnc` with `besra-burst`;
    `contacts --set releases` pairs the two ARDOP 2 releases. Stations run half
    duplex.
  - Setup of `besra` and `besra-burst` records the commit and hashes the pinned
    tag resolved to. `HFMODEM_TREE` and `HFMODEM_COMMIT` select a local commit
    instead. The `besra` kit starts Besra with Burst off.
  - Add `throughput demand`, which measures native ARDOP round demand. It
    accepts `ardopcf`, `besra`, `m0lte` and `ardopb`; the bench marks `ardopb`
    demand incomplete when its pinned TX queue bound equals HIGH. Add throughput
    admission for `ardopcf` and `m0lte`. Besra demand and admission need a
    reviewed list of the source lines that touch Besra's queues for the
    selected hfmodem commit.
  - Besra demand has reviewed sets for v0.10.2 and v0.10.3. A queue held in
    IDLE and a NAK resent on its timer are declared Besra behaviour.
  - A demand capture that differs from its review is marked
    `differs-from-review` and refused as evidence by name.
  - The bench's peer answers every IDLE.
  - Allow an ARDOP worker 5 s to exit, instead of 0.5 s, before it counts as
    stuck.
  - Run the Burst cross pair with each kit at station A and at station B, each
    station calling. Each station of a cross result is set beside the same
    station of its kit's self-pair, and each self-pair station is met by exactly
    one cross contact.
  - Add `contacts --set extra`: contacts of the matrix on the seeds of the cell
    they change, with their bytes changed or with a rig `max_key_s` at each
    `besra-burst` station. `contacts-table` sets each beside its cell.
  - Add `contacts --set optional`: self-pairs of the plan's `[optional]` kits
    leave the short set and run as their own set.
  - A case's `arqbw` sets each station's ARQBW as `<width>MAX` or
    `<width>FORCED`, and `callers` names the calling stations: `A`, `B` or both.
  - The `answer` case kind records whether a direct call is answered within the
    connect bound, the width of each station's first `CONNECTED`, any later
    `CONNECTED`, and the `BW` lines reported after the call.
  - `contacts-table` counts an entry found in two shards once when its id and
    result agree, and lists it as run twice otherwise.
  - Scenario findings name their station.
  - Add `hfinterop --kit ardop contacts-diff`, which sets two contacts or
    scenarios result directories side by side and lists, per cell and station,
    the outcomes, violations and scores that differ, with both runs' values.
- `pair` accepts the same VARA station kit twice, so each kit has a
  self-pair. `matrix-v02` covers every pair of the
  seven station kits, self-pairs included: every pair runs the same built-in
  cells and combined mismatches, and a cell outside a
  station fixture's capabilities reports N/A whichever side the station takes.
  The order of `--pair A,B` no longer changes the plan. Matrix results are
  `hfinterop.matrix/2`; `report` reads 1 and 2.
- Remove the `session` command from the opennms and speedbird kits; use
  `pair --with`. `host` compares the kit's host server with each `--with`
  station.
- Rename `tables --hf-reference` to `--hf-tables` and the result field to
  `hf_tables` (tables schema 6); manifests with `hf_reference` still replay.
  A table that matches under a search-restriction assumption is a conditional
  AGREE, counted separately; a difference under one is UNRESOLVED.
- Screen Signum's GQTor with `hfinterop winlink plan --modem gqtor:signum`. A
  delivery counts only when both stations report GQTor as it lands; any other
  trial ends as `link-mode-fallback`. The Winlink record splits each PACTOR
  call by link mode: bytes, share, time to reach each mode, time on it and its
  own rate, per trial and per cell, beside the standard's rate. Signum stations, with one fixed native
  amplitude, take their levels from a pilot transfer in each cell.
- Add `hfinterop channel-sound`, which sounds the common channel and the IONOS
  port with one tone comb, checks each path's delay, power, Rayleigh envelope,
  Doppler shape, spread and centroid against ITU-R F.1487 with tolerances from
  each estimator's variance, compares the two simulators, and replays the
  published `channel-sounding.json` receipt.
- Add `hfinterop emissions`, which measures transmit audio per keyed burst:
  99% and -26 dB bandwidth, out-of-band mask margin, adjacent band power
  ratios, discrete lines, envelope CCDF at 1%, 0.1% and 0.01%, and rise, fall
  and edge splatter. `--mask` judges against the amateur and digital
  fixed-service HF masks of Recommendation ITU-R SM.1541-7 or the Winlink
  acceptance bandwidth ceiling, and says when a mask cannot be tested within
  the audio. `--winlink-run` reads the transmit evidence a Winlink report
  scores.
- One pytest session can run every kit's checks: each kit's checks import only
  that kit's modules, and no directory beside the checkout can shadow an
  installed package. Distribution checks skip when `dist/` holds no built pair,
  and fail instead when `HFINTEROP_TEST_DIST` names the directory.
- Pin every hfmodem kit to tag `v0.10.3`: `besra`, `besra-burst`, `osprey`,
  `hobby`, `hfmodem-aether`, `hfmodem-ion`, shrike, Kestrel and the Signum
  kit's shrike lanes.
- `hobby` and `hfmodem-aether` run hfmodem's `goshawk` and `kite` staged pipes.
- Add `hfinterop report`, a self-contained HTML report and one-page summary of
  saved runs.
- Add `characterize-campaign/1`: predeclared characterization campaigns with
  incremental reports, `report-only` recovery, `--headroom-profile`,
  `--prune-attempt-pcm` and a disk floor. `throughput campaign` runs a whole
  campaign on one machine. Campaigns refuse `--snr-reference 3000`.
- Add the LinuxALE kit. LinuxALE 0.0.2 decodes recorded hfmodem 2G ALE contacts.
- Add a MIL-STD-188-110 serial-tone kit that sends messages both ways between
  hfmodem's bateleur and Willt125's modem.
- Add `hfinterop winlink`, the software screen of the Winlink HF Modem Acceptance
  Standard of 3 December 2026: planned and resumable speed and weak-signal
  trials, a 300-3,300 Hz channel calibrated on each modem's own audio, exact
  scoring, integration checks and the screening record. Ion HF's IONOS 2.05 port
  is an optional second channel.
- Require hfmodem 0.9.1 or later, whose B2F mail code the screen runs.
- Throughput runs take `--snr-reference 3000`, and each observation records its
  received SNR in 300-3,300 Hz, transmit PAPR and per-burst 99% bandwidth as the
  Winlink screen measures them.

## 0.3.7

- Add shrike PACTOR-4 self-pairs to the throughput comparison. Speed levels follow the implementation; setup prepares and
  records the SL6–10 permutation cache.
- Add signum PACTOR-1/2/3 to the throughput comparison, with
  `signum throughput-fixtures` for the evidence that smoke runs need. signum
  setup now requires Linux ARM64.
- Accept a developer hfmodem commit for shrike through `HFMODEM_COMMIT`.
- Run signum, the channel and the audio converters faster with byte-identical
  results.
- Hold replay decisions to 480-sample boundaries so perturbed block sizes
  cannot move them.
- Pin shrike and Kestrel to hfmodem v0.9.1 and Besra to v0.9.0. The shrike and
  Kestrel checkout must contain the `v0.9.1` tag.
- Order the modem table by protocol and implementation.

## 0.3.6

Revise public guides for clearer setup and usage. Explain internal terms and
preserve the documented checks, timing rules and limits.

## 0.3.5

- Add the shrike PACTOR-1/3 kit, with PACTOR-2 pairs through the signum kit.
- Add the DavidGriffith/hf PACTOR-1 kit. Compile upstream PACTOR behavior
  unchanged, without kit-side quoting, QRT or speed-up changes.
- Add the signum PACTOR-1/2/3 kit pinned to v2.1.0, paired against shrike at
  P1/P2/P3 and hf at P1 in both caller directions, with exact-repeat receipts.
  Preserve implementation mismatches as findings.
- Pin shrike, Kestrel and Besra to hfmodem v0.8.4. Accept hfmodem's own
  in-tree build products during shrike setup.
- Fix signum emission suspension so native calls resume at sample completion
  with their context and completion results retained.

- Finish terminal sample-clock rounds once without replaying host commands or
  admitting more throughput data; session close timing can shift by one host-processing interval.
- Add Mercury, FreeDATA and Ion HF self-pairs to the common throughput
  comparison under the same channel conditions, with explicit timing, storage
  and waveform checks. Add the Ion HF staged PCM kit for Linux ARM64.
- Add a sample-clocked Mercury runtime for native workers, waits, TX completion
  and housekeeping, with native-reference and repeated PCM replay checks.
- Add a bounded FreeDATA object queue for the common byte-stream workload.
  Track host reservations, native object admission and retirement separately.
- Apply the shared 16,384-byte host limit to every kit and top up available
  credit at every HOST stage. Supersede measurements made under the
  previous feeder policy.
- Report measured occupied bandwidth and the ideal AWGN Shannon reference
  alongside throughput. No kit is excluded for not fitting a bandwidth class.
- Use ideal rigs with zero configurable key-up settle, PTT tail and receive
  recovery. Record fixed leads in each kit's `rig` entry and retain the 50 ms
  bench latency.
- Continue single-implementation campaigns past documented channel exclusions
  when observations and cleanup remain intact. Require both passes to agree on
  exclusions, reasons, channel receipts and retained PCM and transcripts; keep
  adapter, worker, cleanup and missing-observation failures fatal.

## 0.3.4

- Add Mercury and FreeDATA self-pair kits for Linux ARM64, with pinned offline
  setup, reference checks and documented scenarios. Self-pairs test each
  implementation against itself; interoperability with another implementation
  is reported as not applicable.
- Exclude both kits from throughput comparisons because their native timing
  cannot yet be advanced in repeatable sample steps and their queue limits are
  unverified. Mercury also needs signal bandwidth and level checks;
  FreeDATA accepts whole messages rather than a bounded byte stream.
- Add a scenario inventory and an opt-in Mercury characterization planner that
  reports these exclusions.

## 0.3.3

- Add staged channel sweeps and throughput benchmarks for VerityRF, M0LTE and
  Kestrel, with pinned setup and M0LTE build support on macOS.
- Correct throughput accounting when a kit retains data for native ARQ retries.
  This corrected accounting supersedes measurements from 0.3.2 for kits
  retaining native ARQ storage.
- Fix Besra receive handling and its readiness check so incoming audio is
  processed consistently across successive blocks.
- Add propagation channels with short and long path delays, delayed echoes,
  separate conditions in each direction, and station clock offset and drift.
  Extend channel validation and offer opt-in throughput plans for these conditions.
- Keep sweep records for the full run and preserve low process priority when
  starting throughput workers. Update setup and channel guides.

## 0.3.2

- Add a throughput benchmark with a standard workload and a characterization
  preset. Compare modems fairly by occupied bandwidth and host interface, report
  verified application goodput versus signal-to-noise ratio, and estimate run
  time from measured smoke runs.
- Reorganize the README and move detailed guides into docs/.
- Fix the peer-free CI selftests so they work with an empty home and caches.
- Version 0.3.1 was not published to PyPI; 0.3.2 is the first PyPI release
  after 0.1.1.

## 0.3.1

- Add source-pinned ARDOP kits for ardopcf, ardopb, M0LTE.Ardop and Besra,
  with native reference checks, isolated stations and shared audio conversion.
- Add ARDOP pair and bandwidth negotiation plans for 200, 500, 1000 and
  2000 Hz, both callers, and explicit traffic and host-interface scenarios.
- Add shared two-way channels for clean audio, noise and fading, with frequency
  offset, drift, separate conditions in each direction and signal blackouts.
  Channel checks cover signal levels, spectra, timing and repeatable simulation.
- Add channel sweep plans that bind conditions and source records before a run.
  Keep attempts, selected outcomes, audio and other evidence under stable identities.
  Summaries distinguish delivery, protocol failures, time limits, setup errors
  and measurements that the adapter cannot supply.
- Expand the station table matrix to cover both callers, all three VARA
  bandwidths, individual table changes, and separate data and control mismatches.
- Add random-keying round trips and default-table round trips. Generate audio,
  derive tables in separate analyzer processes and compare them with the
  selected answer tables, retaining coverage and search assumptions.
- Add the VerityRF kit with pinned source archive and file hashes.
- Check exact delivery through disconnect and drain, including corrupt,
  duplicate and late bytes. Include requested analyzers in matrix completion.
- Bound pipe I/O and ARDOP transfer time; retain results and cleanup records
  through cancellation, startup errors, retries and shutdown.
- Verify retained evidence on resume and comparison, prepared toolchains,
  runtime contents and active staged builds. Remove unused worker and plugin paths.
- Package the shared NumPy baseline and installed command workflows. Document
  prerequisites, setup, command options, result fields and adapter contracts.

## 0.1.1

- Pin the vara-by-ear kit's source. `tables --corpus` compares its tables with
  hfmodem's, checking indices and bits exactly, applying float tolerances and
  retaining evidence for each table.
- Compare against hfmodem's built-in on-air generator by default;
  `--hf-reference corpus` remains available. Matching tables receive AGREE
  against this independent reference with their assumptions labelled, and
  conditional corpus derivations remain UNRESOLVED.
- Record both workers' search assumptions in table evidence and summaries.
- Add `--hf-full-scan` to select full search instead of the default restricted
  Randomize prepass.
- Report non-unit PSK phasors with cell locations before adjacent-pair
  comparisons, which also rejects alternating reciprocal gains.
- Include comparable cells from unresolved phase grids in first differences.
- Keep recordings external. Document runtime installation and optional selftest
  dependencies separately, along with corpus inputs and comparison evidence.

## 0.1.0

First release.
