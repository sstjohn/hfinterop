# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Normal P1 and P1-to-P3 core-session settings, independently admitted."""
SETTINGS = {
    'pactor1': dict(level=1, bandwidth_hz=500, identity='p1-staged-v1'),
    'pactor3': dict(level=3, bandwidth_hz=2400, identity='p3-fixed-work-v1'),
}
CALIBRATION = dict(policy='native-burst-active-rms/1', target_rms=.12,
                   active_mask='sample != 0', conversion='native f32 -> f64le; RX f64 -> f32')
# Ideal rig: no PTT settle, key tail or receiver recovery; the channel supplies all delay.
RIG = dict(settle_samples=0, ptt_tail_samples=0, receive_guard_samples=0)
FLOW = dict(status='ready', semantics='aggregate-host-pending-excludes-arq/1',
            native_storage_bound=65536, encoded_storage_bound=67108864)


def setting(protocol):
    try:
        return dict(SETTINGS[protocol], protocol=protocol, connect='normal',
                    surface='core-session', compression='OFF', native_mode=0,
                    clock_contract='staged-sample/1', sample_rate=48000,
                    sample_quantum=1, speed_levels=[100, 200] if protocol == 'pactor1' else list(range(1, 7)),
                    cycles=['short'] if protocol == 'pactor1' else ['short', 'long'])
    except KeyError:
        raise ValueError('only normal P1 and P1-to-P3 settings are available') from None


def require_shared_feeder():
    from throughput_plan import profile
    from throughput_workload import HIGH, CHUNK
    from throughput_demand import validate
    if HIGH != 16384 or CHUNK != 256 or profile('smoke')['feeder'] != 'saturation-feeder/2':
        raise RuntimeError('requires shared 0.3.5 every-HOST saturation-feeder/2 and native round demand gate')
    return validate
