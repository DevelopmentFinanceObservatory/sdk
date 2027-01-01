"""The graph lookups: what names mean, one node, and a node's members.
`scripts/gen_sync.py` derives the sync twin of this file."""

import json
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import ContractError, InvalidRequestError, NotFoundError
from dfo._core.lookup_results import Match, NodeMember
from dfo._http.transport import AsyncTransport, Session
from tests._fetch_support import BASE, Server, json_response
from tests._v2_bodies import problem
from tests._versions import DATASET

pytestmark = pytest.mark.anyio

KENYA = {"id": "country/KEN", "kind": "place", "label": "Kenya", "origin": "base"}
DRC = {"id": "country/COD", "kind": "place", "label": "Congo [DRC]", "origin": "base"}
CONGO = {"id": "country/COG", "kind": "place", "label": "Congo", "origin": "base"}
NAMES = {
    "mode": "lookup",
    "items": [
        {"name": "Kenya", "status": "found", "node": KENYA},
        {"name": "Congo", "status": "ambiguous", "choices": [DRC, CONGO]},
        {"name": "Atlantis", "status": "not_held"},
        {"name": "Kenyaa", "status": "not_held", "near_matches": [KENYA]},
    ],
}


def client(server: Callable[[httpx2.Request], httpx2.Response]) -> AsyncClient:
    transport = AsyncTransport(
        base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(server)
    )
    return AsyncClient._over(Session(transport))


async def resolved() -> list[Match]:
    async with client(Server(json_response(200, NAMES))) as api:
        return await api.lookup.resolve("Kenya", "Congo", "Atlantis", "Kenyaa")


async def test_each_name_has_a_match_in_order() -> None:
    server = Server(json_response(200, NAMES))
    async with client(server) as api:
        matches = await api.lookup.resolve("Kenya", "Congo", "Atlantis", "Kenyaa")
    (request,) = server.requests
    assert request.url.path == "/v2/graph/node"
    assert request.url.params.multi_items() == [
        ("name", "Kenya"),
        ("name", "Congo"),
        ("name", "Atlantis"),
        ("name", "Kenyaa"),
    ]
    assert [(match.name, match.status) for match in matches] == [
        ("Kenya", "found"),
        ("Congo", "ambiguous"),
        ("Atlantis", "not_held"),
        ("Kenyaa", "not_held"),
    ]
    found, ambiguous, missing, misspelt = matches
    assert found.node is not None and found.choices == ()
    assert (found.node.id, found.node.kind) == ("country/KEN", "place")
    assert (found.node.label, found.node.origin) == ("Kenya", "base")
    assert found.node.description is None and found.node.raw == KENYA
    assert ambiguous.node is None
    assert [node.id for node in ambiguous.choices] == ["country/COD", "country/COG"]
    assert missing.node is None and missing.raw == NAMES["items"][2]
    assert missing.near_matches == () and misspelt.node is None
    assert [node.id for node in misspelt.near_matches] == ["country/KEN"]


@pytest.mark.parametrize(
    "names",
    [(), ("Kenya",) * 26, ("",), ("K" * 201,), (["Kenya"],), ("Kenya", None)],
    ids=["none", "too many", "empty", "too long", "a list", "not text"],
)
async def test_names_past_the_bounds_are_refused_unsent(names: tuple[Any, ...]) -> None:
    server = Server()
    async with client(server) as api:
        with pytest.raises(InvalidRequestError) as caught:
            await api.lookup.resolve(*names)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


async def test_a_match_binds_a_role_only_when_it_was_found() -> None:
    found, ambiguous, missing, _ = await resolved()
    edited: list[Any] = []

    def store(request: httpx2.Request) -> httpx2.Response:
        edited.append(json.loads(request.content)["set"]["roles"])
        links = {"versions": f"/v2/datasets/{DATASET}/versions"}
        body = {"id": DATASET, "kind": "base", "latest_version": None, "links": links}
        return json_response(200, body)

    ghana = NodeMember("country/GHA", "Ghana")
    async with client(store) as api:
        await api.edit(DATASET, entities={"recipient": [found, ghana, "country/NGA"]})
        assert edited == [{"recipient": ["country/KEN", "country/GHA", "country/NGA"]}]
        for match, named in ((ambiguous, "country/COD, country/COG"), (missing, "id")):
            with pytest.raises(InvalidRequestError) as caught:
                await api.edit(DATASET, entities={"recipient": [match]})
            assert caught.value.code == "invalid_argument"
            assert match.name in str(caught.value) and named in str(caught.value)
    assert len(edited) == 1


