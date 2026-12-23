# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned native ladders and controls; mode metadata never measures demand."""
import re
from pathlib import Path

from ardop.contracts import BANDWIDTHS, KITS

FILES = dict(ardopcf='src/common/ARQ.c', ardopb='core/link/datamodes.c',
             m0lte='src/M0LTE.Ardop/Arq/ArdopDataLadder.cs',
             besra='packages/hfmodem/hfmodem/besra/arq/session.py')


def inventory(kit, setting, root):
    if kit not in KITS or setting not in BANDWIDTHS:
        raise ValueError('unknown ARDOP kit or bandwidth')
    if kit == 'm0lte':
        from ardop.m0lte_demand_support import inventory as m0lte_inventory
        return m0lte_inventory(root, setting)
    if kit == 'besra':
        from ardop.besra_demand_support import inventory as besra_inventory
        return besra_inventory(root, setting)
    source = (Path(root)/FILES[kit]).read_text()
    name = dict(ardopcf=f'DataModes{setting}', ardopb=f'modes_{setting}',
                m0lte=f'Modes{setting}')[kit]
    pattern = rf'\b{name}\s*(?:\[\])?\s*=\s*[{{\[]([^}}\]]+)[}}\]];'
    matches = re.findall(pattern, source)
    if len(matches) != 1:
        raise ValueError('native ladder declaration differs')
    ladder = [int(v.strip(), 0) for v in matches[0].split(',') if v.strip()]
    if not ladder or len(ladder) != len(set(ladder)) or any(v & 1 for v in ladder):
        raise ValueError('invalid native ladder')
    modes = [dict(id=f'0x{ft:02x}', kind='data', native_type=ft, rung=rung)
             for rung, base in enumerate(ladder) for ft in (base, base+1)]
    if kit == 'ardopcf':
        sizes_source = (Path(root)/'src/common/ARDOPC.c').read_text()
        matches = re.findall(r'\bFrameSize\[256\]\s*=\s*\{([^}]+)\}', sizes_source)
        if len(matches) != 1:
            raise ValueError('native FrameSize declaration differs')
        values = re.sub(r'//[^\n]*', '', matches[0])
        sizes = [int(v.strip(), 0) for v in values.split(',') if v.strip()]
        if len(sizes) != 256:
            raise ValueError('native FrameSize declaration differs')
        for mode in modes:
            # Only fixture preconditions use these sizes; demand comes from reads.
            mode['setup_frame_bytes'] = sizes[mode['native_type']]
            if mode['setup_frame_bytes'] <= 0:
                raise ValueError('native data setup size is empty')
        modes += ardopcf_controls(root)
    return modes


def ardopcf_controls(root):
    """All control types accepted by FrameInfo and the pinned TX encoders.

    Controls use 200-Hz signaling at every ARQ setting. Connection requests
    advertise all eight MAX/FORCED choices; ACK/NAK include all quality codes.
    These are encoder capabilities, independent of the selected data ladder.
    """
    import hashlib
    from ardop.demand_audit import pinned_audit
    root = Path(root)
    sources = {}
    for name in ('ARDOPC.c', 'ARDOPC.h', 'ARQ.c', 'txframe.c'):
        path = 'src/common/'+name
        raw = (root/path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != pinned_audit()['files'][path]:
            raise ValueError('native control inventory source differs: '+path)
        sources[name] = raw.decode()
    constants = {name: int(value, 16) for name, value in re.findall(
        r'^#define\s+(\w+)\s+(0x[0-9A-Fa-f]+)\b', sources['ARDOPC.h'], re.M)}
    frame_info = sources['ARDOPC.c'].split('BOOL FrameInfo(', 1)[1].split('// 1 Carrier Data modes', 1)[0]
    declared = {constants[name] for name in re.findall(r'case\s+(\w+)\s*:', frame_info)}
    quality = set(range(constants['DataNAKmin'], constants['DataNAKmax']+1)) | set(
        range(constants['DataACKmin'], constants['DataACKmax']+1))
    declared |= quality
    # Literal short controls dispatched by TXFRAME; parameterized encoders
    # below supply the remaining FrameInfo control families.
    encoded = {constants[name] for name in re.findall(
        r'Encode4FSKControl\((\w+),', sources['txframe.c'])}
    request_encoder = sources['ARDOPC.c'].split('int EncodeARQConRequest(', 1)[1].split('int EncodePing(', 1)[0]
    encoded |= {constants[name] for name in re.findall(r'bytReturn\[0\]\s*=\s*(\w+);', request_encoder)}
    encoded |= {constants[name] for name in ('IDFRAME', 'PING', 'PINGACK')}
    encoded |= set(range(constants['ConAckmin'], constants['ConAckmax']+1)) | quality
    if declared != encoded:
        raise ValueError('FrameInfo and native control encoder inventory differ')
    return [dict(id=f'0x{ft:02x}', kind='control', native_type=ft) for ft in sorted(encoded)]


def control_inventory(descriptor):
    """Extract optional descriptor declarations; these are not source evidence."""
    controls = []
    for mode in descriptor.get('modes', []):
        if mode['kind'] != 'control':
            continue
        ft = mode.get('native_type', int(mode['id'], 16))
        if type(ft) is not int or not 0 <= ft <= 255 or mode['id'] != f'0x{ft:02x}':
            raise ValueError('invalid descriptor control frame')
        controls.append(dict(id=mode['id'], kind='control', native_type=ft))
    return controls
