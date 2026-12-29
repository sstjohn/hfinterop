# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run the hfmodem table worker.
It receives no tables or states from the other worker."""
import json
from pathlib import Path
import sys

from interop_kit import kestrel_provenance, validate_kestrel_imports
from interop_tables import LADDER, table_names


def bank_arrays(bank, bandwidths):
    """The tables of ``bank`` under their profile names, with each phase grid's coverage."""
    import numpy as np
    from hfmodem.kestrel.banks.bank import layouts, other_to_tables

    out, coverage = {}, {}
    for bw in bandwidths:
        for slot in range(LADDER[bw]):
            chan, turbo, other = bank.record(bw, slot)
            prefix = f'{bw}/r{slot:02d}/'
            out[prefix + 'channel'], out[prefix + 'turbo'] = chan, turbo
            tables = other_to_tables(bw, slot, other)
            if layouts()[bw][slot].kind == 'fsk':
                out[prefix + 'hops'] = tables['hop_bases']
                out[prefix + 'pilot_indices'] = tables['references']
                out[prefix + 'pilot_values'] = tables['map2'][tables['references']]
            else:
                out[prefix + 'markers'] = tables['marker_rows']
    out['whitener'] = bank.whitener
    for kind in ('psk', 'ofdm'):
        phase, known = getattr(bank, kind + '_phase'), getattr(bank, kind + '_known')
        # Unknown cells must not become ordinary phasors of the sentinel value.
        out[kind + '_phasors'] = np.where(known, np.exp(2j * np.pi * phase / 128), np.nan + 0j)
        coverage[kind] = dict(known=int(known.sum()), total=int(known.size))
    return out, coverage


def generator_arrays(bandwidths):
    """Build the installed on-air bank, retaining its phase coverage and offsets."""
    from hfmodem.kestrel.banks import BUILTIN as bank
    from hfmodem.kestrel.banks.bank import _plain
    out, coverage = bank_arrays(bank, bandwidths)
    evidence = dict(hf_tables='generator', bank='built-in', generator=_plain(bank.generator),
                    whitener_state=bank.whitener_state, phase_coverage=coverage, unresolved={})
    return out, evidence


def unresolved_tables(chain, stream, bandwidths):
    """Attach recovery conditions to every dependent table."""
    def reason(evidence):
        status = evidence.get('status', 'unresolved')
        assumption = evidence.get('assumes')
        if status in ('pinned', 'shared') and not assumption:
            return ''
        parts = [f'status={status}']
        if assumption:
            parts.append(f'assumes={assumption}')
        if evidence.get('reason'):
            parts.append(evidence['reason'])
        return '; '.join(parts)

    bands = chain['bandwidths']
    # fast_chain derives the stream under the BW500 candidate class, then uses
    # that stream to confirm every bandwidth (including shared heads).
    stream_reasons = []
    if detail := reason(stream):
        stream_reasons.append(f'stream: {detail}')
    if detail := reason(bands.get('500', {})):
        stream_reasons.append(f'stream derived under BW500: {detail}')
    unresolved = {}
    for name in table_names(bandwidths):
        reasons = list(stream_reasons)
        if '/' in name:
            bw = name.split('/')[0]
            if detail := reason(bands.get(bw, {})):
                reasons.append(f'BW{bw}: {detail}')
        if reasons:
            unresolved[name] = '; '.join(reasons)
    return unresolved


def arrays(chain, stream, bandwidths):
    import numpy as np
    from hfmodem.kestrel.banks import recover
    from hfmodem.kestrel.banks.bank import PHASES, layouts, other_to_tables, phase_array
    from hfmodem.kestrel.banks.flavors import RndStream
    from hfmodem.kestrel.rx.tablegen import whitener
    out = {}
    for bw in bandwidths:
        band = chain['bandwidths'].get(str(bw), {})
        if not recover.settled(band) or band.get('head') is None:
            continue
        for slot, (chan, turbo, other) in enumerate(recover._generated_records(bw, band['head'])):
            prefix = f'{bw}/r{slot:02d}/'
            out[prefix + 'channel'], out[prefix + 'turbo'] = chan, turbo
            tables = other_to_tables(bw, slot, other)
            if layouts()[bw][slot].kind == 'fsk':
                out[prefix + 'hops'] = tables['hop_bases']
                out[prefix + 'pilot_indices'] = tables['references']
                out[prefix + 'pilot_values'] = tables['map2'][tables['references']]
            else:
                out[prefix + 'markers'] = tables['marker_rows']
    if stream['status'] == 'pinned':
        out['whitener'] = whitener(31376, stream['seed'])
        for name, (rows, cols, _) in PHASES.items():
            raw = RndStream(stream['seed']).take(rows * cols, 129).astype(np.uint8)
            phase = phase_array(raw.tobytes(), name, name)
            out[name + '_phasors'] = np.exp(2j * np.pi * phase / 128.0)
    return out


def main():
    manifest, destination = map(Path, sys.argv[1:])
    validate_kestrel_imports()
    import numpy as np
    inputs = json.loads(manifest.read_text())
    provenance = kestrel_provenance()
    (destination / 'provenance.json').write_text(json.dumps(provenance, indent=2) + '\n')
    # Manifests before hf_tables name the source hf_reference; older ones still
    # describe corpus runs. New invocations default to the built-in generator.
    if inputs.get('hf_tables', inputs.get('hf_reference', 'corpus')) == 'generator':
        values, evidence = generator_arrays(inputs['bandwidths'])
        (destination / 'recovery.json').write_text(json.dumps(evidence, indent=2) + '\n')
        np.savez(destination / 'tables.npz', **values)
        return
    from hfmodem.kestrel.banks import observe, recover
    # Keep hfmodem's receive-only admission and witness checks intact. With no
    # reference table passed, the observer uses only the recording geometry.
    path = destination / 'observations.jsonl'
    observe.observe([r['path'] for r in inputs['recordings']], path, kinds='index')
    frames = recover.observation_frames([path])
    chain, stream = recover.fast_chain(frames, dict(status='unresolved', seed=None,
                                                   candidates=[], records={}),
                                       full_scan=inputs['hf_full_scan'])
    (destination / 'recovery.json').write_text(json.dumps(
        dict(hf_tables='corpus', chain=chain, stream=stream, hf_full_scan=inputs['hf_full_scan'],
             unresolved=unresolved_tables(chain, stream, inputs['bandwidths'])),
        indent=2, default=recover.json_value) + '\n')
    np.savez(destination / 'tables.npz', **arrays(chain, stream, inputs['bandwidths']))


if __name__ == '__main__':
    main()
