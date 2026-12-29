# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""One-way transmissions between bateleur and the pinned modem over a simulated channel."""
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

CARD, NATIVE = 48000, 9600
STATIONS = ('bateleur', 'willt125')
MODES = ('4800N', *(f'{rate}{interleave}' for rate in (2400, 1200, 600, 300, 150, 75) for interleave in 'SLZ'))
MODELS = ('identity/1', 'awgn/1', 'watterson-good/1', 'watterson-moderate/1', 'watterson-poor-midlat/1')
DEFAULTS = dict(model='identity/1', snr_db=None, offset_hz=0., order='lsb', framing='SYNC', seed=0)
PEER_SECONDS = 3600


def payload(size, seed=0):
    return hashlib.shake_256(f'willt125/{seed}'.encode()).digest(size)


def peer(request):
    from willt125 import paths
    with tempfile.TemporaryDirectory(prefix='willt125-') as scratch:
        out = Path(scratch) / ('out.npz' if request['op'] == 'symbols' else 'out')
        if 'audio' in request:
            heard = Path(scratch) / 'audio'
            np.asarray(request['audio'], '<f8').tofile(heard)
            request = dict(request, audio=str(heard))
        environment = {k: v for k, v in os.environ.items() if not k.startswith('PYTHON')}
        try:
            subprocess.run([sys.executable, '-P', '-B', str(paths.HERE / 'peer.py'), str(paths.SOURCE), str(out)],
                           input=json.dumps(request), text=True, check=True, env=environment, timeout=PEER_SECONDS)
        except subprocess.CalledProcessError as error:
            raise RuntimeError(f'the modem process exited with status {error.returncode}') from None
        except subprocess.TimeoutExpired:
            raise RuntimeError(f'the modem process ran past {PEER_SECONDS} s') from None
        if request['op'] == 'symbols':
            with np.load(out) as rows:
                return [rows[name] for name in rows.files]
        return np.fromfile(out, '<f8') if request['op'] == 'send' else json.loads(out.read_text())


def channel(case):
    """ChannelSpec fields of a trial; the horizon follows the audio."""
    root = hashlib.sha256(f'willt125/{case["seed"]}'.encode()).hexdigest()[:32]
    return dict(model=case['model'], noise_enabled=case['snr_db'] is not None,
                snr_db=20. if case['snr_db'] is None else case['snr_db'], offset_hz=case['offset_hz'],
                root_seed_hex=root, realization_group='willt125/1')


def spec(case, samples):
    from interop_channel import ChannelSpec
    return ChannelSpec(**channel(case), horizon_samples=samples)


def judge(sent, got, receptions, mode):
    """What the receiver got wrong; empty for a complete, byte-exact message in the right mode."""
    prefix = len(os.path.commonprefix([sent, got]))
    findings = []
    if not receptions:
        return prefix, ['nothing-heard']
    if len(receptions) > 1:
        findings.append('split')
    if receptions[0]['mode'] != mode:
        findings.append('wrong-mode')
    if prefix == len(sent) < len(got):
        findings.append('extra-bytes')
    elif prefix == len(got) < len(sent):
        findings.append('lost-bytes')
    elif got != sent:
        findings.append('wrong-bytes')
    if not receptions[-1]['complete']:
        findings.append('no-eom')
    return prefix, findings


def checked(sender, receiver, mode, options):
    """The trial's options with defaults, or ValueError before anything runs."""
    from hfmodem.bateleur.charframe import CharFormat
    from interop_channel import Channel
    case = dict(DEFAULTS, **options)
    if mode not in MODES or {sender, receiver} - set(STATIONS) or set(case) != set(DEFAULTS):
        raise ValueError('unknown station, mode or option')
    if case['order'] not in ('lsb', 'msb'):
        raise ValueError(f'bit order {case["order"]!r} is not lsb or msb')
    if case['framing'] != 'SYNC':
        CharFormat.parse(case['framing'])
    Channel(spec(case, CARD))
    return case


