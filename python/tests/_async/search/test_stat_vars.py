"""Tests for `lookup.stat_vars`: the download each call makes, the local filters
and their refusals.

`scripts/gen_sync.py` derives `tests/_sync/search/test_stat_vars.py` from this
file, so the sync client passes the same tests.
"""

import json

import httpx2
import pyarrow as pa
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    DfoTimeoutError,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    ServerError,
)
from dfo._datasets.build import sha256_digest
from dfo._http.transport import AsyncTransport, Session
from dfo._search.stat_vars import StatVarTable, read_stat_var_table
from tests._fetch_support import BASE, SIGNED, Server, redirect
from tests._stat_vars import (
    BUILT_FROM,
    ROWS,
    served,
    table_bytes,
)

pytestmark = pytest.mark.anyio

TABLE = table_bytes()
ROUTE = f"GET {BASE}/graph/node"
SIGNED_FILE = f"GET {SIGNED.partition('?')[0]}"


def client_over(server: Server, *, clock: list[float] | None = None) -> AsyncClient:
    """A client over `server`. With `clock`, its first item is the time the
    transport reads, which a test moves on."""
    transport = AsyncTransport(
        base_url=BASE,
        api_key=False,
        max_retries=0,
        http_transport=httpx2.MockTransport(server),
        **({} if clock is None else {"clock": lambda: clock[0]}),
    )
    return AsyncClient._over(Session(transport))


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


async def test_a_call_downloads_the_table_and_filters_it() -> None:
    server = Server(*served(TABLE), *served(TABLE))
    async with client_over(server) as client:
        cold = await client.lookup.stat_vars()
        warm = await client.lookup.stat_vars(origin="dfo")
    assert server.calls() == [ROUTE, SIGNED_FILE] * 2
    assert dict(server.requests[0].url.params) == {
        "kind": "indicator",
        "format": "parquet",
    }
    assert len(cold) == cold.total == len(ROWS)
    assert cold.complete
    assert cold.built_from == BUILT_FROM
    assert cold.origins_served == ("dfo", "data_commons", "un")
    assert cold.to_arrow().column_names == [
        "stat_var",
        "name",
        "origins",
        "datasets",
        "sources",
    ]
    assert cold.to_arrow().column("stat_var").to_pylist() == [row[0] for row in ROWS]
    assert len(warm) == 3


@pytest.mark.off_contract(
    "answers the client refuses as unexpected", paths=("GET /v2/graph/node",)
)
@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, content=TABLE),
        httpx2.Response(302),
        httpx2.Response(204),
    ],
    ids=["200", "302-without-location", "204"],
)
async def test_an_answer_off_the_contract_is_an_unexpected_response(
    response: httpx2.Response,
) -> None:
    server = Server(response)
    async with client_over(server) as client:
        with pytest.raises(ContractError) as caught:
            await client.lookup.stat_vars()
    assert caught.value.code == "unexpected_response"
    assert len(server.requests) == 1


async def test_a_download_that_fails_twice_raises_its_own_failure() -> None:
    failure = httpx2.ConnectError("reset")
    server = Server(redirect(), failure, redirect(), failure)
    async with client_over(server) as client:
        with pytest.raises(NetworkError) as caught:
            await client.lookup.stat_vars()
    assert caught.value.code == "network_error"
    assert server.calls() == [ROUTE, SIGNED_FILE] * 2


async def test_a_table_past_its_size_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("dfo._search.lookups.STAT_VAR_TABLE_MAX_BYTES", len(TABLE) - 1)
    server = Server(*served(TABLE))
    async with client_over(server) as client:
        with pytest.raises(ServerError) as caught:
            await client.lookup.stat_vars()
    assert caught.value.code == "response_too_large"


