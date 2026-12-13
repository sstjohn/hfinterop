# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bench capabilities for versioned, single-implementation stacks."""
import itertools

KITS = {
    'ion': dict(protocol='ion/hf/a2a2b7716e9f73f75efb8f51237b4d20a308c673', surface='native-node-ipc', settings=[2450],
                semantics='connected-byte-stream', platforms=['linux-arm64']),
    'mercury': dict(protocol='mercury/carousel/86f218b79ee599cefce1b123cc4dc3e25e65be99', surface='native-tnc-ipc', settings=[500, 2300, 2750],
                    semantics='connected-byte-stream', platforms=['linux-arm64']),
    'freedata': dict(protocol='freedata/raw-arq/1', surface='native-raw-arq-ipc', settings=[250, 500, 1700, 2438],
                     semantics='message-session', platforms=['linux-arm64']),
}
SCENARIOS = ('baseline-bidi', 'sizes-turns', 'idle-close-reconnect', 'bulk',
             'host-fragmentation', 'backpressure', 'loss', 'wrong-target',
             'listen-off', 'directional-blackout')


def applicability(a, b):
    if a not in KITS or a != b:
        raise ValueError('cross-protocol pairs are not waveform tests')
    return dict(pair_kind='self', interop='not-applicable',
                interop_reason_code='no-second-implementation', interop_denominator=0)


def capability(kit):
    KITS[kit]
    if kit=='ion':
        return dict(status='not-applicable',reason_code='native-qualification-required',
            reason='Ion fidelity, flow and TX admission require a current explicit qualification receipt.',
            clock_contract='staged-sample/1',deterministic_throughput=False)
    reason = ('Native ARQ, modem RX/TX threads and airtime waits do not acknowledge staged quiescence.'
              if kit == 'mercury' else
              'Native command backoff, ARQ timers and decoder threads do not acknowledge staged quiescence.')
    return dict(status='not-applicable', reason_code='combined-native-step', reason=reason,
                clock_contract='paced-diagnostic/1', deterministic_throughput=False)


def admission(kit):
    if kit=='ion':
        return dict(eligible=False,status='not-applicable',reason_codes=['native-qualification-required'],
                    surface=KITS[kit]['surface'],deferred_surfaces={})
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
