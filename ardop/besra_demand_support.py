# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pure pinned Besra review, inventory and declared entry matrix."""
import ast
import hashlib
import json
import re
from pathlib import Path

from throughput_workload import HIGH
from ardop.sources import pin

PACKAGE = 'packages/hfmodem/hfmodem/besra/'
SESSION = PACKAGE+'arq/session.py'
MODEM = PACKAGE+'arq/modem.py'
FRAME = PACKAGE+'frame/frame.py'
# One review per hfmodem release, bound to its commit; a new release must bring its own review.
REVIEWS = Path(__file__).with_name('besra_demand_reviews.json')
REFERENCE_BYTES = 65535  # largest queue with positive free space under host_buffer_limit=65536
REFERENCE = re.compile(rb'\b(?:_outbound|_in_process|accepted_total|confirmed_total|discarded_total)\b')
ZERO_ENTRIES = ('break', 'purge', 'abort', 'peer-disc', 'peer-end', 'timeout',
                'completion', 'close')
FINAL_ENTRIES = ('completion', 'close')
ENTRIES = ('connect-ack', 'host-send', 'host-id', 'idle-resume', 'ack', 'ack-up',
           'ack-retry-rung', 'ack-hold-retry', 'ack-after-retry', 'ack-after-downshift',
           'nak-down', 'nak-down-worked', 'retry-nak', 'retry-timer', 'turn',
           'turn-manual', 'deposed-turn', 'close-drain', *ZERO_ENTRIES)
# Bytes queued after an unanswered IDLE wait for its DATAACK or the next IDLE slot.
IDLE_HELD = ('idle-ack', 'idle-timer')
FRESH = ('connect-ack', 'host-send', 'host-id', 'idle-resume', *IDLE_HELD, 'turn', 'turn-manual')


def review():
    commit = pin('besra')['commit']
    if commit is None:
        raise ValueError('Besra source not staged; run hfinterop --kit ardop setup besra')
    reviews = json.loads(REVIEWS.read_text())
    for release in reviews['releases'].values():
        if release['commit'] == commit:
            return dict(release, schema=reviews['schema'])
    raise ValueError(f'Besra demand has no review for hfmodem commit {commit}; '
                     f'reviewed releases: {", ".join(reviews["releases"])}')


def pinned_audit():
    selected = review()
    return {key: selected[key] for key in ('schema', 'files', 'references')}


def pinned_lines():
    return review()['lines']


def reviewed_behaviour():
    """Native behaviours a release's review records; each is cited in `declaration`."""
    return set(review().get('behaviour', ()))


def reader_lines():
    lines = pinned_lines()
    return {name: lines[str(line)] for name, line in
            (('tick', 576), ('_send_data', 904), ('_retransmit', 920))}


def scan(root):
    root = Path(root)
    references = []
    for path in sorted((root/PACKAGE).rglob('*')):
        if path.is_symlink():
            raise ValueError('symlink in Besra source audit')
        if path.is_file() and path.suffix == '.py':
            for number, line in enumerate(path.read_bytes().splitlines(), 1):
                if REFERENCE.search(line):
                    references.append(dict(file=path.relative_to(root).as_posix(), line=number,
                                           sha256=hashlib.sha256(line).hexdigest()))
    return references


def source_audit(root):
    expected = pinned_audit()
    files = {name: hashlib.sha256((Path(root)/name).read_bytes()).hexdigest()
             for name in expected['files']}
    references = scan(root)
    return dict(schema=expected['schema'], complete=(files == expected['files'] and
                references == expected['references']), files=files, references=references)


def audit_complete(audit):
    return audit == dict(pinned_audit(), complete=True)


def assignment(tree, name):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return node.value
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            return node.value
    raise ValueError('missing native Besra declaration: '+name)


def inventory(root, setting):
    root = Path(root)
    # Pin dispatch as well as the table: table membership alone is not TX reachability.
    for name, checksum in pinned_audit()['files'].items():
        if hashlib.sha256((root/name).read_bytes()).hexdigest() != checksum:
            raise ValueError('native Besra inventory source differs: '+name)
    tree = ast.parse((root/SESSION).read_text())
    ladder = ast.literal_eval(assignment(tree, '_DATA_LADDER'))[setting]
    bases = [base for base, _ in ladder]
    if not bases or len(bases) != len(set(bases)) or any(base & 1 for base in bases):
        raise ValueError('invalid native ladder')
    frames = ast.parse((root/FRAME).read_text())
    sizes = {}
    for row in assignment(frames, '_DATA').elts:
        ft, _, carriers, _, _, count, _ = row.elts
        sizes[ast.literal_eval(ft)] = ast.literal_eval(carriers)*ast.literal_eval(count)
    modes = [dict(id=f'0x{ft:02x}', kind='data', native_type=ft, rung=rung,
                  setup_frame_bytes=sizes[base])
             for rung, (base, _) in enumerate(ladder) for ft in (base, base+1)]
    declared = {ast.literal_eval(row.elts[1]): ast.literal_eval(row.elts[0])
                for row in assignment(frames, '_CONTROL').elts}
    # Session sends these five controls and every ConReq/ConAck variant;
    # modem.send/_identify_on_close produce IDFrame. No ARQ Busy or Ping emitter.
    names = {'BREAK', 'IDLE', 'DISC', 'END', 'ConRejBW', 'IDFrame'}
    names |= {name for name in declared if name.startswith(('ConReq', 'ConAck'))}
    controls = {declared[name] for name in names} | set(range(32)) | set(range(0xe0, 0x100))
    return modes + [dict(id=f'0x{ft:02x}', kind='control', native_type=ft) for ft in sorted(controls)]


