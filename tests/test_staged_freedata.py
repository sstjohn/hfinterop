# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Red-first timing contracts; native execution is a separate mandatory gate."""
from pathlib import Path
import importlib


def test_freedata_sample_runtime_exists():
    assert (Path(__file__).resolve().parents[1]/'freedata/sample_runtime.py').is_file(), 'FreeDATA sample runtime missing'


def test_freedata_native_owner_exists():
    assert (Path(__file__).resolve().parents[1]/'freedata/sample_owner.py').is_file(), 'FreeDATA native object owner missing'


def runtime(): return importlib.import_module('freedata.sample_runtime').Runtime(934)


def test_wait_backoff_event_timer_and_join_use_samples():
    r=runtime();out=[];event=r.threading.Event()
    def child():
        out.append(('start',r.sample))
        out.append(('timeout',r.threading.Event().wait(.01),r.sample))
        out.append(('event',event.wait(1),r.sample))
    t=r.threading.Thread(target=child);t.start()
    timer=r.threading.Timer(.02,event.set);timer.start()
    def joined(): t.join();out.append(('join',r.sample))
    r.threading.Thread(target=joined).start()
    try:
        r.run_ready(0);assert out==[('start',0)]
        for _ in range(10):r.run_ready(0)
        assert r.next_sample()==480 and out==[('start',0)]
        r.run_ready(479);assert len(out)==1
        r.run_ready(480);assert out[-1]==('timeout',False,480)
        r.run_ready(960);assert out[-2:]==[('event',True,960),('join',960)]
    finally:r.close()


def test_queue_condition_lock_and_creation_order():
    r=runtime();q=r.queue.Queue(1);out=[];cond=r.threading.Condition();ready=[]
    def consume(i):
        out.append((i,q.get(),r.sample))
        with cond:
            ready.append(i);cond.wait_for(lambda:len(ready)==2,.1)
        out.append(('done',i,r.sample))
    for i in range(2):r.threading.Thread(target=consume,args=(i,)).start()
    try:
        r.run_ready(0);q.put(11);r.run_ready(480);q.put(22);r.run_ready(960)
        with cond:cond.notify_all()
        r.run_ready(960)
        assert out==[(0,11,480),(1,22,960),('done',1,960),('done',0,960)]
    finally:r.close()


def test_event_set_clear_latches_existing_waiter_and_seed_repeats():
    r=runtime();event=r.threading.Event();out=[]
    r.threading.Thread(target=lambda:out.append(event.wait(2))).start()
    try:
        r.run_ready(0);event.set();event.clear();r.run_ready(0)
        assert out==[True]
        other=runtime()
        try:assert [r.random.randrange(256) for _ in range(40)]==[other.random.randrange(256) for _ in range(40)]
        finally:other.close()
    finally:r.close()


def test_worker_exceptions_fail_closed():
    import pytest
    r=runtime()
    def fail():raise ValueError('native test fault')
    r.threading.Thread(target=fail).start()
    try:
        with pytest.raises(RuntimeError,match='native continuation failed'):r.run_ready(0)
    finally:r.close()
