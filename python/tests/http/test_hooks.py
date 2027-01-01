"""Tests for `KeyedLock` across a fork, and for the handlers a caller gives."""

import os
import subprocess
import sys
import textwrap

import pytest

from dfo._core.errors import InvalidRequestError
from dfo._http.hooks import sync_notify

FORK_INSIDE_GUARD = textwrap.dedent(
    """
    import os, signal, threading
    from dfo._http.hooks import KeyedLock

    lock = KeyedLock()
    held, release = threading.Event(), threading.Event()

    def inside_enter():
        # As a thread inside `_enter` or `_leave` holds the guard.
        with lock._guard:
            held.set()
            release.wait()

    thread = threading.Thread(target=inside_enter)
    thread.start()
    held.wait()
    pid = os.fork()
    if pid == 0:
        signal.alarm(3)  # kills the child if the hold hangs
        with lock.hold("k", timeout=1):
            pass
        os._exit(0)
    release.set()
    thread.join()
    _, status = os.waitpid(pid, 0)
    raise SystemExit(os.waitstatus_to_exitcode(status))
    """
)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_a_child_forked_while_a_thread_holds_the_guard_can_hold_a_key() -> None:
    # A fresh interpreter, since this one runs pyarrow's threads.
    result = subprocess.run(
        [sys.executable, "-c", FORK_INSIDE_GUARD],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_a_sync_call_refuses_an_async_handler() -> None:
    async def handler(_: int) -> None: ...

    with pytest.raises(InvalidRequestError):
        sync_notify(handler, 1)
