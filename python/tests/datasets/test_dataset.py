"""Datasets from fetched members: provenance, stacking, conversions, display and saving."""

import copy
import json
import math
import pickle
import struct
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import dfo._datasets.dataset as dataset_module
from dfo._core.errors import ContractError, DfoError
from dfo._core.parse import parse_parts
from dfo._core.refs import (
    DatasetRef,
    DerivedMember,
    DerivedRefMember,
    Groupby,
    Member,
    ResolvedPeriod,
)
from dfo._core.types import (
    Assumption,
    CandidatesPart,
    DefinitePart,
    Departure,
    FormatError,
    Gap,
    Layout,
    Rendering,
    RequestedOperation,
)
from dfo._datasets.bundle import BundleError
from dfo._datasets.bundle import load as load_saved
from dfo._datasets.cache import sha256_digest
from dfo._datasets.dataset import (
    Dataset,
    FetchedMember,
    LeftOutSeries,
    LeftOutStep,
    PartyTotalsLeftOut,
    SummedReading,
    build_dataset,
    derived_dataset,
    in_reading_order,
)
from tests._data import DATA, load
from tests._datasets import PARQUET, manifest, other_member, recorded_member, scenario
from tests._fetch_support import FakeCache
from tests.contract.test_replay import (
    BASE_URLS,
    SCENARIOS,
    Clock,
    Exchanges,
    Pollers,
    _client,
    _run,
)
from tests.rule_vectors import ids, vectors

EXPECTED = scenario()["expect"][0]["dataset"]
AID_TYPE = Assumption(
    kind="declared_default",
    binding_ref="how:dac2aAidType",
    text="official development assistance",
    refs=("DAC2aAidType206",),
)


FETCHED = datetime(2026, 11, 13, 9, 14, 5, tzinfo=UTC)
LATER = datetime(2026, 11, 13, 10, 0, 0, tzinfo=UTC)
QUESTION = "Germany's \"ODA\" to Côte d'Ivoire"


def built(*members: FetchedMember, layout: Layout = "long") -> Dataset:
    """A complete, fresh dataset of `members`, or of the recorded member."""
    return build_dataset(
        members or [recorded_member()],
        layout=layout,
        complete=True,
        missing=(),
        stale=False,
    )


def with_retention(
    member: FetchedMember, retention: dict[str, object]
) -> FetchedMember:
    body = copy.deepcopy(dict(member.manifest))
    body["retention"] = retention
    return replace(member, manifest=body)


def _parquet(table: pa.Table) -> bytes:
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink)
    return sink.getvalue().to_pybytes()


def with_table(member: FetchedMember, table: pa.Table) -> FetchedMember:
    """`member` holding `table`, its manifest listing the new artifact."""
    data = _parquet(table)
    body = copy.deepcopy(dict(member.manifest))
    body["artifacts"][0]["artifact_digest"] = sha256_digest(data)
    return replace(member, manifest=body, digest=sha256_digest(data), data=data)


def test_one_member_matches_the_recorded_expectation() -> None:
    data = built()
    assert len(data) == EXPECTED["rows"]
    assert data.to_arrow().column_names == EXPECTED["columns"]
    assert data.complete is EXPECTED["complete"]
    assert data.missing == ()
    (member,) = data.members
    (expected,) = EXPECTED["members"]
    assert member.parts == tuple(expected["parts"])
    assert member.spec.spec_id == expected["spec_id"]
    assert member.content_version == expected["content_version"]
    assert member.sentence == data.sentence == expected["sentence"]
    assert member.rendering == Rendering("parquet", False)


def test_provenance_comes_from_the_manifest() -> None:
    member = recorded_member()
    body = copy.deepcopy(dict(member.manifest))
    body["warnings"] = [
        {"code": "coverage_below_scope", "severity": "warn", "message": "Short."}
    ]
    data = built(replace(member, manifest=body))
    assert data.citation.text == manifest()["citation"]["text"]
    assert data.sources == ("OECD Creditor Reporting System (CRS)",)
    assert data.licence == "OECD Terms and Conditions"
    assert [notice.code for notice in data.warnings] == ["coverage_below_scope"]
    assert data.layout_version == str(manifest()["artifacts"][0]["rendering"]["layout"])
    assert data.assumptions == ()
    assert data.departures == data.requested_operations == ()


def test_the_ref_holds_the_exact_version() -> None:
    data = built()
    assert data.ref is not None
    (stored,) = DatasetRef.from_json(data.ref.to_json()).members
    assert stored.digest == manifest()["artifacts"][0]["artifact_digest"]
    assert stored.content_version == manifest()["content_version"]
    assert stored.rendering == Rendering("parquet", False)


def test_the_frame_layout_names_its_rendering() -> None:
    member = recorded_member()
    member.manifest["artifacts"][0]["rendering"] = {
        "format": "parquet",
        "bundle": False,
        "layout": "frame",
    }
    data = built(member, layout="frame")
    assert data.layout_version == "frame"
    assert data.members[0].rendering == Rendering("parquet", False, "frame")


def test_the_recorded_retention_reads_its_date() -> None:
    data = built()
    held_until = manifest()["retention"]["held_until"]
    assert data.held_until == datetime.fromisoformat(held_until).date()
    assert data.pinned is False


# The forms of `held_until` both clients read alike, and values both read as
# unknown; the TypeScript client's `heldUntilOf` table holds the same rows.
_HELD_UNTIL_FORMS = [
    ("2026-11-18", date(2026, 11, 18)),
    ("2026-11-18T10:00:00Z", date(2026, 11, 18)),
    ("2026-11-18T23:30:00-05:00", date(2026, 11, 18)),
    ("2026-11-18T00:30:00+14:00", date(2026, 11, 18)),
    ("2026-11-18T10:00:00.123456789Z", date(2026, 11, 18)),
    ("2026-11-18T10:00:00", date(2026, 11, 18)),
    ("2024-02-29", date(2024, 2, 29)),
    ("2026-02-30", None),
    ("2026-02-30T10:00:00Z", None),
    ("2026-13-01", None),
    ("2026-11-18T25:00:00Z", None),
    ("2026-11-18T23:59:60Z", None),
    ("soon", None),
    (20261118, None),
    ("20261118", None),
    ("2026-11-18T24:00:00Z", None),
    ("2026-11-18T10:00Z", None),
    ("2026-11-18 10:00:00Z", None),
    ("2026-W47-3", None),
    ("2026-11-18T10:00:00+05:60", None),
    ("0050-01-01", date(50, 1, 1)),
    ("0000-01-01", None),
]


@pytest.mark.parametrize(("held_until", "expected"), _HELD_UNTIL_FORMS)
def test_held_until_reads_the_date_the_text_writes(
    held_until: object, expected: date | None
) -> None:
    data = built(
        with_retention(recorded_member(), {"pinned": False, "held_until": held_until})
    )
    assert data.members[0].held_until == expected
    assert data.held_until == expected


def test_retention_is_read_from_the_members_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = built()
    expected = (data.held_until, data.pinned)

    def again(_: object) -> None:
        raise AssertionError("retention read again after the dataset was made")

    monkeypatch.setattr(dataset_module, "dataset_retention", again)
    assert (data.held_until, data.pinned) == expected


def test_retention_absent_reads_none_and_is_not_shown() -> None:
    body = manifest()
    del body["retention"]
    data = built(recorded_member(manifest=body))
    assert data.held_until is None
    assert data.pinned is False
    assert (data.members[0].pinned, data.members[0].held_until) == (None, None)
    assert "held until" not in repr(data).lower()
    assert "pinned" not in repr(data).lower()


def test_held_until_is_the_earliest_member_date() -> None:
    first = with_retention(
        recorded_member(), {"pinned": False, "held_until": "2026-12-01T10:00:00Z"}
    )
    second = with_retention(
        other_member(), {"pinned": False, "held_until": "2026-11-18T23:00:00+00:00"}
    )
    data = built(first, second)
    assert data.held_until == date(2026, 11, 18)
    assert data.pinned is False
    assert [(member.pinned, member.held_until) for member in data.members] == [
        (False, date(2026, 12, 1)),
        (False, date(2026, 11, 18)),
    ]
    assert "held until 18 November 2026, not pinned" in repr(data)


def test_pinned_when_every_member_is_pinned() -> None:
    pinned = with_retention(recorded_member(), {"pinned": True})
    held = with_retention(
        other_member(), {"pinned": False, "held_until": "2026-11-18T00:00:00Z"}
    )
    both = built(pinned, with_retention(other_member(), {"pinned": True}))
    assert (both.pinned, both.held_until) == (True, None)
    assert "(exact), pinned" in repr(both)
    mixed = built(pinned, held)
    assert (mixed.pinned, mixed.held_until) == (False, date(2026, 11, 18))
    assert [(member.pinned, member.held_until) for member in mixed.members] == [
        (True, None),
        (False, date(2026, 11, 18)),
    ]


def test_several_members_stack_with_a_part_column() -> None:
    first = recorded_member(parts=("ODA disbursements", "health ODA"))
    second = other_member()
    data = built(first, second)
    table = data.to_arrow()
    # The second member's `observationAbout` fills the subject slot, after the
    # recipient; the rest keep the recorded order.
    subject = EXPECTED["columns"].index("financingRecipient_label") + 1
    columns = list(EXPECTED["columns"])
    columns.insert(subject, "observationAbout")
    assert table.column_names == ["part", *columns]
    assert (
        table.column("part").to_pylist()
        == ["ODA disbursements; health ODA"] * 4 + ["GDP"] * 4
    )
    assert table.column("financingProvider").to_pylist()[4:] == [None] * 4
    assert table.column("observationAbout").to_pylist()[:4] == [None] * 4
    assert data.sentence == f"{first.sentence} {second.sentence}"
    assert data.sources == (
        "OECD Creditor Reporting System (CRS)",
        "World Development Indicators",
    )
    assert data.licence == "OECD Terms and Conditions; CC BY 4.0"
    assert [member.parts for member in data.members] == [first.parts, ("GDP",)]


