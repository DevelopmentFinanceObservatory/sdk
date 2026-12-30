"""The async fetch hashes and decodes a file off the event loop.

The sync client calls the same steps in place, so these tests have no sync twin.
"""

import asyncio
import threading
from collections import defaultdict
from collections.abc import Callable

import httpx2
import pytest

import dfo._datasets.v2 as v2_module
from dfo._datasets.build import sha256_digest
from dfo._datasets.dataset import build_dataset
from dfo._datasets.resolve import fetch
from dfo._http.hooks import async_offload
from dfo._http.transport import AsyncTransport
from tests._fetch_support import BASE, Server, json_response, parquet, redirect
from tests._versions import DATASET, FILE, facts


class Threads:
    """The threads each spied call ran on, by name."""

    def __init__(self) -> None:
        self.seen: defaultdict[str, set[int]] = defaultdict(set)

    def spy[**P, R](self, name: str, function: Callable[P, R]) -> Callable[P, R]:
        def call(*args: P.args, **kwargs: P.kwargs) -> R:
            self.seen[name].add(threading.get_ident())
            return function(*args, **kwargs)

        return call


def test_offload_runs_a_call_on_a_worker_thread() -> None:
    async def main() -> tuple[int, int]:
        return threading.get_ident(), await async_offload(threading.get_ident)

    loop, worker = asyncio.run(main())
    assert loop != worker


def test_a_fetch_hashes_and_decodes_off_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads = Threads()
    for name, function in (
        ("sha256_digest", sha256_digest),
        ("build_dataset", build_dataset),
    ):
        monkeypatch.setattr(v2_module, name, threads.spy(name, function))
    monkeypatch.delenv("DFO_OFFLINE", raising=False)
    server = Server(json_response(200, facts()), redirect(), parquet(FILE))

    async def main() -> int:
        transport = AsyncTransport(
            base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(server)
        )
        async with transport:
            await fetch(transport, DATASET)
        return threading.get_ident()

    loop = asyncio.run(main())
    assert threads.seen.keys() == {"sha256_digest", "build_dataset"}
    assert all(loop not in seen for seen in threads.seen.values())
