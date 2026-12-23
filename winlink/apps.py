# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""B2F mail between the two stations' hosts."""
from datetime import datetime, timezone
import hashlib

PAYLOAD_ID = 'hfinterop.winlink-attachment/1'
MESSAGE_DATE = datetime(2026, 12, 3, tzinfo=timezone.utc)


def attachment(seed, trial, side, size):
    return hashlib.shake_256(f'{PAYLOAD_ID}:{seed}:{trial}:{side}'.encode('ascii')).digest(size)


def message_id(seed, trial, side, number=0):
    alphabet = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    raw = hashlib.sha256(f'mid:{seed}:{trial}:{side}:{number}'.encode('ascii')).digest()
    return ''.join(alphabet[b % 36] for b in raw[:12])


class Outgoing:
    def __init__(self):
        self.data = bytearray()

    @property
    def size(self):
        return len(self.data)

    def read(self, offset, count):
        if offset < 0 or count < 0 or offset+count > len(self.data):
            raise ValueError('read past queued host bytes')
        return bytes(self.data[offset:offset+count])


class IntegrityFailure(ValueError):
    pass


class MailApp:
    kind = 'b2f'

    def __init__(self, side, *, call, remote, calling, outbox=(), expect=(), store=None):
        from hfmodem.winlink.session import B2FSession
        self.side = side
        self.session = B2FSession(call, role='calling' if calling else 'answering', target=remote,
                                  outbox=list(outbox), inbox_store=store)
        self.expect = dict(expect)
        self.checked = {}

    def connected(self):
        return self.session.start()

    def data(self, blob):
        out = self.session.feed(blob)
        for message in self.session.inbox:
            if message.mid in self.checked:
                continue
            hashes = [hashlib.sha256(a.data).hexdigest() for a in message.attachments]
            good = self.expect.get(message.mid) == hashes
            self.checked[message.mid] = dict(good=good, bytes=sum(len(a.data) for a in message.attachments),
                                             sha256=hashes)
            if not good:
                raise IntegrityFailure('received message differs from the one sent')
        if self.session.failure:
            raise IntegrityFailure('B2F session failed: '+self.session.failure)
        return out

    @property
    def verified(self):
        return bool(self.expect) and self.checked.keys() >= self.expect.keys()

    @property
    def verified_bytes(self):
        return sum(c['bytes'] for c in self.checked.values() if c['good'])

    @property
    def done(self):
        return self.session.done

    @property
    def awaiting(self):
        return True

    def receipt(self):
        s = self.session
        return dict(kind=self.kind, stage=s.stage, failure=s.failure or None, remote_sid=s.remote_sid,
                    received=dict(self.checked), received_count=len(s.inbox),
                    proposals=[dict(mid=m.mid, status=m.status, answer=m.answer, offset=m.offset)
                               for m in s.proposals],
                    transcript=[dict(sent=ours, line=line) for ours, line, _ in s.exchange])


def mail_message(call, remote, *, seed, trial, side, data, number=0):
    from hfmodem.winlink.message import Attachment, compose
    return compose(call, remote, f'Acceptance trial {trial}', 'hfinterop acceptance trial',
                   attachments=[Attachment('payload.bin', data)], mid=message_id(seed, trial, side, number),
                   date=MESSAGE_DATE)
