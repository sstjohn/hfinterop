# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Common clock endpoint with separately timestamped deferred native admission."""
import json
from sweep_runner import ProcessEndpoint


class Endpoint(ProcessEndpoint):
    def __init__(self, *args, **kwargs):
        self.pactor_state = {}
        self.delivered_levels = set()
        self.link_spans = []
        self.pending_admissions = []
        super().__init__(*args, **kwargs)

    def request(self, *args, **kwargs):
        try:
            result = super().request(*args, **kwargs)
        except EOFError as exc:
            raise EOFError(f'PACTOR endpoint {self.side} ended during {args[0]!r}; '
                           f'see {self.config / "adapter.log"}') from exc
        for event in self.response_events:
            if event.startswith('PACTOR-STATE '):
                self.pactor_state = json.loads(event.split(' ', 1)[1])
                if not self.link_spans or self.link_spans[-1]['mode'] != self.pactor_state.get('protocol'):
                    self.link_spans.append(dict(sample=self.now, mode=self.pactor_state.get('protocol'), bytes=0))
            if event.startswith('DATA:'):
                self.delivered_levels.add(self.pactor_state.get('protocol'))
                if not self.link_spans:
                    self.link_spans.append(dict(sample=self.now, mode=None, bytes=0))
                self.link_spans[-1]['bytes'] += (len(event)-5)//2
        return result

    def snapshot(self, at):
        self.request(f'FLOWJSON {at}', at=at)
        rows = [json.loads(e.split(' ', 1)[1]) for e in self.response_events if e.startswith('FLOWJSON ')]
        if len(rows) != 1 or rows[0]['sample'] != at:
            raise ValueError('missing current native flow snapshot')
        return rows[0]

    def offer(self, blob, offset, at):
        self.command('SEND ' + blob.hex(), at)
        # Every offer is reserved until the native admission observation is
        # drained. Inline native acceptance is reported inline, without replay.
        admissions = self.read_admissions(at)
        current = [a for a in admissions if a['sequence'] == self.host_sequence - 1]
        self.pending_admissions.extend(a for a in admissions if a not in current)
        admissions = current
        if admissions:
            if sum(a['bytes'] for a in admissions) != len(blob) or any(a['sample'] != at for a in admissions):
                raise ValueError('ambiguous native admission at offer')
            return dict(accepted=len(blob), host_ack_sample=at, admission_sample=at)
        return dict(accepted=0, reserved=True, host_ack_sample=at, admission_sample=None)

    def drain_admissions(self, at):
        rows = self.pending_admissions + self.read_admissions(at)
        self.pending_admissions = []
        return rows

    def read_admissions(self, at):
        self.request(f'ADMISSIONS {at}', at=at)
        rows = [json.loads(e.split(' ', 1)[1]) for e in self.response_events if e.startswith('ADMISSIONS ')]
        if len(rows) != 1:
            raise ValueError('missing native admissions')
        return rows[0]
