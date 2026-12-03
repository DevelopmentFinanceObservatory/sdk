"""Concurrent fetches of one artifact download it once, async tasks and threads alike,
and a fetch waits for another only until its deadline.

Concurrency has no sync form in `scripts/gen_sync.py`, so the async tests run the
async client on one loop and the sync tests run the sync client on threads.
"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2
import pytest

import dfo._datasets.fetch as fetch_module
import dfo._datasets.resolve as resolve_module
import dfo._sync._datasets.fetch as sync_fetch_module
import dfo._sync._datasets.resolve as sync_resolve_module
from dfo._client.client import AsyncClient
from dfo._core.errors import DfoTimeoutError
from dfo._core.refs import DatasetRef, RefMember
from dfo._core.types import Spec
from dfo._datasets.cache import Cache, file_entry, manifest_entry, sha256_digest
from dfo._datasets.fetch import Session
from dfo._datasets.resolve import fetch
from dfo._http.hooks import KeyedLock
from dfo._http.transport import AsyncTransport
from dfo._sync._datasets.resolve import fetch as sync_fetch
from dfo._sync._http.transport import Transport
from tests._fetch_support import (
    BASE,
    DATA,
    LONG,
    NARROWED_CV,
    NARROWED_ID,
    POSTED_ID,
    SIGNED,
    fake_build_dataset,
    json_response,
    manifest,
    parquet,
    posted_spec,
    redirect,
)
from tests._stat_vars import ROWS, etag_of, not_modified, served, table_bytes

FETCHES = 10
SENTENCE = "Germany's gross ODA disbursements to Nigeria for basic health care."


@pytest.fixture(autouse=True)
def fake_dataset(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (
        fetch_module,
        resolve_module,
        sync_fetch_module,
        sync_resolve_module,
    ):
        monkeypatch.setattr(module, "build_dataset", fake_build_dataset)
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


class Routes:
    """Answers builds, snapshots, files routes and signed fetches, counting the
    signed fetches."""

    def __init__(self) -> None:
        self.downloads = 0
        self._count = threading.Lock()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == httpx2.URL(SIGNED).host:
            with self._count:
                self.downloads += 1
            return parquet()
        if "/files/" in request.url.path:
            return redirect()
        if request.method == "POST":
            return json_response(200, manifest(POSTED_ID))
        return json_response(200, manifest())


def targets() -> dict[str, Spec | DatasetRef]:
    body = manifest()
    member = RefMember(
        parts=(),
        sentence=SENTENCE,
        spec=Spec(NARROWED_ID, body["definition"], SENTENCE),
        content_version=NARROWED_CV,
        digest=sha256_digest(DATA),
        rendering=LONG,
    )
    return {
        "spec": Spec(POSTED_ID, posted_spec()["definition"], SENTENCE),
        "ref": DatasetRef((member,)),
    }


@pytest.mark.parametrize("target", ["spec", "ref"])
def test_concurrent_async_fetches_download_one_file_once(
    tmp_path: Path, target: str
) -> None:
    routes = Routes()
    cache = Cache(tmp_path, env={})

    async def main() -> list[object]:
        transport = AsyncTransport(
            base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(routes)
        )
        async with transport:
            fetches = [
                fetch(transport, targets()[target], cache=cache, progress=False)
                for _ in range(FETCHES)
            ]
            return await asyncio.gather(*fetches)

    built = asyncio.run(main())
    assert routes.downloads == 1
    assert len(built) == FETCHES
    assert cache.get_bytes(sha256_digest(DATA)) == DATA


def test_concurrent_cold_stat_var_calls_download_the_table_once(tmp_path: Path) -> None:
    table = table_bytes()
    bodies: list[bool] = []

    def routes(request: httpx2.Request) -> httpx2.Response:
        named = request.headers.get("if-none-match") == etag_of(table)
        bodies.append(not named)
        return not_modified(etag_of(table)) if named else served(table)

    async def main() -> list[int]:
        transport = AsyncTransport(
            base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(routes)
        )
        async with AsyncClient._over(Session(transport, Cache(tmp_path, env={}))) as c:
            listed = await asyncio.gather(*(c.lookup.stat_vars() for _ in range(5)))
        return [len(each) for each in listed]

    assert asyncio.run(main()) == [len(ROWS)] * 5
    assert bodies == [True, False, False, False, False]


@pytest.mark.parametrize("target", ["spec", "ref"])
def test_concurrent_threads_download_one_file_once(tmp_path: Path, target: str) -> None:
    # The threads start their fetches together, so they look for the file at once.
    start = threading.Barrier(FETCHES, timeout=10)
    routes = Routes()
    cache = Cache(tmp_path, env={})

    def one(transport: Transport) -> object:
        start.wait()
        return sync_fetch(transport, targets()[target], cache=cache, progress=False)

    with (
        Transport(
            base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(routes)
        ) as transport,
        ThreadPoolExecutor(FETCHES) as pool,
    ):
        built = list(pool.map(one, [transport] * FETCHES))
    assert routes.downloads == 1
    assert len(built) == FETCHES


def test_a_wait_for_another_fetch_ends_at_the_deadline() -> None:
    lock = KeyedLock()

    async def wait_as_a_task() -> None:
        async with lock.hold("digest"), lock.hold("digest", timeout=0.01):
            pass

    with lock.hold("digest"), ThreadPoolExecutor(1) as pool:
        waiter = pool.submit(lambda: lock.hold("digest", timeout=0.01).__enter__())
        with pytest.raises(DfoTimeoutError) as in_a_thread:
            waiter.result()
    with pytest.raises(DfoTimeoutError) as in_a_task:
        asyncio.run(wait_as_a_task())
    assert in_a_thread.value.code == in_a_task.value.code == "deadline_exceeded"
    with lock.hold("digest"):
        pass


@pytest.mark.parametrize("entry", ["artifact", "manifest"])
def test_a_directory_at_an_entry_path_is_a_miss_and_the_fetch_downloads_again(
    tmp_path: Path, entry: str
) -> None:
    routes = Routes()
    cache = Cache(tmp_path, env={})
    spec = targets()["spec"]
    with Transport(
        base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(routes)
    ) as transport:
        sync_fetch(transport, spec, cache=cache, progress=False)
        assert routes.downloads == 1
        if entry == "artifact":
            path = cache.directory / file_entry(sha256_digest(DATA))
        else:
            path = cache.directory / manifest_entry(POSTED_ID, NARROWED_CV, LONG)
        path.unlink()
        path.mkdir()
        sync_fetch(transport, spec, cache=cache, progress=False)
    # A bad artifact downloads again; a bad manifest is fetched again, and the
    # artifact it names is still cached.
    assert routes.downloads == (2 if entry == "artifact" else 1)
