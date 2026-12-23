# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Reviewed M0LTE readers, source variants, and independent case declaration."""
import hashlib
import json
import re
from pathlib import Path
from throughput_workload import HIGH

BASE = 'src/M0LTE.Ardop/'
ENGINE = BASE+'Arq/ArdopArqEngine.cs'
GEAR = BASE+'Arq/ArdopGearshift.cs'
LADDER = BASE+'Arq/ArdopDataLadder.cs'
HOST = BASE+'Host/ArdopHostTnc.cs'
REFERENCE_BYTES = 65535
REFERENCE = re.compile(rb'\b(?:_outbound|_dataInProcessLength|OutboundCount|RemoveDataFromQueue|ClearDataToSend|PurgeBuffer|ClearBuffers)\b')
ENTRIES = ('connect-ack', 'connect-break', 'ack', 'ack-up', 'ack-down', 'nak-up',
           'nak-down', 'idle-resume', 'idle-id', 'turn', 'turn-init', 'turn-manual',
           'retry-timer', 'retry-nak', 'completion', 'break', 'purge', 'abort',
           'peer-disc', 'peer-end', 'disconnect', 'timeout')
ZERO_ENTRIES = ('retry-timer', 'retry-nak', 'completion', 'break', 'purge', 'abort',
                'peer-disc', 'peer-end', 'disconnect', 'timeout')


def pinned_audit():
    return json.loads(Path(__file__).with_name('m0lte_demand_allowlist.json').read_text())


def scan(root):
    refs = []
    for path in sorted(Path(root).rglob('*')):
        if path.is_symlink():
            raise ValueError('symlink in M0LTE source audit')
        if not path.is_file() or path.suffix.lower() != '.cs':
            continue
        for number, line in enumerate(path.read_bytes().splitlines(), 1):
            if REFERENCE.search(line):
                refs.append(dict(file=path.relative_to(root).as_posix(), line=number,
                                 sha256=hashlib.sha256(line).hexdigest()))
    return refs


def source_audit(root):
    root = Path(root)
    review = pinned_audit()
    files = {name: hashlib.sha256((root/name).read_bytes()).hexdigest()
             if (root/name).is_file() else None for name in review['variants']['pinned']['files']}
    refs = scan(root)
    variant = next((name for name, v in review['variants'].items()
                    if files == v['files'] and refs == v['references']), None)
    return dict(schema=review['schema'], complete=variant is not None,
                variant=variant, files=files, references=refs)


def audit_complete(audit):
    review = pinned_audit()
    return any(audit == dict(schema=review['schema'], complete=True, variant=name, **v)
               for name, v in review['variants'].items())


def inventory(root, setting):
    root = Path(root)
    if not audit_complete(source_audit(root)):
        raise ValueError('M0LTE inventory source differs from reviewed sources')
    ladder = re.findall(rf'\bModes{setting}\s*=\s*\[([^]]+)\]', (root/LADDER).read_text())
    if len(ladder) != 1:
        raise ValueError('M0LTE ladder declaration differs')
    bases = [int(v.strip(), 16) for v in ladder[0].split(',')]
    if not bases or len(bases) != len(set(bases)) or any(b & 1 for b in bases):
        raise ValueError('invalid native ladder')
    frame = (root/(BASE+'ArdopFrameInfo.cs')).read_text()
    sizes = {int(a, 16): int(carriers)*int(size) for a, carriers, size in re.findall(
        r'(0x[0-9A-F]+) or 0x[0-9A-F]+ => new ArdopFrameInfo\(type, name, odd, (\d+), ArdopModulation\.\w+, \d+, (\d+),', frame)}
    data = [dict(id=f'0x{ft:02x}', kind='data', native_type=ft, rung=r,
                 setup_frame_bytes=sizes[b]) for r, b in enumerate(bases) for ft in (b, b+1)]
    return data + controls(root)