async def test_a_node_is_read_by_its_id() -> None:
    body = {**KENYA, "description": "A country.", "coverage": None}
    server = Server(json_response(200, body), problem("not_found"))
    async with client(server) as api:
        node = await api.lookup.node("country/KEN")
        with pytest.raises(NotFoundError) as caught:
            await api.lookup.node("country/XXX")
    assert (node.id, node.description, node.raw) == ("country/KEN", "A country.", body)
    assert caught.value.code == "not_found"
    assert [str(request.url.copy_with(query=None)) for request in server.requests] == [
        f"{BASE}/graph/node/detail"
    ] * 2
    assert server.requests[0].url.params.multi_items() == [("id", "country/KEN")]


async def test_members_follow_every_page() -> None:
    first = {
        "items": [{"id": "country/KEN", "label": "Kenya"}],
        "count": 2,
        "gaps": ["dates_not_held"],
        "next_page_token": "p2",
    }
    code = {"id": "Purpose/11220", "label": "Primary", "code": "11220", "parent": "P"}
    last = {"items": [code], "count": 2, "gaps": ["dates_not_held", "cut"]}
    server = Server(json_response(200, first), json_response(200, last))
    async with client(server) as api:
        listed = await api.lookup.members(
            "EuropeanUnion", as_of=date(2020, 1, 31), projection="territories"
        )
    assert listed.items == (
        NodeMember("country/KEN", "Kenya"),
        NodeMember("Purpose/11220", "Primary", "11220", "P"),
    )
    assert (listed.count, listed.gaps) == (2, ("dates_not_held", "cut"))
    asked = {
        "id": "EuropeanUnion",
        "relation": "includes",
        "page_size": "500",
        "as_of": "2020-01-31",
        "projection": "territories",
    }
    assert [dict(request.url.params) for request in server.requests] == [
        asked,
        {**asked, "page_token": "p2"},
    ]


async def test_a_listing_that_repeats_a_page_ends() -> None:
    page = {"items": [], "next_page_token": "p2"}
    server = Server(json_response(200, page), json_response(200, page))
    async with client(server) as api:
        with pytest.raises(ContractError) as caught:
            await api.lookup.members("EuropeanUnion", relation="child")
    assert caught.value.code == "contract_violation"


@pytest.mark.parametrize("node_id", ["", "a/../b", "a?b", "a#b", "a\nb", 7])
async def test_a_malformed_id_is_refused_unsent(node_id: Any) -> None:
    server = Server()
    async with client(server) as api:
        for look in (api.lookup.node, api.lookup.members):
            with pytest.raises(InvalidRequestError) as caught:
                await look(node_id)
            assert caught.value.code == "invalid_argument"
    assert server.requests == []


@pytest.mark.parametrize("as_of", ["2020-01-31", datetime(2020, 1, 31)])
async def test_membership_is_read_on_a_date(as_of: Any) -> None:
    server = Server()
    async with client(server) as api:
        with pytest.raises(InvalidRequestError):
            await api.lookup.members("EuropeanUnion", as_of=as_of)
    assert server.requests == []


@pytest.mark.off_contract("a null the contract leaves out", paths="*")
async def test_a_null_node_reads_as_none() -> None:
    body = {"items": [{"name": "Atlantis", "status": "not_held", "node": None}]}
    async with client(Server(json_response(200, body))) as api:
        (match,) = await api.lookup.resolve("Atlantis")
    assert match.node is None


@pytest.mark.off_contract("nodes the client refuses as malformed", paths="*")
@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        ({"mode": "lookup"}, "/items"),
        ({"items": [{"name": "Kenya"}]}, "/items/0/status"),
        (
            {"items": [{"name": "K", "status": "ambiguous", "choices": [KENYA, {}]}]},
            "/items/0/choices/1/id",
        ),
        (
            {"items": [{"name": "K", "status": "not_held", "near_matches": [{}]}]},
            "/items/0/near_matches/0/id",
        ),
        ({"items": [{"name": "K", "status": "found", "node": 7}]}, "/items/0/node"),
        ({"items": []}, "/items"),
        ({"items": [NAMES["items"][0]] * 2}, "/items"),
    ],
)
async def test_a_result_the_client_cannot_read_names_what_it_lacks(
    body: Any, pointer: str
) -> None:
    async with client(Server(json_response(200, body))) as api:
        with pytest.raises(ContractError) as caught:
            await api.lookup.resolve("Kenya")
    assert caught.value.pointer == pointer


@pytest.mark.off_contract("another number of results than names", paths="*")
async def test_another_number_of_results_is_counted_in_the_message() -> None:
    body = {"items": [NAMES["items"][0]] * 2}
    async with client(Server(json_response(200, body))) as api:
        with pytest.raises(ContractError, match="lookup of 1 name lists 2 results"):
            await api.lookup.resolve("Kenya")