@pytest.mark.parametrize("step", ["hash", "read_stat_var_table", "select"])
async def test_a_deadline_that_passes_while_the_table_is_read_raises(
    monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """A step that ends past the deadline raises. The slow step moves a fake
    clock past it. `tests/search/test_stat_vars_deadline.py` covers the async
    client stopping its wait for a step still under way."""
    clock = [0.0]

    if step == "hash":

        def slow_hash(data: bytes, /) -> str:
            clock[0] += 10
            return sha256_digest(data)

        monkeypatch.setattr("dfo._search.lookups.sha256_digest", slow_hash)
    elif step == "read_stat_var_table":

        def slow_read(data: bytes, /) -> StatVarTable:
            clock[0] += 10
            return read_stat_var_table(data)

        monkeypatch.setattr("dfo._search.lookups.read_stat_var_table", slow_read)
    else:
        select = StatVarTable.select

        def slow_select(self: StatVarTable, **filters: str | None) -> object:
            clock[0] += 10
            return select(self, **filters)  # ty: ignore[invalid-argument-type]

        monkeypatch.setattr(StatVarTable, "select", slow_select)
    server = Server(*served(TABLE))
    async with client_over(server, clock=clock) as client:
        with pytest.raises(DfoTimeoutError) as caught:
            await client.lookup.stat_vars(timeout=5)
    assert caught.value.code == "deadline_exceeded"


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"origin": "dfo"}, ["DebtService_IDS", "ODA_Gross", "dfo/recipe"]),
        ({"origin": "un"}, ["Count_Person"]),
        (
            {"source": "source/WorldBank"},
            ["DebtService_IDS", "Count_Person", "dc/unnamed"],
        ),
        ({"dataset": "dataset/wdi"}, ["Count_Person", "dc/unnamed"]),
        (
            {"origin": "data_commons", "source": "source/WorldBank"},
            ["Count_Person", "dc/unnamed"],
        ),
        ({"origin": "un", "dataset": "dataset/wdi"}, ["Count_Person"]),
        ({"source": "source/IMF"}, []),
        ({"dataset": "dataset/weo"}, []),
    ],
    ids=[
        "origin",
        "second-origin",
        "source",
        "dataset",
        "origin-and-source",
        "origin-and-dataset",
        "held-source-without-rows",
        "held-dataset-without-rows",
    ],
)
async def test_the_filters_keep_the_rows_that_name_them(
    filters: dict[str, str], expected: list[str]
) -> None:
    server = Server(*served(TABLE))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars(**filters)  # ty: ignore[invalid-argument-type]
    assert listed.to_arrow().column("stat_var").to_pylist() == expected
    assert listed.complete
    assert listed.total == len(expected)


@pytest.mark.parametrize(
    "filters",
    [{}, {"dataset": "dataset/wdi"}, {"origin": "dfo"}, {"source": "source/IMF"}],
    ids=["whole", "with-an-unnamed-row", "every-row-named", "no-rows"],
)
async def test_every_list_carries_the_tables_gaps(filters: dict[str, str]) -> None:
    table = table_bytes(metadata={"gaps": ["labels_not_held", "a_new_gap"]})
    server = Server(*served(table))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars(**filters)  # ty: ignore[invalid-argument-type]
    assert listed.gaps == ("labels_not_held", "a_new_gap")


async def test_an_origin_the_deployment_does_not_serve_is_an_incomplete_list() -> None:
    table = table_bytes(metadata={"origins_served": ["dfo", "data_commons"]})
    server = Server(*served(table))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars(origin="un")
    assert len(listed) == 0
    assert (listed.complete, listed.total, listed.gaps) == (
        False,
        None,
        ("labels_not_held", "origin_not_served"),
    )


@pytest.mark.parametrize(
    ("filters", "named"),
    [
        ({"source": "source/WorldBnk"}, '"source/WorldBank"'),
        ({"dataset": "dataset/crss"}, '"dataset/crs"'),
        ({"dataset": "nothing/like/any"}, None),
    ],
    ids=["source", "dataset", "nothing-near"],
)
async def test_a_ref_the_table_does_not_hold_raises_with_the_nearest(
    filters: dict[str, str], named: str | None
) -> None:
    server = Server(*served(TABLE))
    async with client_over(server) as client:
        with pytest.raises(NotFoundError) as caught:
            await client.lookup.stat_vars(**filters)  # ty: ignore[invalid-argument-type]
    assert caught.value.code == "node_not_held"
    assert ("Did you mean" in str(caught.value)) is (named is not None)
    if named is not None:
        assert named in str(caught.value)


