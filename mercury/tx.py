# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native complete-keydown fixtures and explicit scalar TX calibration."""
import ctypes as C
import hashlib
import json
import re
from pathlib import Path
import sys

import numpy as np
from interop_kit import rig, sha256, write_receipt
from mercury.round_demand import native_axes
from single_impl.audio import Convert
from single_impl.sources import fetch
from throughput_admission import burst_measurement

CALIBRATION = dict(policy='native-complete-keydown-rms-012/1', target_rms=.12,
                   active_mask='native int32 sample != 0', gain='one scalar before native playback',
                   bus_check='complete 48 kHz capture; active sample != 0; tolerance 0.10 dB')
SETTING_LEVEL,SETTING_DEEP_FLOOR,SETTING_CONTROL=1,2,3


def stage_tx(source, replace_once):
    path=source/'modem/modem.c'
    replace_once(path, 'static void key_and_play(generic_modem_t *g_modem, int32_t *tx_buffer, size_t total_samples,\n                         float peak_fs)\n{',
        'static int hfi_tx_prepare(int32_t *, size_t);\n'
        'static void hfi_tx_mark(int,int,int,int,int);\n'
        'static void key_and_play(generic_modem_t *g_modem, int32_t *tx_buffer, size_t total_samples,\n                         float peak_fs)\n{\n'
        '    if (hfi_tx_prepare(tx_buffer, total_samples)) return;')
    replace_once(path, '    ptt_on();\n    arq_modem_ptt_on(MERCURY_MODE_MFSK, 0);',
        '    hfi_tx_mark(mfsk_pattern_geometry(),-1,1,0,pattern_kind);\n'
        '    if (hfi_tx_prepare(tx_buffer, total)) { free(tx_buffer); return 0; }\n'
        '    ptt_on();\n    arq_modem_ptt_on(MERCURY_MODE_MFSK, 0);')
    replace_once(path,'    key_and_play(g_modem, tx_buffer, total_samples, peak_fs);',
        '    hfi_tx_mark(mode,-1,frames_per_burst,0,-1);\n'
        '    key_and_play(g_modem, tx_buffer, total_samples, peak_fs);')
    replace_once(path,'    key_and_play(g_modem, tx_buffer, total, peak_fs);',
        '    int hfi_prefix=kd->n>1 && kd->f[0].mode!=kd->f[1].mode;\n'
        '    for(int hfi_i=1+hfi_prefix;hfi_i<kd->n;hfi_i++)\n'
        '        if(kd->f[hfi_i].mode!=kd->f[hfi_prefix].mode) abort();\n'
        '    hfi_tx_mark(kd->f[hfi_prefix].mode,hfi_prefix?kd->f[0].mode:-1,kd->n-hfi_prefix,kd->nav,-1);\n'
        '    key_and_play(g_modem, tx_buffer, total, peak_fs);')
    with path.open('a') as f:
        f.write('\n#include "mercury_cli.h"\nextern int freedv_modes[];\n')
        f.write(Path(__file__).with_name('tx_level.c').read_text())
    with (source/'datalink_arq/carousel.c').open('a') as f:
        f.write('''
int hfi_tx_setting(int bw, int index, int *mode, int *frames) {
    int top=car_max_level_for_bw(bw);
    if(index<0 || index>top+3) return 0;
    if(index>top+1) { *mode=index==top+2?ARQ_CONTROL_MODE:ARQ_CONTROL_MODE_FAST; *frames=1; return 3; }
    car_t c; car_io_t io={0}; car_init(&c,&io,0,0);
    car_set_bandwidth(&c,bw,index>top?MERCURY_MODE_MFSK_N32:car_bw_level_mode(bw,0));
    int lv=index>top?0:index;
    *mode=lmode(&c,lv); *frames=keydown_cap(&c,lv); return index>top?2:1;
}
''')


def configure(lib):
    lib.hfi_tx_fixture.argtypes=[C.c_int]*6+[C.c_uint]
    lib.hfi_tx_capture.argtypes=[C.c_void_p,C.c_size_t]
    lib.hfi_tx_capture.restype=C.c_size_t
    lib.hfi_tx_gain.restype=C.c_double
    lib.hfi_tx_count.restype=C.c_uint64
    lib.hfi_tx_modes.argtypes=[C.c_int]+[C.POINTER(C.c_int)]*3


