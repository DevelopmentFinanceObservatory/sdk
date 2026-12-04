"""The async `lookup.stat_vars` raises at its deadline while the decode or the
filter still runs on a worker thread.

The sync client runs those steps on the calling thread, which nothing can
interrupt, and raises once the step ends, so this test has no sync twin.
"""

import threading
import time
from pathlib import Path

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import DfoTimeoutError
from dfo._datasets.cache import Cache
from dfo._datasets.fetch import Session
from dfo._http.transport import AsyncTransport
from dfo._search.stat_vars import StatVarTable, read_stat_var_table
from tests._fetch_support import BASE, Server
from tests._stat_vars import etag_of, hex_of, not_modified, served, table_bytes

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


@pytest.mark.parametrize("step", ["read_stat_var_table", "select"])
async def test_the_async_client_raises_at_the_deadline_while_a_step_runs(
    monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The slow step blocks until released, which the test does once the call
    has raised, so the call raising first shows it stopped waiting."""
    release = threading.Event()
    if step == "read_stat_var_table":

        def slow_read(data: bytes, /) -> StatVarTable:
            release.wait(10)
            return read_stat_var_table(data)

        monkeypatch.setattr("dfo._search.lookups.read_stat_var_table", slow_read)
    else:
        select = StatVarTable.select

        def slow_select(self: StatVarTable, **filters: str | None) -> object:
            release.wait(10)
            return select(self, **filters)  # ty: ignore[invalid-argument-type]

        monkeypatch.setattr(StatVarTable, "select", slow_select)
    transport = AsyncTransport(
        base_url=BASE,
        api_key=False,
        max_retries=0,
        http_transport=httpx2.MockTransport(Server(served(table_bytes()))),
    )
    started = time.monotonic()
    try:
        async with AsyncClient._over(Session(transport, None)) as client:
            with pytest.raises(DfoTimeoutError) as caught:
                await client.lookup.stat_vars(timeout=0.3)
            waited = time.monotonic() - started
    finally:
        release.set()
    assert caught.value.code == "deadline_exceeded"
    assert waited < 5


@pytest.mark.parametrize(
    "step",
    ["stat_var_tables", "get_bytes", "note_stat_var_table", "put_bytes"],
)
async def test_a_slow_cache_step_does_not_hold_the_call_past_its_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, step: str
) -> None:
    """A warm call reads the cache after a 304 and a cold call stores the table
    after a 200. Each cache step blocks until released, and the call raises
    `deadline_exceeded` near its timeout instead of waiting the step out."""
    table = table_bytes()
    cache = Cache(tmp_path)
    warm = step != "put_bytes"
    if warm:
        digest = f"sha256:{hex_of(table)}"
        cache.put_bytes(digest, table)
        cache.note_stat_var_table(digest)
        server = Server(not_modified(etag_of(table)))
    else:
        server = Server(served(table))
    release = threading.Event()
    method = getattr(Cache, step)

    def slow(self: Cache, *args: object, **kwargs: object) -> object:
        release.wait(10)
        return method(self, *args, **kwargs)

    monkeypatch.setattr(Cache, step, slow)
    transport = AsyncTransport(
        base_url=BASE,
        api_key=False,
        max_retries=0,
        http_transport=httpx2.MockTransport(server),
    )
    started = time.monotonic()
    try:
        async with AsyncClient._over(Session(transport, cache)) as client:
            with pytest.raises(DfoTimeoutError) as caught:
                await client.lookup.stat_vars(timeout=0.1)
            waited = time.monotonic() - started
    finally:
        release.set()
    assert caught.value.code == "deadline_exceeded"
    assert waited < 1
