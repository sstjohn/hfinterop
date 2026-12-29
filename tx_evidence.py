# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded TX evidence: fixtures rendered and measured a batch at a time, only the captures a
receiver reads kept, and every measurement made again at admission."""
import contextlib
import json
from pathlib import Path
import shutil
import tempfile
from interop_kit import sha256
import portable

BATCH=64
# The measurement journal, RX journals and the plan regenerated at admission.
MARGIN=1024**3
JOURNAL='measured.jsonl'


def working(sizes,batch=BATCH):
    """Bytes on disk for the largest batch, given each fixture's."""
    return max((sum(sizes[i:i+batch]) for i in range(0,len(sizes),batch)),default=0)


def room(path,need,what):
    if need>shutil.disk_usage(path).free:raise ValueError(f'{what} needs {need} free bytes')


def rendered(rows,render,measure,kit,batch=BATCH):
    """Each batch rendered, then each of its fixtures measured; `measure` drops what is not kept."""
    for first in range(0,len(rows),batch):
        end=min(first+batch,len(rows));render(first,end)
        for row in rows[first:end]:yield row,measure(row)
        print(f'{kit} TX fixtures {end}/{len(rows)}',flush=True)


def journal(out,measured):
    records=[]
    with (out/JOURNAL).open('x') as f:
        for _,record in measured:f.write(json.dumps(record)+'\n');f.flush();records.append(record)
    return records


def capture(path,**facts):return dict(path=str(path.resolve()),sha256=sha256(path),**facts)


def rederive(out,kit,ids,need,plan,measured,kept=(),finish=None):
    """The journal, equal to a fresh plan, render and measurement of every fixture in a bounded temp dir.

    `kept` are the suffixes of each captured fixture's retained files, its capture first; `finish`
    checks whatever else the kept files feed before the temp dir goes."""
    if not (out/JOURNAL).exists():raise ValueError(f'{kit} TX evidence has no measurement journal; run tx again')
    records=[json.loads(line) for line in (out/JOURNAL).read_text().splitlines()]
    if [r['id'] for r in records]!=ids:raise ValueError(f'incomplete {kit} TX measurements')
    prefix=f'.{kit.lower()}-tx-'
    # A killed check leaves its work beside the evidence; it is never evidence.
    for stale in out.parent.glob(prefix+'*'):shutil.rmtree(stale)
    dest=Path(tempfile.mkdtemp(prefix=prefix,dir=out.parent))
    try:
        room(dest,need,f'{kit} TX check')
        fresh=dest/'plan';plan(fresh)
        for path in sorted(fresh.iterdir()):
            if not (out/path.name).is_file() or path.read_bytes()!=(out/path.name).read_bytes():
                raise ValueError(f'{kit} TX plan differs: '+path.name)
        shutil.rmtree(fresh)
        for (_,new),record in zip(measured(dest),records,strict=True):
            name=record['id']
            if json.loads(json.dumps({k:v for k,v in new.items() if k!='capture'}))!={k:v for k,v in record.items() if k!='capture'}:
                raise ValueError(f'{kit} TX measurement differs from its native render')
            if ('capture' in new)!=('capture' in record):raise ValueError(f'{kit} kept capture inventory differs')
            if 'capture' not in new:continue
            path=out/(name+kept[0])
            if record['capture']!=new['capture']|dict(path=str(path.resolve())) or sha256(path)!=record['capture']['sha256']:
                raise ValueError(f'{kit} kept capture differs')
            for suffix in kept[1:]:
                if sha256(out/(name+suffix))!=sha256(dest/(name+suffix)):raise ValueError(f'{kit} kept RX differs')
            for suffix in kept:(dest/(name+suffix)).unlink()
        if finish:finish(dest)
    finally:shutil.rmtree(dest)
    return records


@contextlib.contextmanager
def admission(out,kit):
    """One admission at a time, since the TX check clears killed checks' work beside the evidence."""
    with (out/'.run.lock').open('a') as lock:
        try:portable.try_lock(lock)
        except BlockingIOError:raise ValueError(f'{kit} evidence already has an active admission') from None
        yield
