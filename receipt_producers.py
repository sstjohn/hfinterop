# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Export producer-selected arrays and generate frame schedules."""
import json
import os
import importlib.util
import subprocess
from interop_ipc import run_command
from pathlib import Path
import sys
import wave

from interop_kit import INTEROP, rig, kestrel_provenance, load_kit, sha256, validate_kestrel_imports
from interop_receipts import export_answer, run_process, source_environment, write_json
from interop_tables import LADDER

PRODUCERS = ('kestrel', 'xara', 'xara-streisand', 'xaranext', 'vara-by-ear')


def schedule():
    # Repeated low records precede each full ladder. Same schedule in both directions.
    return [(500, level) for _ in range(4) for level in (1, 2, 3)] + [
        (bw, level) for bw in LADDER for level in range(1, LADDER[bw] + 1)
        for _ in range(int(os.environ.get('HFINTEROP_FRAMES_PER_LEVEL', '1')))]


def selected_bank(name, control=None, variant=None):
    from hfmodem.kestrel.banks import BUILTIN, Bank
    from hfmodem.kestrel.banks.flavors import KEYGEN_PARTS
    def named(n):
        return BUILTIN if n == 'builtin' else Bank.from_generator(n, 'xara-keygen-v1',
                                                                dict(name=n, parts=list(KEYGEN_PARTS)))
    bank = named(name)
    if control is not None:
        c = named(control)
        bank = bank.replace(flavor='tables', generator=None, control_offset=c.control_offset,
                            control_carry=c.control_carry, call_key=c.call_key,
                            headers=c._literals, header_seeds=c.header_seeds)
    if variant:
        family, donor = variant.split(':', 1)
        other = named(donor)
        changes = dict(flavor='tables', generator=None)
        if family == 'whitener':
            changes['whitener'] = 293  # independent explicit state; all other data held fixed
        elif family in ('psk', 'ofdm'):
            changes[family + '_phase'] = getattr(other, family + '_phase')
        else:
            from hfmodem.kestrel.banks.bank import layouts
            records = {bw: list(rows) for bw, rows in bank.records.items()}
            for bw, rows in records.items():
                for slot, row in enumerate(rows):
                    if row is None or slot >= LADDER[bw]:
                        continue
                    channel, turbo, placement = row
                    dc, dt, dp = other.record(bw, slot)
                    if family == 'channel':
                        channel = dc
                    elif family == 'turbo':
                        turbo = dt
                    elif family in ('hops','pilot-values') and layouts()[bw][slot].kind == 'fsk':
                        placement = placement.copy()
                        n = layouts()[bw][slot].symbols - 1
                        if family == 'hops':
                            placement[:n] = dp[:n]
                        else:
                            placement[n+24:] = dp[n+24:]
                    elif family == 'markers' and layouts()[bw][slot].kind != 'fsk':
                        placement = dp
                    rows[slot] = (channel, turbo, placement)
            changes['records'] = records
        bank = bank.replace(**changes)
    return bank


def bank_arrays(bank):
    from tables_hf import bank_arrays as export_bank
    return export_bank(bank, LADDER)[0]


def profile(arrays):
    import numpy as np
    shapes = json.loads((INTEROP / 'receipt_profile.json').read_text())
    return dict(name='hf-0.1.1-163', bandwidths=list(LADDER), tables={
        n: dict(shape=shape, required=np.ones(shape, bool).tolist()) for n, shape in shapes.items()})


def snapshot_selection(out, arrays):
    """Save the selected arrays before audio modulation."""
    import numpy as np
    path = out / 'selected.npz'
    np.savez(path, **{n: np.asarray(a, dtype='<c16' if n.endswith('_phasors') else '<i8')
                     for n, a in arrays.items()})
    return {path.name: sha256(path)}


def write_audio(path, chunks, rate=48000):
    import numpy as np
    with wave.open(str(path), 'wb') as wav:
        wav.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        for chunk in chunks:
            wav.writeframesraw((np.clip(chunk, -1, 1) * 32767).round().astype('<i2').tobytes())


def kestrel_frames(bank, frames=None):
    import numpy as np
    from hfmodem.kestrel.banks import using
    from hfmodem.kestrel.arq import phy
    from hfmodem.kestrel.tx import varahf500_tx as tx500, varahf2300_tx as txwide
    from hfmodem.kestrel.tx.varahf2300_tx import VB6Rnd
    lead = VB6Rnd(1)
    with using(bank):
        for index, (bw, level) in enumerate(schedule()):
            payload = b'HF' + index.to_bytes(2, 'big') + bytes([level])
            body = phy.vara_body(payload, 'W9AAA', body_len=phy.body_size(str(bw), phy.level_key(str(bw), level)), level=level)
            if bw == 500 and level <= 4:
                frame = body + phy.crc16_genibus(body).to_bytes(2, 'big')
                pcm = tx500.synth_burst(frame, level=level, lead=lead)
            elif bw != 500 and level <= 4:
                frame = body + phy.crc16_genibus(body).to_bytes(2, 'big')
                pcm = txwide.synth_frame(frame, phy.level_key(str(bw), level), lead)
            else:
                pcm = phy.render_level([body], str(bw), level, lead)
            if frames is not None:
                frames.append(dict(bw=bw, level=level, body_hex=body.hex()))
            rms = np.sqrt(np.mean(pcm * pcm))
            yield np.zeros(48000)
            yield pcm * (.12 / rms) if rms else pcm
        yield np.zeros(48000)


