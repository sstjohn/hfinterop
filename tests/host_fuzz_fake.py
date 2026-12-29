# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Scripted line-protocol host server for host-fuzz checks.

argv[1] is JSON: {"refusal": "WRONG", "actions": {"VERB": ACTION}}; argv[2], if
given, is the command port, with data on the next port. ACTION is
ok, refuse, ignore, hang, crash, close or break (refuse everything after).
VERSION answers "VERSION fake"; other verbs answer OK; ZX verbs are refused.
Prints "PORTS cmd data" once listening."""
import json
import os
import socket
import sys
import threading

script = json.loads(sys.argv[1])
refusal, actions = script.get('refusal', 'WRONG'), script.get('actions', {})
state = dict(hung=False, broken=False)


def answer(conn, line):
    verb = line.split(' ', 1)[0].upper()
    action = actions.get(verb, 'refuse' if verb.startswith('ZX') else 'ok')
    if state['broken']:
        action = 'refuse'
    if action == 'crash':
        os._exit(3)
    if action == 'hang':
        state['hung'] = True
        return True
    if action == 'close':
        conn.close()
        return False
    if action == 'break':
        state['broken'] = True
    if action == 'ignore':
        return True
    reply = refusal if action in ('refuse', 'break') else f'VERSION fake' if verb == 'VERSION' else 'OK'
    conn.sendall(reply.encode() + b'\r')
    return True


def command(conn):
    buffer = b''
    while blob := conn.recv(65536):
        *lines, buffer = (buffer + blob).split(b'\r')
        for line in lines:
            if state['hung']:
                continue
            if not answer(conn, line.decode('latin-1')):
                return


def data(conn):
    while conn.recv(65536):
        pass


def serve(listener, handler):
    while True:
        conn, _ = listener.accept()
        threading.Thread(target=handler, args=(conn,), daemon=True).start()


base = int(sys.argv[2]) if len(sys.argv) > 2 else None
listeners = [socket.create_server(('127.0.0.1', 0 if base is None else base + i)) for i in range(2)]
threading.Thread(target=serve, args=(listeners[1], data), daemon=True).start()
print('PORTS', *(s.getsockname()[1] for s in listeners), flush=True)
serve(listeners[0], command)