def _vector_member(base: FetchedMember, served: dict[str, Any]) -> FetchedMember:
    """`base` holding a vector member's table as the server wrote it, under its part."""
    columns, rows = served["columns"], served["rows"]
    # The server writes every column of an empty file as text.
    table = pa.table(
        {
            name: pa.array([row[index] for row in rows], None if rows else pa.string())
            for index, name in enumerate(columns)
        }
    )
    member = with_table(base, table)
    member.manifest["coverage"]["rows"] = len(rows)
    return replace(member, parts=(served["part"],) if "part" in served else ())


@pytest.mark.parametrize("vector", vectors("reading-order"), ids=ids("reading-order"))
def test_the_reading_order_vectors(vector: dict[str, Any]) -> None:
    bases = [recorded_member(), other_member()]
    data = built(
        *(
            _vector_member(base, served)
            for base, served in zip(bases, vector["members"], strict=False)
        )
    )
    table = data.to_arrow()
    assert table.column_names == vector["columns"]
    assert [list(row.values()) for row in table.to_pylist()] == vector["rows"]


def _years(*years: int, part: list[str] | None = None) -> pa.Table:
    """A member's table of `years`, with a `part` data column when given."""
    columns = {
        "time_period": [str(year) for year in years],
        "value": [1.0] * len(years),
    }
    return pa.table({"part": part, **columns} if part else columns)


@pytest.mark.parametrize(
    ("tables", "rows"),
    [
        (
            [_years(2022, 2024), _years(2021, 2023)],
            [
                ["ODA", "2022", 1.0],
                ["ODA", "2024", 1.0],
                ["ODA", "2021", 1.0],
                ["ODA", "2023", 1.0],
            ],
        ),
        (
            [_years(2022, 2020, 2021, part=["b", "a", "b"])],
            [["2020", 1.0, "a"], ["2021", 1.0, "b"], ["2022", 1.0, "b"]],
        ),
    ],
    ids=["members-sharing-a-label", "one-member-with-a-part-column"],
)
def test_member_boundaries_come_from_the_members_not_the_part_label(
    tmp_path: Path, tables: list[pa.Table], rows: list[list[object]]
) -> None:
    """Members whose label is one keep their own rows apart, and a lone member's
    `part` column sorts as any varying column, before and after a save."""
    bases = [recorded_member(parts=("ODA",)), other_member(parts=("ODA",))]
    data = built(
        *(with_table(base, table) for base, table in zip(bases, tables, strict=False))
    )
    path = tmp_path / "saved.parquet"
    data.save(path)
    for shown in (data, load_saved(path)):
        assert [list(row.values()) for row in shown.to_arrow().to_pylist()] == rows


_DUPLICATE_FIELDS = pa.StructArray.from_arrays(
    [pa.array([1, 2, 3, 4]), pa.array([1, 2, 3, 4])], names=["a", "a"]
)


@pytest.mark.parametrize(
    "column",
    [
        pa.array([[("k", 1)]] * 4, pa.map_(pa.string(), pa.int64())),
        pa.array([[[("k", 1)]]] * 4, pa.list_(pa.map_(pa.string(), pa.int64()))),
        _DUPLICATE_FIELDS,
    ],
    ids=["map", "list-of-maps", "struct-naming-a-field-twice"],
)
def test_a_column_of_another_nesting_is_refused(column: pa.Array) -> None:
    table = pq.read_table(PARQUET).replace_schema_metadata(None)
    with pytest.raises(ContractError) as caught:
        built(with_table(recorded_member(), table.append_column("nested", column)))
    assert caught.value.code == "contract_violation"


def test_struct_columns_stack_by_field_name() -> None:
    """Two members' structs unify by field name, in the order the first names
    them, a field one member lacks null in its rows."""
    # Typed in full, since older pyarrow sorts the keys of an inferred struct.
    first = pa.table(
        {
            "time_period": ["2020"],
            "value": [1.0],
            "s": pa.array(
                [{"b": "x", "a": 1}],
                pa.struct([("b", pa.string()), ("a", pa.int64())]),
            ),
        }
    )
    second = pa.table(
        {
            "time_period": ["2021"],
            "value": [2.0],
            "s": pa.array(
                [{"a": 2.5, "c": True}],
                pa.struct([("a", pa.float64()), ("c", pa.bool_())]),
            ),
        }
    )
    data = built(
        with_table(recorded_member(), first), with_table(other_member(), second)
    )
    table = data.to_arrow()
    assert table.schema.field("s").type == pa.struct(
        [("b", pa.string()), ("a", pa.float64()), ("c", pa.bool_())]
    )
    assert table["s"].to_pylist() == [
        {"b": "x", "a": 1.0, "c": None},
        {"b": None, "a": 2.5, "c": True},
    ]


def _struct_member(base: FetchedMember, column: pa.Array) -> FetchedMember:
    """`base` holding one row whose `s` column holds `column`."""
    table = pa.table({"time_period": ["2020"], "value": [1.0], "s": column})
    return with_table(base, table)


def test_a_struct_field_too_large_to_unify_raises_a_contract_error() -> None:
    """A uint64 above 2**63 unified with an int64 fits neither."""
    members = [
        _struct_member(
            recorded_member(),
            pa.array([{"a": 2**63 + 5}], pa.struct([("a", pa.uint64())])),
        ),
        _struct_member(
            other_member(),
            pa.array(
                [{"a": -1, "c": True}],
                pa.struct([("a", pa.int64()), ("c", pa.bool_())]),
            ),
        ),
    ]
    with pytest.raises(ContractError) as caught:
        built(*members)
    assert caught.value.code == "contract_violation"


def test_a_sort_key_the_order_cannot_compare_is_refused() -> None:
    table = pq.read_table(PARQUET).replace_schema_metadata(None)
    # Arrow sorts no 16-bit float, and a varying column is a sort key.
    halves = _halves([float(row) for row in range(table.num_rows)])
    table = table.append_column("half", halves)
    with pytest.raises(ContractError) as caught:
        built(with_table(recorded_member(), table))
    assert caught.value.code == "contract_violation"


def _halves(values: list[float]) -> pa.Array:
    """A 16-bit float array."""
    return pa.array(values).cast(pa.float16())


# A NaN with another payload than the one Python writes.
_OTHER_NAN = struct.unpack("<d", struct.pack("<Q", 0x7FF8000000000001))[0]


# A varying column comes before the varying `label`, a constant one after it.
@pytest.mark.parametrize(
    ("share", "varies"),
    [
        (_halves([0.0, -0.0]), False),
        (pa.array([0.0, -0.0], pa.float32()), False),
        (pa.array([0.0, -0.0]), False),
        (pa.array([math.nan, _OTHER_NAN]), False),
        (pa.array([0.0, math.nan]), True),
        (pa.array([{"a": 1, "b": -0.0}, {"a": 1, "b": 0.0}]), False),
        (pa.array([[math.nan], [_OTHER_NAN]]), False),
        (pa.array([[1.0], [2.0]]), True),
    ],
    ids=[
        "float16-signed-zeros",
        "float32-signed-zeros",
        "signed-zeros",
        "nan-payloads",
        "zero-and-nan",
        "struct-signed-zeros",
        "list-nan-payloads",
        "lists-differ",
    ],
)
def test_a_column_varies_by_value(share: pa.Array, varies: bool) -> None:
    table = pa.table({"value": [1.0, 1.0], "share": share, "label": ["a", "b"]})
    ordered = in_reading_order(table, member_rows=[2])
    expected = ["share", "label"] if varies else ["label", "share"]
    assert ordered.column_names == ["value", *expected]


def test_a_list_column_varies_by_value_and_sorts_no_rows() -> None:
    plain = pq.read_table(PARQUET).replace_schema_metadata(None)
    # Descending items, which as a sort key would reverse the rows that tie before
    # the time period.
    rows = plain.num_rows
    nested = plain.append_column(
        "nested", pa.array([[rows - index] for index in range(rows)])
    )
    table = built(with_table(recorded_member(), nested)).to_arrow()
    expected = built(with_table(recorded_member(), plain)).to_arrow()
    assert table.drop_columns(["nested"]).equals(expected)
    # The list column varies, so it leads the columns after the reading slots,
    # which here are all constant.
    after = expected.column_names.index("financingProvider")
    names = expected.column_names
    assert table.column_names == [*names[:after], "nested", *names[after:]]


def test_the_preview_and_the_digest_keep_their_order() -> None:
    """The notebook preview leads with the reading columns, and the member's
    digest is the server file's, hashed before the columns moved."""
    member = recorded_member()
    data = built(member)
    markup = data._repr_html_()
    headers = markup.split("<thead>")[1].split("</thead>")[0]
    assert (
        headers
        == "<tr>"
        + "".join(f"<th>{name}</th>" for name in EXPECTED["columns"])
        + "</tr>"
    )
    server_order = pq.read_table(pa.BufferReader(member.data)).column_names
    assert server_order != EXPECTED["columns"]
    assert data.members[0].digest == sha256_digest(PARQUET.read_bytes())


