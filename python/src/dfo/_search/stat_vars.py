"""Every StatVar DFO Search serves, read from the server's StatVar table.

`GET /graph/variables/table` serves a Parquet file whose weak `ETag` names the
sha256 of its bytes, with one row per StatVar in dcid order. Its columns are
`stat_var`, `name`, `origins`, `datasets` and `sources`, and its key-value
metadata holds `built_from`, `gaps`, `origins_served`, `complete`,
`sources_held` and `datasets_held`, each as JSON text.
`read_stat_var_table` decodes the file and `StatVarTable.select` applies the
`origin`, `source` and `dataset` filters locally, with pyarrow compute, so a
filtered list cannot disagree with the whole one.

Both clients call this module. It is sync and works on local bytes only. It
imports pyarrow inside the functions that read or filter a table, so
`import dfo` stays light.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal, Never

from dfo._core.codes import CONTRACT_VIOLATION, INVALID_ARGUMENT
from dfo._core.errors import NotFoundError, client_error
from dfo._core.nearest import nearest
from dfo._core.text import cited, single_line

if TYPE_CHECKING:
    import pandas
    import polars
    import pyarrow as pa

# The table's type. An alias's value is evaluated only when read, so
# `typing.get_type_hints(StatVars)` resolves `_table` without importing pyarrow.
type _ArrowTable = pa.Table

type StatVarOrigin = Literal["dfo", "data_commons", "un"]
"""An origin group a StatVar is served under: DFO's own variables, Data
Commons' base variables, or the UN System's."""

ORIGINS: Final[tuple[StatVarOrigin, ...]] = ("dfo", "data_commons", "un")

# The table's columns, in order, as `StatVars.to_arrow` returns them.
COLUMNS: Final = ("stat_var", "name", "origins", "datasets", "sources")

# The gap a list filtered to an origin the deployment does not serve carries.
ORIGIN_NOT_SERVED: Final = "origin_not_served"

_NOT_A_FRAME = (
    "StatVars is a table. Use stat_vars.to_pandas(), stat_vars.to_polars(), "
    "or stat_vars.to_arrow()."
)


def check_filters(*, origin: object, source: object, dataset: object) -> None:
    """Refuse a filter the table cannot hold before any request.

    Raises:
        InvalidRequestError: `origin` is not None or one of `dfo`,
            `data_commons` and `un`, or `source` or `dataset` is not None or a
            non-empty string (`invalid_argument`).
    """
    if origin is not None and origin not in ORIGINS:
        raise client_error(
            INVALID_ARGUMENT,
            f"origin is one of {', '.join(map(cited, ORIGINS))}, or None for "
            f"every origin, not {cited(origin)}",
        )
    for name, value in (("source", source), ("dataset", dataset)):
        if value is not None and (not isinstance(value, str) or not value):
            raise client_error(
                INVALID_ARGUMENT,
                f"{name} is a non-empty string, a ref from the table's "
                f"{name}s column, or None, not {cited(value)}",
            )


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class StatVars:
    """Every StatVar DFO Search serves, or those a filter keeps, as a table.

    One row per StatVar, in dcid order, with the columns `stat_var` (its dcid),
    `name` (its label, null where no table DFO holds names it), and the list
    columns `origins`, `datasets` and `sources`: the origin groups serving it
    (`dfo`, `data_commons`, `un`), the dataset refs holding it, and the source
    dcids those datasets sit under. `datasets` is empty for a StatVar no dataset
    holds, such as a conversion recipe.

    A StatVars holds no Python rows. Convert it with `to_pandas()`,
    `to_polars()` or `to_arrow()`. `len()` counts the StatVars.

    Attributes:
        complete: Whether the rows are the whole list the filters ask for.
            False when the server marks the table incomplete, or when the list
            is filtered to an origin the deployment does not serve, which
            `gaps` names as `origin_not_served`.
        gaps: The codes of each way the list falls short. They are the
            table's gaps, which every filtered list keeps, then
            `origin_not_served` where it applies. `labels_not_held` says some
            names are null because no table DFO holds in memory names those
            StatVars.
        built_from: The builds the table was read from, by table name:
            `origin_catalogue`, `coverage_index` and `code_index`.
        origins_served: The origin groups the deployment serves, a subset of
            `dfo`, `data_commons` and `un` in that order.
    """

    complete: bool
    gaps: tuple[str, ...]
    built_from: Mapping[str, str]
    origins_served: tuple[str, ...]
    _table: _ArrowTable

    @property
    def total(self) -> int | None:
        """How many StatVars the list holds, or None when it is not complete."""
        return self._table.num_rows if self.complete else None

    def __len__(self) -> int:
        """The number of StatVars in the table."""
        return self._table.num_rows

    def __iter__(self) -> Never:
        """Refuse, naming the conversions, since a StatVars holds no Python rows."""
        raise TypeError(_NOT_A_FRAME)

    def __getitem__(self, key: object, /) -> Never:
        """Refuse, naming the conversions, since a StatVars holds no Python columns."""
        raise TypeError(_NOT_A_FRAME)

    def to_arrow(self) -> pa.Table:
        """The table as a `pyarrow.Table`, its state in the schema metadata.

        The metadata holds `complete` as `true` or `false`, and `gaps`,
        `built_from` and `origins_served` as JSON text, the keys and encoding
        of the server's table.
        """
        return self._table.replace_schema_metadata(
            {
                "complete": "true" if self.complete else "false",
                "gaps": json.dumps(list(self.gaps)),
                "built_from": json.dumps(dict(self.built_from)),
                "origins_served": json.dumps(list(self.origins_served)),
            }
        )

    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object:
        """A fresh Arrow C stream of the table, read by pandas, polars and DuckDB."""
        return self.to_arrow().__arrow_c_stream__(requested_schema)

    def to_pandas(self) -> pandas.DataFrame:
        """The table as a pandas DataFrame, each list column a column of arrays,
        with `complete`, `gaps`, `built_from` and `origins_served` in `attrs`.

        `df.explode("datasets")` gives one row per StatVar and dataset. A merge
        or a concat drops `attrs`. The state stays on the StatVars.

        Raises:
            ImportError: pandas is not installed.
        """
        try:
            import pandas  # noqa: F401, PLC0415 - an optional extra, imported on use
        except ImportError as error:
            raise ImportError(
                "to_pandas() needs pandas: pip install 'development-finance[pandas]'"
            ) from error
        frame = self._table.to_pandas()
        frame.attrs.update(
            complete=self.complete,
            gaps=list(self.gaps),
            built_from=dict(self.built_from),
            origins_served=list(self.origins_served),
        )
        return frame

    def to_polars(self) -> polars.DataFrame:
        """The table as a polars DataFrame, each list column a list column.

        Raises:
            ImportError: polars is not installed.
        """
        try:
            import polars  # noqa: PLC0415 - an optional extra, imported on use
        except ImportError as error:
            raise ImportError(
                "to_polars() needs polars: pip install 'development-finance[polars]'"
            ) from error
        frame = polars.from_arrow(self._table)
        assert isinstance(frame, polars.DataFrame)
        return frame

    def __str__(self) -> str:
        rows = self._table.num_rows
        count = f"{rows:,} {'StatVar' if rows == 1 else 'StatVars'}"
        state = "complete" if self.complete else "incomplete"
        gaps = f"; gaps: {', '.join(self.gaps)}" if self.gaps else ""
        return single_line(f"{count}, {state}{gaps}")

    def __repr__(self) -> str:
        return f"StatVars({self})"


@dataclass(frozen=True, slots=True)
class StatVarTable:
    """The decoded StatVar table, before any filter.

    `sources_held` and `datasets_held` are None for a table that does not list
    them, whose `select` refuses a `source` or `dataset` filter.
    """

    table: _ArrowTable
    built_from: Mapping[str, str]
    gaps: tuple[str, ...]
    origins_served: tuple[str, ...]
    complete: bool
    sources_held: frozenset[str] | None
    datasets_held: frozenset[str] | None

    def select(
        self,
        *,
        origin: StatVarOrigin | None = None,
        source: str | None = None,
        dataset: str | None = None,
    ) -> StatVars:
        """The StatVars the filters keep, all of them together.

        An origin the deployment does not serve keeps no rows and marks the list
        incomplete with the gap `origin_not_served`, after the table's gaps. A
        source or dataset the table holds that no row names keeps no rows, and
        the list is as complete as the table. Every list keeps the table's
        gaps, `labels_not_held` included.

        Raises:
            NotFoundError: The table holds no such source or dataset
                (`node_not_held`), naming the nearest it holds.
            ContractError: A `source` or `dataset` filter on a table that lists
                no `sources_held` or `datasets_held` (`contract_violation`).
        """
        table, complete, gaps = self.table, self.complete, self.gaps
        for name, value, held in (
            ("source", source, self.sources_held),
            ("dataset", dataset, self.datasets_held),
        ):
            if value is not None:
                _check_held(name, value, held)
        if origin is not None and origin not in self.origins_served:
            table = table.slice(0, 0)
            complete = False
            if ORIGIN_NOT_SERVED not in gaps:
                gaps = (*gaps, ORIGIN_NOT_SERVED)
        else:
            for column, value in (
                ("origins", origin),
                ("sources", source),
                ("datasets", dataset),
            ):
                if value is not None:
                    table = _rows_naming(table, column, value)
        return StatVars(
            complete=complete,
            gaps=gaps,
            built_from=self.built_from,
            origins_served=self.origins_served,
            _table=table,
        )


def _check_held(name: str, value: str, held: frozenset[str] | None) -> None:
    if held is None:
        raise client_error(
            CONTRACT_VIOLATION,
            f"The StatVar table lists no {name}s_held, so a {name} it holds no "
            f"rows for cannot be told from one it does not know; upgrade the "
            f"server, or filter the table's {name}s column yourself",
        )
    if value in held:
        return
    near = nearest(value, _within_reach(value, held))
    hint = f" Did you mean {cited(near)}?" if near is not None else ""
    raise NotFoundError(
        f"The StatVar table holds no {name} {cited(value)}.{hint}",
        code="node_not_held",
    )


def _within_reach(word: str, names: Iterable[str]) -> list[str]:
    """The names whose length lies within `nearest`'s reach of `word`'s, sorted,
    since no other name can be the nearest and the edit distance is slow."""
    reach = max(1, len(word) // 3)
    return sorted(name for name in names if abs(len(name) - len(word)) <= reach)


def _rows_naming(table: pa.Table, column: str, value: str) -> pa.Table:
    """The rows of `table` whose list `column` holds `value`, in their order."""
    import pyarrow.compute as pc  # noqa: PLC0415 - pyarrow loads on first use

    lists = table.column(column).combine_chunks()
    flat = pc.call_function("list_flatten", [lists])
    named = pc.call_function("equal", [flat, _string_scalar(value)])
    parents = pc.call_function("list_parent_indices", [lists])
    return table.take(parents.filter(named).unique())


def _string_scalar(value: str) -> pa.Scalar:
    """`value` as an Arrow string scalar, built from its UTF-8 bytes.

    `pa.scalar` and `pa.array` look for pandas types in what they convert, which
    imports pandas when it is installed, adding a quarter of a second to the
    first filtered call. Buffers carry no Python objects to look at.
    """
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

    data = value.encode()
    offsets = pa.py_buffer(struct.pack("<ii", 0, len(data)))
    return pa.Array.from_buffers(pa.string(), 1, [None, offsets, pa.py_buffer(data)])[0]


def read_stat_var_table(data: bytes, /) -> StatVarTable:
    """The StatVar table the Parquet `data` holds, its schema metadata read.

    Columns other than `COLUMNS` are dropped, and the table keeps no metadata.

    Raises:
        ContractError: `data` is not Parquet, lacks a column, holds it
            twice or as another type, has a null `stat_var`, `origins`,
            `datasets` or `sources`, or a null item in one of the last three, or
            a row naming a dataset or source its `datasets_held` or
            `sources_held` lacks, or its metadata lacks `built_from`, `gaps`,
            `origins_served` or a `complete` of `true` or `false`, or holds
            one, or `sources_held` or `datasets_held`, as another JSON type
            (`contract_violation`).
    """
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use
    import pyarrow.compute as pc  # noqa: PLC0415 - pyarrow loads on first use
    import pyarrow.parquet as pq  # noqa: PLC0415 - pyarrow loads on first use

    try:
        # One thread: threaded reads under pyarrow 26 hung now and then, and
        # one thread decodes the whole table in tens of milliseconds.
        table = pq.ParquetFile(pa.BufferReader(data)).read(use_threads=False)
    except (pa.ArrowException, OSError) as error:
        raise _refused(f"is not a Parquet file ({error})") from error
    for name in COLUMNS:
        count = table.column_names.count(name)
        if count != 1:
            raise _refused(f"has {count or 'no'} {name} columns")
        field = table.schema.field(name)
        kind = field.type
        if name in ("stat_var", "name"):
            fits = pa.types.is_string(kind) or pa.types.is_large_string(kind)
        else:
            fits = (
                pa.types.is_list(kind) or pa.types.is_large_list(kind)
            ) and pa.types.is_string(kind.value_type)
        if not fits:
            raise _refused(f"holds {name} as {kind}")
    metadata = table.schema.metadata or {}
    table = table.select(list(COLUMNS)).replace_schema_metadata(None)
    for name in ("stat_var", "origins", "datasets", "sources"):
        if table.column(name).null_count:
            raise _refused(f"has a row with no {name}")
    for name in ("origins", "datasets", "sources"):
        if pc.call_function("list_flatten", [table.column(name)]).null_count:
            raise _refused(f"has a null item in a row's {name}")
    complete = metadata.get(b"complete")
    if complete not in (b"true", b"false"):
        raise _refused("names no complete of true or false")
    built_from = _meta(metadata, "built_from", dict)
    if built_from is None or not all(
        isinstance(value, str) for value in built_from.values()
    ):
        raise _refused("names no built_from object of strings")
    gaps = _strings(metadata, "gaps", required=True)
    origins_served = _strings(metadata, "origins_served", required=True)
    sources_held = _strings(metadata, "sources_held", required=False)
    datasets_held = _strings(metadata, "datasets_held", required=False)
    assert gaps is not None and origins_served is not None
    for name, held in (("datasets", datasets_held), ("sources", sources_held)):
        if held is not None:
            _check_rows_held(table.column(name), name, held)
    return StatVarTable(
        table=table,
        built_from=MappingProxyType(built_from),
        gaps=tuple(gaps),
        origins_served=tuple(origins_served),
        complete=complete == b"true",
        sources_held=None if sources_held is None else frozenset(sources_held),
        datasets_held=None if datasets_held is None else frozenset(datasets_held),
    )


def _check_rows_held(column: pa.ChunkedArray, name: str, held: Iterable[str]) -> None:
    """Refuse a row's `name` list that holds a ref outside `held`.

    Arrow finds the distinct refs, a few thousand in a table of 200,000 rows,
    and Python checks only those. A lookup array built with `pa.array` would
    import pandas, as `_string_scalar` explains.

    Raises:
        ContractError: A row names a ref the table's `{name}_held` lacks.
    """
    import pyarrow.compute as pc  # noqa: PLC0415 - pyarrow loads on first use

    refs = pc.call_function("unique", [pc.call_function("list_flatten", [column])])
    stray = sorted(set(refs.to_pylist()) - set(held))
    if stray:
        raise _refused(
            f"has a row naming {cited(stray[0])} in {name}, which its {name}_held lacks"
        )


def _meta[T](metadata: Mapping[bytes, bytes], key: str, kind: type[T]) -> T | None:
    """The JSON value `key` holds in `metadata`, or None when absent.

    Raises:
        ContractError: The value is not JSON of type `kind`.
    """
    text = metadata.get(key.encode())
    if text is None:
        return None
    try:
        value = json.loads(text)
    except ValueError as error:
        raise _refused(f"holds {key} as text that is not JSON") from error
    if not isinstance(value, kind):
        raise _refused(f"holds {key} as JSON of another type")
    return value


def _strings(
    metadata: Mapping[bytes, bytes], key: str, *, required: bool
) -> list[str] | None:
    """The JSON array of strings `key` holds in `metadata`, or None when absent
    and not `required`.

    Raises:
        ContractError: The value is absent and `required`, or is not a JSON
            array of strings.
    """
    value = _meta(metadata, key, list)
    if value is None:
        if required:
            raise _refused(f"names no {key}")
        return None
    if not all(isinstance(item, str) for item in value):
        raise _refused(f"holds {key} with an item that is not a string")
    return value


def _refused(problem: str) -> Exception:
    return client_error(CONTRACT_VIOLATION, f"The StatVar table {problem}")