def transfer(sender, receiver, mode, data, fields, order='lsb', framing='SYNC'):
    """Key data at the sender, pass it through the channel and hear it at the receiver."""
    from scipy.signal import resample_poly
    from interop_channel import Channel, ChannelSpec
    from willt125 import station
    air = dict(order=order, framing=framing)
    if sender == 'bateleur':
        audio = station.send(mode, data, **air)
    else:
        audio = resample_poly(peer(dict(op='send', mode=mode, data=data.hex(), **air)), CARD // NATIVE, 1)
    audio = audio * .12 / np.sqrt(np.mean(audio ** 2))
    audio = np.concatenate([np.zeros(CARD // 2), audio, np.zeros(2 * CARD + -audio.size % 480)])
    channel = Channel(ChannelSpec(**fields, horizon_samples=audio.size))
    heard = np.concatenate([channel.process(audio[at:at + CARD]) for at in range(0, audio.size, CARD)])
    if receiver == 'bateleur':
        result = station.receive(mode, heard, **air)
    else:
        result = peer(dict(op='receive', audio=resample_poly(heard, 1, CARD // NATIVE), **air))
    return result, round(audio.size / CARD, 2)


def trial(sender, receiver, mode, size, **options):
    case = checked(sender, receiver, mode, options)
    data = payload(size, case['seed'])
    result, seconds = transfer(sender, receiver, mode, data, channel(case), case['order'], case['framing'])
    got = bytes.fromhex(result['data'])
    prefix, findings = judge(data, got, result['receptions'], mode)
    if result.get('failures'):
        findings.append('receiver-failure')
    return outcome(case, sender, receiver, mode, size, seconds=seconds, findings=findings,
                   received=len(got), right_bytes=prefix, after=got[prefix:prefix + 64].hex(),
                   receptions=result['receptions'], failures=result.get('failures', []))


class Link:
    """Both stations as a PHY link for phy_ber: synchronous bytes, least significant bit first."""
    stations = STATIONS
    modes = {4800: '4800N', **{rate: f'{rate}L' for rate in (2400, 1200, 600, 300, 150, 75)}}

    def timing(self, mode):
        """User bit rate and interleaver span in seconds; the 4800 and zero settings interleave nothing."""
        return int(mode[:-1]), dict(S=.6, L=4.8).get(mode[-1])

    def provenance(self):
        from willt125 import paths
        return paths.provenance()

    def transfer(self, sender, receiver, mode, data, path):
        case = checked(sender, receiver, mode, dict(model=path['model'], snr_db=path['snr_db'], seed=path['seed']))
        fields = channel(case) | dict(snr_reference_hz=path['snr_reference_hz'])
        return bytes.fromhex(transfer(sender, receiver, mode, data, fields)[0]['data'])


def outcome(case, sender, receiver, mode, size, *, findings, **measured):
    return dict(case, sender=sender, receiver=receiver, mode=mode, size=size, delivered=not findings,
                findings=findings, **measured)


def _run(job):
    """A trial whose harness or modem process fails is that trial's finding, not the end of the matrix."""
    (sender, receiver, mode, size), options = job
    try:
        return trial(sender, receiver, mode, size, **options)
    except Exception as error:
        return outcome(dict(DEFAULTS, **options), sender, receiver, mode, size, seconds=None, findings=['trial-error'],
                       received=0, right_bytes=0, after='', receptions=[], failures=[f'{type(error).__name__}: {error}'])


def matrix(out, jobs, workers=None, report=print):
    from willt125 import paths
    if not jobs:
        raise ValueError('no trials selected; a modem paired with itself needs --controls')
    for sender, receiver, mode, options in {(s, r, m, tuple(sorted(o.items()))) for (s, r, m, _), o in jobs}:
        checked(sender, receiver, mode, dict(options))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    context = multiprocessing.get_context('spawn')
    with ProcessPoolExecutor(workers or max(1, (os.cpu_count() or 2) // 2), mp_context=context) as pool, \
            (out / 'trials.jsonl').open('x') as journal:
        for row in pool.map(_run, jobs):
            rows.append(row)
            journal.write(json.dumps(row) + '\n')
            journal.flush()
            report(line(row))
    result = dict(schema='hfinterop.willt125-matrix/1', provenance=paths.provenance(),
                  delivered=sum(r['delivered'] for r in rows), trials=rows)
    (out / 'result.json').write_text(json.dumps(result, indent=1) + '\n')
    return result


def line(row):
    path = row['model'].removesuffix('/1') + ('' if row['snr_db'] is None else f' {row["snr_db"]:g} dB')
    last = row['receptions'][-1] if row['receptions'] else {}
    return (f'{row["sender"]:>8} -> {row["receiver"]:<8} {row["mode"]:>5} {row["size"]:>5} B  {path:<26} '
            f'{"ok" if row["delivered"] else ", ".join(row["findings"])}'
            f' ({row["right_bytes"]}/{row["size"]} right, {row["received"]} received, SNR {last.get("snr_db")})')