def with_column(
    member: FetchedMember, values: pa.Array, name: str = "extra"
) -> FetchedMember:
    """`member` with a `name` column holding `values` in every row."""
    table = pq.read_table(pa.BufferReader(member.data))
    return with_table(
        member, table.append_column(name, pa.repeat(values[0], table.num_rows))
    )


@pytest.mark.parametrize(
    ("first", "second", "widened"),
    [
        (pa.array([1], pa.int32()), pa.array([2], pa.int64()), pa.int64()),
        (pa.array([1], pa.int64()), pa.array([2.5]), pa.float64()),
        (pa.array([1], pa.int32()), pa.array(["two"]), None),
    ],
    ids=["int32-int64", "int64-double", "int32-string"],
)
def test_stacking_widens_a_column_or_raises_a_contract_error(
    first: pa.Array, second: pa.Array, widened: pa.DataType | None
) -> None:
    members = [
        with_column(recorded_member(), first),
        with_column(other_member(), second),
    ]
    if widened is None:
        with pytest.raises(ContractError) as caught:
            built(*members)
        assert caught.value.code == "contract_violation"
        return
    data = built(*members)
    assert data.to_arrow().schema.field("extra").type == widened


def _recorded_table() -> pa.Table:
    return pq.read_table(PARQUET)


def _with_value(values: list[object]) -> bytes:
    table = _recorded_table()
    index = table.column_names.index("value")
    return _parquet(table.set_column(index, "value", pa.array(values)))


def _empty_as_served() -> bytes:
    """The recorded table with no rows and every column text, as the server
    writes an empty build."""
    table = _recorded_table().slice(0, 0)
    return _parquet(
        table.cast(pa.schema([(name, pa.string()) for name in table.column_names]))
    )


_GARBLED = "unexpected_response"
_MALFORMED = "contract_violation"


@pytest.mark.parametrize(
    ("data", "code"),
    [
        pytest.param(b"PAR1 not a parquet file PAR1", _GARBLED, id="garbage"),
        pytest.param(b"", _GARBLED, id="empty-file"),
        pytest.param(PARQUET.read_bytes()[:-100], _GARBLED, id="truncated"),
        pytest.param(
            PARQUET.read_bytes()[:4] + b"\xff" * 200 + PARQUET.read_bytes()[204:],
            _GARBLED,
            id="damaged-pages",
        ),
        pytest.param(
            _parquet(pa.table({"time_period": [2020], "a": [1]})),
            _MALFORMED,
            id="no-value-column",
        ),
        pytest.param(
            _parquet(pa.table({"value": [1.0]})), _MALFORMED, id="no-time-period"
        ),
        pytest.param(
            _parquet(
                pa.Table.from_arrays(
                    [pa.array([2020]), pa.array([1.0]), pa.array([2.0])],
                    names=["time_period", "value", "value"],
                )
            ),
            _MALFORMED,
            id="two-value-columns",
        ),
        pytest.param(_with_value(["x", "y", "z", "w"]), _MALFORMED, id="value-as-text"),
        pytest.param(_empty_as_served(), _MALFORMED, id="no-rows-counted-4"),
    ],
)
def test_an_artifact_that_is_not_a_dataset_raises_and_leaves_the_cache(
    data: bytes, code: str
) -> None:
    member = recorded_member(
        data=data, digest=sha256_digest(data), rendering=Rendering("parquet", False)
    )
    cache = FakeCache(files={member.digest: data})
    with pytest.raises(ContractError) as caught:
        build_dataset(
            [member],
            layout="long",
            complete=True,
            missing=(),
            stale=False,
            cache=cache,
        )
    assert caught.value.code == code
    assert member.digest in str(caught.value)
    assert cache.files == {}


def test_an_empty_artifact_whose_manifest_counts_no_rows_is_empty_and_stacks() -> None:
    data = _empty_as_served()
    body = manifest()
    body["coverage"]["rows"] = 0
    empty = recorded_member(
        data=data,
        digest=sha256_digest(data),
        rendering=Rendering("parquet", False),
        manifest=body,
    )
    assert len(built(empty)) == 0
    beside = other_member()
    stacked = built(empty, beside)
    assert len(stacked) == pq.read_table(pa.BufferReader(beside.data)).num_rows
    assert len(stacked.members) == 2


def test_a_member_file_with_a_part_column_raises_only_when_members_stack() -> None:
    held = with_column(recorded_member(), pa.array(["theirs"]), name="part")
    alone = built(held)
    assert alone.to_arrow().column("part")[0].as_py() == "theirs"
    with pytest.raises(ContractError) as caught:
        built(held, other_member())
    assert caught.value.code == "contract_violation"


def test_a_member_with_no_part_is_labelled_by_its_sentence() -> None:
    data = built(recorded_member(), other_member())
    assert data.to_arrow().column("part")[0].as_py() == recorded_member().sentence


def test_departures_operations_and_assumptions_come_from_the_answer_parts() -> None:
    (part,) = parse_parts(load("search-1.json"))
    assert isinstance(part, DefinitePart)
    departure = Departure(code="closest_match", text="The closest reading.")
    operation = RequestedOperation(verb="rank", phrase="top 5 donors")
    asked = DefinitePart(
        status=part.status,
        spec=part.spec,
        departures=(departure,),
        operations=(operation, operation),
        assumptions=(AID_TYPE, AID_TYPE),
    )
    data = built(recorded_member(answer_parts=(asked,)))
    assert data.departures == (departure,)
    assert data.requested_operations == (operation,)
    assert data.assumptions == (AID_TYPE,)


def test_a_manifest_without_the_artifact_is_refused() -> None:
    member = recorded_member()
    member.manifest["artifacts"] = member.manifest["artifacts"][1:]
    with pytest.raises(ContractError) as caught:
        built(member)
    assert caught.value.code == "contract_violation"


@pytest.mark.parametrize(
    "rendering",
    [
        Rendering("parquet", False),
        Rendering("parquet", False, without_party_totals=True),
    ],
)
def test_a_ref_member_the_manifest_does_not_list_takes_the_refs_rendering(
    rendering: Rendering,
) -> None:
    member = recorded_member(rendering=rendering)
    member.manifest["artifacts"] = member.manifest["artifacts"][1:]
    data = built(member)
    assert data.layout_version == "long"
    assert data.members[0].rendering == rendering


def test_the_frame_layout_refuses_several_members() -> None:
    with pytest.raises(ValueError, match="one member"):
        built(recorded_member(), other_member(), layout="frame")
    with pytest.raises(ValueError, match="at least one"):
        build_dataset([], layout="long", complete=True, missing=(), stale=False)


def test_to_arrow_carries_the_provenance() -> None:
    data = built()
    metadata = data.to_arrow().schema.metadata
    assert metadata[b"dfo.sentence"].decode() == data.sentence
    assert data.ref is not None
    assert metadata[b"dfo.ref"].decode() == data.ref.to_json()
    assert metadata[b"dfo.licence"] == b"OECD Terms and Conditions"
    assert b"ARROW:schema" not in metadata
    assert b"pandas" not in metadata


def test_pandas_gets_the_provenance_in_attrs() -> None:
    pytest.importorskip("pandas")
    frame = built().to_pandas()
    assert len(frame) == 4
    assert frame.attrs["sentence"] == EXPECTED["members"][0]["sentence"]
    assert frame.attrs["sources"] == ["OECD Creditor Reporting System (CRS)"]
    assert (frame.attrs["complete"], frame.attrs["missing"]) == (True, [])


def test_pandas_attrs_carry_the_parts_a_partial_fetch_left_out() -> None:
    pytest.importorskip("pandas")
    gaps = _gaps()
    data = build_dataset(
        [recorded_member()],
        layout="long",
        complete=False,
        missing=gaps,
        stale=False,
    )
    attrs = data.to_pandas().attrs
    assert attrs["complete"] is False
    assert attrs["missing"] == [
        {"kind": gap.kind, "message": gap.message} for gap in gaps
    ]


def test_polars_gets_the_table() -> None:
    polars = pytest.importorskip("polars")
    frame = built().to_polars()
    assert isinstance(frame, polars.DataFrame)
    assert frame.columns == EXPECTED["columns"]


@pytest.mark.parametrize(
    ("method", "extra"), [("to_pandas", "pandas"), ("to_polars", "polars")]
)
def test_a_missing_extra_names_itself(
    method: str, extra: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, extra, None)
    with pytest.raises(ImportError, match=rf"development-finance\[{extra}\]"):
        getattr(built(), method)()


def test_the_arrow_stream_is_fresh_per_call() -> None:
    data = built()
    assert hasattr(pa.Table, "__arrow_c_stream__")
    first = pa.RecordBatchReader.from_stream(data).read_all()
    second = pa.RecordBatchReader.from_stream(data).read_all()
    assert first.equals(second)
    assert first.num_rows == 4


def test_pandas_reads_the_arrow_stream() -> None:
    pandas = pytest.importorskip("pandas")
    if not hasattr(pandas.DataFrame, "from_arrow"):
        pytest.skip("this pandas has no DataFrame.from_arrow")
    frame = pandas.DataFrame.from_arrow(built())
    assert list(frame.columns) == EXPECTED["columns"]
    assert len(frame) == 4


@pytest.mark.parametrize(
    "read",
    [
        list,
        lambda data: data["value"],
        lambda data: pytest.importorskip("pandas").DataFrame(data),
    ],
    ids=["iter", "index", "pandas-constructor"],
)
def test_reading_a_dataset_as_rows_or_columns_names_the_conversions(
    read: Callable[[Dataset], object],
) -> None:
    with pytest.raises(TypeError, match=r"data\.to_pandas\(\)"):
        read(built())


