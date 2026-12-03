"""The async `lookup.stat_vars` raises at its deadline while the decode or the
filter still runs on a worker thread.

The sync client runs those steps on the calling thread, which nothing can
interrupt, and raises once the step ends, so this test has no sync twin.
"""

import threading
import time

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import DfoTimeoutError
from dfo._datasets.fetch import Session
from dfo._http.transport import AsyncTransport
from dfo._search.stat_vars import StatVarTable, read_stat_var_table
from tests._fetch_support import BASE, Server
from tests._stat_vars import served, table_bytes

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
