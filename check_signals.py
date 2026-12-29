# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Signal delivery for checks that interrupt themselves."""
import signal
import threading


def blocked():
    """This thread's blocked signals; Windows has no masks."""
    return signal.pthread_sigmask(signal.SIG_BLOCK, set()) if hasattr(signal, 'pthread_sigmask') else set()


def sigterm_main_thread():
    """SIGTERM the main thread, as os.kill does in a single-threaded process.

    A process-directed signal can land on another thread (pytest-xdist runs I/O
    threads), whose C handler may then run arbitrarily late on a loaded host.
    """
    if not hasattr(signal, 'pthread_kill'):
        # Windows runs every Python signal handler in the main thread.
        signal.raise_signal(signal.SIGTERM)
        return
    signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM)