def test_polars_reads_the_arrow_stream() -> None:
    polars = pytest.importorskip("polars")
    frame = polars.DataFrame(built())
    assert frame.columns == EXPECTED["columns"]
    assert frame.height == 4


def test_duckdb_reads_the_arrow_stream() -> None:
    duckdb = pytest.importorskip("duckdb")
    data = built()  # noqa: F841 - DuckDB finds it by name
    assert duckdb.sql("select count(*) from data").fetchall() == [(4,)]


def test_a_dataset_pickles() -> None:
    data = build_dataset(
        [recorded_member(parts=("ODA",)), other_member()],
        layout="long",
        complete=False,
        missing=_gaps(),
        stale=True,
    )
    loaded = pickle.loads(pickle.dumps(data))
    _assert_same(loaded, data)


def test_save_then_load_returns_an_equal_dataset(tmp_path: Path) -> None:
    data = _saved()
    path = tmp_path / "saved.parquet"
    data.save(path)

    stored = pq.read_metadata(path).metadata
    assert stored[b"dfo.sentence"].decode() == data.sentence
    assert data.ref is not None
    assert stored[b"dfo.ref"].decode() == data.ref.to_json()
    assert stored[b"dfo.format_version"] == b"1"
    assert b"dfo.left_out" not in stored
    # The earliest member's time, as a JSON string with seconds and Z.
    assert json.loads(stored[b"dfo.fetched_at"]) == "2026-11-13T09:14:05Z"
    assert json.loads(stored[b"dfo.question"]) == QUESTION
    assert path.read_bytes() == data.to_bytes()
    for loaded in (load_saved(path), load_saved(data.to_bytes())):
        _assert_same(loaded, data)
        assert (loaded.fetched_at, loaded.question) == (FETCHED, QUESTION)
        assert loaded.from_cache is False


def test_save_streams_to_pyarrow_without_building_the_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pyarrow writes the file as it builds it, to a path or a filesystem URI.
    data = _saved()
    expected = data.to_bytes()
    monkeypatch.setattr(Dataset, "to_bytes", _no_bytes)
    path = tmp_path / "saved.parquet"
    data.save(path.as_uri())
    assert path.read_bytes() == expected


def _no_bytes(_: object) -> bytes:
    raise AssertionError("save built the whole file in memory")


def test_a_file_saved_without_question_or_fetch_time_loads_them_as_unknown(
    tmp_path: Path,
) -> None:
    data = built()
    assert (data.question, data.fetched_at, data.from_cache) == (None, None, False)
    path = tmp_path / "saved.parquet"
    data.save(path)
    stored = pq.read_metadata(path).metadata
    assert b"dfo.question" not in stored
    assert b"dfo.fetched_at" not in stored
    loaded = load_saved(path)
    assert (loaded.question, loaded.fetched_at) == (None, None)


@pytest.mark.parametrize(
    ("times", "cached", "fetched_at", "from_cache"),
    [
        ((LATER, FETCHED), (False, False), FETCHED, False),
        ((LATER, None), (False, True), None, True),
        ((FETCHED,), (True,), FETCHED, True),
    ],
    ids=["earliest", "one-unknown", "one-cached"],
)
def test_a_dataset_holds_its_earliest_fetch_time_and_any_cache_hit(
    times: tuple[datetime | None, ...],
    cached: tuple[bool, ...],
    fetched_at: datetime | None,
    *,
    from_cache: bool,
) -> None:
    members = [recorded_member(parts=("ODA",)), other_member()][: len(times)]
    data = built(
        *(
            replace(member, fetched_at=time, from_cache=hit)
            for member, time, hit in zip(members, times, cached, strict=True)
        )
    )
    assert (data.fetched_at, data.from_cache) == (fetched_at, from_cache)


@pytest.mark.parametrize(
    ("fetched_at", "from_cache", "stale", "line"),
    [
        (FETCHED, False, False, None),
        (
            FETCHED,
            True,
            False,
            "Cached: read from the cache, fetched 13 November 2026 09:14 UTC",
        ),
        (None, True, False, "Cached: read from the cache, fetch time unknown"),
        (
            FETCHED,
            True,
            True,
            "Stale: read from the cache without asking for a newer version, "
            "fetched 13 November 2026 09:14 UTC",
        ),
    ],
    ids=["fresh", "cached", "cached-unknown", "offline"],
)
def test_the_repr_says_when_the_data_came_from_the_cache(
    fetched_at: datetime | None, *, from_cache: bool, stale: bool, line: str | None
) -> None:
    member = replace(recorded_member(), fetched_at=fetched_at, from_cache=from_cache)
    data = build_dataset(
        [member], layout="long", complete=True, missing=(), stale=stale
    )
    cached = [
        text.strip()
        for text in repr(data).splitlines()
        if text.strip().startswith(("Cached:", "Stale:"))
    ]
    assert cached == ([] if line is None else [line])


def test_load_refuses_bytes_that_are_not_a_parquet_file() -> None:
    with pytest.raises(BundleError) as caught:
        load_saved(b"PK\x03\x04 a zip")
    assert caught.value.reason == "not_a_bundle"


def test_a_dataset_of_versions_loads_no_left_out_series_or_steps(
    tmp_path: Path,
) -> None:
    path = tmp_path / "saved.parquet"
    _saved().save(path)
    derived = tmp_path / "derived.parquet"
    _derived().save(derived)
    stored = pq.read_metadata(derived).metadata
    table = pq.read_table(path)
    metadata = {
        **table.schema.metadata,
        b"dfo.left_out": stored[b"dfo.left_out"],
        b"dfo.steps": stored[b"dfo.steps"],
    }
    pq.write_table(table.replace_schema_metadata(metadata), path)
    loaded = load_saved(path)
    assert (loaded.left_out, loaded._steps) == ((), ())


@pytest.mark.parametrize("version", [b"0", b"4", b"two"])
def test_a_saved_file_of_another_format_version_is_refused(
    tmp_path: Path, version: bytes
) -> None:
    path = tmp_path / "derived.parquet"
    _derived().save(path)
    table = pq.read_table(path)
    metadata = {**table.schema.metadata, b"dfo.format_version": version}
    pq.write_table(table.replace_schema_metadata(metadata), path)
    with pytest.raises(FormatError) as caught:
        load_saved(path)
    assert isinstance(caught.value, DfoError)
    assert caught.value.pointer == "/dfo.format_version"


def _derived(name: str = "chain") -> Dataset:
    """The derived dataset of a recorded analysis: aid per person, then its
    growth, which dropped three series over its two steps."""
    member = _derived_member(name)
    data = (DATA / f"analysis-{name}-frame.parquet").read_bytes()
    return derived_dataset(member, load(f"analysis-{name}-manifest.json"), data)


def _derived_member(name: str = "chain") -> DerivedRefMember:
    ready = load(f"analysis-{name}-ready.json")
    (member,) = DatasetRef.from_json(json.dumps(ready["ref"])).members
    assert isinstance(member, DerivedRefMember)
    return member


def test_a_derived_dataset_reads_the_left_out_series_the_manifest_serves() -> None:
    data = _derived()
    served = load("analysis-chain-manifest.json")["left_out"]
    assert [
        (s.step.verb, s.step.node, s.side, s.reason, s.rows, dict(s.coordinates))
        for s in data.left_out
    ] == [
        (
            row["step"]["verb"],
            row["step"]["node"],
            row["side"],
            row["reason"],
            row["rows"],
            row["coordinates"],
        )
        for row in served
    ]
    assert data.ref == DatasetRef((_derived_member(),))
    assert (data.held_until, data.pinned, data.layout_version) == (
        date(2026, 11, 27),
        False,
        "frame",
    )


def test_a_derived_dataset_prints_its_steps_period_and_left_out_series() -> None:
    chain, ranked = _derived(), _derived("rank")
    assert repr(chain).splitlines()[1:] == [
        "  Derived: quotient_of by financingRecipient, then growth by "
        "financingRecipient, from 2 readings",
        "  Missing data: 3 series left out · data.left_out",
        "  Version: ocv_422e3d46d9e05f9ea8027c97c0c2f58b (exact), held until 27 "
        "November 2026, not pinned",
        # A frame holds time_period as text, which a filter on 2022 would miss.
        '  Rows: 1, time_period as text, such as "2022" or "2021/2022"',
        "  Keep: data.save(path) · newest later: dfo.fetch(data.ref, latest=True)>",
    ]
    assert repr(ranked).splitlines()[1:3] == [
        "  Derived: rank by financingRecipient, limit 2, from 1 reading",
        "  Period: 2022, the newest year at least half the series hold",
    ]


def _partitioned() -> Dataset:
    """The rank dataset with its step split per destination."""
    data = _derived("rank")
    (step,) = data._steps
    return replace(data, _steps=(replace(step, per=("destination",)),))


def test_a_ranking_split_per_column_prints_its_per() -> None:
    assert (
        "  Derived: rank by financingRecipient per destination, limit 2, from 1 reading"
        in repr(_partitioned()).splitlines()
    )


def test_a_served_rank_reads_its_partition_by_into_per() -> None:
    manifest = copy.deepcopy(load("analysis-rank-manifest.json"))
    parameters = manifest["recipe"]["tree"]["op_spec"]["parameters"]
    parameters["partition_by"] = ["destination", "time_period"]
    member = _derived_member("rank")
    data = (DATA / "analysis-rank-frame.parquet").read_bytes()
    (step,) = derived_dataset(member, manifest, data)._steps
    assert step.per == ("destination", "time_period")