def metadata(producer, name, arrays, provenance, binary, invocation):
    return dict(producer=producer, rig=rig(producer), version=provenance, source=provenance,
                adapter_sha256=sha256(__file__),
                harness={n:sha256(INTEROP/n) for n in ('receipt_producers.py','receipt_xara.rs','receipt_profile.json')}, binary_sha256=sha256(binary), invocation=invocation,
                generator=dict(algorithm='builtin' if name == 'builtin' else 'xara-keygen', version=1, name=name),
                profile=profile(arrays), calls=['W9AAA', 'W9BBB'], schedule=schedule(),
                input_hashes={}, transforms=[], coverage='generated schedule; recovery reports observed/model coverage')


def kestrel(out, name):
    validate_kestrel_imports()
    bank = selected_bank(name)
    arrays = bank_arrays(bank)  # Actual immutable bank selected before modulation.
    selected_exports = snapshot_selection(out, arrays)
    meta = metadata('kestrel', name, arrays, kestrel_provenance(), sys.executable, sys.argv)
    meta['selected_exports'] = selected_exports
    meta['control'] = dict(seed_offset=bank.control_offset, carry=bank.control_carry, call_key=bank.call_key)
    write_json(out / 'selection.json', dict(bank_digest=bank.digest, control=meta['control']))
    frames = []
    for direction in ('a-to-b', 'b-to-a'):
        write_audio(out / f'{direction}.wav', kestrel_frames(bank, frames))
    write_json(out / 'frames.json', frames)
    meta['input_hashes'] = {'frames.json': sha256(out / 'frames.json')}
    meta['inputs'] = {'frames.json': json.loads((out / 'frames.json').read_text())}
    export_answer(out, arrays, meta, [(f'{d}.wav', d) for d in ('a-to-b', 'b-to-a')])


def xara(producer, out, name):
    import numpy as np
    kit = load_kit(producer)
    (kit.validate_probe if producer == 'xara' else kit.validate)()
    if producer == 'xara' and name != 'builtin':
        validate_kestrel_imports()
        bank = selected_bank(name)
        literal = out / 'literal'
        literal.mkdir()
        for bw, rows in bank.records.items():
            for slot, row in enumerate(rows):
                if row is None:
                    continue
                for field, value, dtype in zip(('channel', 'turbo', 'other'), row, ('<u4','<u4','<u2')):
                    np.asarray(value, dtype).tofile(literal / f'{bw}-{slot}-{field}.u{32 if field != "other" else 16}le')
        np.asarray(bank.whitener, 'u1').tofile(literal / 'white.u8')
        selected = bank_arrays(bank)
        for family in ('psk','ofdm'):
            selected[family + '_phasors'].astype('<c16').tofile(literal / f'{family}.c128le')
        write_json(out / 'literal-origin.json', dict(generator='Kestrel xara-keygen-v1', name=name,
                                                    source=kestrel_provenance(), bank_digest=bank.digest))
    run_command([str(kit.PROBE), 'receipt', name, str(out)], check=True, timeout=600)
    (kit.validate_probe if producer == 'xara' else kit.validate)()
    write_json(out / 'frames.json', json.loads((out / 'frames.json').read_text()))
    arrays = {n: np.asarray(v, dtype='<i8') for n, v in
              json.loads((out / 'selected-discrete.json').read_text()).items()}
    for family in ('psk', 'ofdm'):
        shape = tuple(map(int, (out / f'{family}.shape').read_text().split()))
        arrays[family + '_phasors'] = np.fromfile(out / f'{family}.c128le', '<c16').reshape(shape)
    pcm = np.fromfile(out / 'audio.f64le', '<f8')
    for direction in ('a-to-b', 'b-to-a'):
        write_audio(out / f'{direction}.wav', [pcm])
    meta = metadata(producer, name, arrays, kit.selection(), kit.PROBE, sys.argv)
    meta['selected_exports'] = {n: sha256(out / n) for n in
                               ('selected-discrete.json', 'psk.shape', 'psk.c128le',
                                'ofdm.shape', 'ofdm.c128le')}
    if (out / 'literal-origin.json').exists():
        meta['literal_origin'] = json.loads((out / 'literal-origin.json').read_text())
        meta['selected_exports']['literal-origin.json'] = sha256(out / 'literal-origin.json')
    offset = out / 'control-offset.txt'
    meta['control'] = dict(seed_offset=int(offset.read_text()) if offset.exists() else 0)
    meta['audio_transforms'] = {f'{d}.wav': [dict(parent_path='audio.f64le',
        parent_sha256=sha256(out/'audio.f64le'), operation='float64le to PCM16 mono',
        input_rate=48000, output_rate=48000)] for d in ('a-to-b','b-to-a')}
    meta['directional_audio'] = 'same frame schedule rendered once and duplicated into directional files; no receive provenance'
    meta['input_hashes'] = {'frames.json': sha256(out / 'frames.json')}
    meta['inputs'] = {'frames.json': json.loads((out / 'frames.json').read_text())}
    export_answer(out, arrays, meta, [(f'{d}.wav', d) for d in ('a-to-b', 'b-to-a')])


