# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Local staged owner with an owned native bridge and unchanged FIFO timing."""
import json
import struct
import time
from shrike.endpoint import Endpoint as PactorEndpoint
from signum.staged import PipeOwner
from sweep_runner import read_exact, write_all


class Journal:
    def __init__(self, emit):
        self.emit = emit
        self.state = None
        self.repeated = None
        self.latest_sample = 0

    def flush(self):
        if self.repeated is not None:
            self.emit(self.repeated | dict(sample=self.latest_sample))
            self.repeated = None

    def event(self, row):
        self.latest_sample = max(self.latest_sample, row.get('sample', 0))
        # Acknowledgements still undergo the common checks; the journal retains native evidence.
        if row.get('event', '').startswith(('STAGE-ACK ', 'BARRIER-ACK ', 'FLOWJSON ', 'ADMISSIONS ')):
            return
        self.flush()
        self.emit(row)

    def flow(self, row):
        self.latest_sample = max(self.latest_sample, row.get('sample', 0))
        if row.get('event') == 'FLOW-OBSERVATION':
            state = {k: v for k, v in row.items() if k != 'sample'}
            if state == self.state:
                if self.repeated is None:
                    self.repeated = dict(event='FLOW-UNCHANGED', first_sample=row['sample'],
                                         last_sample=row['sample'], observations=0)
                self.repeated['last_sample'] = row['sample']
                self.repeated['observations'] += 1
                return
            self.state = state
        self.event(row)


class Bridge:
    def __init__(self, endpoint):
        self.endpoint = endpoint

    def request(self, text):
        endpoint = self.endpoint
        deadline = time.monotonic() + endpoint.timeout
        write_all(endpoint.process.stdin, text.encode('ascii') + b'\n', deadline)
        count, = struct.unpack('<I', read_exact(endpoint.process.stdout, 4, deadline))
        if count > 1048576:
            raise ValueError('oversized native reply')
        return json.loads(read_exact(endpoint.process.stdout, count, deadline))

    def close(self):
        # The common process owner supplies EOF, bounded cleanup and process-group evidence.
        pass


class Endpoint(PactorEndpoint):
    # The owner creates adapter.log before launch; native diagnostics use that
    # descriptor, and native files stay inside scratch/home, outside */*.log.
    fixed_journal_files = True

    def __init__(self, descriptor, cell, side, root, emit):
        self.owner = None
        self.eof_grace = 10
        self.journal = Journal(emit)
        self.emit_flow = self.journal.flow
        worker = descriptor['worker']
        launch = descriptor | dict(worker=worker | dict(
            argv=[worker['native_binary'], '{call}', str(descriptor['setting']['level'])]))
        super().__init__(launch, cell, side, root, self.journal.event)
        self.descriptor = descriptor
        try:
            self.owner = PipeOwner(None, descriptor['setting']['protocol'], self.call, self.remote,
                                   native=Bridge(self), capture_directory=self.config / 'scratch')
        except BaseException:
            self.close()
            raise

    def exchange(self, command, samples, reply_samples):
        events, pcm = self.owner.dispatch(command, samples)
        if pcm.nbytes != reply_samples * 8:
            raise ValueError('local Signum reply length differs')
        return events, pcm

    def close(self):
        try:
            self.journal.flush()
        finally:
            try:
                if self.owner is not None:
                    self.owner.close()
                    self.owner = None
            finally:
                super().close()
