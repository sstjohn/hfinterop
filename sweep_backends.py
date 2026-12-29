# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Resolve built-in protocol workers without fetching or building sources.

The runner owns channels, metrics, process lifetime and attempt selection.
"""
import importlib
import json
from pathlib import Path
import sys

from interop_kit import load_kit, rig, sha256
from single_impl.contracts import NATIVE_QUALIFIED

STAGED_QUALIFIED = (*NATIVE_QUALIFIED, 'freedata', 'mercury')

VARA = ('kestrel', 'speedbird', 'opennms', 'xara', 'xara-streisand', 'xaranext', 'verityrf')
NATIVE = ('xara', 'xara-streisand', 'xaranext', 'verityrf')
PACTOR = {'signum': ('pactor1', 'pactor2', 'pactor3', 'gqtor'), 'shrike': ('pactor1', 'pactor3', 'pactor4'),
          'hf': ('pactor1',)}
PACTOR_SCOPE = {'signum': 'Signum implements PACTOR-1/2/3 only',
                'shrike': 'Shrike common throughput supports PACTOR-1, PACTOR-3 and PACTOR-4 only',
                'hf': 'hf implements PACTOR-1 only'}


def unavailable(reason, surface, reason_code='adapter-unavailable'):
    return dict(status='not-applicable', reason=reason, reason_code=reason_code, surface=surface, bandwidths_hz=[],
                source_receipt=None, source_receipt_unavailable_reason=reason,
                calibration=None, calibration_unavailable_reason=reason, worker=None)


def checked_receipt(kit, label, path):
    """Explicit receipt relocation checks content, sources and pinned artifacts.

    A receipt from another installed harness location is usable only when every
    build input matches byte-for-byte. No receipt or cached artifact is changed.
    """
    raw = json.loads(Path(path).read_text())
    if label not in NATIVE:
        raise ValueError('explicit receipt relocation is supported for native-pipe kits only')
    if raw.get('build_inputs') != kit.build_inputs() or raw.get('probe_sha256') != sha256(raw['probe_path']):
        raise ValueError('adapter build inputs or artifact hash differ')
    if raw.get('rust_version') != kit.RUST_VERSION:
        raise ValueError('toolchain receipt differs')
    if label == 'verityrf':
        if raw.get('source_pin') != kit.PIN or raw.get('profile') != kit.PROFILE:
            raise ValueError('source inventory/profile differs')
        kit.validate_source(raw['source_root'])
    else:
        if not raw.get('requested_ref') or not raw.get('source_url'):
            raise ValueError('source selection missing')
        kit.validate_checkout(Path(raw['xara_root']), raw['xara_commit'])
        if getattr(kit, 'PROFILE', raw.get('profile')) != raw.get('profile'):
            raise ValueError('adapter profile differs')
    from matrix_native import identity
    root = Path(raw['matrix_source'])
    if not root.is_dir() or raw.get('matrix_inventory') != identity(root):
        raise ValueError('compiled source inventory differs')
    return raw


def resolve(protocol, station, surface, receipt=None):
    return dict(_resolve(protocol, station, surface, receipt), rig=rig(station))


def _resolve(protocol, station, surface, receipt=None):
    from single_impl.contracts import HFMODEM, KITS, capability, implementations, speaks
    if implementations(protocol):
        speaks(station, protocol)
        kit = station
        expected = KITS[kit]['surface']
        if surface not in ('adapter-default', expected):
            return unavailable('host surface deferred', surface, 'surface-deferred')
        if kit in HFMODEM:
            return load_kit(kit).descriptor(surface, receipt)
        if receipt:
            raise ValueError('single-implementation evidence requires local setup/fidelity')
        if kit in NATIVE_QUALIFIED:
            # Throughput qualification gates throughput cells only, through their admissions.
            return importlib.import_module(kit+'.qualification').endpoint()
        from single_impl.sources import cache, validate
        # The staged Mercury endpoint validates its own build.
        if kit == 'mercury' and (cache()/kit/'staged-candidate.json').exists():
            return importlib.import_module(kit+'.qualification').endpoint()
        raw = validate(kit)  # missing build/fidelity is an error, never structural N/A
        if kit == 'freedata':
            return importlib.import_module(kit+'.qualification').endpoint()
        cap = capability(kit)
        result = unavailable(cap['reason'], expected, cap['reason_code'])
        result.update(bandwidths_hz=KITS[kit]['settings'], source_receipt=raw,
                      source_receipt_unavailable_reason=None,
                      worker=dict(kind='paced-single-ipc', clock_contract=cap['clock_contract']))
        return result
    if protocol in ('pactor1', 'pactor2', 'pactor3', 'pactor4', 'gqtor'):
        if station not in PACTOR and protocol != 'gqtor':
            raise ValueError('PACTOR stations are signum, shrike and hf')
        if protocol not in PACTOR.get(station, ()):
            return unavailable('GQTor is implemented by signum only' if protocol == 'gqtor' else PACTOR_SCOPE[station], surface)
        if station == 'signum':
            return load_kit('signum').descriptor(protocol, surface=surface, receipt_path=receipt)
        return load_kit(station).descriptor(protocol, surface, receipt)
    if protocol == 'bench-fixture':
        if station != 'tone':
            return unavailable('unknown synthetic signal fixture', surface)
        return dict(status='ready', reason=None, surface='signal-fixture', bandwidths_hz=[500, 2300, 2750],
                    source_receipt=dict(generator='hfinterop.synthetic-tone/1'), receipt_path=None,
                    calibration=dict(policy='fixed-fixture-rms-012/1', native_rms=.12, gain=1, active_mask='continuous tone'),
                    worker=dict(kind='signal-fixture'))
    if protocol in ('ardop1', 'ardop-burst'):
        from ardop.sources import validate
        from ardop.contracts import KITS, BANDWIDTHS, BURST_KITS, capabilities
        if station not in (KITS if protocol == 'ardop1' else BURST_KITS):
            return unavailable('station is not registered for the requested protocol', surface)
        if surface == 'adapter-default': surface = 'native-host-parser'
        if surface != 'native-host-parser':
            return unavailable('requested surface is not exposed by this adapter', surface)
        kit = capabilities()[station]
        capability = kit['staged_barrier']
        if capability['status'] != 'ready':
            return unavailable(capability['reason'], surface, capability['reason_code'])
        if receipt:
            return unavailable('ARDOP receipts require local source/build/fidelity admission', surface,
                               'ardop-explicit-receipt-unsupported')
        try:
            raw = validate(station)
            level = json.loads((Path(raw['fidelity_path']).parent/'level.json').read_text())
            from ardop.pep import selected
            level = selected(raw, station) or level
        except (ValueError, RuntimeError, OSError) as exc:
            raise RuntimeError(f'{station}: {type(exc).__name__}: {exc}; run hfinterop --kit ardop setup {station}, then fidelity {station} with a fresh --out directory; create a new sweep plan') from exc
        return dict(status='ready', reason=None, surface=surface, bandwidths_hz=kit.get('burst_widths', list(BANDWIDTHS)),
                    source_receipt=raw, calibration=level,
                    worker=dict(kind='ardop-pipe', clock_contract=capability['clock_contract'],
                                sample_quantum=capability['sample_quantum'],
                                **({'native_wait': dict(capability['native_wait'])} if 'native_wait' in capability else {})),
                    python=sys.executable, explicit_receipt=False)
    if protocol == 'vara':
        if station not in VARA:
            return unavailable('station is not registered for the requested protocol', surface)
        supported = 'tcp-host' if station == 'speedbird' else 'native-host-parser' if station == 'opennms' else 'core-session'
        if surface == 'adapter-default':
            surface = supported
        if surface != supported:
            return unavailable('requested surface is not exposed by this adapter', surface)
        kit = load_kit(station)
        capability = getattr(kit, 'SWEEP_CAPABILITY', None)
        if capability is not None and capability['status'] != 'ready':
            return unavailable(capability['reason'], surface, capability['reason_code'])
        if station not in (*NATIVE, 'opennms', 'speedbird', 'kestrel'):
            return unavailable('adapter does not implement staged-sample/1', surface, 'unsupported-clock-contract')
        try:
            if receipt:
                raw = checked_receipt(kit, station, receipt)
                receipt_path = str(Path(receipt).resolve())
            else:
                (kit.validate_probe if station == 'xara' else kit.validate)()
                raw = kit.selection()
                receipt_path = str(kit.RECEIPT)
            if station in NATIVE:
                worker = dict(kind='native-pipe', probe=raw['probe_path'])
            elif station in ('opennms', 'speedbird'):
                argv = [str(v) for v in kit.station_argv('{bandwidth_hz}', '{call}', True)]
                argv[-1] = '{registered}'
                worker = dict(kind='native-host-pipe', argv=argv)
            elif station == 'kestrel':
                worker = dict(kind='staged-pipe', host_stage=True,
                    argv=kit.station_argv('{bandwidth_hz}', '{call}', '{remote}',
                                          '{registered}', '{compression}'))
            worker['clock_contract'] = 'staged-sample/1'
            if capability and 'native_wait' in capability:
                worker['native_wait'] = dict(capability['native_wait'])
            if station == 'speedbird': worker['cold_compile'] = True
            return dict(status='ready', reason=None, surface=surface, bandwidths_hz=[500, 2300, 2750],
                        source_receipt=raw, receipt_path=receipt_path,
                        calibration=dict(policy='existing-adapter-level/1', native_rms=None, gain=None,
                                         reason=('native Kestrel PCM scaled per burst to 0.12 RMS at the sweep adapter boundary' if station == 'kestrel' else
                                                 'retain adapter level behavior; measured TX statistics required for level matching'),
                                         active_mask='sample != 0'),
                        worker=worker, python=sys.executable, explicit_receipt=bool(receipt))
        except (ValueError, RuntimeError, OSError) as exc:
            raise RuntimeError(f'{station}: {type(exc).__name__}: {exc}; run hfinterop --kit {station} setup, then create a new sweep plan') from exc
    from single_impl.contracts import KITS, speaks
    if station in KITS:
        speaks(station, protocol)
    return unavailable('protocol is not supported; select vara, ardop1, ardop-burst, pactor1 to pactor4, gqtor, a single-implementation protocol or bench-fixture', surface)


def revalidate(cell):
    for name, expected in zip((cell['a'], cell['b']), cell['resolved']['endpoints']):
        actual = resolve(cell['protocol'], name, cell['surface'], expected.get('receipt_path') if expected.get('explicit_receipt') else None)
        if actual != expected:
            raise ValueError('endpoint source/build receipt or capability changed since plan expansion')


CONTACT_QUALIFIED = ('mercury', 'data2g', 'aether', 'ion')


def contact_unqualified(descriptor):
    """Whether a staged endpoint lacks the qualification whose admitted TX shapes bound its contact cells.

    A present but stale qualification raises: the run stops, as it does for throughput."""
    from single_impl.sources import cache
    kind = (descriptor.get('worker') or {}).get('kind')
    kit = next((k for k in CONTACT_QUALIFIED if kind == k+'-sample-ipc'), None)
    if kit is None:
        return False
    if not (cache()/kit/'throughput-qualified.json').exists():
        return True
    importlib.import_module(kit+'.qualification').validate()
    return False


def saturation_capability(protocol, station, descriptor):
    """Versioned throughput-only observations; historical worker schemas stay fixed."""
    if descriptor.get('status') == 'not-applicable':
        return {k: descriptor[k] for k in ('status', 'reason_code', 'reason')}
    if (protocol in ('pactor1', 'pactor2', 'pactor3', 'pactor4') and station in ('shrike', 'hf', 'signum')
            or (protocol, station) == ('gqtor', 'signum')):
        return dict(load_kit(station).THROUGHPUT_CAPABILITY)
    if protocol == 'vara' and station in VARA:
        capability = getattr(load_kit(station), 'THROUGHPUT_CAPABILITY', None)
        if capability is not None:
            return dict(capability)
    if protocol == 'ardop1':
        from ardop.sources import HERE
        capability = json.loads((HERE/'capabilities.json').read_text())['kits'].get(station, {}).get('throughput')
        if capability is not None:
            return dict(capability)
    worker=descriptor.get('worker') or {}
    from single_impl.contracts import HFMODEM
    if station in HFMODEM:
        if worker.get('kind')=='staged-pipe' and worker.get('flow') and worker.get('clock_contract')=='staged-sample/1':
            from single_impl.hfmodem import THROUGHPUT_CAPABILITY
            return dict(THROUGHPUT_CAPABILITY)
        return dict(status='not-applicable', reason_code='native-flow-unavailable',
                    reason=f'The selected hfmodem commit has no staged pipe that answers FLOW for {station}.')
    if station in STAGED_QUALIFIED and worker.get('kind')==station+'-sample-ipc' and worker.get('clock_contract')=='staged-sample/1':
        from single_impl.contracts import qualification_required
        from single_impl.sources import cache
        # The staged endpoint serves contact cells from its build; throughput needs the kit's qualification.
        if not (cache()/station/'throughput-qualified.json').exists():
            return qualification_required(station)
        importlib.import_module(station+'.qualification').validate()
        return dict(status='ready',semantics='aggregate-host-pending-excludes-arq/1',native_storage_bound=65536,
                    encoded_storage_bound=worker['native_heap_bound']+worker.get('native_static_bytes',0))
    expected = {('vara', kit): 'native-pipe' for kit in ('xara', 'xara-streisand', 'xaranext')}
    expected.update({('vara', kit): 'native-host-pipe' for kit in ('opennms', 'speedbird')})
    expected.update({('ardop1', kit): 'ardop-pipe' for kit in ('ardopcf', 'ardopb', 'besra')})
    if worker.get('kind')=='synthetic' or (worker.get('kind')==expected.get((protocol,station)) and worker.get('clock_contract')=='staged-sample/1'):
        return dict(status='ready',semantics='aggregate-host-pending-excludes-arq/1',native_storage_bound=65536,
                    encoded_storage_bound=67108864)
    return dict(status='not-applicable', reason_code='native-flow-unavailable',
                reason='Native aggregate host-pending/admission/free-space observations unavailable for this worker.')