def lessons(out, name):
    import numpy as np
    from scipy.signal import resample_poly
    kit = load_kit('vara-by-ear')
    kit.prepared()
    sys.path.insert(0, str(kit.SOURCE))
    import vara_turbo_decode as peer
    import make_lessons as lesson
    spec = importlib.util.spec_from_file_location('lesson_export', kit.HERE / 'adapter.py')
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    table_state = peer.Rnd().seeded(43 if name == 'builtin' else 44).state
    white_state = peer.Rnd().seeded(292).state
    arrays = adapter.arrays(peer, table_state, white_state, list(LADDER))
    selected_exports = snapshot_selection(out, arrays)
    # All selected arrays come from this producer; the limited schedule is explicit.
    white, phasors = arrays['whitener'], arrays['ofdm_phasors']
    phrases = [b'hfinterop generated lesson', b'plain operator text', b'0123456789 abcdefghij']
    write_json(out / 'phrases.json', [p.decode('ascii') for p in phrases])
    audio, emitted, unsupported = [np.zeros(48000)], [], []
    all_levels = {bw: peer.build_levels(LADDER[bw], table_state, bw) for bw in LADDER}
    for index, (bw, number) in enumerate(schedule()):
        level = all_levels[bw][number]
        if level.kind == 'psk' or (level.kind == 'ofdm' and level.qam):
            unsupported.append((bw, number))
            continue
        payload = (f'{index:04d} '.encode() + phrases[index % len(phrases)])[:level.frame_bytes-5]
        frame = lesson.data_frame(level, payload, False, index)
        pcm = (lesson.fsk_audio(level, frame, white) if level.kind == 'fsk' else
               lesson.ofdm_audio(level, frame, white, phasors))
        audio += [0.5 * pcm, np.zeros(48000)]
        emitted.append((bw, number))
    original = np.concatenate(audio)
    original.astype('<f8').tofile(out / 'audio.f64le')
    pcm = resample_poly(original, 1, 6)
    for direction in ('a-to-b', 'b-to-a'):
        write_audio(out / f'{direction}.wav', [pcm], 8000)
    meta = metadata('vara-by-ear', name, arrays, kit.prepared(), sys.executable, sys.argv)
    meta['selected_exports'] = selected_exports
    meta.update(generator=dict(algorithm='vb6-rnd', version=1, table_state=table_state,
                               white_state=white_state), schedule=emitted,
                input_hashes={'phrases.json':sha256(out / 'phrases.json')},
                inputs={'phrases.json':json.loads((out / 'phrases.json').read_text())},
                unsupported=dict(audio_levels=sorted(set(unsupported)), reason='native lesson producer has no PSK or QAM modulator'))
    meta['audio_transforms'] = {f'{d}.wav': [dict(parent_path='audio.f64le',
        parent_sha256=sha256(out/'audio.f64le'), operation='resample_poly 1/6 then PCM16 mono',
        input_rate=48000, output_rate=8000)] for d in ('a-to-b','b-to-a')}
    export_answer(out, arrays, meta, [(f'{d}.wav', d) for d in ('a-to-b', 'b-to-a')])


def produce(producer, name, out, timeout=600, frames_per_level=1):
    out = Path(out).resolve()
    environment = dict(source_environment(), HFINTEROP_FRAMES_PER_LEVEL=str(frames_per_level))
    python = load_kit('vara-by-ear').prepared()['python'] if producer == 'vara-by-ear' else sys.executable
    if producer == 'speedbird':
        kit = load_kit(producer)
        kit.validate()
        python = kit.PYTHON
        environment['NUMBA_CACHE_DIR'] = str(kit.CACHE / 'numba')
    result = run_process([python, '-B', INTEROP / 'receipt_producers.py', producer, name, out],
                         out, timeout=timeout, env=environment)
    write_json(out / 'generation.json', result)
    if result['returncode'] != 0 or result['error'] or result.get('live_processes'):
        raise RuntimeError(f'{producer} generation failed: {result}; see {out / "worker.log"}')
    (out / 'worker.log').rename(out / 'generation.log')


def main():
    producer, name, directory = sys.argv[1:]
    if producer == 'kestrel':
        kestrel(Path(directory), name)
    elif producer in ('xara', 'xara-streisand', 'xaranext', 'opennms'):
        if producer == 'opennms' and name != 'builtin': raise ValueError('table selection is outside this receipt fixture')
        xara(producer, Path(directory), name)
    elif producer == 'vara-by-ear':
        lessons(Path(directory), name)
    elif producer == 'speedbird':
        if name != 'builtin': raise ValueError('table selection is outside this receipt fixture')
        from receipt_native import speedbird
        speedbird(Path(directory))
    else:
        raise RuntimeError(f'{producer}: producer adapter unavailable')


if __name__ == '__main__':
    main()
