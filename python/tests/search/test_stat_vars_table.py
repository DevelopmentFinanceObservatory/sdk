"""The StatVar table at full size: decoding and filtering stay within budget.

Building the 207,678-row table takes about a second, so the module builds it
once. The budgets are 200 ms to decode and a few tens of milliseconds to
filter on a laptop; each assertion allows five times that, so a slow CI runner
passes and a Python loop over the rows, about a hundred times slower, fails.
"""

import subprocess
import sys
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from dfo._core.errors import ContractError, NotFoundError
from dfo._search.stat_vars import read_stat_var_table
from tests._stat_vars import FULL_ROWS, ROWS, synthetic_table_bytes, table_bytes

_LIST = pa.list_(pa.string())


@pytest.fixture(scope="module")
def table() -> bytes:
    return synthetic_table_bytes()


def test_the_full_table_decodes_within_budget(table: bytes) -> None:
    started = time.perf_counter()
    held = read_stat_var_table(table)
    assert time.perf_counter() - started < 1.0
    assert held.table.num_rows == FULL_ROWS


@pytest.mark.parametrize(
    "filters",
    [
        {"origin": "un"},
        {"source": "source/Publisher007"},
        {"dataset": "dataset/entry_0042", "origin": "dfo"},
    ],
    ids=["origin", "source", "dataset-and-origin"],
)
def test_a_filter_on_the_full_table_runs_within_budget(
    table: bytes, filters: dict[str, str]
) -> None:
    held = read_stat_var_table(table)
    started = time.perf_counter()
    listed = held.select(**filters)  # ty: ignore[invalid-argument-type]
    assert time.perf_counter() - started < 0.25
    assert 0 < len(listed) < FULL_ROWS


def test_an_unknown_dataset_names_the_nearest_of_thousands_quickly(
    table: bytes,
) -> None:
    held = read_stat_var_table(table)
    started = time.perf_counter()
    with pytest.raises(NotFoundError) as caught:
        held.select(dataset="dataset/entry_O042")
    assert time.perf_counter() - started < 0.5
    assert '"dataset/entry_0042"' in str(caught.value)


def test_a_filter_matches_a_ref_outside_ascii() -> None:
    rows = [
        ("a", "A", ["dfo"], ["dataset/Société"], ["source/Société"]),
        ("b", "B", ["dfo"], ["dataset/Societe"], ["source/Societe"]),
    ]
    held = read_stat_var_table(
        table_bytes(
            rows,  # ty: ignore[invalid-argument-type]
            metadata={
                "sources_held": ["source/Société", "source/Societe"],
                "datasets_held": ["dataset/Société", "dataset/Societe"],
            },
        )
    )
    listed = held.select(source="source/Société", dataset="dataset/Société")
    assert listed.to_arrow().column("stat_var").to_pylist() == ["a"]


