# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""The full matrix as a JSON plan."""
from dataclasses import asdict
import json
from pathlib import Path
import re
import tomllib

from interop_kit import sha256
from weak_signal import sources
from weak_signal.protocol import MODES

HERE = Path(__file__).resolve().parent
SCHEMA = 'hfinterop.weak-signal-plan/1'
DECLARATION = 'hfinterop.weak-signal/1'
SEED = '0' * 32
WRITTEN = 'written description'
FIELDS = {'encode': {'message', 'mode', 'freq_hz', 'offset_s', 'wav'}, 'decode': {'mode', 'wav'}}
DT_ORIGINS = ('slot', 'nominal')

MESSAGES = {
    'FT8': {
        'locator': ('CQ K1ABC FN42', 'K1ABC W9XYZ EN37'),
        'directed CQ': ('CQ TEST K1ABC FN42', 'CQ DX K1ABC'),
        'report': ('W9XYZ K1ABC -11', 'K1ABC W9XYZ R-09', 'W9XYZ K1ABC -42'),
        'acknowledgment': ('W9XYZ K1ABC RRR', 'K1ABC W9XYZ RR73', 'K1ABC W9XYZ 73'),
        'free text': ('TNX BOB 73 GL',),
        'non-standard call': ('CQ YW18FIFA', '<W9XYZ> YW18FIFA', 'YW18FIFA <W9XYZ> RRR', '<KA1ABC> YW18FIFA RR73'),
        'hashed call': ('<YW18FIFA> W9XYZ -11', 'W9XYZ <YW18FIFA> R-09', '<YW18FIFA> KA1ABC 73'),
        'compound call': ('CQ PJ4/K1ABC', 'PJ4/K1ABC <W9XYZ>', '<W9XYZ> PJ4/K1ABC RRR', 'W9XYZ <PJ4/K1ABC> -11',
                          'CQ G4ABC/P IO91', 'PA9XYZ G4ABC/P RR73', 'K1ABC/R W9XYZ EN37', 'W9XYZ K1ABC/R R FN42',
                          'CQ K1ABC/MM'),
        '6-character locator': ('<PA9XYZ> <G4ABC/P> 570123 IO91NP', '<G4ABC/P> <PA9XYZ> R 580071 JO22DB'),
    },
    'WSPR': {
        'type 1': ('K1ABC FN42 37', 'K1ABC FN42 33', 'KA1ABC FN42 0', 'W9XYZ EN37 60'),
        'type 2': ('PJ4/K1ABC 37', 'W7/VE3DEF 37', 'WA2XYZ/37 37', 'K1ABC/P 37', 'K1ABC/7 37'),
        'type 3': ('<PJ4/K1ABC> FK52UD 37', '<K1ABC> FN42AX 37'),
        'type 3, 4-character locator': ('<K1ABC> FN42 37',),
    },
}
# Sent only by encoders that accept them, and scored on the text as written.
UNDESCRIBED = {'type 3, 4-character locator'}
# Distinct callsigns, because a decoder may merge signals that share one.
TRAFFIC = {
    'FT8': ('CQ K1ABC FN42', 'CQ W9XYZ EN37', 'CQ KA1ABC FN42', 'CQ G4ABC IO91', 'CQ PA9XYZ JO22', 'CQ KA0DEF EN34',
            'CQ G3AAA IO91', 'CQ VE3DEF FN03', 'CQ WA9XYZ EN37', 'CQ WA2XYZ FN20'),
    'WSPR': ('K1ABC FN42 37', 'W9XYZ EN37 33', 'KA1ABC FN42 30', 'G4ABC IO91 23', 'PA9XYZ JO22 20', 'KA0DEF EN34 37',
             'G3AAA IO91 27', 'VE3DEF FN03 40', 'WA9XYZ EN37 43', 'WA2XYZ FN20 17'),
}
SNRS = {'FT8': range(-23, -11), 'WSPR': range(-34, -25)}
STILL = dict(freq_hz=1500., offset_s=0., drift_hz=0., signals=1, apart_hz=0.)
CONDITIONS = {
    'FT8': {
        'centred': {},
        'time -0.5 s': dict(offset_s=-.5), 'time +0.04 s': dict(offset_s=.04),
        'time +1 s': dict(offset_s=1.), 'time +2 s': dict(offset_s=2.),
        'frequency 300 Hz': dict(freq_hz=300.), 'frequency 2700 Hz': dict(freq_hz=2700.),
        'frequency +1.5625 Hz': dict(freq_hz=1501.5625), 'frequency +3.125 Hz': dict(freq_hz=1503.125),
        'drift 2 Hz': dict(drift_hz=2.), 'drift 5 Hz': dict(drift_hz=5.), 'drift 10 Hz': dict(drift_hz=10.),
        '5 signals 60 Hz apart': dict(signals=5, apart_hz=60.), '10 signals 60 Hz apart': dict(signals=10, apart_hz=60.),
    },
    'WSPR': {
        'centred': {},
        'time -1 s': dict(offset_s=-1.), 'time +1 s': dict(offset_s=1.), 'time +3 s': dict(offset_s=3.),
        'frequency 1400 Hz': dict(freq_hz=1400.), 'frequency 1600 Hz': dict(freq_hz=1600.),
        'frequency +0.37 Hz': dict(freq_hz=1500.37),
        'drift 1 Hz': dict(drift_hz=1.), 'drift -2 Hz': dict(drift_hz=-2.), 'drift 4 Hz': dict(drift_hz=4.),
        '5 signals 20 Hz apart': dict(signals=5, apart_hz=20.), '10 signals 15 Hz apart': dict(signals=10, apart_hz=15.),
    },
}
SLOTS = {'FT8': 60, 'WSPR': 40}
NOISE_SLOTS = {'FT8': 2000, 'WSPR': 1000}


