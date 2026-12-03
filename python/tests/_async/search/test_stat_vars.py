"""Tests for `lookup.stat_vars`: the requests a full list costs, the digest cache,
the local filters and their refusals.

`scripts/gen_sync.py` derives `tests/_sync/search/test_stat_vars.py` from this
file, so the sync client passes the same tests.
"""

from pathlib import Path

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    ServerError,
)
from dfo._datasets.cache import Cache
from dfo._datasets.fetch import Session
from dfo._http.transport import AsyncTransport
from tests._fetch_support import BASE, ORIGIN, Server, problem
from tests._stat_vars import (
    BUILT_FROM,
    ROWS,
    hex_of,
    redirect_to,
    served,
    table_bytes,
    table_path,
)

pytestmark = pytest.mark.anyio

TABLE = table_bytes()
ROUTE = f"GET {BASE}/graph/variables/table"
DIGEST_URL = f"GET {ORIGIN}{table_path(TABLE)}"


def client_over(server: Server, cache: Cache | None = None) -> AsyncClient:
    transport = AsyncTransport(
        base_url=BASE,
        api_key=False,
        max_retries=0,
        http_transport=httpx2.MockTransport(server),
    )
    return AsyncClient._over(Session(transport, cache))


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


@pytest.fixture
def cache(tmp_path: Path) -> Cache:
    return Cache(tmp_path)


async def test_a_full_list_costs_two_requests_cold_and_one_warm(cache: Cache) -> None:
    server = Server(redirect_to(TABLE), served(TABLE), redirect_to(TABLE))
    async with client_over(server, cache) as client:
        cold = await client.lookup.stat_vars()
        warm = await client.lookup.stat_vars()
    assert server.calls() == [ROUTE, DIGEST_URL, ROUTE]
    for listed in (cold, warm):
        assert len(listed) == listed.total == len(ROWS)
        assert listed.complete
        assert listed.built_from == BUILT_FROM
        assert listed.origins_served == ("dfo", "data_commons", "un")
        assert listed.to_arrow().column_names == [
            "stat_var",
            "name",
            "origins",
            "datasets",
            "sources",
        ]
        assert listed.to_arrow().column("stat_var").to_pylist() == [
            row[0] for row in ROWS
        ]


async def test_a_filtered_call_reads_the_cached_table_too(cache: Cache) -> None:
    server = Server(redirect_to(TABLE), served(TABLE), redirect_to(TABLE))
    async with client_over(server, cache) as client:
        await client.lookup.stat_vars()
        listed = await client.lookup.stat_vars(origin="dfo")
    assert server.calls() == [ROUTE, DIGEST_URL, ROUTE]
    assert len(listed) == 3


async def test_a_new_digest_downloads_the_new_table(cache: Cache) -> None:
    newer = table_bytes(ROWS[:2])
    server = Server(
        redirect_to(TABLE), served(TABLE), redirect_to(newer), served(newer)
    )
    async with client_over(server, cache) as client:
        await client.lookup.stat_vars()
        listed = await client.lookup.stat_vars()
    assert server.calls()[3] == f"GET {ORIGIN}{table_path(newer)}"
    assert len(listed) == 2


async def test_a_gone_digest_follows_the_redirect_once_more(cache: Cache) -> None:
    newer = table_bytes(ROWS[:2])
    server = Server(
        redirect_to(TABLE), problem(404, "not_found"), redirect_to(newer), served(newer)
    )
    async with client_over(server, cache) as client:
        listed = await client.lookup.stat_vars()
    assert server.calls() == [
        ROUTE,
        DIGEST_URL,
        ROUTE,
        f"GET {ORIGIN}{table_path(newer)}",
    ]
    assert len(listed) == 2


async def test_a_digest_gone_twice_raises() -> None:
    server = Server(
        redirect_to(TABLE),
        problem(404, "not_found"),
        redirect_to(TABLE),
        problem(404, "not_found"),
    )
    async with client_over(server) as client:
        with pytest.raises(NotFoundError):
            await client.lookup.stat_vars()
    assert len(server.requests) == 4