def test_a_filter_leaves_pandas_unimported(tmp_path: Path) -> None:
    """`pa.scalar` imports pandas to look for its types, a quarter of a second
    on the first filtered call; the filter builds its value without it."""
    table = tmp_path / "table.parquet"
    table.write_bytes(table_bytes())
    script = (
        "import sys\n"
        "from dfo._search.stat_vars import read_stat_var_table\n"
        f"held = read_stat_var_table(open({str(table)!r}, 'rb').read())\n"
        "held.select(origin='dfo', source='source/OECD', dataset='dataset/crs')\n"
        "print('pandas' in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert result.stdout.split() == ["False"]


def _rewritten(
    data: bytes, *, metadata: dict[str, str | None] | None = None, **columns: object
) -> bytes:
    """`data` with raw metadata values set (None drops a key) and columns
    replaced by Arrow arrays, each field nullable. A name ending in `+` appends
    a second column of that name."""
    table = pq.read_table(pa.BufferReader(data))
    held = {
        key.decode(): value.decode() for key, value in table.schema.metadata.items()
    }
    for key, value in (metadata or {}).items():
        if value is None:
            held.pop(key, None)
        else:
            held[key] = value
    for name, column in columns.items():
        assert isinstance(column, pa.Array)
        if name.endswith("+"):
            field = pa.field(name.removesuffix("+"), column.type)
            table = table.append_column(field, column)
            continue
        index = table.schema.get_field_index(name)
        table = table.set_column(index, pa.field(name, column.type), column)
    sink = pa.BufferOutputStream()
    pq.write_table(table.replace_schema_metadata(held), sink)
    return sink.getvalue().to_pybytes()


_ROWS = len(ROWS)


@pytest.mark.parametrize(
    ("raw", "complete"), [("true", True), ("false", False)], ids=["true", "false"]
)
def test_complete_reads_from_the_metadata(raw: str, complete: bool) -> None:
    held = read_stat_var_table(_rewritten(table_bytes(), metadata={"complete": raw}))
    assert held.complete is complete
    assert held.select(dataset="dataset/wdi").complete is complete


@pytest.mark.parametrize(
    ("metadata", "columns"),
    [
        ({"complete": None}, {}),
        ({"complete": "True"}, {}),
        ({"complete": "1"}, {}),
        ({}, {"origins": pa.array([["dfo"]] * (_ROWS - 1) + [None], _LIST)}),
        ({}, {"datasets": pa.array([None] + [[]] * (_ROWS - 1), _LIST)}),
        ({}, {"sources": pa.array([[]] * (_ROWS - 1) + [None], _LIST)}),
        ({}, {"stat_var": pa.array(["a"] * (_ROWS - 1) + [None], pa.string())}),
        ({}, {"origins": pa.array([["dfo", None]] * _ROWS, _LIST)}),
        ({}, {"datasets": pa.array([[]] * (_ROWS - 1) + [[None]], _LIST)}),
        ({}, {"sources": pa.array([[None, "source/UN"]] + [[]] * (_ROWS - 1), _LIST)}),
        ({}, {"origins": pa.array([[1]] * _ROWS, pa.list_(pa.int8()))}),
        ({}, {"stat_var+": pa.array(["a"] * _ROWS, pa.string())}),
        ({}, {"datasets": pa.array([["dataset/stray"]] * _ROWS, _LIST)}),
        ({}, {"sources": pa.array([[]] * (_ROWS - 1) + [["source/stray"]], _LIST)}),
    ],
    ids=[
        "complete-missing",
        "complete-capitalised",
        "complete-one",
        "null-origins",
        "null-datasets",
        "null-sources",
        "null-stat-var",
        "null-item-in-origins",
        "null-item-in-datasets",
        "null-item-in-sources",
        "list-of-integers",
        "stat-var-twice",
        "dataset-outside-datasets-held",
        "source-outside-sources-held",
    ],
)
def test_a_table_off_the_contract_shape_is_a_contract_violation(
    metadata: dict[str, str | None], columns: dict[str, pa.Array]
) -> None:
    data = _rewritten(table_bytes(), metadata=metadata, **columns)
    with pytest.raises(ContractError) as caught:
        read_stat_var_table(data)
    assert caught.value.code == "contract_violation"


def test_bytes_that_are_not_parquet_are_a_contract_violation() -> None:
    with pytest.raises(ContractError) as caught:
        read_stat_var_table(b"<html>not a table</html>")
    assert caught.value.code == "contract_violation"


def test_a_large_list_column_reads_as_a_list() -> None:
    large = pa.large_list(pa.string())
    data = _rewritten(
        table_bytes(),
        origins=pa.array([row[2] for row in ROWS], large),
        datasets=pa.array([row[3] for row in ROWS], large),
    )
    listed = read_stat_var_table(data).select(origin="dfo", dataset="dataset/crs")
    assert listed.to_arrow().column("stat_var").to_pylist() == ["ODA_Gross"]