def declaration(modes, reference=REFERENCE_BYTES):
    data = [m for m in modes if m['kind'] == 'data']
    by_rung = {(m['rung'], m['native_type'] & 1): m for m in data}
    n = len(data)//2
    if set(by_rung) != {(r, p) for r in range(n) for p in (0, 1)}:
        raise ValueError('Besra matrix requires both parities of every native rung')
    reviewed = reviewed_behaviour()
    entries = ENTRIES + IDLE_HELD if 'idle-held' in reviewed else ENTRIES
    cases, unreachable = [], []
    for m in data:
        rung, parity = m['rung'], m['native_type'] & 1
        for entry in entries:
            prior = rung + (1 if entry in ('nak-down', 'nak-down-worked', 'ack-after-downshift') else
                            -1 if entry in ('ack-up', 'ack-retry-rung') else 0)
            retained = entry not in FRESH
            ack_entry = entry.startswith('ack') or entry == 'close-drain'
            prior_parity = parity ^ int(ack_entry)
            before = by_rung.get((prior, prior_parity if ack_entry else parity)) if retained else None
            windows = ('final',) if entry in FINAL_ENTRIES else ('HIGH', 'reference', 'partial')
            for window in windows:
                reason = citation = None
                if entry == 'connect-ack' and (rung or parity):
                    reason, citation = 'connection resets to rung zero and even parity', '454-467,743-752,925-931'
                elif prior < 0:
                    reason, citation = 'upshift has no predecessor below rung zero', '947-977'
                elif prior >= n:
                    reason, citation = 'downshift has no predecessor above the top rung', '982-995'
                elif entry == 'ack-hold-retry' and rung == n-1:
                    reason, citation = 'no higher rung exists to retry; top-rung guard runs first', '953-964'
                elif entry == 'ack-hold-retry' and window == 'partial':
                    reason, citation = 'one-byte tail brake runs before failed-rung retry guard', '968-973'
                elif entry in ('ack-up', 'ack-retry-rung') and window == 'partial':
                    reason, citation = 'ACK leaves one byte; tail brake suppresses upshift', '955-969,1012-1027'
                size = before['setup_frame_bytes'] if before else 0
                bound = {'HIGH': HIGH, 'reference': reference, 'partial': size+1, 'final': size}[window]
                case = dict(entry=entry, mode=m['id'], parity=parity,
                            from_mode=before['id'] if before else None, window=window, bound=bound)
                for pattern in (0, 1):
                    item = dict(case, pattern=pattern)
                    if reason:
                        unreachable.append(dict(case=item, reason=reason, source=SESSION+':'+citation))
                    else:
                        cases.append(item)
    for entry, reason, lines in (
        ('ack-down', 'ACK only attempts an upshift; downshift is NAK-only', '756-766,1000-1027'),
        ('nak-up', 'NAK only attempts a downshift', '758-766,982-995'),
        ('connect-break', 'ISS_CONACK accepts only DATAACK', '743-753'),
        ('idle-ack', 'queue_data leaves IDLE and sends inline; no native path holds queued bytes in IDLE', '490-498,591-597,834-845'),
        ('tx-complete-read', 'adapter completion advances its queue/clock; session readers run only in RX/HOST/TIMERS', '573-577,904,920'),
    ):
        if entry not in entries:
            unreachable.append(dict(entry=entry, reason=reason, source=SESSION+':'+lines))
    nak = ('a NAK resends at once only when it shifts the rung; after one that does not, the repeat timer resends'
           if 'nak-shift-only' in reviewed else 'every NAK resends at once at the rung then in force')
    behaviour = [dict(topic='nak', reason=nak, source=SESSION+':758-766')]
    if 'idle-held' in reviewed:
        behaviour.append(dict(topic='idle', reason='queue_data holds bytes queued after an unanswered IDLE; '
                              'its DATAACK or the next IDLE slot sends them',
                              source=SESSION+':493-498,591-597,841-845'))
    lines = pinned_lines()
    for item in unreachable + behaviour:
        path, numbers = item['source'].rsplit(':', 1)
        item['source'] = path + ':' + re.sub(r'\d+', lambda m: str(lines[m[0]]), numbers)
    return dict(cases=cases, unreachable=unreachable, behaviour=behaviour)