@pytest.mark.parametrize("missing", ["sources_held", "datasets_held"])
async def test_a_table_without_its_held_refs_refuses_only_the_filter_on_them(
    missing: str,
) -> None:
    table = table_bytes(metadata={missing: None})
    server = Server(*served(table), *served(table))
    name = missing.removesuffix("s_held")
    async with client_over(server) as client:
        assert len(await client.lookup.stat_vars()) == len(ROWS)
        with pytest.raises(ContractError) as caught:
            await client.lookup.stat_vars(**{name: "source/OECD"})  # ty: ignore[invalid-argument-type]
    assert caught.value.code == "contract_violation"


@pytest.mark.parametrize(
    "metadata",
    [{"built_from": None}, {"gaps": "labels_not_held"}, {"origins_served": [1]}],
    ids=["no-built-from", "gaps-not-a-list", "origin-not-a-string"],
)
async def test_a_table_whose_metadata_breaks_the_contract_is_refused(
    metadata: dict[str, object],
) -> None:
    table = table_bytes(metadata=metadata)
    server = Server(*served(table))
    async with client_over(server) as client:
        with pytest.raises(ContractError) as caught:
            await client.lookup.stat_vars()
    assert caught.value.code == "contract_violation"


@pytest.mark.parametrize(
    "filters",
    [{"origin": "dc"}, {"origin": "DFO"}, {"source": ""}, {"dataset": 3}],
    ids=["unknown-origin", "origin-case", "empty-source", "dataset-not-a-string"],
)
async def test_an_invalid_filter_raises_before_any_request(
    filters: dict[str, object],
) -> None:
    server = Server()
    async with client_over(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.lookup.stat_vars(**filters)  # ty: ignore[invalid-argument-type]
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


async def test_offline_raises_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DFO_OFFLINE", "1")
    server = Server()
    async with client_over(server) as client:
        with pytest.raises(NetworkError) as caught:
            await client.lookup.stat_vars()
    assert caught.value.code == "offline"
    assert server.requests == []


async def test_stat_vars_refuse_iteration_naming_the_converters() -> None:
    server = Server(*served(TABLE))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars()
    for attempt in (lambda: iter(listed), lambda: listed["name"]):
        with pytest.raises(TypeError, match=r"to_pandas\(\)"):
            attempt()


async def test_pandas_searches_the_names_and_explodes_the_datasets() -> None:
    server = Server(*served(TABLE))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars()
    frame = listed.to_pandas()
    found = frame[frame["name"].str.contains("debt service", case=False, na=False)]
    assert found["stat_var"].tolist() == ["DebtService_IDS"]
    assert len(frame.explode("datasets")) == 6
    assert listed.to_polars().height == len(ROWS)


async def test_the_conversions_carry_the_lists_state() -> None:
    table = table_bytes(metadata={"origins_served": ["dfo", "data_commons"]})
    server = Server(*served(table))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars(origin="un")
    state = {
        "complete": False,
        "gaps": ["labels_not_held", "origin_not_served"],
        "built_from": BUILT_FROM,
        "origins_served": ["dfo", "data_commons"],
    }
    assert listed.to_pandas().attrs == state
    for arrow in (listed.to_arrow(), pa.table(listed)):
        metadata = arrow.schema.metadata
        assert metadata[b"complete"] == b"false"
        assert {
            key: json.loads(metadata[key.encode()])
            for key in ("gaps", "built_from", "origins_served")
        } == {key: state[key] for key in ("gaps", "built_from", "origins_served")}
