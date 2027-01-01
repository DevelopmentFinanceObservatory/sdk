"""`lookup.stat_vars` calls made at once share one download of the table.

The sync client's calls run one after another on a thread, so this test, which
starts them together on one event loop, has no sync twin.
"""

import asyncio

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._http.transport import AsyncTransport, Session
from tests._fetch_support import BASE, Server
from tests._stat_vars import ROWS, served, table_bytes

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_five_calls_at_once_download_the_table_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)
    served_once = served(table_bytes())
    server = Server(*served_once)
    transport = AsyncTransport(
        base_url=BASE,
        api_key=False,
        max_retries=0,
        http_transport=httpx2.MockTransport(server),
    )
    async with AsyncClient._over(Session(transport)) as client:
        lists = await asyncio.gather(*(client.lookup.stat_vars() for _ in range(5)))
    assert [len(listed) for listed in lists] == [len(ROWS)] * 5
    assert len(server.requests) == len(served_once)
