"""The typed v2 graph routes and their cross-origin indicator download."""

from datetime import date

import anyio
import httpx2
import pytest

from dfo._search import lookups
from dfo.errors import InvalidRequestError, ServerError
from tests._stat_vars import table_bytes
from tests.test_v2_publication import client

pytestmark = pytest.mark.anyio
SITE = "https://developmentfinance.org/v2"


async def test_the_signed_statvar_download_keeps_the_api_key_on_the_gateway():
    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "storage.googleapis.com":
            assert (
                "authorization" not in request.headers
                and "x-api-key" not in request.headers
            )
            return httpx2.Response(200, content=table_bytes())
        assert request.url.path == "/v2/graph/node"
        assert request.url.params.get("format") == "parquet"
        return httpx2.Response(
            302,
            headers={
                "Location": "https://storage.googleapis.com/fixture/indicators.parquet"
            },
        )

    async with client(reply, graph_api="v2") as api:
        assert len(await api.lookup.stat_vars()) > 0


@pytest.mark.parametrize(
    "call",
    [
        lambda lookup: lookup.resolve("Kenya", kinds=["country"]),
        lambda lookup: lookup.node("country/KEN", as_of=date(2026, 1, 1)),
    ],
    ids=["resolve", "node"],
)
@pytest.mark.parametrize("options", [{"graph_api": "v2"}, {"base_url": SITE}])
async def test_typed_lookups_refuse_v2_graph_and_name_the_setting_that_works(
    call, options
):
    sent = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(500)

    async with client(reply, **options) as api:
        with pytest.raises(InvalidRequestError) as error:
            await call(api.lookup)
    assert error.value.code == "invalid_argument"
    assert 'graph_api="v1"' in str(error.value)
    assert sent == []

    async with client(reply, **options | {"graph_api": "v1"}) as api:
        with pytest.raises(ServerError):
            await call(api.lookup)
    assert [request.url.path.startswith("/api/v1/graph/") for request in sent] == [True]


async def test_the_statvar_table_survives_a_dropped_download_and_is_decoded_once(
    monkeypatch,
):
    """Two calls at once share a download whose first try drops, and a later
    download of the same bytes takes the table already decoded."""
    asked, downloads, decoded = [], [], []
    read = lookups.read_stat_var_table
    monkeypatch.setattr(
        lookups, "read_stat_var_table", lambda data: decoded.append(1) or read(data)
    )

    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host != "storage.googleapis.com":
            asked.append(1)
            target = f"https://storage.googleapis.com/fixture/{len(asked)}"
            return httpx2.Response(302, headers={"Location": target})
        downloads.append(request.url.path)
        if len(downloads) == 1:
            raise httpx2.ReadError("the connection closed", request=request)
        return httpx2.Response(200, content=table_bytes())

    async with client(reply, graph_api="v2") as api:
        found = []

        async def look() -> None:
            found.append(await api.lookup.stat_vars())

        async with anyio.create_task_group() as calls:
            calls.start_soon(look)
            calls.start_soon(look)
        assert downloads == ["/fixture/1", "/fixture/2"]
        found.append(await api.lookup.stat_vars())
    assert len({len(page) for page in found}) == 1 and len(found[0]) > 0
    assert len(downloads) == 3 and decoded == [1]