@pytest.mark.parametrize(
    "partition_by",
    ["financingProvider", ["financingProvider", 7], [], ["a", "a"]],
    ids=["string", "mixed-array", "empty-array", "repeated"],
)
def test_a_served_rank_with_a_malformed_partition_by_is_refused(
    partition_by: object,
) -> None:
    manifest = copy.deepcopy(load("analysis-rank-manifest.json"))
    manifest["recipe"]["tree"]["op_spec"]["parameters"]["partition_by"] = partition_by
    with pytest.raises(ContractError) as caught:
        derived_dataset(
            _derived_member("rank"),
            manifest,
            (DATA / "analysis-rank-frame.parquet").read_bytes(),
        )
    assert caught.value.code == "contract_violation"


def test_a_served_rank_without_partition_by_prints_a_global_rank() -> None:
    manifest = copy.deepcopy(load("analysis-rank-manifest.json"))
    manifest["recipe"]["tree"]["op_spec"]["parameters"].pop("partition_by", None)
    data = derived_dataset(
        _derived_member("rank"),
        manifest,
        (DATA / "analysis-rank-frame.parquet").read_bytes(),
    )
    assert (
        "  Derived: rank by financingRecipient, limit 2, from 1 reading"
        in repr(data).splitlines()
    )


def test_a_derived_dataset_prints_the_statvars_it_summed_before_its_period() -> None:
    summed = replace(
        _derived("rank"), stat_vars_summed=(SummedReading("spec_a", "cv_a", 1598),)
    )
    lines = repr(summed).splitlines()
    end = next(i for i, line in enumerate(lines) if line.startswith("  Version:"))
    assert lines[1:end] == [
        "  Derived: rank by financingRecipient, limit 2, from 1 reading",
        "  Summed: 1,598 StatVars",
        "  Period: 2022, the newest year at least half the series hold",
    ]


@pytest.mark.parametrize(
    ("periods", "line"),
    [
        ([(0, "2024")], "Period: 2024, the newest year at least half the series hold"),
        (
            [(-4, "2020"), (0, "2024")],
            "Period: 2020 to 2024, counted back from 2024, the newest year at least "
            "half the series hold",
        ),
        (
            [(-1, "2023")],
            "Period: 2023, counted back from 2024, the newest year at least half the "
            "series hold",
        ),
    ],
    ids=["latest", "window", "before-latest"],
)
def test_the_period_line_counts_back_from_the_newest_year(
    periods: list[tuple[int, str]], line: str
) -> None:
    resolved = tuple(
        ResolvedPeriod("latest", offset, "half1", period) for offset, period in periods
    )
    data = _derived("rank")
    (member,) = data.members
    assert isinstance(member, DerivedMember)
    changed = replace(data, members=(replace(member, resolved_periods=resolved),))
    assert f"  {line}" in repr(changed).splitlines()


def test_a_derived_dataset_pickles() -> None:
    data = _derived()
    loaded = pickle.loads(pickle.dumps(data))
    _assert_same(loaded, data)
    assert repr(loaded) == repr(data)


def test_an_incomplete_left_out_list_prints_at_least() -> None:
    data = replace(_derived(), _left_out_complete=False)
    assert (
        "  Missing data: at least 3 series left out · data.left_out"
        in repr(data).splitlines()
    )


@pytest.mark.parametrize("complete", [True, False])
def test_a_derived_dataset_saves_its_ref_left_out_series_and_steps(
    tmp_path: Path, *, complete: bool
) -> None:
    data = replace(_derived(), _left_out_complete=complete)
    path = tmp_path / "derived.parquet"
    data.save(path)
    stored = pq.read_metadata(path).metadata
    # A client that reads format 1 alone refuses the file as a later format.
    assert stored[b"dfo.format_version"] == b"2"
    assert json.loads(stored[b"dfo.ref"])["format_version"] == 2
    assert json.loads(stored[b"dfo.left_out"]) == {
        "series": load("analysis-chain-manifest.json")["left_out"],
        "complete": complete,
    }
    loaded = load_saved(path)
    _assert_same(loaded, data)
    assert repr(loaded) == repr(data)


def test_a_partitioned_ranking_saves_format_3_and_loads_back(tmp_path: Path) -> None:
    data = _partitioned()
    path = tmp_path / "derived.parquet"
    data.save(path)
    stored = pq.read_metadata(path).metadata
    assert stored[b"dfo.format_version"] == b"3"
    assert json.loads(stored[b"dfo.steps"]) == [
        {
            "verb": "rank",
            "by": ["financingRecipient"],
            "limit": 2,
            "per": ["destination"],
        }
    ]
    loaded = load_saved(path)
    assert loaded._steps == data._steps
    _assert_same(loaded, data)


def test_a_derived_dataset_without_per_saves_format_2_steps(tmp_path: Path) -> None:
    path = tmp_path / "derived.parquet"
    _derived("rank").save(path)
    stored = pq.read_metadata(path).metadata
    assert stored[b"dfo.format_version"] == b"2"
    assert json.loads(stored[b"dfo.steps"]) == [
        {"verb": "rank", "by": ["financingRecipient"], "limit": 2}
    ]


@pytest.mark.parametrize(
    ("per", "pointer"),
    [
        (["destination"], "/dfo.steps/0/per"),
        ([], "/dfo.steps/0/per"),
        (["a", "a"], "/dfo.steps/0/per"),
        (["financingRecipient"], "/dfo.steps/0/per"),
        ("destination", "/dfo.steps/0/per"),
        ([""], "/dfo.steps/0/per/0"),
    ],
    ids=[
        "in-format-2",
        "empty",
        "repeated",
        "names-by",
        "not-an-array",
        "empty-column",
    ],
)
def test_a_per_the_format_does_not_allow_is_refused(
    tmp_path: Path, per: object, pointer: str
) -> None:
    path = tmp_path / "derived.parquet"
    # Format 2 refuses any per; format 3 refuses a per that breaks its rule.
    (_derived("rank") if per == ["destination"] else _partitioned()).save(path)
    table = pq.read_table(path)
    steps = [{"verb": "rank", "by": ["financingRecipient"], "limit": 2, "per": per}]
    metadata = {**table.schema.metadata, b"dfo.steps": json.dumps(steps).encode()}
    pq.write_table(table.replace_schema_metadata(metadata), path)
    with pytest.raises(FormatError) as caught:
        load_saved(path)
    assert (caught.value.reason, caught.value.pointer) == ("format_invalid", pointer)


def test_a_step_is_checked_in_key_order_so_both_clients_give_one_pointer(
    tmp_path: Path,
) -> None:
    path = tmp_path / "derived.parquet"
    _partitioned().save(path)
    table = pq.read_table(path)
    # A bad limit, verb and per: the limit is the first the loaders refuse.
    steps = [{"verb": 1, "by": ["a"], "limit": "x", "per": []}]
    metadata = {**table.schema.metadata, b"dfo.steps": json.dumps(steps).encode()}
    pq.write_table(table.replace_schema_metadata(metadata), path)
    with pytest.raises(FormatError) as caught:
        load_saved(path)
    assert caught.value.pointer == "/dfo.steps/0/limit"
    steps = [{"verb": 1, "by": ["a"], "limit": 2, "per": []}]
    metadata[b"dfo.steps"] = json.dumps(steps).encode()
    pq.write_table(table.replace_schema_metadata(metadata), path)
    with pytest.raises(FormatError) as caught:
        load_saved(path)
    assert caught.value.pointer == "/dfo.steps/0/verb"


_ROLES = {"financingProvider": "origin", "financingRecipient": "destination"}


@pytest.mark.parametrize(
    ("partition_by", "roles"),
    [
        (["financingProvider"], {"financingProvider": "origin"}),
        (["financingProvider", "time_period"], {"financingProvider": "origin"}),
    ],
    ids=["one-column", "two-columns"],
)
def test_a_written_format_3_file_always_loads_back(
    tmp_path: Path, partition_by: list[str], roles: dict[str, str]
) -> None:
    manifest = copy.deepcopy(load("analysis-rank-manifest.json"))
    manifest["recipe"]["tree"]["op_spec"]["parameters"]["partition_by"] = partition_by
    data = derived_dataset(
        _derived_member("rank"),
        manifest,
        (DATA / "analysis-rank-frame.parquet").read_bytes(),
        roles=roles,
    )
    path = tmp_path / "derived.parquet"
    data.save(path)
    assert load_saved(path)._steps == data._steps


@pytest.mark.parametrize(
    "partition_by",
    [["financingRecipient"], ["financingProvider", "financingProvider"], [""]],
    ids=["names-by", "repeated", "empty-column"],
)
def test_a_tree_whose_per_a_saved_file_could_not_hold_is_refused_at_build(
    partition_by: list[str],
) -> None:
    manifest = copy.deepcopy(load("analysis-rank-manifest.json"))
    manifest["recipe"]["tree"]["op_spec"]["parameters"]["partition_by"] = partition_by
    with pytest.raises(ContractError) as caught:
        derived_dataset(
            _derived_member("rank"),
            manifest,
            (DATA / "analysis-rank-frame.parquet").read_bytes(),
        )
    assert caught.value.code == "contract_violation"


def test_two_columns_called_by_one_role_give_a_per_that_names_by() -> None:
    manifest = copy.deepcopy(load("analysis-rank-manifest.json"))
    manifest["recipe"]["tree"]["op_spec"]["parameters"]["partition_by"] = [
        "financingProvider"
    ]
    with pytest.raises(ContractError) as caught:
        derived_dataset(
            _derived_member("rank"),
            manifest,
            (DATA / "analysis-rank-frame.parquet").read_bytes(),
            roles={
                "financingProvider": "destination",
                "financingRecipient": "destination",
            },
        )
    assert caught.value.code == "contract_violation"


