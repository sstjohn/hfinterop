# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Common native-round measurements, independent of kit and wire protocol."""
import importlib
import json
from pathlib import Path

from interop_kit import sha256
from throughput_workload import HIGH, LOW

COVERAGE = 'all-enabled-native-rounds/1'
DIFFERS = 'differs-from-review'
SCHEMA = 'hfinterop.native-round-capture/1'
REFERENCE = 65536
BOUNDS = (HIGH, REFERENCE)
# Kits whose producers write SCHEMA captures, by the module holding each one's validator.
VALIDATORS = dict(shrike='shrike.demand', mercury='mercury.round_demand', freedata='freedata.round_demand',
                  ion='ion.demand', data2g='data2g.demand', aether='aether.demand')
WORKER_KITS = {'ardop-pipe': 'ardop', 'mercury-sample-ipc': 'mercury', 'freedata-sample-ipc': 'freedata',
               'ion-sample-ipc': 'ion', 'data2g-sample-ipc': 'data2g', 'aether-sample-ipc': 'aether'}
RECEIPT_KITS = {'hfinterop.hfmodem-kit/1': 'hfmodem', 'hfinterop.shrike-build/1': 'shrike',
                'hfinterop.signum-build/1': 'signum'}


def review_refusal(differences):
    # Evidence that departs from its source review waits for the review, not a throughput round.
    return 'capture differs from its review: ' + '; '.join(
        ' '.join(str(d['case'][k]) for k in ('entry', 'mode', 'window') if k in d['case']) +
        ': ' + ', '.join(d['differences']) for d in differences)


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


def endpoint_kit(descriptor):
    return (WORKER_KITS.get((descriptor.get('worker') or {}).get('kind')) or
            RECEIPT_KITS.get((descriptor.get('source_receipt') or {}).get('schema')))


def evidence_kit(evidence, protocol):
    if protocol == 'ardop1' or evidence.get('protocol') == 'ardop1':
        return 'ardop'
    from single_impl.contracts import HFMODEM
    return 'hfmodem' if evidence.get('kit') in HFMODEM else evidence.get('kit')


def write_capture(path, header, rows):
    with Path(path).open('x') as stream:
        stream.write(json.dumps(dict(header, schema=SCHEMA), sort_keys=True)+'\n')
        for row in rows:
            stream.write(json.dumps(row, sort_keys=True)+'\n')


def read_capture(path):
    with Path(path).open() as stream:
        header = json.loads(next(stream))
        rows = [json.loads(line) for line in stream]
    if header.get('schema') != SCHEMA:
        raise ValueError('native round capture schema differs')
    return header, rows


def produced(kit, capture, replay, maximum_bytes, coverage):
    return dict(kit=kit, maximum_bytes=maximum_bytes, coverage=coverage,
                capture=dict(path=str(Path(capture).resolve()), sha256=sha256(capture)),
                replay=dict(path=str(Path(replay).resolve()), sha256=sha256(replay)))


def check(evidence, kit, descriptor, recorded, assess, uncovered=lambda header, rows: ()):
    """Errors in a kit's evidence, re-derived from its capture.

    `recorded(descriptor)` is the implementation the endpoint's setup recorded; without a
    descriptor it is not compared. `assess(header, rows)` returns the rows' maximum and the errors
    against the inventory the kit's own source declared; `uncovered(header, rows)` names enabled
    admission modes the capture has no round for."""
    errors = []
    try:
        capture = evidence['capture']
        if sha256(capture['path']) != capture['sha256']:
            errors.append('native round demand capture hash differs')
        header, rows = read_capture(capture['path'])
        replay = evidence['replay']
        if sha256(replay['path']) != replay['sha256'] or replay['sha256'] != capture['sha256']:
            errors.append('native round demand replay differs')
        if evidence['kit'] != kit or header['kit'] != kit:
            errors.append('native round demand capture names another kit')
        if descriptor is not None and header['implementation'] != recorded(descriptor):
            errors.append('native round demand capture names another implementation than setup')
        measured, problems = assess(header, rows)
        errors.extend(problems)
        errors.extend(f'enabled mode {mode} has no measured native round' for mode in uncovered(header, rows))
        if measured != evidence['maximum_bytes']:
            errors.append('native round demand capture maximum differs')
    except (LookupError, TypeError, ValueError, OSError, StopIteration, AttributeError, ImportError) as exc:
        errors.append(f'invalid native round demand capture: {exc}')
    return sorted(set(errors))


def validate(receipt, descriptor=None, setting=None, protocol=None, compression=None):
    """The enclosing TX admission binds this measurement to the built endpoint.

    A frame payload or source-derived estimate is not a measured native round.
    The capture must include every enabled native round configuration, including
    synchronous reads of multiple blocks before control returns to HOST. Each
    kit's validator re-derives the maximum and that coverage from its capture;
    evidence from a kit without one is never verified.
    """
    evidence = measurement(receipt)
    size = maximum(receipt)
    errors = []
    if size is None:
        errors.append('missing measured native round demand')
    elif size > HIGH:
        errors.append('host-queue-demand-exceeded')
    if evidence.get('coverage') == DIFFERS:
        errors.append(review_refusal(evidence.get('review_differences', [])))
    elif evidence.get('coverage') != COVERAGE:
        errors.append('incomplete native round demand coverage')
    capture = evidence.get('capture') or {}
    try:
        if sha256(capture['path']) != capture['sha256']:
            errors.append('native round demand capture hash differs')
    except (KeyError, TypeError, OSError):
        errors.append('missing native round demand capture')
    if not evidence:
        return errors
    modes = (receipt or {}).get('modes')
    # The endpoint names its kit; the evidence never picks its own validator for an endpoint.
    kit = endpoint_kit(descriptor) if descriptor is not None else evidence_kit(evidence, protocol)
    if kit == 'ardop':
        from ardop.demand_capture import validate as validate_capture
        errors.extend(validate_capture(evidence, descriptor, setting, modes))
    elif kit == 'hfmodem':
        from single_impl.hfmodem_demand import validate as validate_rounds
        errors.extend(validate_rounds(evidence, descriptor, setting, modes, compression))
    elif kit in VALIDATORS:
        errors.extend(importlib.import_module(VALIDATORS[kit]).validate(evidence, descriptor, setting, modes, protocol))
    else:
        errors.append(f'no native round demand validator for {kit or "this endpoint"}')
    return errors


def defect(admissions, descriptors=None, setting=None, protocol=None, compression=None):
    # Exceeding the shared limit is a harness defect even if other evidence is
    # missing. Never relabel it as a modem failure or a structural exclusion.
    if any((maximum(r) or 0) > HIGH for r in admissions):
        return 'host-queue-demand-exceeded', 'Measured native round demand exceeds the shared host queue limit.'
    descriptors = descriptors if descriptors is not None else [None]*len(admissions)
    errors = [error for r, d in zip(admissions, descriptors)
              for error in validate(r, d, setting, protocol, compression)]
    if len(descriptors) != len(admissions):
        errors.append('native round endpoint inventory differs')
    if len(admissions) != 2 or errors:
        return 'native-round-demand-unverified', '; '.join(sorted(set(errors))) or 'Missing endpoint round demand measurements.'
    return None
