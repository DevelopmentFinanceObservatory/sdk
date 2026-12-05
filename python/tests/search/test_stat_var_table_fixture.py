"""Read the StatVar table the API's own writer encoded, which the TypeScript tests
read too, so both clients decode the server's bytes alike."""

import hashlib
from pathlib import Path

import pytest

from dfo._core.errors import NotFoundError
from dfo._search.stat_vars import read_stat_var_table

_TABLE = (
    Path(__file__).resolve().parents[3]
    / "typescript"
    / "test"
    / "data"
    / "stat-var-table.parquet"
)
_DIGEST = "c2e0fc548fc4f68878fc5ca61d19bc161bb42a07810261fb1bc604837db7dbba"


@pytest.fixture(scope="module")
def data() -> bytes:
    data = _TABLE.read_bytes()
    assert hashlib.sha256(data).hexdigest() == _DIGEST
    return data


def test_the_api_writers_table_reads_with_its_rows_and_metadata(data: bytes) -> None:
    held = read_stat_var_table(data)
    assert held.table.to_pylist() == [
        {
            "stat_var": "Amount_Disbursed_ODA",
            "name": "ODA disbursed",
            "origins": ["dfo"],
            "datasets": ["dc/d/OECD_CRS"],
            "sources": ["dc/s/OECD"],
        },
        {
            "stat_var": "Count_Person",
            "name": "Population",
            "origins": ["dfo", "data_commons", "un"],
            "datasets": ["dc/d/UN_WPP", "dc/d/WorldBank_WDI"],
            "sources": ["dc/s/UnitedNations", "dc/s/WorldBank"],
        },
        {
            "stat_var": "Debt_Service_Ratio",
            "name": None,
            "origins": ["dfo"],
            "datasets": ["ledger/LedgerDebt"],
            "sources": [],
        },
        {
            "stat_var": "sdg/SI_POV_DAY1",
            "name": "Poverty headcount at $2.15",
            "origins": ["un"],
            "datasets": [],
            "sources": [],
        },
    ]
    assert held.gaps == ("labels_not_held",)
    assert held.origins_served == ("dfo", "data_commons", "un")
    assert held.sources_held == {
        "dc/s/OECD",
        "dc/s/UnitedNations",
        "dc/s/WorldBank",
        "dc/s/Empty",
    }
    assert held.datasets_held == {
        "dc/d/OECD_CRS",
        "dc/d/UN_WPP",
        "dc/d/WorldBank_WDI",
        "ledger/LedgerDebt",
        "dc/d/Empty",
    }
    assert dict(held.built_from) == {
        "origin_catalogue": "cat-fixture",
        "coverage_index": "cov-fixture",
        "code_index": "idx-fixture",
        "graph_release": "rel-fixture",
    }
    assert held.complete


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"origin": "un"}, ["Count_Person", "sdg/SI_POV_DAY1"]),
        ({"dataset": "ledger/LedgerDebt"}, ["Debt_Service_Ratio"]),
        ({"source": "dc/s/Empty"}, []),
    ],
    ids=["origin", "dataset", "held-source-without-rows"],
)
def test_the_api_writers_table_filters(
    data: bytes, filters: dict[str, str], expected: list[str]
) -> None:
    listed = read_stat_var_table(data).select(**filters)  # ty: ignore[invalid-argument-type]
    assert listed.to_arrow().column("stat_var").to_pylist() == expected
    assert listed.complete
    assert listed.gaps == ("labels_not_held",)


def test_the_api_writers_table_names_no_unknown_dataset(data: bytes) -> None:
    with pytest.raises(NotFoundError) as caught:
        read_stat_var_table(data).select(dataset="dc/d/Unknown")
    assert caught.value.code == "node_not_held"
