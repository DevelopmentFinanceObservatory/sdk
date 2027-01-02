"""The callables a transport takes for its clock, its sleep and extra headers, and the
helpers that differ between the async and sync clients.

An async source names the `Async` alias or `async_` helper, and `scripts/gen_sync.py`
swaps in the sync one.
"""

import asyncio
import inspect
import os
import threading
import time
from collections.abc import Awaitable, Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx2

from dfo._core.codes import DEADLINE_EXCEEDED, INVALID_ARGUMENT
from dfo._core.errors import DfoError, client_error

type Clock = Callable[[], float]
type Sleep = Callable[[float], None]
type AsyncSleep = Callable[[float], Awaitable[None]]
type HeaderProvider = Callable[[], Mapping[str, str]]
type AsyncHeaderProvider = Callable[[], Awaitable[Mapping[str, str]]]

monotonic: Clock = time.monotonic
sync_sleep: Sleep = time.sleep
async_sleep: AsyncSleep = asyncio.sleep


async def async_offload[**P, R](
    function: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    return await asyncio.to_thread(function, *args, **kwargs)


def sync_offload[**P, R](
    function: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    return function(*args, **kwargs)


async def async_notify[T](handler: Callable[[T], object], event: T, /) -> None:
    if inspect.isawaitable(result := handler(event)):
        await result


def sync_notify[T](handler: Callable[[T], object], event: T, /) -> None:
    """Call `handler(event)`, and refuse a handler that returned a coroutine, which only
    `AsyncClient` awaits."""
    if inspect.iscoroutine(result := handler(event)):
        result.close()
        raise client_error(
            INVALID_ARGUMENT,
            "An async handler needs AsyncClient; give Client a plain function",
            builtin=TypeError,
        )


class OverranError(Exception):
    pass


async def async_within[R](seconds: float | None, call: Callable[[], Awaitable[R]]) -> R:
    """Await `call()` for at most `seconds`, or without limit for None, then cancel it
    and raise `OverranError`. A `TimeoutError` that `call()` raises itself passes
    through."""
    scope = asyncio.timeout(seconds)
    try:
        async with scope:
            return await call()
    except TimeoutError as exc:
        if scope.expired():
            raise OverranError from exc
        raise


def sync_within[R](seconds: float | None, call: Callable[[], R]) -> R:
    """Call `call()` on the caller's thread, without a bound.

    A blocking call cannot be interrupted, and a thread per call to stop waiting would
    leave the call running unseen.
    """
    return call()


async def async_each[T, R](
    items: Sequence[T], call: Callable[[T], Awaitable[R]], /, *, limit: int
) -> list[R]:
    """Await `call(item)` for each item, at most `limit` at once, and return the results
    in the items' order.

    The first call to fail cancels the others, and its error raises as it is, outside an
    `ExceptionGroup`.
    """
    results: dict[int, R] = {}
    pending = iter(enumerate(items))

    async def work() -> None:
        for index, item in pending:
            results[index] = await call(item)

    failure: BaseException | None = None
    try:
        async with asyncio.TaskGroup() as group:
            for _ in range(min(limit, len(items))):
                group.create_task(work())
    except BaseExceptionGroup as failed:
        failure = failed.exceptions[0]
    if failure is not None:
        raise failure
    return [results[index] for index in range(len(items))]


def sync_each[T, R](
    items: Sequence[T], call: Callable[[T], R], /, *, limit: int
) -> list[R]:
    return [call(item) for item in items]


def event_loop(client: httpx2.AsyncClient | httpx2.Client, /) -> object | None:
    if isinstance(client, httpx2.AsyncClient):
        return asyncio.get_running_loop()
    return None


class KeyedLock:
    """One holder per key at a time, among threads or among one loop's tasks.

    Each key's lock lives while it has holders or waiters. A forked child starts with no
    locks and a fresh guard over them, since a parent thread may hold either at the
    fork.
    """

    __slots__ = ("_guard", "_locks")

    def __init__(self) -> None:
        self._reset()
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=self._reset)

    def _reset(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[Hashable, _Entry[Any]] = {}

    def hold(self, key: Hashable, /, *, timeout: float | None = None) -> "Hold":
        """A context manager, sync or async, that holds `key`'s lock.

        Entering it waits up to `timeout` seconds, or without limit for None, and raises
        `DfoTimeoutError` when the wait passes that.
        """
        return Hold(self, key, timeout)

    def _enter[L](self, key: Hashable, make: Callable[[], L]) -> "_Entry[L]":
        with self._guard:
            entry = self._locks.get(key)
            if entry is None:
                entry = self._locks[key] = _Entry(make())
            entry.holders += 1
            return entry

    def _leave(self, key: Hashable, entry: "_Entry[Any]") -> None:
        with self._guard:
            entry.holders -= 1
            if entry.holders == 0:
                del self._locks[key]


@dataclass(slots=True)
class _Entry[L]:
    lock: L
    holders: int = 0


class Hold:
    __slots__ = ("_held", "_key", "_owner", "_timeout")

    def __init__(self, owner: KeyedLock, key: Hashable, timeout: float | None) -> None:
        self._owner = owner
        self._key = key
        self._timeout = timeout
        self._held: tuple[Hashable, _Entry[Any]] | None = None

    def __enter__(self) -> None:
        key = ("thread", self._key)
        entry = self._owner._enter(key, threading.Lock)
        try:
            wait = -1 if self._timeout is None else max(self._timeout, 0)
            if not entry.lock.acquire(timeout=wait):
                raise _waited_too_long()
        except BaseException:
            self._owner._leave(key, entry)
            raise
        self._held = key, entry

    def __exit__(self, *exc_info: object) -> None:
        self._release()

    async def __aenter__(self) -> None:
        # An asyncio lock serves one loop, so each loop has one.
        key = (asyncio.get_running_loop(), self._key)
        entry = self._owner._enter(key, asyncio.Lock)
        try:
            async with asyncio.timeout(self._timeout):
                await entry.lock.acquire()
        except TimeoutError:
            self._owner._leave(key, entry)
            raise _waited_too_long() from None
        except BaseException:
            self._owner._leave(key, entry)
            raise
        self._held = key, entry

    async def __aexit__(self, *exc_info: object) -> None:
        self._release()

    def _release(self) -> None:
        assert self._held is not None
        key, entry = self._held
        entry.lock.release()
        self._owner._leave(key, entry)


def _waited_too_long() -> DfoError:
    return client_error(
        DEADLINE_EXCEEDED,
        "The timeout passed while the call waited for another call to finish",
    )
