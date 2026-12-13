# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Suspend native synchronous calls at their existing emission boundary."""
from contextvars import copy_context


class Emissions:
    def __init__(self, completion_type, then):
        from greenlet import greenlet, getcurrent
        self.completion_type, self.then = completion_type, then
        self.greenlet, self.getcurrent, self.tasks = greenlet, getcurrent, set()

    def run(self, method, *args, **kwargs):
        task = self.greenlet(lambda: method(*args, **kwargs))
        task.gr_context = copy_context()
        self.tasks.add(task)

        def advance(value=None, error=None):
            try:
                result = (task.throw(error) if error is not None else
                          task.switch(value) if task else task.switch())
                if task.dead:
                    self.tasks.discard(task)
                    return result
                if not isinstance(result, self.completion_type):
                    raise TypeError('native call suspended without an emission')
                return self.then(result, advance, lambda exc: advance(error=exc))
            except BaseException:
                self.tasks.discard(task)
                raise
        return advance()

    def wait(self, result):
        task = self.getcurrent()
        if task in self.tasks and isinstance(result, self.completion_type):
            return task.parent.switch(result)
        return result
