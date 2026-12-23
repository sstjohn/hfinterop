# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""What the screen checks, and what needs outside evidence."""
CHECKED, PARTLY, OUTSIDE = 'checked', 'partly', 'outside'

ROWS = (
    ('targets', '1, A3', 'Fixed targets, 110% of the rounded PACTOR 4 readings',
     'winlink/standard.py, frozen to release 2026-12-03', CHECKED, None),
    ('speed-screen', 'A3', 'Speed: 120,000 B in 10 min at +20, +25 and +30 dB in WGN, MPG and MPP; five of five '
     'deliveries and the target rate at two of three points in every profile', 'winlink plan --path speed, then run and report', CHECKED, None),
    ('weak-screen', 'A3', 'Weak signal: 32,000 B in 40 min at 0 dB in MPG and MPP; four of five deliveries and '
     '1,500 B/min in each; five WGN trials recorded', 'winlink plan --path weak, then run and report', CHECKED, None),
    ('validation-counts', '2', 'Validation series: 20 trials a cell, 19 of 20 (speed) or 18 of 20 (weak)',
     '--series validation rehearses the counts in software', PARTLY, 'The validation result on a calibrated hardware IONOS'),
    ('timing', '3', 'Time from the call command; success is SHA-256 of the whole attachment inside the deadline',
     'Sample clock from CONNECT to the last verified byte', CHECKED, None),
    ('goodput', '3', 'Delivered bytes over total minutes; a failure counts zero bytes and the full deadline',
     'Exact integer arithmetic in winlink/standard.py', CHECKED, None),
    ('separate-times', '3', 'Acquisition, completion, disconnect reason and teardown kept apart',
     'Fields of every trial result', CHECKED, None),
    ('balance', '3, A3', 'Alternate sender; independent, recorded channel seeds', 'Fixed in the plan', CHECKED, None),
    ('fresh', '3, A3', 'Clear session and queue state before each trial', 'New processes and empty homes per trial',
     CHECKED, None),
    ('payload', '3, A3', 'Incompressible attachments, hashes recorded, modem compression off',
     'SHAKE-256 payloads; adapters set compression OFF', CHECKED, None),
    ('express', '3', 'Two Winlink Express endpoints in B2F peer-to-peer mode',
     "The harness runs B2F peer to peer with hfmodem's mail code instead", PARTLY,
     'A Winlink Express peer-to-peer session log'),
    ('profiles', '3, A2', 'WGN, MPG and MPP tap delays, spreads, equal powers, Gaussian spectra',
     'hfinterop.channel/1 taps; channel-validate checks the statistics', CHECKED, None),
    ('passband', 'A2', 'One 300-3,300 Hz passband on signal and noise', 'winlink/channel.py band-pass', CHECKED, None),
    ('snr', '3, A2', 'Receive SNR in 3 kHz measured and within 1 dB, both directions',
     "Measured on the modem's own audio; uncalibrated points can't qualify, and each WGN trial is checked again",
     CHECKED, None),
    ('offsets', 'A2', 'No added frequency or clock offset, interference or fading; no noise suppression, AGC or '
     'enhancement', 'The channel has none of them; its settings are in plan.json', CHECKED, None),
    ('headroom', '3, A2', 'No clipping, underruns or audio bypass; peak headroom checked',
     'Clipped trials are refused; the clean transfers are replayed through the channel sample by sample', CHECKED, None),
    ('drive', '3, A1', 'Drive held fixed during a trial, same power basis',
     'Most adapters set each burst to 0.12 RMS; one with a fixed gain keeps it, and is levelled on what it keys', PARTLY,
     'Levels from a bench with one fixed drive setting'),
    ('ionos-port', 'A1', "Ion HF's port of IONOS firmware 2.05 as the channel", 'winlink plan --channel ionos', CHECKED,
     None),
    ('clean', 'A2', 'One clean transfer each way first; both call and return pass through the channel',
     'Gate before calibration and scoring', CHECKED, None),
    ('sweep', '5', '+30 to 0 dB in 5 dB steps in all three profiles, five trials a point, claimed path',
     'winlink plan --sweep; recorded, not scored', CHECKED, None),
    ('all-attempts', '5', 'Every scheduled attempt included, faults explained',
     'A ledger lists every attempt; a call with an outcome is final; faults carry a reason', CHECKED, None),
    ('screen-record', '5, A4', 'Screening record', 'winlink report writes SCREENING-RECORD.md, JSON and CSV', CHECKED,
     None),
    ('mail-exchange', '4', 'B2F message and attachment both ways, direction reversal, graceful disconnect',
     'winlink integration, scenario mail', PARTLY, 'The same exchange between a Winlink client and an isolated test RMS'),
    ('reconnect', '4', 'Interruption and reconnect with no loss, corruption or duplicate',
     "winlink integration, scenarios cut-body and cut-ack, with hfmodem's mail code at both ends", PARTLY,
     'The same interruptions between a Winlink client and an isolated test RMS'),
    ('busy', '4', 'New calls deferred on a busy channel', 'winlink integration, scenario busy', PARTLY,
     'A test with the mail program, if it is what holds the call, and the real receiver'),
    ('ssb', '4', 'Tested within a common SSB channel', '300-3,300 Hz in every run', CHECKED, None),
    ('ptt-timeout', '4', 'Push-to-talk released when the link times out', 'winlink integration, scenarios cut-body and cut-ack',
     PARTLY, 'The PTT line itself, measured at the radio'),
    ('ptt-host', '4', 'Push-to-talk released when the host fails', 'No common adapter exposes a host connection to cut',
     OUTSIDE, 'A test that kills the host program while the modem is keyed'),
    ('relisten', '4', 'Back to unattended listening after recovery',
     'winlink integration: the same station takes a new call after each failure', PARTLY,
     'An unattended station log'),
    ('host-api', '4', 'Host API documented for connect, accept, disconnect, data, status and errors', 'None', OUTSIDE,
     'The API document'),
    ('sysop', '4', 'How a sysop enables, disables and rolls back the mode', 'None', OUTSIDE, 'The sysop instructions'),
    ('bandwidth', '4', '99% occupied bandwidth for each bandwidth and the widest transmit state, 2.4 kHz ceiling',
     'Every keyed burst measured; states the runs never used are not covered', PARTLY,
     "The modem's full transmit inventory, for example a throughput admission receipt"),
    ('deployment', '4', 'Operating restrictions, supported systems, audio and radio interfaces, installation, '
     'minimum host', 'None', OUTSIDE, 'Deployment documents'),
    ('support', '4', 'Installable builds for both ends, release notes, licence, protocol and host documents, support '
     'contact, diagnostics', 'None', OUTSIDE, 'The release files and documents'),
    ('submission', '5', 'Screening record, tested build and configuration, client-to-RMS results if any, claimed path, '
     'known limitations', 'The record names the claimed path and the build', PARTLY,
     'The installable build and your list of known limitations'),
    ('validation', '2, 3, 6', 'Validation on the hardware IONOS', 'None', OUTSIDE, 'The validation finding'),
    ('pilot', '6', 'Review, isolated RMS results and pilot', 'None', OUTSIDE, 'The acceptance decision'),
)
FIELDS = ('id', 'section', 'requirement', 'check', 'coverage', 'evidence_needed')
REQUIREMENTS = tuple(dict(zip(FIELDS, row)) for row in ROWS)


def table():
    lines = ['| § | Requirement | How hfinterop checks it | Coverage | Evidence still needed |',
             '| --- | --- | --- | --- | --- |']
    lines += [f'| {r["section"]} | {r["requirement"]} | {r["check"]} | {r["coverage"]} | {r["evidence_needed"] or ""} |'
              for r in REQUIREMENTS]
    return '\n'.join(lines)+'\n'