def declaration(path):
    path = Path(path)
    value = tomllib.loads(path.read_text())
    problems = [name for name in ('name', 'modes') if name not in value]
    if value.get('schema') != DECLARATION or problems or not set(value['modes']) <= set(MODES):
        raise ValueError(f'{path}: not a {DECLARATION} declaration for {", ".join(MODES)}')
    if not value.keys() & FIELDS.keys():
        raise ValueError(f'{path}: declares neither an encode nor a decode command')
    result = dict(name=value['name'], modes=value['modes'], declaration_sha256=sha256(path), pin=None, products=None)
    for side in value.keys() & FIELDS.keys():
        command = value[side]['command']
        unknown = set(re.findall('{([a-z_]+)}', ' '.join(command))) - FIELDS[side] - {'python', 'kit'}
        if unknown:
            raise ValueError(f'{path}: unknown {side} fields: {", ".join(sorted(unknown))}')
        result[side] = dict(command=command, not_offered=value[side].get('not_offered', {}))
        if side == 'decode':
            origin, calibrated = value[side].get('dt_origin'), value[side].get('snr_calibrated')
            if origin not in DT_ORIGINS or not isinstance(calibrated, bool):
                raise ValueError(f'{path}: decode needs dt_origin ({" or ".join(DT_ORIGINS)}) and snr_calibrated (true or false)')
            result[side].update(dt_origin=origin, snr_calibrated=calibrated)
        classes = {name for mode in value['modes'] for name in MESSAGES[mode]}
        if set(result[side]['not_offered']) - classes:
            raise ValueError(f'{path}: not_offered names an unknown message class')
    if value.get('setup'):
        receipt = sources.validate(value['setup'])
        result.update(pin=receipt['pin'], products=receipt['products'])
    return dict(sorted(result.items()))


def shipped():
    return sorted(path for path in HERE.glob('*.toml') if path.name != 'pins.toml')


def build(declarations=None, *, modes=None, seed=SEED, slots=None, noise_slots=None):
    if not re.fullmatch('[0-9a-f]{32}', seed):
        raise ValueError('the seed must be 32 lowercase hexadecimal digits')
    implementations = sorted((declaration(path) for path in declarations or shipped()), key=lambda item: item['name'])
    names = [item['name'] for item in implementations]
    if len(set(names)) != len(names) or WRITTEN in names:
        raise ValueError('implementation names must be distinct')
    modes = [mode for mode in MODES if mode in (modes or MODES) and any(mode in item['modes'] for item in implementations)]
    if not modes:
        raise ValueError('no selected implementation covers the selected modes')
    if 'FT8' in modes:
        sources.generator()
    plan = dict(schema=SCHEMA, seed=seed, implementations=implementations, modes={})
    for mode in modes:
        present = [item for item in implementations if mode in item['modes']]
        conditions = {name: {**STILL, **change} for name, change in CONDITIONS[mode].items()}
        plan['modes'][mode] = dict(
            description=dict(asdict(MODES[mode]), spacing_hz=MODES[mode].spacing_hz, symbol_s=MODES[mode].symbol_s,
                             duration_s=MODES[mode].duration_s),
            messages={name: list(messages) for name, messages in MESSAGES[mode].items()}, freq_hz=STILL['freq_hz'],
            encoders=[WRITTEN, *(item['name'] for item in present if 'encode' in item)],
            decoders=[item['name'] for item in present if 'decode' in item],
            traffic=list(TRAFFIC[mode]), conditions=conditions, snr_db=list(SNRS[mode]),
            slots=SLOTS[mode] if slots is None else slots,
            noise_slots=NOISE_SLOTS[mode] if noise_slots is None else noise_slots)
        if min(plan['modes'][mode]['slots'], plan['modes'][mode]['noise_slots']) < 1:
            raise ValueError('slots must be positive')
    return plan


def load(path):
    plan = json.loads(Path(path).read_text())
    if not isinstance(plan, dict) or plan.get('schema') != SCHEMA:
        raise ValueError(f'{path}: not a {SCHEMA} plan')
    return plan
