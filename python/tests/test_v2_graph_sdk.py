"""The typed v2 graph routes and their cross-origin indicator download."""

from datetime import date

import anyio
import httpx2
import pytest

from dfo._search import lookups
from dfo.errors import ContractError
from tests._stat_vars import table_bytes
from tests.test_v2_publication import client

pytestmark = pytest.mark.anyio


async def test_typed_graph_and_the_signed_statvar_download_keep_the_api_key_on_the_gateway():
    def reply(request: httpx2.Request) -> httpx2.Response:
        query = request.url.params
        if request.url.host == "storage.googleapis.com":
            assert (
                "authorization" not in request.headers
                and "x-api-key" not in request.headers
            )
            return httpx2.Response(200, content=table_bytes())
        if request.url.path.endswith("/detail"):
            assert query.get("as_of") == "2026-01-01" and query.get("view") == "typed"
            return httpx2.Response(
                200,
                json={
                    "detail": {
                        "ref": "country/KEN",
                        "kind": "country",
                        "label": "Kenya",
                        "types": ["Country"],
                    }
                },
            )
        assert request.url.path == "/v2/graph/node"
        if query.get("format") == "parquet":
            return httpx2.Response(
                302,
                headers={
                    "Location": "https://storage.googleapis.com/fixture/indicators.parquet"
                },
            )
        assert query.get("view") == "typed" and query.get_list("kinds") == [
            "country",
            "group",
        ]
        assert query.get("expand_members") == "true"
        return httpx2.Response(
            200,
            json={
                "items": [
                    {
                        "name": "Kenya",
                        "resolution": {
                            "input": "Kenya",
                            "status": "resolved",
                            "entity": {
                                "ref": "country/KEN",
                                "label": "Kenya",
                                "kind": "country",
                            },
                        },
                    }
                ]
            },
        )

    async with client(reply, graph_api="v2") as api:
        found = await api.lookup.resolve(
            "Kenya", kinds=["country", "group"], expand_members=True
        )
        assert found[0].entity is not None and found[0].entity.dcid == "country/KEN"
        node = await api.lookup.node("country/KEN", as_of=date(2026, 1, 1))
        assert node.types == ("Country",)
        assert len(await api.lookup.stat_vars()) > 0


@pytest.mark.parametrize(
    "original", [" Kenya ", "\u0085Kenya\u2003", "\ufeffKenya\ufeff"]
)
async def test_typed_graph_validates_both_the_original_and_trimmed_names(original):
    normal = original.strip() if not original.startswith("\ufeff") else original
    echoed = original
    resolved = normal

    def reply(request: httpx2.Request) -> httpx2.Response:
        assert request.url.params.get_list("name") == [original]
        return httpx2.Response(
            200,
            json={
                "items": [
                    {
                        "name": echoed,
                        "resolution": {"input": resolved, "status": "not_found"},
                    }
                ]
            },
        )

    async with client(reply, graph_api="v2") as api:
        assert (await api.lookup.resolve(original))[0].text == normal
        echoed = "Another name"
        with pytest.raises(ContractError) as error:
            await api.lookup.resolve(original)
        assert error.value.code == "contract_violation"
        echoed = original
        resolved = "Another name"
        with pytest.raises(ContractError) as error:
            await api.lookup.resolve(original)
        assert error.value.code == "contract_violation"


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