def mode_inventory(lib):
    rows=[]
    for index in range(128):
        mode,payload,samples=C.c_int(),C.c_int(),C.c_int()
        rc=lib.hfi_tx_modes(index,C.byref(mode),C.byref(payload),C.byref(samples))
        if not rc:return rows
        if rc<0:continue
        if min(payload.value,samples.value)<=0:raise ValueError('invalid native mode dimensions')
        rows.append(dict(mode=mode.value,payload=payload.value,samples=samples.value,
                         rate_ceiling_bps=payload.value*8*8000/samples.value))
    raise ValueError('unterminated native mode inventory')


def capture(lib, shape, seed):
    rc=lib.hfi_tx_fixture(shape['mode'],shape['prefix'],shape['frames'],shape['nav'],shape['pattern'],shape['geometry'],seed)
    if rc:raise RuntimeError(f'native TX fixture failed: {shape}: {rc}')
    n=lib.hfi_tx_capture(None,0)
    if not 0<n<=8000*600:raise ValueError('unbounded native TX capture')
    raw=np.empty(n,dtype=np.int32)
    lib.hfi_tx_capture(raw.ctypes.data,n)
    # This is exactly audio_host.c's int32 -> int16 path and the pinned bus
    # conversion. Explicit zero padding retains the entire converter tail.
    bus=Convert().up(np.pad((raw>>16).astype('<i2').astype(float)/32768,(0,64)))
    return raw,bus


def native_controls():
    """ARQ_CONTROL_MODE and ARQ_CONTROL_MODE_FAST, resolved through the pinned mode definitions."""
    source=fetch('mercury',offline=True)
    defines={}
    for header in ('modem/freedv/freedv_api.h','modem/modem_mfsk.h','modem/modem_psk.h','datalink_arq/arq_protocol.h'):
        defines|=dict(re.findall(r'^#define\s+(\w+)\s+(\w+)',(source/header).read_text(),re.M))
    def value(name):
        v=defines[name]
        return int(v) if v.isdigit() else value(v)
    return [value('ARQ_CONTROL_MODE'),value('ARQ_CONTROL_MODE_FAST')]


def shapes(modes, lib, bandwidth, nlevels, control_modes):
    """Conservative HF inventory, including all native registered HF modes.

    Every level the session can select at the bandwidth, the deep floor and
    both control modes, as single bursts, maximum carousel trains, both
    control prefixes, deep-floor geometry, NAV and both pattern kinds.
    Wider-than-setting modes are facts; no waveform is excluded to force a
    bandwidth class.
    """
    result=[]
    bymode={m['mode']:m for m in modes}
    lib.hfi_tx_setting.argtypes=[C.c_int,C.c_int]+[C.POINTER(C.c_int)]*2
    lib.car_bw_level_mode.argtypes=[C.c_int]*2
    lib.car_max_level_for_bw.argtypes=[C.c_int]
    ladder={};controls=[];floors=set();levels=[];deep=[]
    for index in range(64):
        mode,frames=C.c_int(),C.c_int()
        kind=lib.hfi_tx_setting(bandwidth,index,C.byref(mode),C.byref(frames))
        if not kind:break
        if mode.value not in bymode:raise ValueError('native ladder has an unregistered mode')
        if kind==SETTING_CONTROL:controls.append(mode.value);continue
        ladder[mode.value]=max(ladder.get(mode.value,0),frames.value)
        if kind==SETTING_LEVEL:levels.append(mode.value)
        if kind==SETTING_DEEP_FLOOR:deep.append(mode.value)
        if kind==SETTING_DEEP_FLOOR or index==0:floors.add(mode.value)
    else:raise ValueError('unterminated native setting inventory')
    # The carousel's own ladder accessors, apart from the inventory hook.
    selectable=[lib.car_bw_level_mode(bandwidth,lv) for lv in range(lib.car_max_level_for_bw(bandwidth)+1)]
    # BW500's level 7 repeats QAM16N2 to fill the ladder; its sessions never send it.
    expected=nlevels-(bandwidth==500)
    if levels!=selectable or len(levels)!=expected:
        raise ValueError(f'native TX inventory differs from the {bandwidth} Hz ladder: {levels} != {selectable}, {expected} levels')
    if len(deep)!=1 or controls!=control_modes:
        raise ValueError(f'native TX inventory lacks the deep floor or controls at {bandwidth} Hz: {deep}, {controls}')
    for mode in sorted(set(ladder)|set(controls)):
        result.append(dict(mode=mode,prefix=-1,frames=1,nav=0,pattern=-1,geometry=-1))
    for mode,frames in sorted(ladder.items()):
        for prefix in [-1,*sorted(set(controls)|floors)]:
            for nav in (0,1):
                for geometry in sorted(floors) if nav else [-1]:
                    shape=dict(mode=mode,prefix=prefix,frames=frames+(prefix==-1 and mode in floors),nav=nav,pattern=-1,geometry=geometry)
                    if shape not in result:result.append(shape)
    # The public floor selectors are queried from the native ladders.
    for mode in sorted(floors):
        for pattern in (0,1):
            result.append(dict(mode=mode,prefix=-1,frames=1,nav=0,pattern=pattern,geometry=mode))
    for row in result:
        row['payload_bytes']=0 if row['pattern']>=0 else (bymode[row['mode']]['payload']*row['frames']+
            (bymode[row['prefix']]['payload'] if row['prefix']>=0 else 0))
        row['rate_ceiling_bps']=max(bymode[row['mode']]['rate_ceiling_bps'],
            bymode[row['prefix']]['rate_ceiling_bps'] if row['prefix']>=0 else 1)
    return result


