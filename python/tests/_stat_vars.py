"""StatVar tables built in the tests, in the shape `GET /graph/variables/table`
serves, and the 200 and 304 responses that serve them.

Nothing here awaits, so the async tests and the sync tests generated from them
use the same helpers.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence

import httpx2
import pyarrow as pa
import pyarrow.parquet as pq

_STRINGS = pa.list_(pa.field("element", pa.string(), nullable=False))

SCHEMA = pa.schema(
    [
        pa.field("stat_var", pa.string(), nullable=False),
        pa.field("name", pa.string()),
        pa.field("origins", _STRINGS, nullable=False),
        pa.field("datasets", _STRINGS, nullable=False),
        pa.field("sources", _STRINGS, nullable=False),
    ]
)

type Row = tuple[str, str | None, list[str], list[str], list[str]]

ROWS: list[Row] = [
    (
        "DebtService_IDS",
        "Debt service on external debt",
        ["dfo"],
        ["dataset/ids"],
        ["source/WorldBank"],
    ),
    (
        "ODA_Gross",
        "ODA, gross disbursements",
        ["dfo"],
        ["dataset/crs"],
        ["source/OECD"],
    ),
    (
        "Count_Person",
        "Population",
        ["data_commons", "un"],
        ["dataset/wdi", "dataset/un_pop"],
        ["source/WorldBank", "source/UN"],
    ),
    ("dc/unnamed", None, ["data_commons"], ["dataset/wdi"], ["source/WorldBank"]),
    ("dfo/recipe", "Net ODA, constant", ["dfo"], [], []),
]

BUILT_FROM = {
    "origin_catalogue": "cat_1",
    "coverage_index": "cov_1",
    "code_index": "ci_1",
}
SOURCES_HELD = ["source/OECD", "source/UN", "source/WorldBank", "source/IMF"]
DATASETS_HELD = [
    "dataset/crs",
    "dataset/ids",
    "dataset/un_pop",
    "dataset/wdi",
    "dataset/weo",
]


def table_bytes(
    rows: Sequence[Row] = ROWS, *, metadata: Mapping[str, object | None] | None = None
) -> bytes:
    """A StatVar table of `rows` as Parquet bytes. `metadata` overrides the
    default key-value metadata, each value JSON-encoded, and None drops a key."""
    held: dict[str, object | None] = {
        "built_from": BUILT_FROM,
        "gaps": ["labels_not_held"],
        "origins_served": ["dfo", "data_commons", "un"],
        "sources_held": SOURCES_HELD,
        "datasets_held": DATASETS_HELD,
        "complete": True,
    } | dict(metadata or {})
    columns = list(zip(*rows, strict=True)) if rows else [[]] * 5
    table = pa.Table.from_arrays(
        [
            pa.array(list(column), field.type)
            for column, field in zip(columns, SCHEMA, strict=True)
        ],
        schema=SCHEMA.with_metadata(
            {key: json.dumps(value) for key, value in held.items() if value is not None}
        ),
    )
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression="snappy")
    return sink.getvalue().to_pybytes()


def hex_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def etag_of(data: bytes) -> str:
    """The weak `ETag` the route answers for the table `data`."""
    return f'W/"{hex_of(data)}"'


def served(data: bytes, *, etag: str | None = "") -> httpx2.Response:
    """The 200 `GET /graph/variables/table` answers for the table `data`, with
    the `ETag` naming its digest, or `etag` when given, or none for None."""
    headers = {
        "content-type": "application/vnd.apache.parquet",
        "cache-control": "public, max-age=60",
    }
    if etag is not None:
        headers["etag"] = etag or etag_of(data)
    return httpx2.Response(200, headers=headers, content=data)


def not_modified(etag: str | None) -> httpx2.Response:
    """The 304 the route answers when `If-None-Match` names the current table,
    with the `ETag` `etag`, or none for None."""
    headers = {"cache-control": "public, max-age=60"}
    if etag is not None:
        headers["etag"] = etag
    return httpx2.Response(304, headers=headers)


# The StatVars the dfo-dev build served, the size the timing tests read.
FULL_ROWS = 207_678

_DATASETS = [f"dataset/entry_{n:04d}" for n in range(2000)]
_SOURCES = [f"source/Publisher{n:03d}" for n in range(120)]


def synthetic_table_bytes(rows: int = FULL_ROWS) -> bytes:
    """A StatVar table of `rows` rows in the shape the server writes: dcids in
    order, names of about 60 characters with every 250th null, one or two
    origins, none to three of 2,000 datasets and one or two of 120 sources,
    dictionary-encoded and snappy-compressed, as the server writes it."""
    import numpy as np  # noqa: PLC0415 - only the timing tests need it

    index = np.arange(rows)
    names = [
        None if n % 250 == 0 else f"Share of external debt service held by sector {n}"
        for n in index.tolist()
    ]
    table = pa.Table.from_arrays(
        [
            pa.array([f"dc/topic/Variable_{n:07d}" for n in index.tolist()]),
            pa.array(names, pa.string()),
            _lists(rows, ["dfo", "data_commons", "un"], widths=(1, 2), stride=1),
            _lists(rows, _DATASETS, widths=(0, 1, 2, 3), stride=7),
            _lists(rows, _SOURCES, widths=(1, 2), stride=13),
        ],
        schema=SCHEMA.with_metadata(
            {
                "built_from": json.dumps(BUILT_FROM),
                "gaps": json.dumps(["labels_not_held"]),
                "origins_served": json.dumps(["dfo", "data_commons", "un"]),
                "sources_held": json.dumps(_SOURCES),
                "datasets_held": json.dumps(_DATASETS),
                "complete": "true",
            }
        ),
    )
    sink = pa.BufferOutputStream()
    pq.write_table(
        table,
        sink,
        row_group_size=1 << 20,
        use_dictionary=True,
        compression="snappy",
        write_statistics=False,
    )
    return sink.getvalue().to_pybytes()


def _lists(
    rows: int, values: list[str], *, widths: tuple[int, ...], stride: int
) -> pa.Array:
    """A list column: row i holds `widths[i % len(widths)]` of `values`, picked
    by `stride`, so the column repeats values as a served one does."""
    import numpy as np  # noqa: PLC0415 - only the timing tests need it

    sizes = np.resize(np.array(widths, np.int32), rows)
    offsets = np.concatenate([[0], np.cumsum(sizes)]).astype(np.int32)
    picks = (np.arange(offsets[-1], dtype=np.int64) * stride) % len(values)
    flat = pa.array(values, pa.string()).take(pa.array(picks))
    return pa.ListArray.from_arrays(pa.array(offsets), flat, type=_STRINGS)