def controls(root):
    """FrameInfo's controls intersected with actual ARQ Encode* call sites."""
    root = Path(root)
    constants = {name: int(value, 16) for name, value in re.findall(
        r'public const byte (\w+) = (0x[0-9A-Fa-f]+);', (root/(BASE+'ArdopFrameType.cs')).read_text())}
    table = (root/(BASE+'ArdopFrameInfo.cs')).read_text().split('// 200 Hz class data.', 1)[0]
    declared = {constants[name] for name in re.findall(r'ArdopFrameType\.(\w+)', table) if name in constants}
    quality = set(range(constants['DataNakMin'], constants['DataNakMax']+1)) | set(range(constants['DataAckMin'], 256))
    declared |= quality | set(range(constants['ConReqMin'], constants['ConReqMax']+1))
    declared |= set(range(constants['ConAck200'], constants['PingAck']+1))
    engine = (root/ENGINE).read_text()
    codec = (root/(BASE+'ArdopFrameCodec.cs')).read_text()
    methods = set(re.findall(r'ArdopFrameCodec\.(Encode\w+)\(', engine))
    if not methods <= set(re.findall(r'public static byte\[\] (Encode\w+)\(', codec)):
        raise ValueError('M0LTE ARQ encoder dispatch differs')
    emitted = {constants[name] for name in re.findall(r'EncodeControl\(ArdopFrameType\.(\w+)', engine)}
    for method, names in (('EncodeIdFrame', ['IdFrame']), ('EncodePing', ['Ping']), ('EncodePingAck', ['PingAck'])):
        if method in methods:
            emitted |= {constants[name] for name in names}
    if {'EncodeDataAck', 'EncodeDataNak'} <= methods:
        emitted |= quality
    if 'EncodeConReq' in methods:
        mapping = (root/(BASE+'Arq/ArdopArqTypes.cs')).read_text().split('ConReqFrameType(', 1)[1].split('};', 1)[0]
        emitted |= {constants[name] for name in re.findall(r'=> ArdopFrameType\.(\w+)', mapping)}
    if 'EncodeConAck' in methods:
        negotiation = engine.split('private static int Negotiate(', 1)[1].split('private static int ConAckBandwidth', 1)[0]
        emitted |= {constants[name] for name in re.findall(r'=> ArdopFrameType\.(ConAck\w+)', negotiation)}
    if declared != emitted:
        raise ValueError('M0LTE frame table and ARQ producer inventory differ')
    return [dict(id=f'0x{ft:02x}', kind='control', native_type=ft) for ft in sorted(declared & emitted)]


def declaration(modes, reference=REFERENCE_BYTES):
    data = [m for m in modes if m['kind'] == 'data']
    n = len(data)//2
    by = {(m['rung'], m['native_type'] & 1): m for m in data}
    if len(by) != len(data) or set(by) != {(r, p) for r in range(n) for p in (0, 1)}:
        raise ValueError('M0LTE matrix requires both parities of every rung')
    cases, unreachable = [], []
    for m in data:
        r, p = m['rung'], m['native_type'] & 1
        for entry in ENTRIES:
            prior = r + (1 if entry.endswith('-down') else -1 if entry.endswith('-up') else 0)
            retained = entry.startswith(('ack', 'nak')) or entry in ZERO_ENTRIES
            before = by.get((prior, p ^ int(entry.startswith('ack')))) if retained else None
            for window in (('final',) if entry == 'completion' else ('HIGH', 'reference', 'partial')):
                reason = cite = None
                if entry == 'ack-down':
                    reason, cite = 'NAK threshold cannot survive until ACK: RecordNak shifts and resets it immediately', GEAR+':88-110,153-177,200-205; '+ENGINE+':1143-1155'
                elif entry.startswith('connect-') and (r != n//2 or p):
                    reason, cite = 'connection initializes FastStart midpoint and even parity', ENGINE+':991-998,1021-1055; '+GEAR+':52-57'
                elif entry == 'turn-init':
                    reason, cite = 'both native handshakes initialize the ladder before IRS can take the link; guard is defensive', ENGINE+':738-750,991-998,1021-1055,812-826,353-365,1555-1573'
                elif prior < 0:
                    reason, cite = 'no predecessor below rung zero for upshift', GEAR+':179-205'
                elif prior >= n:
                    reason, cite = 'no predecessor above top rung for downshift', GEAR+':171-177'
                elif entry == 'ack-up' and window == 'partial':
                    reason, cite = 'retirement leaves one byte; tail brake suppresses upshift', ENGINE+':1103-1109; '+GEAR+':183-188'
                size = before['setup_frame_bytes'] if before else 0
                bound = dict(HIGH=HIGH, reference=reference, partial=size+1, final=size)[window]
                for pattern in (0, 1):
                    case = dict(entry=entry, mode=m['id'], parity=p, from_mode=before['id'] if before else None,
                                window=window, pattern=pattern, bound=bound)
                    if reason:
                        unreachable.append(dict(case=case, reason=reason, source=cite))
                    else:
                        cases.append(case)
    for entry, reason, cite in (
        ('tx-complete-read', 'completion only dequeues TX metadata and arms repeat; SendData is synchronous in RX', ENGINE+':311-322,365,916,1055,1113,1154'),
        ('host-read', 'AcceptHostData only appends; no SendData caller in host dispatch', HOST+':290-310; '+ENGINE+':491-507'),
        ('timer-read', 'Poll repeats the encoded _lastTx; it never calls SendData', ENGINE+':235-245,1257-1350'),
        ('turn-long-control', 'single IRStoISS ACK shortcut precedes all state dispatch', ENGINE+':353-366'),
        ('idle-id-empty', 'ID with empty IDLE queue emits only ID and IDLE; replenished HOST makes queue nonempty', ENGINE+':910-933'),
    ):
        unreachable.append(dict(entry=entry, reason=reason, source=cite))
    return dict(cases=cases, unreachable=unreachable)
