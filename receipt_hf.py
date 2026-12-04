# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Measure generated audio.
The adapter does not assert receive provenance."""
import json
import hashlib
from pathlib import Path
import sys

from interop_kit import kestrel_provenance, validate_kestrel_imports
from interop_tables import table_names
from tables_hf import arrays, bank_arrays, unresolved_tables


def main():
    validate_kestrel_imports()
    import numpy as np
    from scipy.signal import resample_poly
    from hfmodem.kestrel.banks import observe, recover
    manifest, out = map(Path, sys.argv[1:])
    inputs = json.loads(manifest.read_text())
    (out / 'provenance.json').write_text(json.dumps(kestrel_provenance(), sort_keys=True) + '\n')
    space = inputs.get('declared_assumptions', {}).get('name_space')
    rows = []
    for entry in inputs['recordings']:
        path = Path(entry['path'])
        rate, length = observe._recording_info(path)
        factor = observe._upsampling(rate)
        seen = set()
        for lo in range(0, length, rate * 50):
            hi = min(length, lo + rate * 60)
            native = observe._read_audio(path, start=lo, stop=hi)
            audio = resample_poly(native, factor, 1) if factor > 1 else native
            measured = list(observe._frames(audio, None, observe.THRESHOLD))
            if space:
                # The name search reads PSK tone rows and confirms on every frame kind.
                for bw in inputs['bandwidths']:
                    measured.extend(observe._phase_frames(audio, bw, {'tone', 'ofdm'}))
            for start, stop, measurements in measured:
                start, stop = start // factor + lo, -(-stop // factor) + lo
                kind = (measurements[0]['kind'], measurements[0].get('bw')) if space else None
                if start < lo or stop > hi or any(abs(start - old) < 2048 // factor and kind == was
                                                  for old, was in seen):
                    continue
                if measurements[0]['kind'] == 'burst' and ((lo and start - lo < rate) or
                                                           (hi < length and hi - stop < rate)):
                    continue
                seen.add((start, kind))
                for row in measurements:
                    row.pop('_analysis_window', None)
                    row.update(frame_id=f'{path.name}:{start}', source=dict(
                        path=str(path), start=start, stop=stop, rate=rate,
                        sha256=entry['sha256'], file_sha256=entry['sha256'],
                        provenance='generated', sha256_scope='complete-file'))
                    rows.append(row)
    observations = out / 'observations.jsonl'
    observations.write_text(''.join(json.dumps(r, allow_nan=False) + '\n' for r in rows))
    if space:
        from hfmodem.kestrel.banks import named
        bank, found = named.recover(named.NameSpace(space['prefix'], space['alphabet'], space['length']), rows)
        names = sorted(table_names(inputs['bandwidths']))
        evidence = dict(hf_reference='generated-audio', named=found,
                        unresolved={} if bank else dict.fromkeys(names, found['reason']),
                        assumptions=dict.fromkeys(names, space['label']) if bank else {},
                        observation_scope='index, tone, ofdm; table-free physical measurements; '
                                          'expansion of the one name confirmed by CRC-clean decodes')
        (out / 'recovery.json').write_text(json.dumps(evidence, default=recover.json_value) + '\n')
        np.savez(out / 'tables.npz', **(bank_arrays(bank, inputs['bandwidths'])[0] if bank else {}))
        return
    frames = recover.observation_frames([observations])
    if inputs.get('generated_independence'):
        # Synthetic trials count distinct waveform bytes, never invented remote
        # stations or receive-only provenance. Duplicate directional WAVs count once.
        for frame in frames:
            source = frame['source']
            pcm = observe._read_audio(Path(source['path']), start=source['start'], stop=source['stop'])
            source['generated_witness'] = hashlib.sha256(np.asarray(pcm, '<f8').tobytes()).hexdigest()
        recover._identity = lambda source, decoded_remote=None: source.get('generated_witness')
    chain, stream = recover.fast_chain(frames, dict(status='unresolved', seed=None,
                                                   candidates=[], records={}),
                                       full_scan=inputs['hf_full_scan'])
    evidence = dict(hf_reference='generated-audio', chain=chain, stream=stream,
                    hf_full_scan=inputs['hf_full_scan'],
                    unresolved=unresolved_tables(chain, stream, inputs['bandwidths']),
                    observation_scope='index; table-free physical measurements; model expansion')
    evidence['witness_policy'] = ('distinct generated waveform SHA-256' if inputs.get('generated_independence')
                                  else 'native receive provenance')
    (out / 'recovery.json').write_text(json.dumps(evidence, default=recover.json_value) + '\n')
    np.savez(out / 'tables.npz', **arrays(chain, stream, inputs['bandwidths']))


if __name__ == '__main__':
    main()
