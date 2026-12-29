# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bench capabilities for versioned, single-implementation stacks."""
import importlib
import itertools

NATIVE_QUALIFIED = ('ion','data2g','aether')
DISPLAY_NAMES = {'ion': 'Ion', 'data2g': 'Data2G', 'aether': 'Aether HF', 'freedata': 'FreeDATA', 'mercury': 'Mercury'}
# hfmodem's implementations, selected from HFMODEM_TREE, by kit and hfmodem package.
HFMODEM = {'osprey': 'osprey', 'hobby': 'goshawk', 'hfmodem-aether': 'kite', 'hfmodem-ion': 'kahu'}

MERCURY, DATA2G, AETHER = 'mercury/1.9.28-rev0', 'data2g/1.0', 'aether/link-13'
ION = 'ion/hf/f063c1b64881f3649b461c533176a9c30ed0794e'
KITS = {
    'data2g': dict(protocol=DATA2G, implementation='Data2G v1.0.0-beta4 ed910284f53592f286f74bbf2b9516fc6ce95e19',
                   surface='native-core-host-ipc', settings=[500, 1200, 2300],
                   semantics='connected-byte-stream', platforms=['linux-arm64']),
    'aether': dict(protocol=AETHER, implementation='Aether HF v0.3.0-beta.24 f1ab937bb2ac8e2d41f19d13f979dbaf892494c9',
                   surface='native-granted-ipc', settings=[500,2300],
                   semantics='connected-byte-stream', platforms=['linux-arm64']),
    'ion': dict(protocol=ION, implementation='Ion HF v0.1.0-beta.1 f063c1b64881f3649b461c533176a9c30ed0794e',
                surface='native-node-ipc', settings=[2450],
                semantics='connected-byte-stream', platforms=['linux-arm64']),
    'mercury': dict(protocol=MERCURY, implementation='Mercury v1.9.28 c336566a9d367fb87ff051dea560c0def6ec5dbe',
                    surface='native-tnc-ipc', settings=[500, 2300, 2750],
                    semantics='connected-byte-stream', platforms=['linux-arm64']),
    'freedata': dict(protocol='freedata/raw-arq/1', implementation='FreeDATA 2b3f037db7aefa5c693acbbf51548fd43cd0e1c3',
                     surface='native-raw-arq-ipc', settings=[250, 500, 1700, 2438],
                     semantics='message-session', platforms=['linux-arm64']),
    **{kit: dict(protocol=protocol, implementation='hfmodem, as selected at setup', surface='core-session', settings=settings,
                 semantics='connected-byte-stream', platforms=['linux-arm64', 'darwin-arm64'])
       for kit, protocol, settings in (('osprey', MERCURY, [500, 2300, 2750]), ('hobby', DATA2G, [500, 1200, 2300]),
                                       ('hfmodem-aether', AETHER, [500, 2300]), ('hfmodem-ion', ION, [2450]))},
}
SCENARIOS = ('baseline-bidi', 'sizes-turns', 'idle-close-reconnect', 'bulk',
             'host-fragmentation', 'backpressure', 'loss', 'wrong-target',
             'listen-off', 'directional-blackout')


class Refused(ValueError):
    """Two kits that cannot pair, with the reason code a plan records."""
    def __init__(self, reason_code, message):
        super().__init__(message)
        self.reason_code = reason_code


def implementations(protocol):
    return tuple(kit for kit, spec in KITS.items() if spec['protocol'] == protocol)


def speaks(kit, protocol):
    """Refuse a kit that does not speak this protocol identity, family and version."""
    if kit not in KITS:
        raise Refused('not-single-implementation', f'{kit} is not a single-implementation kit')
    own = KITS[kit]['protocol']
    family, _, version = protocol.partition('/')
    if own.partition('/')[0] != family:
        raise Refused('protocol-differs', f'cross-protocol pair: the plan speaks {protocol}; {kit} speaks {own}')
    if own != protocol:
        raise Refused('version-differs', f'{family} version differs: the plan speaks {version}; {kit} speaks {own.partition("/")[2]}')