def probe(artifact, reference, directory):
    out=Path(directory);out.mkdir(parents=True,exist_ok=False)
    lib=C.CDLL(str(artifact));configure(lib)
    lib.hfi_runtime_start(C.c_uint64(1700000000000))
    ref=C.CDLL(str(reference));configure(ref)
    modes=mode_inventory(lib)
    # Inventory enumeration also opens the codec pool. Each CDLL owns its own
    # pool; the ordinary reference has no modem/runtime startup to open it.
    reference_modes=mode_inventory(ref)
    if reference_modes!=modes:
        raise ValueError('native TX mode inventories differ')
    nlevels,controls=native_axes()['levels'],native_controls()
    inventory=[]
    for bw in (500,2300,2750):
        for shape in shapes(modes,lib,bw,nlevels,controls):
            if shape not in inventory:inventory.append(shape)
    rows=[]
    for index,shape in enumerate(inventory):
        for seed in range(4):
            lib.hfi_level_enable(0);ref.hfi_level_enable(0)
            original,_=capture(ref,shape,seed)
            candidate,_=capture(lib,shape,seed)
            if not np.array_equal(original,candidate):
                raise ValueError(f'native renderer PCM differs: {shape}, seed={seed}')
            raw_hash=hashlib.sha256(candidate.tobytes()).hexdigest()
            lib.hfi_level_enable(1)
            raw,bus=capture(lib,shape,seed)
            ref.hfi_level_enable(1)
            reference_raw,_=capture(ref,shape,seed)
            if not np.array_equal(raw,reference_raw):raise ValueError('calibrated native renderer differs')
            path=out/f'{index:04d}-{seed}.f64le';bus.astype('<f8').tofile(path)
            measured=burst_measurement(bus)
            rows.append(measured|dict(mode=f'shape-{index}',fixture_seed=seed,
                payload_bytes=shape['payload_bytes'],shape=shape,gain=lib.hfi_tx_gain(),
                native_renderer_sha256=raw_hash,native_renderer_equal=True,
                capture=dict(path=str(path.resolve()),sha256=sha256(path),bytes=path.stat().st_size)))
            print(f'TX fixture {index+1}/{len(inventory)} seed={seed}',flush=True)
    result=dict(schema='hfinterop.mercury-tx-fixtures/1',rig=rig('mercury'),artifact_sha256=sha256(artifact),
                reference_sha256=sha256(reference),
                calibration=CALIBRATION,native_modes=modes,
                settings={str(bw):[inventory.index(s) for s in shapes(modes,lib,bw,nlevels,controls)] for bw in (500,2300,2750)},
                modes=[dict(id=f'shape-{i}',kind='data',maximum_payload=s['payload_bytes'],
                            rate_ceiling_bps=s['rate_ceiling_bps'],shape=s) for i,s in enumerate(inventory)],bursts=rows)
    write_receipt(out/'tx.json',result)
    return result


if __name__=='__main__':
    if len(sys.argv)!=4:raise SystemExit('usage: python -m mercury.tx ARTIFACT REFERENCE OUTPUT')
    probe(*sys.argv[1:])
