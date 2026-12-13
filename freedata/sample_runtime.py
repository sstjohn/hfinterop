# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Serialized native Python continuations, driven exclusively by integer samples.

Real threads supply stacks, never scheduling decisions. Only the selected thread
runs; it returns ownership at a sample-clock wait or exit. Wall time is used only
by the owner's failure watchdog. Imports are substituted in FreeDATA modules
alone, leaving IPC, the supervisor and third-party libraries on their own clock.
"""
import builtins
from collections import deque
import datetime
import importlib.abc
import importlib.machinery
import math
import queue
import random
import sys
import threading
import time
from types import SimpleNamespace

RATE = 48000
EPOCH = 1700000000


class Cancelled(BaseException):
    pass


class Runtime:
    def __init__(self, seed, *, watchdog=30, max_threads=128):
        self.sample = 0
        self.seed = seed
        self.random = random.Random(seed)
        self.watchdog = watchdog
        self.max_threads = max_threads
        self.cv = threading.Condition()
        self.threads = []
        self.current = None
        self.local = threading.local()
        self.stopped = False
        self.error = None
        self.dispatches = 0
        self.modules = set()
        rt = self

        class Thread:
            def __init__(self, group=None, target=None, name=None, args=(), kwargs=None, daemon=None):
                if group is not None: raise ValueError('thread groups unsupported')
                self.target, self.args, self.kwargs = target, args, kwargs or {}
                self.name, self.daemon = name, daemon
                self.started = self.done = False
                self.predicate = lambda: True
                self.deadline = None
                self.real = None

            def start(self):
                if self.started: raise RuntimeError('thread already started')
                rt.threads[:] = [t for t in rt.threads if not t.done]
                if len(rt.threads) >= rt.max_threads: raise RuntimeError('native thread bound exceeded')
                self.started = True
                rt.threads.append(self)
                self.real = threading.Thread(target=self._run, daemon=True)
                self.real.start()

            def _run(self):
                rt.local.thread = self
                with rt.cv:
                    while rt.current is not self and not rt.stopped: rt.cv.wait()
                try:
                    if rt.stopped: raise Cancelled()
                    if self.target: self.target(*self.args, **self.kwargs)
                except Cancelled:
                    pass
                except BaseException as exc:
                    rt.error = exc
                finally:
                    with rt.cv:
                        self.done = True
                        if rt.current is self: rt.current = None
                        rt.cv.notify_all()

            def is_alive(self): return self.started and not self.done

            def join(self, timeout=None):
                if not self.started or getattr(rt.local, 'thread', None) is self:
                    raise RuntimeError('invalid native join')
                rt.wait(lambda: self.done, timeout)

        class Event:
            def __init__(self): self.flag = False; self.generation = 0
            def is_set(self): return self.flag
            def set(self): self.flag = True; self.generation += 1
            def clear(self): self.flag = False
            def wait(self, timeout=None):
                generation = self.generation
                return rt.wait(lambda: self.flag or self.generation != generation, timeout)

        class Lock:
            def __init__(self, recursive=False): self.owner = None; self.depth = 0; self.recursive = recursive
            def acquire(self, blocking=True, timeout=-1):
                owner = getattr(rt.local, 'thread', rt)
                if self.recursive and self.owner is owner:
                    self.depth += 1; return True
                if not blocking and self.owner is not None: return False
                if not rt.wait(lambda: self.owner is None, None if timeout == -1 else timeout): return False
                self.owner = owner; self.depth = 1; return True
            def release(self):
                if self.owner is None: raise RuntimeError('unlocked native lock')
                self.depth -= 1
                if not self.depth: self.owner = None
            def locked(self): return self.owner is not None
            def __enter__(self): self.acquire(); return self
            def __exit__(self, *args): self.release()

        class Condition:
            def __init__(self, lock=None): self.lock = lock or Lock(True); self.waiters = []
            def __enter__(self): self.lock.acquire(); return self
            def __exit__(self, *args): self.lock.release()
            def acquire(self, *args, **kwargs): return self.lock.acquire(*args, **kwargs)
            def release(self): self.lock.release()
            def wait(self, timeout=None):
                if self.lock.owner is not getattr(rt.local, 'thread', rt): raise RuntimeError('unowned condition')
                waiter = [False]; self.waiters.append(waiter)
                depth = self.lock.depth
                for _ in range(depth): self.lock.release()
                try: return rt.wait(lambda: waiter[0], timeout)
                finally:
                    self.waiters.remove(waiter)
                    for _ in range(depth): self.lock.acquire()
            def wait_for(self, predicate, timeout=None):
                deadline = None if timeout is None else rt.sample + rt.samples(timeout)
                while not predicate():
                    left = None if deadline is None else max(0, deadline-rt.sample)/RATE
                    if left == 0 or not self.wait(left): return bool(predicate())
                return True
            def notify(self, n=1):
                if self.lock.owner is not getattr(rt.local, 'thread', rt): raise RuntimeError('unowned condition')
                for waiter in [w for w in self.waiters if not w[0]][:n]: waiter[0] = True
            def notify_all(self): self.notify(len(self.waiters))

        class Queue:
            def __init__(self, maxsize=0):
                self.maxsize = maxsize; self.queue = deque(); self.unfinished_tasks = 0
                self.mutex = Lock()
            def qsize(self): return len(self.queue)
            def empty(self): return not self.queue
            def full(self): return self.maxsize > 0 and len(self.queue) >= self.maxsize
            def put(self, item, block=True, timeout=None):
                if self.full() and (not block or not rt.wait(lambda: not self.full(), timeout)): raise queue.Full
                if len(self.queue) >= 32768: raise RuntimeError('native queue item bound exceeded')
                self.queue.append(item); self.unfinished_tasks += 1
            def get(self, block=True, timeout=None):
                if not self.queue and (not block or not rt.wait(lambda: bool(self.queue), timeout)): raise queue.Empty
                return self.queue.popleft()
            def put_nowait(self, item): return self.put(item, False)
            def get_nowait(self): return self.get(False)
            def task_done(self):
                self.unfinished_tasks -= 1
                if self.unfinished_tasks < 0: raise ValueError('too many task_done calls')
            def join(self): rt.wait(lambda: self.unfinished_tasks == 0)

        class Timer(Thread):
            def __init__(self, interval, function, args=None, kwargs=None):
                self.finished = Event()
                def run():
                    if not self.finished.wait(interval): function(*(args or ()), **(kwargs or {}))
                    self.finished.set()
                super().__init__(target=run)
            def cancel(self): self.finished.set()

        class DateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                # Explicit UTC epoch, independent of local TZ.
                value = cls.fromtimestamp(EPOCH + rt.sample/RATE, datetime.timezone.utc)
                return value.astimezone(tz) if tz else value.replace(tzinfo=None)
            @classmethod
            def utcnow(cls): return cls.now()
            @classmethod
            def today(cls): return cls.now()

        self.threading = SimpleNamespace(Thread=Thread, Event=Event, Timer=Timer, Lock=Lock,
            RLock=lambda: Lock(True), Condition=Condition, local=threading.local,
            current_thread=lambda: getattr(rt.local, 'thread', rt))
        self.queue = SimpleNamespace(Queue=Queue, SimpleQueue=Queue, Empty=queue.Empty, Full=queue.Full)
        self.time = SimpleNamespace(time=lambda: EPOCH+rt.sample/RATE, monotonic=lambda: rt.sample/RATE,
            perf_counter=lambda: rt.sample/RATE, time_ns=lambda: EPOCH*10**9+rt.sample*10**9//RATE,
            monotonic_ns=lambda: rt.sample*10**9//RATE, sleep=lambda seconds: rt.wait(lambda: False, seconds))
        self.datetime = SimpleNamespace(datetime=DateTime, date=datetime.date, timezone=datetime.timezone,
                                        timedelta=datetime.timedelta)

    @staticmethod
    def samples(seconds):
        if not math.isfinite(seconds) or seconds < 0: raise ValueError('invalid native timeout')
        return math.ceil(seconds*RATE)

    def wait(self, predicate, timeout=None):
        if predicate(): return True
        ticks = None if timeout is None else self.samples(timeout)
        if ticks == 0: return False
        thread = getattr(self.local, 'thread', None)
        if thread is None: raise RuntimeError('blocking native call outside owned continuation')
        with self.cv:
            thread.predicate = predicate
            thread.deadline = None if ticks is None else self.sample+ticks
            self.current = None; self.cv.notify_all()
            while self.current is not thread and not self.stopped: self.cv.wait()
            if self.stopped: raise Cancelled()
            return bool(predicate())

    def run_ready(self, sample):
        if not isinstance(sample, int) or sample < self.sample: raise ValueError('nonmonotone sample clock')
        self.sample = sample
        with self.cv:
            for _ in range(100000):
                if self.error: raise RuntimeError('native continuation failed') from self.error
                ready = next((t for t in self.threads if not t.done and
                    (t.predicate() or t.deadline is not None and t.deadline <= sample)), None)
                if ready is None: return
                self.current = ready; self.dispatches += 1; self.cv.notify_all()
                end = time.monotonic()+self.watchdog
                while self.current is not None:
                    remaining = end-time.monotonic()
                    if remaining <= 0: raise TimeoutError('native continuation failed to quiesce')
                    self.cv.wait(remaining)
            raise RuntimeError('unbounded same-sample native work')

    def next_sample(self):
        return min((t.deadline for t in self.threads if not t.done and t.deadline is not None
                    and t.deadline > self.sample), default=None)

    def close(self):
        with self.cv: self.stopped = True; self.cv.notify_all()
        for t in self.threads:
            if t.real: t.real.join(self.watchdog)
            if t.real and t.real.is_alive(): raise RuntimeError('native continuation survived cleanup')

    def install(self):
        if any(n == 'freedata_server' or n.startswith('freedata_server.') for n in sys.modules):
            raise RuntimeError('sample imports must precede all native imports')
        rt = self
        replacements = dict(threading=self.threading, queue=self.queue, time=self.time,
                            datetime=self.datetime, random=self.random)
        original_import = builtins.__import__
        def imported(name, globals=None, locals=None, fromlist=(), level=0):
            if level == 0 and name in replacements: return replacements[name]
            return original_import(name, globals, locals, fromlist, level)
        class Loader(importlib.abc.Loader):
            def __init__(self, original): self.original = original
            def create_module(self, spec): return self.original.create_module(spec)
            def exec_module(self, module):
                module.__dict__['__builtins__'] = vars(builtins) | {'__import__': imported}
                rt.modules.add(module.__name__)
                self.original.exec_module(module)
        class Finder(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == 'freedata_server' or fullname.startswith('freedata_server.'):
                    spec = importlib.machinery.PathFinder.find_spec(fullname, path)
                    if spec and isinstance(spec.loader, importlib.machinery.SourceFileLoader):
                        spec.loader = Loader(spec.loader)
                    return spec
        self.finder = Finder(); sys.meta_path.insert(0, self.finder)