def test_a_saved_derived_dataset_keeps_its_roots_groupby(tmp_path: Path) -> None:
    member = _derived_member()
    groupby = Groupby(by=("time_period",), op="sum")
    grouped = replace(member, roots=(replace(member.roots[0], groupby=groupby),))
    data = (DATA / "analysis-chain-frame.parquet").read_bytes()
    manifest = load("analysis-chain-manifest.json")
    path = tmp_path / "derived.parquet"
    derived_dataset(grouped, manifest, data).save(path)
    (loaded,) = load_saved(path).ref.members
    assert isinstance(loaded, DerivedRefMember)
    assert loaded.roots[0].groupby == groupby
    assert loaded.roots == grouped.roots


@pytest.mark.parametrize(
    ("key", "value", "pointer"),
    [
        (b"dfo.left_out", b"{garbage", "/dfo.left_out"),
        (b"dfo.left_out", b"[]", "/dfo.left_out"),
        (b"dfo.left_out", b'{"series": []}', "/dfo.left_out/complete"),
        (
            b"dfo.left_out",
            b'{"series": [{"coordinates": {"origin": 1}}], "complete": true}',
            "/dfo.left_out/series/0/step",
        ),
        (
            b"dfo.left_out",
            b'{"series": [{"coordinates": {"origin": 1}, "step": {"verb": "s", '
            b'"node": 0}, "side": "data", "reason": "r", "rows": 1}], '
            b'"complete": true}',
            "/dfo.left_out/series/0/coordinates/origin",
        ),
        (
            b"dfo.left_out",
            b'{"series": [{"coordinates": {}, "step": {"verb": "s", "node": -1}, '
            b'"side": "data", "reason": "r", "rows": 1}], "complete": true}',
            "/dfo.left_out/series/0/step/node",
        ),
        (
            b"dfo.left_out",
            b'{"series": [{"coordinates": {}, "step": {"verb": "s", "node": 0}, '
            b'"side": "data", "reason": "r", "rows": -1}], "complete": true}',
            "/dfo.left_out/series/0/rows",
        ),
        (b"dfo.steps", b'[{"verb": "rank", "by": []}]', "/dfo.steps/0/limit"),
    ],
    ids=[
        "not-json",
        "not-an-object",
        "complete-missing",
        "step-missing",
        "value-not-text",
        "node-negative",
        "rows-negative",
        "step-limit-missing",
    ],
)
def test_a_damaged_derived_key_raises_format_error(
    tmp_path: Path, key: bytes, value: bytes, pointer: str
) -> None:
    path = tmp_path / "derived.parquet"
    _derived().save(path)
    table = pq.read_table(path)
    metadata = {**table.schema.metadata, key: value}
    pq.write_table(table.replace_schema_metadata(metadata), path)
    with pytest.raises(FormatError) as caught:
        load_saved(path)
    assert (caught.value.reason, caught.value.pointer) == ("format_invalid", pointer)


@pytest.mark.parametrize(
    ("change", "pointer"),
    [
        ({"content_version": "ocv_" + "0" * 32}, None),
        ({"left_out": {}}, "/left_out"),
        ({"left_out": [{"step": {}}]}, "/left_out/0/coordinates"),
        (
            {
                "left_out": [
                    {
                        "coordinates": {},
                        "step": {"verb": "growth", "node": "0"},
                        "side": "data",
                        "reason": "endpoint_missing",
                        "rows": 1,
                    }
                ]
            },
            "/left_out/0/step/node",
        ),
        ({"left_out_complete": None}, "/left_out_complete"),
    ],
    ids=[
        "another-frame",
        "left-out-not-a-list",
        "series-damaged",
        "node-mistyped",
        "complete-null",
    ],
)
def test_a_derived_manifest_the_client_cannot_read_raises_contract_error(
    change: dict[str, Any], pointer: str | None
) -> None:
    manifest_body = {**load("analysis-chain-manifest.json"), **change}
    data = (DATA / "analysis-chain-frame.parquet").read_bytes()
    with pytest.raises(ContractError) as caught:
        derived_dataset(_derived_member(), manifest_body, data)
    assert caught.value.code == "contract_violation"
    assert getattr(caught.value, "pointer", None) == pointer


def test_a_derived_manifest_s_added_left_out_keys_are_ignored() -> None:
    manifest_body = load("analysis-chain-manifest.json")
    added = copy.deepcopy(manifest_body)
    for series in added["left_out"]:
        series["unit"] = "USDollar"
        series["step"]["op_id"] = "op_1"
    data = (DATA / "analysis-chain-frame.parquet").read_bytes()
    assert (
        derived_dataset(_derived_member(), added, data).left_out
        == derived_dataset(_derived_member(), manifest_body, data).left_out
    )


def test_left_out_series_hash_alike_whatever_the_coordinate_order() -> None:
    def series(coordinates: dict[str, str]) -> LeftOutSeries:
        return LeftOutSeries(
            coordinates, LeftOutStep("growth", 0), "data", "endpoint_missing", 1
        )

    first = series({"origin": "country/DEU", "destination": "country/NGA"})
    second = series({"destination": "country/NGA", "origin": "country/DEU"})
    assert first == second
    assert len({first, second}) == 1


def test_a_compare_lists_its_primary_input_s_steps_first() -> None:
    def step(verb: str, parameters: dict[str, Any], **inputs: Any) -> dict[str, Any]:
        return {"op_spec": {"verb": verb, "parameters": parameters}, "inputs": inputs}

    tree = step(
        "compare",
        {},
        # Compare reads `data`, its primary input, as the right frame.
        frame_ref=step("rank", {"rank_by": ["financingSource"], "limit": 5}),
        right_frame_ref=step("growth", {"entity_by": ["financingSource"]}),
    )
    manifest_body = {**load("analysis-chain-manifest.json"), "recipe": {"tree": tree}}
    data = (DATA / "analysis-chain-frame.parquet").read_bytes()
    dataset = derived_dataset(_derived_member(), manifest_body, data)
    assert [step.verb for step in dataset._steps] == ["growth", "rank", "compare"]


# A kept series whose unit is an object, as a frame in constant prices holds it.
_KEPT_IN = [
    {
        "series": {
            "measurementMethod": None,
            "stat_var": "dfo/grossOdaDisbursements",
            "unit": {"base_year": 2021, "currency": "USD", "prices": "constant"},
        },
        "time_periods": ["2020", "2021"],
    }
]
_ROOT_TOTALS = [
    {"role": "financingProvider", "entities": ["GroupOfSeven"], "provenance": "p/A"},
    {"role": "observationAbout", "entities": ["World"], "kept_in": _KEPT_IN},
]


def _kept_in(entry: PartyTotalsLeftOut) -> list[dict[str, Any]]:
    return [
        {"series": dict(kept.series), "time_periods": list(kept.time_periods)}
        for kept in entry.kept_in
    ]


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        (_ROOT_TOTALS, None, [(0, 0), (0, 1)]),
        ([_ROOT_TOTALS[0]], [_ROOT_TOTALS[1]], [(0, 0), (1, 1)]),
        (None, None, []),
        ({"role": "x"}, [[], _ROOT_TOTALS[0]], [(1, 0)]),
    ],
    ids=["one-root", "each-root", "older-server", "malformed-entries-dropped"],
)
def test_a_derived_dataset_reports_its_roots_party_totals(
    tmp_path: Path,
    first: object,
    second: object,
    expected: list[tuple[int, int]],
) -> None:
    manifest_body = copy.deepcopy(load("analysis-chain-manifest.json"))
    for root, served in zip(manifest_body["roots"], (first, second), strict=True):
        if served is not None:
            root["party_totals_left_out"] = served
    data = (DATA / "analysis-chain-frame.parquet").read_bytes()
    member = _derived_member()
    dataset = derived_dataset(member, manifest_body, data)
    assert [
        (entry.spec_id, entry.role, _kept_in(entry), entry.role_key)
        for entry in dataset.party_totals_left_out
    ] == [
        (
            member.roots[root].spec_id,
            _ROOT_TOTALS[index]["role"],
            _ROOT_TOTALS[index].get("kept_in", []),
            ("origin", None)[index],
        )
        for root, index in expected
    ]
    lines = [line for line in repr(dataset).splitlines() if "Party totals" in line]
    if expected:
        assert lines[0].startswith("  Party totals left out of the readings: ")
    else:
        assert lines == []
    path = tmp_path / "derived.parquet"
    dataset.save(path)
    assert load_saved(path).party_totals_left_out == dataset.party_totals_left_out
    assert "party_totals_left_out" not in json.dumps(
        json.loads(pq.read_metadata(path).metadata[b"dfo.ref"])
    )


@pytest.mark.parametrize(
    "unmatched",
    [None, "content_version", "spec_id"],
    ids=["reversed", "reversed-beside-unmatched", "reversed-beside-list-spec-id"],
)
def test_a_derived_dataset_orders_root_party_totals_by_the_ref_s_roots(
    tmp_path: Path, unmatched: str | None
) -> None:
    manifest_body = copy.deepcopy(load("analysis-chain-manifest.json"))
    for root, served in zip(manifest_body["roots"], _ROOT_TOTALS, strict=True):
        root["party_totals_left_out"] = [served]
    manifest_body["roots"].reverse()
    if unmatched is not None:
        first = manifest_body["roots"][0]
        changed = (
            "cv_" + "4" * 32 if unmatched == "content_version" else [first["spec_id"]]
        )
        manifest_body["roots"].insert(0, {**first, unmatched: changed})
    data = (DATA / "analysis-chain-frame.parquet").read_bytes()
    member = _derived_member()
    dataset = derived_dataset(member, manifest_body, data)
    assert [(entry.spec_id, entry.role) for entry in dataset.party_totals_left_out] == [
        (root.spec_id, served["role"])
        for root, served in zip(member.roots, _ROOT_TOTALS, strict=True)
    ]
    path = tmp_path / "derived.parquet"
    dataset.save(path)
    assert load_saved(path).party_totals_left_out == dataset.party_totals_left_out