async def test_bytes_that_miss_their_digest_are_refused_and_not_cached(
    cache: Cache,
) -> None:
    tampered = table_bytes(ROWS[:1])
    server = Server(redirect_to(TABLE), served(tampered), served(tampered))
    async with client_over(server, cache) as client:
        with pytest.raises(ServerError) as caught:
            await client.lookup.stat_vars()
    assert caught.value.code == "digest_mismatch"
    assert cache.get_bytes(f"sha256:{hex_of(TABLE)}") is None


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (served(TABLE), "unexpected_response"),
        (httpx2.Response(303), "unexpected_response"),
        (
            httpx2.Response(303, headers={"location": "/api/v1/graph/variables/table"}),
            "contract_violation",
        ),
        (
            httpx2.Response(
                303,
                headers={
                    "location": f"https://elsewhere.example.org{table_path(TABLE)}"
                },
            ),
            "contract_violation",
        ),
    ],
    ids=["no-redirect", "no-location", "no-digest", "other-origin"],
)
async def test_a_redirect_without_a_digest_url_is_refused(
    response: httpx2.Response, code: str
) -> None:
    server = Server(response)
    async with client_over(server) as client:
        with pytest.raises(ContractError) as caught:
            await client.lookup.stat_vars()
    assert caught.value.code == code
    assert len(server.requests) == 1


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
    server = Server(redirect_to(TABLE), served(TABLE))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars(**filters)  # ty: ignore[invalid-argument-type]
    assert listed.to_arrow().column("stat_var").to_pylist() == expected
    assert listed.complete
    assert listed.total == len(expected)


@pytest.mark.parametrize(
    ("filters", "gaps"),
    [
        ({}, ("labels_not_held",)),
        ({"dataset": "dataset/wdi"}, ("labels_not_held",)),
        ({"origin": "dfo"}, ()),
    ],
    ids=["whole", "with-an-unnamed-row", "every-row-named"],
)
async def test_labels_not_held_stays_while_a_kept_row_has_no_name(
    filters: dict[str, str], gaps: tuple[str, ...]
) -> None:
    server = Server(redirect_to(TABLE), served(TABLE))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars(**filters)  # ty: ignore[invalid-argument-type]
    assert listed.gaps == gaps


async def test_an_origin_the_deployment_does_not_serve_is_an_incomplete_list() -> None:
    table = table_bytes(metadata={"origins_served": ["dfo", "data_commons"]})
    server = Server(redirect_to(table), served(table))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars(origin="un")
    assert len(listed) == 0
    assert (listed.complete, listed.total, listed.gaps) == (
        False,
        None,
        ("origin_not_served",),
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
    server = Server(redirect_to(TABLE), served(TABLE))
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
    server = Server(
        redirect_to(table), served(table), redirect_to(table), served(table)
    )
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
    server = Server(redirect_to(table), served(table))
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
    monkeypatch: pytest.MonkeyPatch, cache: Cache
) -> None:
    monkeypatch.setenv("DFO_OFFLINE", "1")
    server = Server()
    async with client_over(server, cache) as client:
        with pytest.raises(NetworkError) as caught:
            await client.lookup.stat_vars()
    assert caught.value.code == "offline"
    assert server.requests == []


async def test_stat_vars_refuse_iteration_naming_the_converters() -> None:
    server = Server(redirect_to(TABLE), served(TABLE))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars()
    for attempt in (lambda: iter(listed), lambda: listed["name"]):
        with pytest.raises(TypeError, match=r"to_pandas\(\)"):
            attempt()


async def test_pandas_searches_the_names_and_explodes_the_datasets() -> None:
    server = Server(redirect_to(TABLE), served(TABLE))
    async with client_over(server) as client:
        listed = await client.lookup.stat_vars()
    frame = listed.to_pandas()
    found = frame[frame["name"].str.contains("debt service", case=False, na=False)]
    assert found["stat_var"].tolist() == ["DebtService_IDS"]
    assert len(frame.explode("datasets")) == 6
    assert listed.to_polars().height == len(ROWS)