def applicability(a, b):
    if a not in KITS:
        raise Refused('not-single-implementation', f'{a} is not a single-implementation kit')
    speaks(b, KITS[a]['protocol'])
    if a != b:
        return dict(pair_kind='mixed', interop='exercised', interop_reason_code=None, interop_denominator=1)
    return dict(pair_kind='self', interop='not-applicable',
                interop_reason_code='no-second-implementation', interop_denominator=0)


def qualification_required(kit):
    return dict(status='not-applicable',reason_code='native-qualification-required',
                reason=DISPLAY_NAMES[kit]+' throughput cells require a current explicit qualification of fidelity, flow and TX admission.')


def capability(kit):
    KITS[kit]
    if kit in HFMODEM:
        return dict(status='not-applicable', reason_code='staged-seam-required',
                    reason=f'Sweeps need hfmodem.{HFMODEM[kit]}.staged_pipe in the selected hfmodem commit.',
                    clock_contract='staged-sample/1', deterministic_throughput=False)
    if kit in NATIVE_QUALIFIED:
        return dict(qualification_required(kit),clock_contract='staged-sample/1',deterministic_throughput=False)
    reason = ('Native ARQ, modem RX/TX threads and airtime waits do not acknowledge staged quiescence.'
              if kit == 'mercury' else
              'Native command backoff, ARQ timers and decoder threads do not acknowledge staged quiescence.')
    return dict(status='not-applicable', reason_code='combined-native-step', reason=reason,
                clock_contract='paced-diagnostic/1', deterministic_throughput=False)


def admission(kit):
    if kit in HFMODEM:
        return dict(eligible=False, status='not-applicable', reason_codes=['staged-seam-required'],
                    surface=KITS[kit]['surface'], deferred_surfaces={'vara-host': 'surface-deferred'})
    if kit in NATIVE_QUALIFIED:
        deferred = {} if kit == 'ion' else getattr(importlib.import_module(kit+'.qualification'), 'DEFERRED_SURFACES', {})
        return dict(eligible=False,status='not-applicable',reason_codes=['native-qualification-required'],
                    surface=KITS[kit]['surface'],deferred_surfaces=dict(deferred))
    reasons = ['combined-native-step', 'native-flow-bound-unproven']
    if kit == 'freedata': reasons += ['whole-object-admission']
    else: reasons += ['all-mode-spectrum-unqualified', 'fixed-level-unqualified']
    return dict(eligible=False, status='not-applicable', reason_codes=reasons,
                surface=KITS[kit]['surface'],
                deferred_surfaces={'p2p': 'native-compression-required'} if kit == 'freedata' else {'tcp-host': 'surface-deferred'})


def scenarios(kit):
    rows = []
    for bw, caller, direction, scenario in itertools.product(KITS[kit]['settings'], ('A','B'),
                                                          ('A->B','B->A'), SCENARIOS):
        reason = None
        if kit == 'freedata' and caller!=direction.split('->')[0]:
            reason = 'message-session-caller-is-sender'
        if kit == 'freedata' and scenario in ('sizes-turns', 'idle-close-reconnect', 'listen-off', 'host-fragmentation'):
            reason = 'message-session-operation-unsupported'
        rows.append(dict(kit=kit, protocol=KITS[kit]['protocol'], bandwidth_hz=bw, caller=caller,
                         direction=direction, scenario=scenario, status='not-applicable' if reason else 'planned',
                         reason_code=reason, **applicability(kit,kit)))
    return rows


def plan_counts(settings):
    if not isinstance(settings, int) or settings < 0: raise ValueError('invalid setting count')
    sessions = settings * 4 * (2 + 42 * 381)
    return dict(sessions=sessions, caller_direction_configurations=4*settings,
                observation_seconds=sessions*1800, audio_bytes=sessions*(1800+60+5)*1536000,
                measured_wall_seconds=None, measured_disk_bytes=None,
                estimate_reason_code='measurement-required')