def test_a_manifest_without_left_out_reads_as_none_left_out() -> None:
    manifest_body = {
        **load("analysis-chain-manifest.json"),
        "left_out": None,
        "left_out_complete": None,
        "recipe": None,
    }
    data = (DATA / "analysis-chain-frame.parquet").read_bytes()
    dataset = derived_dataset(_derived_member(), manifest_body, data)
    assert dataset.left_out == ()
    assert "  Derived: from 2 readings" in repr(dataset).splitlines()


# The keys the 0.1.0 loader requires in `dfo.dataset` and refuses beyond.
DATASET_KEYS_0_1_0 = {
    "member_citations",
    "warnings",
    "departures",
    "requested_operations",
    "assumptions",
    "complete",
    "missing",
    "held_until",
    "pinned",
    "stale",
    "layout_version",
    "member_rows",
}


def test_a_fetch_that_left_party_totals_out_names_them_and_saves_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = SCENARIOS["fetch-spec-party-totals-left-out"]
    exchanges = Exchanges(record, BASE_URLS["api-path"])
    clock = Clock(Pollers(monkeypatch).poll_waits)
    client = _client("sync", BASE_URLS["api-path"], exchanges, clock)
    (step,) = record["call"]
    data = _run(step, client, None, None)
    (served,) = record["exchanges"][0]["response"]["json"]["trace"][
        "party_totals_left_out"
    ]
    assert isinstance(served["provenance"], str)
    assert data.party_totals_left_out == (
        PartyTotalsLeftOut(
            spec_id=data.members[0].spec.spec_id,
            role="financingProvider",
            entities=tuple(served["entities"]),
            provenance=served["provenance"],
        ),
    )
    count = len(served["entities"])
    assert (
        f"  Party totals left out: {count} on financingProvider (origin) · "
        "data.party_totals_left_out"
    ) in repr(data).splitlines()

    path = tmp_path / "saved.parquet"
    data.save(path)
    stored = pq.read_metadata(path).metadata
    assert set(json.loads(stored[b"dfo.dataset"])) == DATASET_KEYS_0_1_0
    assert b"dfo.party_totals_left_out" in stored
    _assert_same(load_saved(path), data)


@pytest.mark.parametrize(
    ("served", "provenance", "every"),
    [
        ({"provenance": "provenance/OECD_DAC2a"}, "provenance/OECD_DAC2a", False),
        ({"provenance": None}, None, False),
        ({}, None, True),
        (
            {"provenance": "provenance/OECD_DAC2a", "kept_in": _KEPT_IN},
            "provenance/OECD_DAC2a",
            False,
        ),
    ],
    ids=["named", "rows-without-provenance", "every-provenance", "kept-in"],
)
def test_party_totals_keep_the_provenance_through_save_and_load(
    tmp_path: Path, served: dict[str, Any], provenance: str | None, *, every: bool
) -> None:
    body = manifest()
    entry = {"role": "financingRecipient", "entities": ["AfricaTotal"], **served}
    body["trace"] = {"party_totals_left_out": [entry], "other": 1}
    data = built(recorded_member(manifest=body))
    (read,) = data.party_totals_left_out
    assert (read.provenance, read.every_provenance) == (provenance, every)
    assert _kept_in(read) == served.get("kept_in", [])
    assert read.role_key == "destination"
    path = tmp_path / "saved.parquet"
    data.save(path)
    saved = json.loads(pq.read_metadata(path).metadata[b"dfo.party_totals_left_out"])
    assert saved[0].get("kept_in") == served.get("kept_in")
    assert load_saved(path).party_totals_left_out == data.party_totals_left_out


def test_a_dataset_without_party_totals_left_out_saves_no_key(tmp_path: Path) -> None:
    data = built()
    assert data.party_totals_left_out == ()
    assert not any("Party totals" in line for line in repr(data).splitlines())
    path = tmp_path / "saved.parquet"
    data.save(path)
    assert b"dfo.party_totals_left_out" not in pq.read_metadata(path).metadata


_TOTALS = {"role": "financingProvider", "entities": ["DACWorldBank"]}


def _with_kept_in(*items: object) -> dict[str, Any]:
    """A trace of one `_TOTALS` entry with `kept_in` holding `items`."""
    return {"party_totals_left_out": [{**_TOTALS, "kept_in": list(items)}]}


def _kept(unit: object, *periods: str) -> dict[str, Any]:
    """A kept series of one `unit` cell in `periods`, `1968` by default."""
    return {"series": {"unit": unit}, "time_periods": list(periods or ["1968"])}


@pytest.mark.parametrize(
    ("trace", "expected"),
    [
        ([], 0),
        ({"party_totals_left_out": {}}, 0),
        ({"party_totals_left_out": [[]]}, 0),
        ({"party_totals_left_out": [{"entities": []}]}, 0),
        ({"party_totals_left_out": [{"role": "financingProvider"}]}, 0),
        (
            {"party_totals_left_out": [{"role": "financingProvider", "entities": [1]}]},
            0,
        ),
        (
            {
                "party_totals_left_out": [
                    {"role": "financingProvider", "entities": [], "provenance": 2}
                ]
            },
            0,
        ),
        ({"party_totals_left_out": [[], _TOTALS, {"role": 1, "entities": []}]}, 1),
        ({"party_totals_left_out": [{**_TOTALS, "role": ""}]}, 0),
        ({"party_totals_left_out": [{**_TOTALS, "entities": ["G7", ""]}]}, 0),
        ({"party_totals_left_out": [{**_TOTALS, "kept_in": {}}]}, 0),
        (_with_kept_in(), 0),
        (_with_kept_in([]), 0),
        (_with_kept_in({**_kept("USD"), "rows": 2}), 0),
        (_with_kept_in({**_kept("USD"), "series": []}), 0),
        (_with_kept_in(_kept(2)), 0),
        (_with_kept_in(_kept("USD") | {"time_periods": []}), 0),
        (_with_kept_in(_kept("USD") | {"time_periods": [1968]}), 0),
        (_with_kept_in(_kept("USD", "")), 0),
        (_with_kept_in(_kept("USD", "2", "1")), 0),
        (_with_kept_in(_kept("USD", "1", "1")), 0),
        (_with_kept_in(_kept({"currency": "USD"}), _kept("USD")), 0),
        (_with_kept_in(_kept("USD"), _kept(None)), 0),
        (_with_kept_in(_kept({"b": 1}), _kept({"a": 2})), 0),
        (_with_kept_in(_kept("USD"), _kept("USD", "1969")), 0),
        (_with_kept_in(_kept(None), _kept("EUR"), _kept("USD"), _kept({"a": 2})), 1),
        (
            _with_kept_in(
                {"series": {"a": "x", "b": "z"}, "time_periods": ["1"]},
                {"series": {"a": "y", "b": "a"}, "time_periods": ["1"]},
            ),
            1,
        ),
        (
            {
                "party_totals_left_out": [
                    _TOTALS,
                    {**_TOTALS, "kept_in": [_kept("USD")]},
                    {**_TOTALS, "kept_in": [_kept("USD")]},
                ]
            },
            3,
        ),
    ],
    ids=[
        "trace-not-object",
        "list-not-array",
        "entry-not-object",
        "role-missing",
        "entities-missing",
        "entity-not-text",
        "provenance-not-text",
        "good-entry-beside-bad-ones",
        "role-empty",
        "entity-empty",
        "kept-in-not-array",
        "kept-in-empty",
        "kept-item-not-object",
        "kept-item-extra-key",
        "kept-series-not-object",
        "kept-cell-a-number",
        "kept-periods-empty",
        "kept-period-not-text",
        "kept-period-empty",
        "kept-periods-unsorted",
        "kept-period-repeated",
        "kept-object-before-string",
        "kept-string-before-null",
        "kept-objects-out-of-jcs-order",
        "kept-series-repeated",
        "kept-in-contract-order",
        "kept-in-ordered-by-first-column",
        "entries-sharing-role-and-provenance-kept-apart",
    ],
)
def test_a_malformed_party_totals_trace_reads_leniently(
    trace: object, expected: int
) -> None:
    body = manifest()
    body["trace"] = trace
    data = built(recorded_member(manifest=body))
    assert [entry.role for entry in data.party_totals_left_out] == [
        "financingProvider"
    ] * expected


def _saved() -> Dataset:
    """A dataset of two members and two gaps, with every provenance member filled."""
    (part,) = parse_parts(load("search-1.json"))
    assert isinstance(part, DefinitePart)
    asked = DefinitePart(
        status=part.status,
        spec=part.spec,
        departures=(Departure(code="closest_match", text="The closest reading."),),
        operations=(RequestedOperation(verb="rank", phrase="top 5", over="origin"),),
        assumptions=(AID_TYPE,),
    )
    first = with_retention(
        recorded_member(parts=("ODA",), answer_parts=(asked,)),
        {"pinned": False, "held_until": "2026-11-18T00:00:00Z"},
    )
    return build_dataset(
        [
            replace(first, fetched_at=LATER),
            replace(other_member(), fetched_at=FETCHED, from_cache=True),
        ],
        layout="long",
        complete=False,
        missing=_gaps(),
        stale=False,
        question=QUESTION,
    )


