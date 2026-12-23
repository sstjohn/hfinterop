# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Common native-round measurements, independent of kit and wire protocol."""
from interop_kit import sha256
from throughput_workload import HIGH, LOW


def measurement(receipt):
    feeder = receipt.get('feeder') if isinstance(receipt, dict) else None
    evidence = feeder.get('native_round_demand') if isinstance(feeder, dict) else None
    return evidence if isinstance(evidence, dict) else {}


def maximum(receipt):
    value = measurement(receipt).get('maximum_bytes')
    return value if type(value) is int and value > 0 else None


def facts(admissions):
    values = [maximum(r) for r in admissions]
    return dict(endpoint_native_round_demand_bytes=values,
                largest_native_round_demand_bytes=max(values) if len(values) == 2 and all(v is not None for v in values) else None,
                shared_host_high_watermark=HIGH, shared_host_low_watermark_reference=LOW)


def validate(receipt, descriptor=None, setting=None, protocol=None):
    """The enclosing TX admission binds this measurement to the built endpoint.

    A frame payload or source-derived estimate is not a measured native round.
    The capture must include every enabled native round configuration, including
    synchronous reads of multiple blocks before control returns to HOST.
    """
    evidence = measurement(receipt)
    size = maximum(receipt)
    errors = []
    if size is None:
        errors.append('missing measured native round demand')
    elif size > HIGH:
        errors.append('host-queue-demand-exceeded')
    if evidence.get('coverage') != 'all-enabled-native-rounds/1':
        errors.append('incomplete native round demand coverage')
    capture = evidence.get('capture') or {}
    try:
        if sha256(capture['path']) != capture['sha256']:
            errors.append('native round demand capture hash differs')
    except (KeyError, TypeError, OSError):
        errors.append('missing native round demand capture')
    is_ardop = ((protocol == 'ardop1' and descriptor is None) or evidence.get('protocol') == 'ardop1' or
                (descriptor or {}).get('worker', {}).get('kind') == 'ardop-pipe')
    if is_ardop:
        from ardop.demand_capture import validate as validate_capture
        errors.extend(validate_capture(evidence, descriptor, setting, (receipt or {}).get('modes')))
    return errors


def defect(admissions, descriptors=None, setting=None, protocol=None):
    # Exceeding the shared limit is a harness defect even if other evidence is
    # missing. Never relabel it as a modem failure or a structural exclusion.
    if any((maximum(r) or 0) > HIGH for r in admissions):
        return 'host-queue-demand-exceeded', 'Measured native round demand exceeds the shared host queue limit.'
    descriptors = descriptors if descriptors is not None else [None]*len(admissions)
    errors = [error for r, d in zip(admissions, descriptors)
              for error in validate(r, d, setting, protocol)]
    if len(descriptors) != len(admissions):
        errors.append('native round endpoint inventory differs')
    if len(admissions) != 2 or errors:
        return 'native-round-demand-unverified', '; '.join(sorted(set(errors))) or 'Missing endpoint round demand measurements.'
    return None