def _dataset_edit(
    change: Callable[[dict[str, Any]], None],
) -> Callable[[dict[bytes, bytes]], None]:
    """A metadata edit that changes the decoded `dfo.dataset` object in place."""

    def edit(metadata: dict[bytes, bytes]) -> None:
        rest = json.loads(metadata[b"dfo.dataset"])
        change(rest)
        metadata[b"dfo.dataset"] = json.dumps(rest).encode()

    return edit


@pytest.mark.parametrize(
    ("edit", "pointer"),
    [
        (lambda m: m.pop(b"dfo.citation"), "/dfo.citation"),
        (lambda m: m.update({b"dfo.citation": b"null"}), "/dfo.citation"),
        (lambda m: m.update({b"dfo.dataset": b"{garbage"}), "/dfo.dataset"),
        (lambda m: m.pop(b"dfo.sentence"), "/dfo.sentence"),
        (lambda m: m.update({b"dfo.sentence": b"\xff"}), "/dfo.sentence"),
        (lambda m: m.pop(b"dfo.ref"), "/dfo.dataset/member_citations"),
        (_dataset_edit(lambda d: d.pop("stale")), "/dfo.dataset/stale"),
        (_dataset_edit(lambda d: d.update(complete="no")), "/dfo.dataset/complete"),
        (_dataset_edit(lambda d: d.update(complete=True)), "/dfo.dataset/complete"),
        (_dataset_edit(lambda d: d.update(missing=[])), "/dfo.dataset/complete"),
        (
            _dataset_edit(lambda d: d.update(held_until="soon")),
            "/dfo.dataset/held_until",
        ),
        (
            _dataset_edit(lambda d: d["missing"][0].update(kind="bogus")),
            "/dfo.dataset/missing/0/kind",
        ),
        (
            _dataset_edit(lambda d: d["missing"][1].update(part=[])),
            "/dfo.dataset/missing/1/part",
        ),
        (
            _dataset_edit(
                lambda d: d["member_citations"][0]["sources"][0].update(label=5)
            ),
            "/dfo.dataset/member_citations/0/sources/0/label",
        ),
        (
            _dataset_edit(lambda d: d["departures"][0].pop("code")),
            "/dfo.dataset/departures/0/code",
        ),
        (
            _dataset_edit(lambda d: d["requested_operations"][0].update(over=1)),
            "/dfo.dataset/requested_operations/0/over",
        ),
        (
            _dataset_edit(lambda d: d["assumptions"][0].update(refs="x")),
            "/dfo.dataset/assumptions/0/refs",
        ),
        (_dataset_edit(lambda d: d.pop("member_rows")), "/dfo.dataset/member_rows"),
        (
            _dataset_edit(lambda d: d.update(member_rows=[4, 3])),
            "/dfo.dataset/member_rows",
        ),
        (
            _dataset_edit(lambda d: d.update(member_rows=[8])),
            "/dfo.dataset/member_rows",
        ),
        (
            _dataset_edit(lambda d: d.update(member_rows=[9, -1])),
            "/dfo.dataset/member_rows",
        ),
        (
            lambda m: m.update({b"dfo.party_totals_left_out": b"{}"}),
            "/dfo.party_totals_left_out",
        ),
        (
            lambda m: m.update(
                {b"dfo.party_totals_left_out": b'[{"role": "r", "entities": []}]'}
            ),
            "/dfo.party_totals_left_out/0/spec_id",
        ),
        (
            lambda m: m.update(
                {
                    b"dfo.party_totals_left_out": json.dumps(
                        [
                            {
                                "spec_id": json.loads(m[b"dfo.ref"])["members"][0][
                                    "spec"
                                ]["spec_id"],
                                "role": "r",
                                "entities": [],
                                "kept_in": [
                                    {"series": {}, "time_periods": ["2001", "2000"]}
                                ],
                            }
                        ]
                    ).encode()
                }
            ),
            "/dfo.party_totals_left_out/0/kept_in/0/time_periods",
        ),
        (lambda m: m.update({b"dfo.question": b"a bare text"}), "/dfo.question"),
        (lambda m: m.update({b"dfo.question": b"7"}), "/dfo.question"),
        (lambda m: m.update({b"dfo.fetched_at": b'"soon"'}), "/dfo.fetched_at"),
        (
            lambda m: m.update({b"dfo.fetched_at": b'"2026-11-13T09:14:05"'}),
            "/dfo.fetched_at",
        ),
        (lambda m: m.update({b"dfo.fetched_at": b"1763025245"}), "/dfo.fetched_at"),
    ],
    ids=[
        "citation-removed",
        "citation-null",
        "dataset-not-json",
        "sentence-removed",
        "sentence-not-utf8",
        "ref-removed",
        "flag-removed",
        "flag-not-boolean",
        "complete-beside-missing",
        "incomplete-without-missing",
        "held-until-not-a-date",
        "gap-kind-unknown",
        "gap-part-not-object",
        "source-label-not-text",
        "departure-without-code",
        "operation-over-not-text",
        "assumption-refs-not-array",
        "member-rows-removed",
        "member-rows-not-summing-to-the-rows",
        "member-rows-not-one-per-member",
        "member-rows-negative",
        "party-totals-not-array",
        "party-totals-without-spec-id",
        "kept-in-periods-unsorted",
        "question-not-json",
        "question-not-text",
        "fetched-at-not-a-time",
        "fetched-at-without-zone",
        "fetched-at-not-text",
    ],
)
def test_a_damaged_saved_file_raises_format_error(
    tmp_path: Path, edit: Callable[[dict[bytes, bytes]], None], pointer: str
) -> None:
    path = tmp_path / "saved.parquet"
    _saved().save(path)
    table = pq.read_table(path)
    metadata = dict(table.schema.metadata)
    edit(metadata)
    pq.write_table(table.replace_schema_metadata(metadata), path)
    with pytest.raises(FormatError) as caught:
        load_saved(path)
    assert (caught.value.reason, caught.value.pointer) == ("format_invalid", pointer)


def test_repr_leads_with_the_sentence() -> None:
    text = repr(built())
    assert text.startswith("<Dataset " + EXPECTED["members"][0]["sentence"])
    assert "Source: OECD Creditor Reporting System (CRS)" in text
    assert "Version: cv_bf242138f8d0a892c97da9373d1626f4" in text
    # The long layout holds time_period as integers, which the Rows line names.
    assert "  Rows: 4, time_period as integer years\n" in text
    assert "(exact)" in text
    assert text.splitlines()[-1].startswith("  Keep: data.save(")


@pytest.mark.parametrize(
    ("caller", "loaded", "names"),
    [("client", False, "client"), ("dfo", False, "dfo"), ("client", True, "dfo")],
    ids=["client", "default-client", "loaded"],
)
def test_the_repr_names_the_newest_fetch_on_the_client_that_fetched_it(
    tmp_path: Path, caller: str, *, loaded: bool, names: str
) -> None:
    data = build_dataset(
        [recorded_member()],
        layout="long",
        complete=True,
        missing=(),
        stale=False,
        caller=caller,
    )
    if loaded:
        data.save(tmp_path / "saved.parquet")
        data = load_saved(tmp_path / "saved.parquet")
    keep = repr(data).splitlines()[-1]
    assert keep.endswith(f"newest later: {names}.fetch(data.ref, latest=True)>")


def test_the_html_display_escapes_every_server_string() -> None:
    hostile = "<script>alert('x')</script>"
    member = recorded_member(sentence=f"Aid {hostile} & more")
    member.manifest["citation"]["sources"][0]["label"] = f"Source {hostile}"
    table = pq.read_table(PARQUET)
    table = table.set_column(
        table.column_names.index("financingProvider_label"),
        "financingProvider_label",
        pa.array([hostile] * table.num_rows),
    )
    markup = built(with_table(member, table))._repr_html_()
    assert "<script>" not in markup
    assert "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;" in markup
    assert "Aid &lt;script&gt;" in markup
    assert "&amp; more" in markup
    assert "Source &lt;script&gt;" in markup


def _gaps() -> tuple[Gap, ...]:
    parts = parse_parts(load("search-4.json"))
    (candidates,) = parse_parts(load("search-2.json"))
    assert isinstance(candidates, CandidatesPart)
    return (
        Gap(
            part_index=0,
            part=candidates,
            kind="choice",
            message="3 readings",
            options=candidates.candidates,
        ),
        Gap(
            part_index=1,
            part=parts[1],
            kind="no_data",
            message="No data for this part.",
        ),
    )


def _assert_same(loaded: Dataset, data: Dataset) -> None:
    assert loaded.to_arrow().equals(data.to_arrow(), check_metadata=True)
    for name in (
        "sentence",
        "members",
        "citation",
        "warnings",
        "departures",
        "requested_operations",
        "assumptions",
        "complete",
        "missing",
        "held_until",
        "pinned",
        "stale",
        "layout_version",
        "sources",
        "licence",
        "ref",
        "left_out",
        "party_totals_left_out",
        "question",
        "fetched_at",
    ):
        assert getattr(loaded, name) == getattr(data, name), name
    assert len(loaded) == len(data)
    assert [gap.part.raw for gap in loaded.missing] == [
        gap.part.raw for gap in data.missing
    ]
    assert [
        member.spec.definition
        for member in loaded.members
        if isinstance(member, Member)
    ] == [
        member.spec.definition for member in data.members if isinstance(member, Member)
    ]
