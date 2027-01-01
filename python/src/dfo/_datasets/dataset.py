"""The `Dataset` a fetch returns, and how fetched members become one.

A dataset holds its table and its provenance and carries no client, so its
conversions run offline. Several members stack into one table with a leading
`part` column labelling each row's member, and the dataset holds each member's row
count, in member order, so a member's rows are known without reading the labels,
which two members may share. Every table a dataset holds presents its
columns and rows in the contract's reading order, `READING_COLUMNS` first and
`stat_var` last, after the member's file was hashed, so the digest and the ref name
the server's file. `save` writes one Parquet file, the bytes `to_bytes` returns,
whose key-value metadata carries the provenance and the ref, which `dfo.load` reads
back. That file is the durable form. A dataset also pickles, for transfer between
processes that run the same client version, as `multiprocessing` does. Another
version may fail to load the pickle or load it wrong.

A saved file can also hold a frame DFO's `/api/v1` computed from a recipe of steps.
It opens with its steps, the series they left out, and the group totals the fetch
left out of the readings.

Both clients call this module. It is sync and works on local data only. It imports
pyarrow inside the functions that read or build a table, so `import dfo` stays light.
"""

from __future__ import annotations

import html
import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime
from itertools import accumulate
from os import PathLike
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Never, override

from dfo._core.codes import (
    CONTRACT_VIOLATION,
    REF_UNAVAILABLE,
    UNEXPECTED_RESPONSE,
)
from dfo._core.errors import ContractError, client_error, message_of
from dfo._core.json_text import jcs_text
from dfo._core.parse import parse_citation, parse_notices, parse_part
from dfo._core.refs import (
    AnyRefMember,
    DatasetRef,
    DerivedMember,
    DerivedRefMember,
    Member,
    RefMember,
    ResolvedPeriod,
    VersionRefMember,
    derived_member,
    load_ref,
    member_version,
    ref_object,
)
from dfo._core.text import single_line
from dfo._core.types import (
    DIGEST,
    Assumption,
    Candidate,
    CandidatesPart,
    Citation,
    CitationSource,
    Departure,
    FormatError,
    Gap,
    NoDataPart,
    Notice,
    Option,
    Rendering,
    RequestedOperation,
    Spec,
    check_keys,
    clipped,
    decode,
    decode_value,
    is_gap_kind,
    is_integer,
    matches,
    object_at,
)
from dfo._datasets.build import counted_rows, read_held_until
from dfo._generated.reading_order import READING_COLUMNS
from dfo._generated.role_keys import COLUMN_ROLE_KEYS

if TYPE_CHECKING:
    import pandas
    import polars
    import pyarrow as pa

# The table's type. An alias's value is evaluated only when read, so
# `typing.get_type_hints(Dataset)` resolves `_table` without importing pyarrow.
type _ArrowTable = pa.Table

# What iterating or indexing a dataset raises, which `pd.DataFrame(data)` shows.
_NOT_A_FRAME = (
    "A Dataset is a table with its provenance. Use data.to_pandas(), "
    "data.to_polars(), or pd.DataFrame.from_arrow(data)."
)

# The conversions of a Dataset, which an Answer and a Recipe name when asked for one.
DATA_METHODS = frozenset(
    {"to_pandas", "to_polars", "to_arrow", "to_rows", "save", "__arrow_c_stream__"}
)

# The column that labels each row's member in a dataset of several members.
PART_COLUMN = "part"

# The column the reading order puts after every other.
_LAST_COLUMN = "stat_var"

# The reading columns the rows do not sort by among the slots: a measure, and the
# time period, which sorts after every other key.
_NOT_SLOT_KEYS = ("value", "time_period")

# What a NaN cell or item stands as when cells are compared, so that NaN is the
# same value as NaN whatever its payload.
_NAN = object()

# The columns every artifact a dataset reads holds, in both layouts.
REQUIRED_COLUMNS = ("time_period", "value")

# The version of the provenance a saved file carries under `dfo.*` keys. A
# dataset of dataset versions saves format 1. A derived dataset saves format 2,
# whose `dfo.ref` is a format 2 ref and which adds `dfo.left_out` and
# `dfo.steps`, so a client that reads format 1 alone refuses it as a later format.
# A derived dataset with a partitioned ranking saves format 3, which lets a step
# carry `per`. Format 2 steps are the closed `{verb, by, limit}`.
# A dataset of versions fetched through `/v2` saves format 4, whose `dfo.ref` is a
# format 3 ref and which adds `dfo.version_files`, each member's digest and
# sentence, which the ref does not name, and `dfo.version_parts`, the words of the
# answer parts each member answers, when a member answers any.
SAVED_FORMAT_VERSION = 1
SAVED_DERIVED_FORMAT_VERSION = 2
SAVED_PER_FORMAT_VERSION = 3
SAVED_VERSION_FORMAT_VERSION = 4
# The rendering of a version fetched through `/v2`: the rows of the Parquet frame,
# every party total kept.
V2_RENDERING = Rendering("parquet", False, "frame")
# The format of the record `Provenance.to_json` writes.
PROVENANCE_FORMAT_VERSION = 1

# A member's retention: whether its version is pinned and the date it is held
# until, each None when unknown.
type _Retention = tuple[bool | None, date | None]

_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

# Rows the notebook display previews.
_PREVIEW_ROWS = 5


def day_text(day: date) -> str:
    """A day as a Dataset's repr prints it, such as `27 November 2026`."""
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


@dataclass(frozen=True, slots=True)
class FetchedMember:
    """One version, downloaded and ready to become part of a dataset.

    Attributes:
        spec: The version's spec.
        sentence: Search's sentence for the version.
        content_version: The version's id.
        manifest: The version's citation, warnings, retention and row count, as
            `dfo._datasets.version_facts.facts_manifest` writes them.
        digest: The digest of the downloaded artifact, `sha256:<hex>`.
        data: The artifact's bytes, a bare Parquet file, already checked against
            `digest`. `build_dataset` decodes it.
        fetched_at: When `data` left the server, in UTC to the second.
        moved_from: The exact versions the fetch asked for that the server moved
            to this one.
        parts: The words of the answer parts the version answers, in query order.
        stale: Whether DFO marks the version as due a check for newer data.
    """

    spec: Spec
    sentence: str
    content_version: str
    manifest: Mapping[str, Any] = field(repr=False)
    digest: str
    data: bytes = field(repr=False)
    fetched_at: datetime
    moved_from: tuple[VersionRefMember, ...] = ()
    parts: tuple[str, ...] = ()
    stale: bool = False


def fetch_time() -> datetime:
    """The current UTC time to the second, as a dataset's `fetched_at` holds it."""
    return datetime.now(UTC).replace(microsecond=0)


def _time_text(moment: datetime) -> str:
    """A UTC time as the repr prints it, such as `27 November 2026 09:14 UTC`."""
    moment = moment.astimezone(UTC)
    return f"{day_text(moment.date())} {moment:%H:%M} UTC"


def _iso_time(moment: datetime) -> str:
    """A UTC time as a saved file's `dfo.fetched_at` holds it, such as
    `2026-11-27T09:14:05Z`."""
    return f"{moment.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


@dataclass(frozen=True, slots=True)
class LeftOutStep:
    """The step of a saved frame's recipe that dropped a series.

    Attributes:
        verb: The step's operation, such as `growth`.
        node: The step's place in the recipe: 0 is the step that made the
            Dataset, and each step comes before the steps it reads from.
    """

    verb: str
    node: int


@dataclass(frozen=True, slots=True)
class LeftOutSeries:
    """A series a step of the recipe behind a saved frame dropped for missing data.

    The repr leads with the entity, as
    `LeftOutSeries(destination=country/NGA: growth dropped 1 row from data,
    endpoint_missing)`. The file names a column as the fetch that saved it did, by
    a role such as `destination` or by DFO's column, such as
    `financingRecipient`. The `stat_var` of a frame an earlier step computed,
    `dcid:ops_…`, is left out of the repr.

    `reason` is one of DFO's data-gap codes:

    - `endpoint_missing`: growth found no value in the window's first year or
      its last.
    - `zero_or_sign_crossing_base`: a relative growth's first-year value is
      zero, or the value changes sign, so the fraction has no meaning.
    - `non_finite`: the change worked out to a number too large to hold.
    - `unmatched_key`: the other reading holds no row for this member, as
      when a population reading lacks Ghana; `side` names the reading that
      held the row.
    - `period_unmatched`: the two readings share no year for this member, or
      hold some of its years on one side only.
    - `zero_denominator`: a quotient whose other reading sums to zero.
    - `unit_unbound`: the rows declare no unit, so the step could not check
      that both readings share one.

    Attributes:
        coordinates: The value of each column that names the series, by DFO's
            column names, such as `{"financingRecipient": "country/NGA"}`,
            which match the frame's columns.
        step: The step that dropped the series.
        side: The step input it came from: `data`, or `other` for the second
            reading of a two-reading operation.
        reason: Why the step dropped it, one of the codes above.
        rows: The rows of the series the step left out.
    """

    coordinates: Mapping[str, str]
    step: LeftOutStep
    side: str
    reason: str
    rows: int

    @override
    def __hash__(self) -> int:
        return hash(
            (
                frozenset(self.coordinates.items()),
                self.step,
                self.side,
                self.reason,
                self.rows,
            )
        )

    @override
    def __repr__(self) -> str:
        entity = [
            (key, value) for key, value in self.coordinates.items() if key != "stat_var"
        ]
        variable = self.coordinates.get("stat_var")
        if variable is not None and not variable.startswith("dcid:ops_"):
            entity.append(("stat_var", variable))
        named = ", ".join(f"{key}={value}" for key, value in entity)
        rows = "1 row" if self.rows == 1 else f"{self.rows:,} rows"
        lead = f"{named}: " if named else ""
        return single_line(
            f"LeftOutSeries({lead}{self.step.verb} dropped {rows} "
            f"from {self.side}, {self.reason})"
        )


@dataclass(frozen=True, slots=True)
class KeptSeries:
    """One series whose rows kept a `PartyTotalsLeftOut` entry's totals, and the
    periods in which they stayed.

    Attributes:
        series: Each column of the frame's grain other than the entry's role,
            `time_period` and `provenance`, such as `stat_var`, the frame's other
            role columns, `unit` and `measurementMethod`, mapped to the cell the
            series holds there: a string, None, or a unit as a dict.
        time_periods: The `time_period` values, sorted, in which the series kept
            the totals.
    """

    series: Mapping[str, object]
    time_periods: tuple[str, ...]

    @override
    def __hash__(self) -> int:
        return hash((jcs_text(self.series), self.time_periods))


@dataclass(frozen=True, slots=True)
class PartyTotalsLeftOut:
    """Group totals left out of one member's rows.

    A `/v2` version has one entry, which names no role. A file saved from
    `/api/v1` has one per party role, provenance and set of kept series and
    periods, in member order. Two of its entries can share a role and a
    provenance. The entries of a frame DFO computed describe each reading its
    recipe ran on, in the order of its roots.

    Attributes:
        spec_id: The spec of the member whose rows lost the totals, or for a
            derived Dataset the reading's.
        role: The party role, by DFO's column name, such as `financingProvider`.
            None for a `/v2` version, which does not name it.
        entities: The dcids of the totals left out, such as `DACCountriesTotal`.
        provenance: The dataset whose rows lost the totals, or None for rows with
            no provenance, or when `every_provenance` is true.
        every_provenance: Whether the totals left the rows of every dataset, as
            on a version DFO recorded before it named the provenance.
        kept_in: The series whose rows kept these totals, each with the
            periods in which they stayed, in the contract's order; empty when
            the totals left every series in every period.
        labels: The name of each total by its dcid, such as `{"DACCountriesTotal":
            "DAC countries"}`; empty for a file saved from `/api/v1`.
    """

    spec_id: str
    role: str | None
    entities: tuple[str, ...]
    provenance: str | None = None
    every_provenance: bool = False
    kept_in: tuple[KeptSeries, ...] = ()
    labels: Mapping[str, str] = field(default_factory=dict, hash=False)

    @property
    def role_key(self) -> str | None:
        """The key a caller names the role by in `entities`, `origin` or
        `destination`, or None for a column the client does not know."""
        return None if self.role is None else COLUMN_ROLE_KEYS.get(self.role)


@dataclass(frozen=True, slots=True)
class DerivedStep:
    """One step of a saved frame's recipe, as the repr names it.

    Attributes:
        verb: The operation.
        by: The columns or roles it keeps apart.
        limit: The most members it keeps, for a ranking.
        per: The columns or roles that split a ranking, each part ranked on
            its own.
    """

    verb: str
    by: tuple[str, ...] = ()
    limit: int | None = None
    per: tuple[str, ...] = ()

    def text(self) -> str:
        """The step as `rank by origin per destination, limit 10`."""
        text = self.verb + (f" by {', '.join(self.by)}" if self.by else "")
        if self.per:
            text += f" per {', '.join(self.per)}"
        return text + (f", limit {self.limit}" if self.limit is not None else "")


def steps_text(steps: Sequence[DerivedStep], source: str) -> str:
    """Steps in the order they run and what they start from, as
    `growth by origin, then rank by origin, limit 10, from 1 reading`."""
    done = ", then ".join(step.text() for step in steps)
    return f"{done}, from {source}" if done else f"from {source}"


@dataclass(frozen=True, slots=True, repr=False)
class Provenance:
    """Where a dataset came from, as one record to store beside the data.

    `data.provenance.to_json()` gives the record as JSON text, and
    `Provenance.from_json` reads it back, in this client or the TypeScript
    one. It holds what the file `data.save` writes holds of the same
    dataset, so the provenance of a dataset `dfo.load` read equals the
    provenance of the dataset that saved it. Two records are equal when
    they hold the same facts.

    Attributes:
        sentence: What the data shows, as `Dataset.sentence`.
        citation: How to cite the data, every member's sources together.
        fetched_at: When the data left the server, in UTC to the second; None
            when the fetch time of a member is unknown.
        question: The question the data answers, when it was fetched from an
            answer to one; None otherwise.
        warnings: The datasets surface's warnings about the members' data.
        members: One member per built spec or derived frame, each an exact
            version with its digest, parts, sentence, citation, `pinned` and
            `held_until`. Empty for a website bundle opened from a folder.
        complete: Whether every part of the question has a member, as
            `Dataset.complete`.
        missing: The parts a partial fetch left out, as `Dataset.missing`.
    """

    sentence: str
    citation: Citation
    fetched_at: datetime | None
    question: str | None
    warnings: tuple[Notice, ...]
    members: tuple[Member | DerivedMember, ...]
    complete: bool
    missing: tuple[Gap, ...]
    # `held_until` and `pinned`, from the members once, when the record is made.
    _retention_of_members: tuple[date | None, bool] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "_retention_of_members", dataset_retention(self.members)
        )

    @property
    def pinned(self) -> bool:
        """Whether every member's version is kept without a time limit. False
        with no members."""
        return self._retention_of_members[1]

    @property
    def held_until(self) -> date | None:
        """The earliest date any member's version not pinned can still be
        fetched. None when every member is pinned or no such member's date is
        known."""
        return self._retention_of_members[0]

    @property
    def ref(self) -> DatasetRef | None:
        """The exact versions the members name, to fetch them again with
        `dfo.fetch(ref)`; None when there are no members."""
        return DatasetRef.of(self.members) if self.members else None

    @override
    def __repr__(self) -> str:
        count = len(self.members)
        fetched = (
            "fetch time unknown"
            if self.fetched_at is None
            else f"fetched {_time_text(self.fetched_at)}"
        )
        noun = "member" if count == 1 else "members"
        return single_line(
            f"Provenance({clipped(self.sentence)}, {count} {noun}, {fetched})"
        )

    def to_json(self) -> str:
        """The record as JSON text, which `Provenance.from_json` reads back in
        any DFO client.

        The keys are `format_version`, `sentence`, `citation`, `fetched_at`,
        `question`, `ref`, `pinned`, `held_until`, `warnings`, `complete`,
        `missing`, and `members`, each member's `spec_id`, `content_version`,
        `digest`, `parts`, `sentence`, `citation`, `pinned` and `held_until`, with
        `cite_as`, `inputs` and `resolved_periods` where the member has them.
        `ref` is the object `DatasetRef.to_json` writes, or null with no
        members. Each `missing` entry is the part's `part_index`, `part`,
        `kind`, `message` and `options`, as the saved file holds it.
        """
        return json.dumps(provenance_object(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, value: str | bytes | dict[str, Any], /) -> Provenance:
        """Read a record written by any DFO client, from its JSON text, as str
        or bytes, or from the object `json.loads` gives for it. The TypeScript
        client's `Provenance.fromJSON` takes the text or the parsed value too.

        A key the format does not name is ignored, at the top level, in a
        member, in a citation and its sources, in a warning, and in a missing
        part and its options, so a record a later client wrote reads here. The
        ref keeps its own versioned format, which `DatasetRef.from_json` reads
        strictly.

        Raises:
            FormatError: The value is neither JSON text nor a JSON object,
                breaks the provenance format or comes from a later format
                version, a member differs from the member its ref names, the
                record's `pinned` or `held_until` differs from what its members
                give, members or none, `complete` is not whether `missing`
                is empty, or the ref breaks its own format, as
                `DatasetRef.from_json` raises, with a pointer under `/ref`.
        """
        record = (
            decode(value) if isinstance(value, str | bytes) else object_at(value, "")
        )
        _require(record, "", _PROVENANCE_KEYS)
        version = record["format_version"]
        if version != PROVENANCE_FORMAT_VERSION or isinstance(version, bool):
            raise FormatError(
                "format_invalid",
                "/format_version",
                f"not {PROVENANCE_FORMAT_VERSION}; a later client reads it",
            )
        stored = (
            () if record["ref"] is None else load_ref(record["ref"], "/ref").members
        )
        entries = _array(record["members"], "/members")
        if len(entries) != len(stored):
            raise FormatError(
                "format_invalid",
                "/members",
                f"holds {len(entries)} members for the {len(stored)} members ref names",
            )
        pinned = record["pinned"]
        if not isinstance(pinned, bool):
            raise FormatError("format_invalid", "/pinned", "not a boolean")
        question = record["question"]
        held_until = _load_day(record["held_until"], "/held_until")
        members = tuple(
            _provenance_member(entry, member, f"/members/{index}")
            for index, (entry, member) in enumerate(zip(entries, stored, strict=True))
        )
        check_retention(pinned, held_until, members, "")
        complete = record["complete"]
        if not isinstance(complete, bool):
            raise FormatError("format_invalid", "/complete", "not a boolean")
        missing = tuple(
            _load_gap(item, f"/missing/{index}", closed=False)
            for index, item in enumerate(_array(record["missing"], "/missing"))
        )
        check_complete(complete, missing, "")
        return cls(
            sentence=_string(record["sentence"], "/sentence"),
            citation=_load_citation(record["citation"], "/citation", closed=False),
            fetched_at=(
                None
                if record["fetched_at"] is None
                else _load_time(
                    _iso(record["fetched_at"], "/fetched_at"), "/fetched_at"
                )
            ),
            question=None if question is None else _string(question, "/question"),
            warnings=tuple(
                _load_warning(item, f"/warnings/{index}")
                for index, item in enumerate(_array(record["warnings"], "/warnings"))
            ),
            members=members,
            complete=complete,
            missing=missing,
        )


def provenance_object(provenance: Provenance) -> dict[str, Any]:
    """The record as the JSON object `Provenance.to_json` writes."""
    ref = provenance.ref
    return {
        "format_version": PROVENANCE_FORMAT_VERSION,
        "sentence": provenance.sentence,
        "citation": _citation_object(provenance.citation),
        "fetched_at": (
            None if provenance.fetched_at is None else _iso_time(provenance.fetched_at)
        ),
        "question": provenance.question,
        "ref": None if ref is None else ref_object(ref),
        "pinned": provenance.pinned,
        "held_until": _day_text(provenance.held_until),
        "warnings": [_warning_object(notice) for notice in provenance.warnings],
        "complete": provenance.complete,
        "missing": [_gap_object(gap) for gap in provenance.missing],
        "members": [
            {
                "spec_id": member.spec.spec_id,
                "content_version": member.content_version,
                "digest": member.digest,
                "parts": list(member.parts),
                "sentence": member.sentence,
                "citation": _citation_object(member.citation),
                **_retention_object(member),
                **_statements_object(member),
            }
            for member in provenance.members
        ],
    }


def _retention_object(member: Member | DerivedMember) -> dict[str, Any]:
    """A member's retention as the provenance record and `dfo.retention` hold it."""
    return {"pinned": member.pinned, "held_until": _day_text(member.held_until)}


def _statements_object(member: Member | DerivedMember) -> dict[str, Any]:
    """The link a version is cited by and what it was computed from, where the
    member holds them."""
    if not isinstance(member, Member):
        return {}
    held = {
        "cite_as": member.cite_as,
        "inputs": member.inputs,
        "resolved_periods": member.resolved_periods,
    }
    return {key: value for key, value in held.items() if value is not None}


def _day_text(day: date | None) -> str | None:
    return None if day is None else day.isoformat()


# The keys of the object `Provenance.to_json` writes, and of one member in it.
# A reader requires these and ignores any other.
_PROVENANCE_KEYS = (
    "format_version",
    "sentence",
    "citation",
    "fetched_at",
    "question",
    "ref",
    "pinned",
    "held_until",
    "warnings",
    "complete",
    "missing",
    "members",
)
_PROVENANCE_MEMBER_KEYS = (
    "spec_id",
    "content_version",
    "digest",
    "parts",
    "sentence",
    "citation",
    "pinned",
    "held_until",
)


def _provenance_member(
    value: object, stored: AnyRefMember, pointer: str
) -> Member | DerivedMember:
    """A provenance member, which names the ref member at its position, with its
    citation and retention. A version member's digest, sentence and parts, which
    its ref member does not name, come from the entry."""
    entry = object_at(value, pointer)
    _require(entry, pointer, _PROVENANCE_MEMBER_KEYS)
    spec_id, content_version = member_version(stored)
    named: dict[str, object] = {"spec_id": spec_id, "content_version": content_version}
    if isinstance(stored, VersionRefMember):
        version_file = _load_version_file(entry, pointer)
        parts = _load_parts(entry["parts"], f"{pointer}/parts")
    else:
        named |= {
            "digest": stored.digest,
            "parts": list(stored.parts),
            "sentence": stored.sentence,
        }
        version_file, parts = None, ()
    for key, expected in named.items():
        if entry[key] != expected:
            raise FormatError(
                "format_invalid",
                f"{pointer}/{key}",
                f"is not the {key} of the ref's member at the same position",
            )
    return _saved_member(
        stored,
        _load_citation(entry["citation"], f"{pointer}/citation", closed=False),
        _load_retention(entry, pointer),
        version_file,
        parts,
        facts=entry,
    )


def _load_parts(value: object, pointer: str) -> tuple[str, ...]:
    """The words of the answer parts a version member answers."""
    return tuple(
        _filled(item, f"{pointer}/{index}")
        for index, item in enumerate(_array(value, pointer))
    )


def _load_version_file(entry: Mapping[str, Any], pointer: str) -> tuple[str, str]:
    """A version member's stored `digest` and `sentence`."""
    _require(entry, pointer, ("digest", "sentence"))
    digest = entry["digest"]
    if not matches(DIGEST, digest):
        raise FormatError("format_invalid", f"{pointer}/digest", "not a digest")
    return digest, _string(entry["sentence"], f"{pointer}/sentence")


def _load_retention(entry: Mapping[str, Any], pointer: str) -> _Retention:
    """A member's stored `pinned`, a boolean or null, and `held_until`, an ISO
    date or null."""
    pinned = entry["pinned"]
    if pinned is not None and not isinstance(pinned, bool):
        raise FormatError(
            "format_invalid", f"{pointer}/pinned", "not a boolean or null"
        )
    return pinned, _load_day(entry["held_until"], f"{pointer}/held_until")


def check_complete(complete: bool, missing: Sequence[Gap], pointer: str) -> None:
    """Refuse a stored record, a saved file's `dfo.dataset` or a provenance
    record, whose `complete` is not whether `missing` is empty. Every client
    writes `complete` as true exactly when no part was left out.

    Raises:
        FormatError: At `{pointer}/complete`.
    """
    if complete == bool(missing):
        raise FormatError(
            "format_invalid",
            f"{pointer}/complete",
            "is not whether missing is empty: true exactly when no part was left out",
        )


def check_retention(
    pinned: bool,
    held_until: date | None,
    members: Sequence[Member | DerivedMember],
    pointer: str,
) -> None:
    """Refuse a stored record's `pinned` or `held_until` that differs from what
    its members' retention gives, as `dataset_retention` derives it: a saved
    file's `dfo.dataset` against its members, or a provenance record against
    its members. A record with no member is not pinned and has no
    `held_until`, so what a reader takes is what the record states.

    Raises:
        FormatError: At `{pointer}/pinned` or `{pointer}/held_until`.
    """
    derived_held, derived_pinned = dataset_retention(members)
    if pinned != derived_pinned:
        raise FormatError(
            "format_invalid",
            f"{pointer}/pinned",
            "is not what the members' pinned gives: true exactly when there are "
            "members and every one is pinned",
        )
    if held_until != derived_held:
        raise FormatError(
            "format_invalid",
            f"{pointer}/held_until",
            "is not the earliest held_until of the members not pinned",
        )


def dataset_retention(
    members: Iterable[Member | DerivedMember],
) -> tuple[date | None, bool]:
    """The earliest `held_until` of the members not pinned, and whether every
    member is pinned. A member whose `pinned` is unknown counts as not pinned.
    A dataset with no members is not pinned, as a website bundle opened from a
    folder names no version to keep."""
    members = tuple(members)
    if members and all(member.pinned is True for member in members):
        return None, True
    dates = [
        member.held_until
        for member in members
        if member.pinned is not True and member.held_until is not None
    ]
    return (min(dates) if dates else None), False


# The forms a provenance record writes a time and a date in, as its schema
# gives them, which both clients read alike.
_ISO_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?"
    r"(Z|[+-][0-9]{2}:[0-9]{2})"
)
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _iso(value: object, pointer: str, form: re.Pattern[str] = _ISO_TIME) -> str:
    """The string `value` in the ISO 8601 form `form` matches."""
    text = _string(value, pointer)
    if form.fullmatch(text) is None:
        raise FormatError("format_invalid", pointer, "not in the ISO 8601 form")
    return text


def _load_day(value: object, pointer: str) -> date | None:
    """A stored ISO date, `YYYY-MM-DD` on a date that exists, or None for null."""
    if value is None:
        return None
    return _load_held_until(_iso(value, pointer, _ISO_DATE), pointer)


def _warning_object(notice: Notice) -> dict[str, Any]:
    """A warning as a provenance record stores it: the four members the record
    format names, so a `/v2` warning's `params` stay out."""
    return {
        "code": notice.code,
        "severity": notice.severity,
        "message": notice.message,
        "spec_id": notice.spec_id,
    }


def _load_warning(value: object, pointer: str) -> Notice:
    """A provenance record's warning; a key it does not name is ignored."""
    obj = object_at(value, pointer)
    _require(obj, pointer, ("code", "severity", "message", "spec_id"))
    return Notice(
        **_strings(
            obj, pointer, ("code", "severity", "message"), ("spec_id",), closed=False
        )
    )


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Dataset:
    """A table of data with its provenance, one exact version per member.

    A fetch writes `time_period` as text: a year such as `"2022"`, or for a
    growth an interval of its first and last years, such as `"2021/2022"`. So
    `df[df.time_period == 2022]` finds no rows. A file saved in the long layout
    holds it as an integer year, and a merge of the two must cast one side first.
    The repr's Rows line names the type.

    Attributes:
        sentence: What the data shows, in Search's words, or the members' sentences
            in order when there are several.
        members: One member per built spec, each an exact version; readings
            that narrow to one spec share a member. A saved file of a frame DFO
            computed holds derived members instead. Empty for a website bundle opened
            from a folder, which names no artifact.
        citation: How to cite the data, every member's sources together.
        warnings: The datasets surface's warnings about the members' data.
        departures: How the readings differ from the question, from the parts
            `answer.fetch()` fetched. Empty for a dataset fetched outside an
            answer, as are the next two.
        requested_operations: Computations the question asked for, which the
            data leaves to the caller, from the same parts.
        assumptions: What Search assumed to read the question, from the same
            parts.
        complete: Whether every part of the question has a member. A fetch of a
            `DatasetRef` is complete for the members it names, since a ref
            carries no gaps, so a dataset saved from a partial fetch loses its
            gaps on the next ref fetch: save from a fetch without `partial`.
        missing: The parts left out of a partial fetch. Their candidates belong
            to no answer; fetch one with `dfo.fetch(candidate.spec)`.
        held_until: The earliest date any member's version can still be fetched
            without being pinned. None when every member is pinned or the server
            does not say.
        pinned: Whether every member's version is kept without a time limit.
        stale: Whether `latest="stored"` read a version DFO marks as due a check
            for newer data, or a file an earlier client saved came from its cache.
            False for every other fetch.
        fetched_at: When the data left the server, in UTC to the second: the
            earliest member's time. None for a file saved without one, and for a
            website bundle.
        question: The question the data answers, when it was fetched from an
            answer to one; None otherwise.
        layout_version: The column set of the table: `frame` for a fetch, a
            bundle's rendition, or a saved file's long layout version.
        left_out: Every series a step of the recipe behind a saved frame DFO
            computed dropped for missing data, at any step, each naming its step.
            Empty for a Dataset of dataset versions. DFO lists at most 2,000; the repr
            says "at least" when it dropped more.
        party_totals_left_out: The group totals, such as the DAC total, that each
            member's rows leave out, or that the inputs of a calculation were read
            without. One entry per member that leaves any out. A file saved from
            `/api/v1` has one per member or reading, party role, provenance and
            set of kept series and periods.
    """

    sentence: str
    members: tuple[Member | DerivedMember, ...]
    citation: Citation
    warnings: tuple[Notice, ...]
    departures: tuple[Departure, ...]
    requested_operations: tuple[RequestedOperation, ...]
    complete: bool
    missing: tuple[Gap, ...]
    stale: bool
    layout_version: str
    _table: _ArrowTable = field(repr=False)
    # Each member's row count, in member order, summing to the table's rows; empty
    # for a dataset of no members, whose table is one unit.
    _member_rows: tuple[int, ...] = field(repr=False)
    assumptions: tuple[Assumption, ...] = ()
    # The owner of the call the repr's newest-versions line names: the fetching
    # client's `client` or `dfo`, and `dfo` for a dataset `dfo.load` read.
    _caller: str = field(default="dfo", repr=False)
    left_out: tuple[LeftOutSeries, ...] = ()
    party_totals_left_out: tuple[PartyTotalsLeftOut, ...] = ()
    # Whether `left_out` lists every series the recipe dropped.
    _left_out_complete: bool = field(default=True, repr=False)
    # The recipe's steps in the order they ran, for the repr's derived line.
    _steps: tuple[DerivedStep, ...] = field(default=(), repr=False)
    # The share slot a share fetch read, as the repr's "Shown by" line names it:
    # `share k3Qx8vTa, slot 2 "Malaria grants", on 3 October 2026`. None otherwise.
    _shown_by: str | None = field(default=None, repr=False)
    fetched_at: datetime | None = None
    question: str | None = None
    # `held_until` and `pinned`, from the members once, when the dataset is made.
    _retention_of_members: tuple[date | None, bool] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "_retention_of_members", dataset_retention(self.members)
        )
        rows = self._member_rows
        if len(rows) != len(self.members) or (
            rows and sum(rows) != self._table.num_rows
        ):
            raise ValueError(
                f"{len(self.members)} members cannot hold the row counts {rows} "
                f"of a table of {self._table.num_rows} rows"
            )
        # Every way a dataset is made presents the same reading order.
        object.__setattr__(
            self, "_table", in_reading_order(self._table, member_rows=rows)
        )

    @property
    def held_until(self) -> date | None:
        """The earliest date any member's version not pinned can still be
        fetched, from the members' `held_until`."""
        return self._retention_of_members[0]

    @property
    def pinned(self) -> bool:
        """Whether every member's version is kept without a time limit; False
        with no members."""
        return self._retention_of_members[1]

    @property
    def cite_as(self) -> str | None:
        """The permanent link to cite the data by, such as
        `https://developmentfinance.org/v/cv_…`. None for a dataset of several
        members, each of which has its own `cite_as`, and for one whose version
        states none."""
        if len(self.members) != 1 or not isinstance(self.members[0], Member):
            return None
        return self.members[0].cite_as

    @property
    def ref(self) -> DatasetRef:
        """The exact versions the dataset holds, to fetch them again later.

        Raises:
            InvalidRequestError: The dataset is a website bundle opened from a
                folder, which names no version (`ref_unavailable`).
        """
        if (ref := self._ref()) is None:
            raise client_error(
                REF_UNAVAILABLE,
                "A website bundle opened from a folder names no version, so it has "
                "no ref; open the bundle's ZIP, or fetch the dataset with dfo.fetch",
                builtin=ValueError,
            )
        return ref

    def _ref(self) -> DatasetRef | None:
        return DatasetRef.of(self.members) if self.members else None

    @property
    def provenance(self) -> Provenance:
        """Where the data came from, as one record: `to_json()` gives it as
        JSON text to store beside the data, and `Provenance.from_json` reads
        it back."""
        return Provenance(
            sentence=self.sentence,
            citation=self.citation,
            fetched_at=self.fetched_at,
            question=self.question,
            warnings=self.warnings,
            members=self.members,
            complete=self.complete,
            missing=self.missing,
        )

    @property
    def sources(self) -> tuple[str, ...]:
        """The names of the sources the data comes from, each once."""
        return tuple(_labels(self.citation.sources))

    @property
    def licence(self) -> str:
        """The licences the sources publish under, joined by "; ", or empty when none says."""
        return "; ".join(
            _unique(
                source.licence
                for source in self.citation.sources
                if source.licence is not None
            )
        )

    def __len__(self) -> int:
        """The number of rows in the table."""
        return self._table.num_rows

    def __iter__(self) -> Never:
        """Refuse, naming the conversions: a dataset holds no Python rows."""
        raise TypeError(_NOT_A_FRAME)

    def __getitem__(self, key: object, /) -> Never:
        """Refuse, naming the conversions: a dataset holds no Python columns."""
        raise TypeError(_NOT_A_FRAME)

    def to_arrow(self) -> pa.Table:
        """The table as a `pyarrow.Table`, with the provenance in its schema metadata."""
        return self._table.replace_schema_metadata(self._metadata())

    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object:
        """A fresh Arrow C stream of the table, read by pandas, polars and DuckDB."""
        return self.to_arrow().__arrow_c_stream__(requested_schema)

    def to_pandas(self) -> pandas.DataFrame:
        """The table as a pandas DataFrame, with the provenance in `attrs`.

        `attrs` holds `sentence`, `citation`, `sources`, `licence`, `ref` as
        JSON, `complete`, and `missing`, a list of `{kind, message}` per part a
        partial fetch left out.

        A merge or a concat drops `attrs`. The provenance stays on the dataset.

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
        frame.attrs.update(self._attrs())
        return frame

    def to_polars(self) -> polars.DataFrame:
        """The table as a polars DataFrame.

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

    def save(self, path: str | PathLike[str], /) -> None:
        """Write the table to one Parquet file that carries the provenance and the ref.

        `path` is a local path, or a URI such as `s3://bucket/data.parquet` that
        pyarrow's filesystems reach. The file holds the bytes `to_bytes` returns.
        `dfo.load(path)` reads a local file back into a dataset with the same
        table, provenance and ref.
        """
        import pyarrow.parquet as pq  # noqa: PLC0415 - pyarrow loads on first use

        pq.write_table(self.to_arrow(), path)

    def to_bytes(self) -> bytes:
        """The Parquet file `save` writes, as bytes, to store where a path cannot
        reach, such as a database column or an HTTP upload.

        `dfo.load(data)` reads the bytes back as it reads the file.
        """
        import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use
        import pyarrow.parquet as pq  # noqa: PLC0415 - pyarrow loads on first use

        sink = pa.BufferOutputStream()
        pq.write_table(self.to_arrow(), sink)
        return sink.getvalue().to_pybytes()

    def __repr__(self) -> str:
        lines = [self.sentence, *(f"  {line}" for line in self._summary())]
        return "<Dataset " + "\n".join(single_line(line) for line in lines) + ">"

    def _repr_html_(self) -> str:
        items = "".join(f"<li>{_shown_html(line)}</li>" for line in self._summary())
        return (
            '<div class="dfo-dataset">'
            f"<p><strong>{_shown_html(self.sentence)}</strong></p>"
            f"<ul>{items}</ul>{_preview_html(self._table)}</div>"
        )

    def _summary(self) -> list[str]:
        """The repr's lines after the sentence, ending with the line that keeps
        the data and, for versions a fetch reads, later fetches their newest."""
        lines: list[str] = []
        if self.sources:
            lines.append("Source: " + "; ".join(self.sources))
        # The text of a bundle's citation is its title, which is its sentence.
        if self.citation.text not in {"", self.sentence}:
            lines.append(f"Cite: {self.citation.text}")
        lines.extend(self._derived_summary())
        if totals := _party_totals_line(
            self.party_totals_left_out,
            derived=any(isinstance(member, DerivedMember) for member in self.members),
        ):
            lines.append(totals)
        if self._shown_by is not None:
            lines.append(f"Shown by: {self._shown_by}")
        versions = [member.content_version for member in self.members]
        retention = self._retention()
        if versions:
            label = "Version" if len(versions) == 1 else "Versions"
            held = f", {retention}" if retention else ""
            lines.append(f"{label}: {', '.join(versions)} (exact){held}")
        elif retention:
            lines.append(retention[0].upper() + retention[1:])
        lines.append(f"Rows: {len(self):,}{self._period_type()}")
        if not self.complete:
            lines.append(f"Incomplete: {len(self.missing)} part(s) left out")
        if self.stale:
            lines.append(self._stale_line())
        keep = "Keep: data.save(path)"
        if versions and all(isinstance(m, Member) and m._v2 for m in self.members):
            keep += f" · newest later: {self._caller}.fetch(data.ref, latest=True)"
        lines.append(keep)
        return lines

    def _stale_line(self) -> str:
        """The repr's line for data that can lag DFO's newest: a version due a check,
        or data an earlier client read from its cache, with its fetch time."""
        if any(isinstance(member, Member) and member._v2 for member in self.members):
            return "Stale: DFO is due to check this version for newer data"
        fetched = (
            "fetch time unknown"
            if self.fetched_at is None
            else f"fetched {_time_text(self.fetched_at)}"
        )
        return f"Stale: read from a cache without asking for a newer version, {fetched}"

    def _period_type(self) -> str:
        """The type `time_period` holds, as the Rows line names it."""
        import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

        names = self._table.column_names
        if "time_period" not in names:
            return ""
        kind = self._table.schema.field("time_period").type
        if pa.types.is_integer(kind):
            return ", time_period as integer years"
        if pa.types.is_string(kind) or pa.types.is_large_string(kind):
            return ', time_period as text, such as "2022" or "2021/2022"'
        return f", time_period as {kind}"

    def _derived_summary(self) -> list[str]:
        """The lines of a derived dataset: its steps, the StatVars it summed, the
        period its latest years settled on, and the series it left out. Empty for
        dataset versions."""
        derived = [m for m in self.members if isinstance(m, DerivedMember)]
        if not derived:
            return []
        roots = _unique(root for member in derived for root in member.roots)
        readings = f"{len(roots)} reading" + ("" if len(roots) == 1 else "s")
        lines = [f"Derived: {steps_text(self._steps, readings)}"]
        if period := _period_line(derived[0].resolved_periods):
            lines.append(period)
        if self.left_out:
            count = len(self.left_out)
            least = "" if self._left_out_complete else "at least "
            lines.append(
                f"Missing data: {least}{count:,} series left out · data.left_out"
            )
        return lines

    def _retention(self) -> str | None:
        if self.pinned:
            return "pinned"
        if self.held_until is None:
            return None
        return f"held until {day_text(self.held_until)}, not pinned"

    def _attrs(self) -> dict[str, Any]:
        ref = self._ref()
        return {
            "sentence": self.sentence,
            "citation": self.citation.text,
            "sources": list(self.sources),
            "attributions": _unique(
                source.attribution
                for source in self.citation.sources
                if source.attribution is not None
            ),
            "licence": self.licence,
            "ref": ref.to_json() if ref is not None else None,
            "complete": self.complete,
            "missing": [
                {"kind": gap.kind, "message": gap.message} for gap in self.missing
            ],
        }

    def _metadata(self) -> dict[bytes, bytes]:
        """The provenance as the saved file's key-value metadata, under `dfo.*`
        keys. The values `Provenance.to_json` writes come from it, so the file
        and the record agree."""
        record = provenance_object(self.provenance)
        derived = any(isinstance(member, DerivedMember) for member in self.members)
        v2 = [m for m in self.members if isinstance(m, Member) and m._v2]
        if v2:
            version = SAVED_VERSION_FORMAT_VERSION
        elif not derived:
            version = SAVED_FORMAT_VERSION
        elif any(step.per for step in self._steps):
            version = SAVED_PER_FORMAT_VERSION
        else:
            version = SAVED_DERIVED_FORMAT_VERSION
        metadata = {
            "dfo.format_version": str(version),
            "dfo.sentence": record["sentence"],
            "dfo.citation": _dumps(_closed_citation_object(self.citation)),
            "dfo.sources": _dumps(list(self.sources)),
            "dfo.licence": self.licence,
            "dfo.dataset": _dumps(
                {
                    "member_citations": [
                        _closed_citation_object(member.citation)
                        for member in self.members
                    ],
                    "warnings": record["warnings"],
                    "departures": [asdict(item) for item in self.departures],
                    "requested_operations": [
                        asdict(item) for item in self.requested_operations
                    ],
                    "assumptions": [asdict(item) for item in self.assumptions],
                    "complete": record["complete"],
                    "missing": record["missing"],
                    "held_until": record["held_until"],
                    "pinned": record["pinned"],
                    "stale": self.stale,
                    "layout_version": self.layout_version,
                    "member_rows": list(self._member_rows),
                }
            ),
        }
        citations = [self.citation, *(member.citation for member in self.members)]
        if any(s.publisher or s.attribution for c in citations for s in c.sources):
            # A key of its own, since the sources of a saved citation are closed.
            first, *rest = map(_attributions_object, citations)
            metadata["dfo.attributions"] = _dumps(
                {"citation": first, "member_citations": rest}
            )
        if record["ref"] is not None:
            metadata["dfo.ref"] = _dumps(record["ref"])
            metadata["dfo.retention"] = _dumps(
                [_retention_object(member) for member in self.members]
            )
        if v2:
            metadata["dfo.version_files"] = _dumps(
                [{"digest": m.digest, "sentence": m.sentence} for m in v2]
            )
            # A key of its own, since `dfo.version_files` entries are closed and a
            # reader ignores a `dfo.*` key it does not name.
            if any(m.parts for m in v2):
                metadata["dfo.version_parts"] = _dumps([list(m.parts) for m in v2])
            totals = {
                entry.spec_id: [
                    {"id": dcid, "label": entry.labels.get(dcid, dcid)}
                    for dcid in entry.entities
                ]
                for entry in self.party_totals_left_out
            }
            facts = [
                _statements_object(m)
                | (
                    {"party_totals_left_out": totals[m.spec.spec_id]}
                    if m.spec.spec_id in totals
                    else {}
                )
                for m in v2
            ]
            if any(facts):
                metadata["dfo.version_facts"] = _dumps(facts)
        # Keys of their own, as for the party totals below.
        if record["question"] is not None:
            metadata["dfo.question"] = _dumps(record["question"])
        if record["fetched_at"] is not None:
            metadata["dfo.fetched_at"] = _dumps(record["fetched_at"])
        if derived:
            metadata["dfo.left_out"] = _dumps(
                {
                    "series": [_left_out_object(series) for series in self.left_out],
                    "complete": self._left_out_complete,
                }
            )
            metadata["dfo.steps"] = _dumps([_step_object(step) for step in self._steps])
        if self.party_totals_left_out and not v2:
            # A key of its own, since the 0.1.0 loader refuses any key in
            # `dfo.dataset` it does not know, and reads only the `dfo.*` keys it names.
            metadata["dfo.party_totals_left_out"] = _dumps(
                [_party_totals_object(entry) for entry in self.party_totals_left_out]
            )
        return {key.encode(): value.encode() for key, value in metadata.items()}


def _step_object(step: DerivedStep) -> dict[str, Any]:
    """A step as a saved file keeps it, with `per` only where the step has one,
    since format 2 steps are the closed `{verb, by, limit}`."""
    obj = asdict(step)
    if not step.per:
        del obj["per"]
    return obj


def _party_totals_line(
    entries: Sequence[PartyTotalsLeftOut], *, derived: bool
) -> str | None:
    """The repr's line counting the totals left out on each role, with the key a
    caller names it by where the client knows it, as `Party totals left out: 15
    on financingProvider (origin) · data.party_totals_left_out`, or None when
    none were. A derived Dataset's line counts the totals its readings left out."""
    by_role: dict[str | None, set[str]] = {}
    keys: dict[str | None, str | None] = {}
    for entry in entries:
        by_role.setdefault(entry.role, set()).update(entry.entities)
        keys[entry.role] = entry.role_key
    if not by_role:
        return None
    counts = ", ".join(
        f"{len(dcids):,}"
        + (f" on {role}" if role else "")
        + (f" ({key})" if (key := keys[role]) else "")
        for role, dcids in by_role.items()
    )
    label = (
        "Party totals left out of the readings" if derived else "Party totals left out"
    )
    return f"{label}: {counts} · data.party_totals_left_out"


def _period_line(periods: Sequence[ResolvedPeriod]) -> str | None:
    """The years a recipe's latest years settled on, and the newest year they
    count back from, as `Period: 2020 to 2024, counted back from 2024, ...`."""
    if not periods:
        return None
    # Each period is a year, and its offset counts years back from the newest.
    newest = int(periods[0].period) - periods[0].offset
    years = sorted({int(period.period) for period in periods})
    span = f"{years[0]}" if len(years) == 1 else f"{years[0]} to {years[-1]}"
    rule = "the newest year at least half the series hold"
    if years == [newest]:
        return f"Period: {newest}, {rule}"
    return f"Period: {span}, counted back from {newest}, {rule}"


def in_reading_order(table: pa.Table, *, member_rows: Sequence[int]) -> pa.Table:
    """`table` with its columns and rows in the reading-order rule's order.

    `member_rows` holds each member's row count, in member order. The table is
    stacked, its first column `part`, when it counts more than one member; in a
    table of one member, or of none, `part` is an ordinary column.

    The columns are `part` first when stacked, then the first name of each
    `READING_COLUMNS` slot the table holds, in slot order, then the other columns
    whose values differ between rows, then those holding one value in every row,
    null included, each group in the table's order, and `stat_var` last. Varying is
    judged over the whole table, so a stacked one's members are judged together.

    Two cells hold the same value when they are equal: a list cell item by item
    in order, a struct cell field by field in any order, 0.0 the same as -0.0,
    and NaN the same as NaN.

    The rows of each member, its `member_rows` count of consecutive rows, sort by
    the filled slots other than `value` and `time_period`, then by the varying
    columns, then by `stat_var` when it varies, then by `time_period`: ascending,
    nulls last, ties in the table's order. A list or struct column is no sort
    key. The members keep their order. Applied to its own result, the order
    changes nothing.

    Raises:
        ContractError: A column holds a type the order cannot compare, such as
            a 16-bit float as a sort key or a map (`contract_violation`).
    """
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

    try:
        return _ordered(table, member_rows=member_rows)
    except (
        pa.ArrowNotImplementedError,
        pa.ArrowInvalid,
        pa.ArrowTypeError,
    ) as error:
        raise client_error(
            CONTRACT_VIOLATION, f"The dataset's table cannot be ordered: {error}"
        ) from error


def _ordered(table: pa.Table, *, member_rows: Sequence[int]) -> pa.Table:
    """The body of `in_reading_order`, raising pyarrow's errors."""
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

    names = table.column_names
    lead = names[:1] if len(member_rows) > 1 else []
    held = set(names[len(lead) :])
    filled = [
        found
        for slot in READING_COLUMNS
        if (found := next((name for name in slot if name in held), None))
    ]
    placed = {*lead, *filled, _LAST_COLUMN}
    others = [name for name in names if name not in placed]
    varying = [name for name in others if _varies(table[name])]
    last = [_LAST_COLUMN] if _LAST_COLUMN in held else []
    presented = [
        *lead,
        *filled,
        *varying,
        *(name for name in others if name not in varying),
        *last,
    ]
    if presented != names:
        table = table.select(presented)

    keys = [
        name
        for name in [
            *(name for name in filled if name not in _NOT_SLOT_KEYS),
            *varying,
            *(name for name in last if _varies(table[name])),
            *(["time_period"] if "time_period" in held else []),
        ]
        if not _is_list_or_struct(table.schema.field(name).type)
    ]
    if table.num_rows < 2 or not keys:
        return table
    sorting = [(name, "ascending") for name in keys]
    # Arrow's sort is stable and puts nulls last by default.
    runs = [run.sort_by(sorting) for run in _member_runs(table, member_rows)]
    return runs[0] if len(runs) == 1 else pa.concat_tables(runs)


def _is_list_or_struct(data_type: pa.DataType) -> bool:
    """Whether a column of `data_type` holds list or struct cells."""
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

    return (
        pa.types.is_list(data_type)
        or pa.types.is_large_list(data_type)
        or pa.types.is_struct(data_type)
    )


def _varies(column: pa.ChunkedArray) -> bool:
    """Whether `column` holds more than one value, null counting as one. List and
    struct cells compare by `_cell_key`; 0.0 is -0.0 and every NaN is every other."""
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use
    import pyarrow.compute as pc  # noqa: PLC0415 - pyarrow loads on first use

    if _is_list_or_struct(column.type):
        keys = (
            _cell_key(cell) for chunk in column.chunks for cell in chunk.to_pylist()
        )
        first = next(keys, None)
        return any(key != first for key in keys)
    if pa.types.is_float16(column.type):
        # Arrow before 26 has no unique kernel for 16-bit floats, so they are cast
        # to doubles, which hold them exactly.
        column = column.cast(pa.float64())
    unique = column.unique()
    if len(unique) < 2 or not pa.types.is_floating(unique.type):
        return len(unique) > 1
    # Arrow's unique tells 0.0 from -0.0, and one NaN payload from another. Over
    # the unique values, as doubles, adding 0.0 turns -0.0 into 0.0, and one NaN
    # stands for every NaN. pyarrow generates its compute functions at import, so
    # they are called by name.
    values = unique.cast(pa.float64())
    folded = pc.call_function(
        "if_else",
        [
            pc.call_function("is_nan", [values]),
            pa.scalar(math.nan),
            pc.call_function("add", [values, pa.scalar(0.0)]),
        ],
    )
    return len(folded.unique()) > 1


def _cell_key(cell: object) -> object:
    """A hashable stand-in for a list or struct cell, equal for two cells that hold
    the same value: list items in order, struct fields in any order, 0.0 as -0.0
    and NaN as NaN."""
    if isinstance(cell, float) and math.isnan(cell):
        return _NAN
    if isinstance(cell, list):
        return tuple(_cell_key(item) for item in cell)
    if isinstance(cell, dict):
        return frozenset((name, _cell_key(value)) for name, value in cell.items())
    return cell


def _member_runs(table: pa.Table, member_rows: Sequence[int]) -> list[pa.Table]:
    """`table` split into its members' rows by their counts, or whole for one member
    or none."""
    if len(member_rows) < 2:
        return [table]
    starts = [0, *accumulate(member_rows)]
    return [
        table.slice(start, count)
        for start, count in zip(starts, member_rows, strict=False)
    ]


def build_dataset(members: Sequence[FetchedMember], *, caller: str = "dfo") -> Dataset:
    """Make one dataset from the members a fetch downloaded.

    Each member's artifact must decode as Parquet, hold `time_period` and
    `value` columns of distinct names, hold rows when its manifest's coverage
    counts some, and, when it holds rows, a numeric `value`. An empty member adds
    no rows to a stacked table.

    Several members stack into one table in member order, each member's rows
    together, a `part` column first, which `_part_labels` fills, then the
    members' columns gathered in member order, each once. Columns one member lacks
    are null in its rows, and a column whose types differ in width widens, as an
    int32 with an int64 to int64 and an integer with a double to double. The
    dataset presents the columns and rows by `in_reading_order`.

    Args:
        members: The members, in the order given to the fetch.
        caller: The fetching client's hint name, `client` or `dfo`, which the
            repr's newest-versions line names.

    Raises:
        ValueError: No members.
        ContractError: A member's artifact is not Parquet
            (`unexpected_response`); an artifact breaks the rules above, or two
            members hold a column whose types cannot widen to one
            (`contract_violation`).
    """
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

    if not members:
        raise ValueError("a dataset needs at least one member")
    tables: list[pa.Table] = []
    built: list[Member] = []
    warnings: list[Notice] = []
    for fetched in members:
        pinned, held_until = served_retention(fetched.manifest)
        built.append(
            Member(
                parts=fetched.parts,
                spec=fetched.spec,
                content_version=fetched.content_version,
                sentence=fetched.sentence,
                citation=parse_citation(fetched.manifest.get("citation")),
                digest=fetched.digest,
                rendering=V2_RENDERING,
                pinned=pinned,
                held_until=held_until,
                retention=served_retention_state(fetched.manifest),
                cite_as=fetched.manifest.get("cite_as"),
                inputs=fetched.manifest.get("inputs"),
                resolved_periods=fetched.manifest.get("resolved_periods"),
                _v2=True,
                _moved_from=fetched.moved_from,
            )
        )
        warnings.extend(parse_notices(fetched.manifest.get("warnings")))
        tables.append(
            read_artifact(
                fetched.data,
                digest=fetched.digest,
                spec_id=fetched.spec.spec_id,
                manifest=fetched.manifest,
            )
        )
    member_rows = tuple(table.num_rows for table in tables)

    if len(tables) > 1:
        tables = [
            _with_part(table, label)
            for table, label in zip(tables, _part_labels(built), strict=True)
        ]
        # An empty member adds no rows, and its all-text columns would not
        # widen to the others' types.
        tables = [table for table in tables if table.num_rows] or tables[:1]
        try:
            table = pa.concat_tables(tables, promote_options="permissive")
        # ArrowInvalid covers a cell too large for the unified type.
        except (pa.ArrowTypeError, pa.ArrowInvalid) as error:
            raise client_error(
                CONTRACT_VIOLATION,
                f"The members' tables cannot stack into one: {error}",
            ) from error
    else:
        table = tables[0]

    return Dataset(
        sentence=" ".join(member.sentence for member in built),
        members=tuple(built),
        citation=_merge_citations(member.citation for member in built),
        warnings=tuple(_unique_notices(warnings)),
        departures=(),
        requested_operations=(),
        complete=True,
        missing=(),
        stale=any(fetched.stale for fetched in members),
        layout_version="frame",
        party_totals_left_out=version_totals(
            (fetched.spec.spec_id, fetched.manifest) for fetched in members
        ),
        _table=table.replace_schema_metadata(None),
        _member_rows=member_rows,
        _caller=caller,
        fetched_at=min(fetched.fetched_at for fetched in members),
    )


def read_party_totals(
    value: object, pointer: str, *, spec_id: str
) -> PartyTotalsLeftOut:
    """One entry of `party_totals_left_out` as a saved file keeps it.

    It is `{role, entities, provenance, kept_in}`, where an absent `provenance`
    means every dataset's rows and an absent `kept_in` means the totals left every
    series in every period.

    Raises:
        FormatError: A key of that shape is missing or of the wrong type, `role`
            or an entity is empty, or `kept_in` breaks `_read_kept_in`.
            `pointer` locates it.
    """
    obj = object_at(value, pointer)
    _require(obj, pointer, ("role", "entities"))
    entities = tuple(
        _filled(item, f"{pointer}/entities/{index}")
        for index, item in enumerate(_array(obj["entities"], f"{pointer}/entities"))
    )
    provenance = obj.get("provenance")
    if provenance is not None:
        _string(provenance, f"{pointer}/provenance")
    kept_in = (
        _read_kept_in(obj["kept_in"], f"{pointer}/kept_in") if "kept_in" in obj else ()
    )
    return PartyTotalsLeftOut(
        spec_id=spec_id,
        role=_filled(obj["role"], f"{pointer}/role"),
        entities=entities,
        provenance=provenance,
        every_provenance="provenance" not in obj,
        kept_in=kept_in,
    )


def _read_kept_in(value: object, pointer: str) -> tuple[KeptSeries, ...]:
    """An entry's `kept_in`: a non-empty list of `{series, time_periods}` objects
    in the contract's order, which `_series_order` gives, no two holding the same
    series. A series maps column names to a string, null or object, and
    `time_periods` is a non-empty list of non-empty strings, sorted by code
    point, each once.

    Raises:
        FormatError: `value` breaks that shape or order. `pointer` locates it.
    """
    items = _array(value, pointer)
    if not items:
        raise FormatError("format_invalid", pointer, "is an empty list")
    kept: list[KeptSeries] = []
    previous: tuple[tuple[str, int, str], ...] | None = None
    for index, item in enumerate(items):
        at = f"{pointer}/{index}"
        obj = object_at(item, at)
        check_keys(obj, at, required=("series", "time_periods"))
        series = dict(object_at(obj["series"], f"{at}/series"))
        for column, cell in series.items():
            if not (cell is None or isinstance(cell, str | dict)):
                raise FormatError(
                    "format_invalid",
                    f"{at}/series/{column}",
                    "is not a string, null or object",
                )
        periods = tuple(
            _filled(period, f"{at}/time_periods/{position}")
            for position, period in enumerate(
                _array(obj["time_periods"], f"{at}/time_periods")
            )
        )
        if not periods or list(periods) != sorted(set(periods)):
            raise FormatError(
                "format_invalid",
                f"{at}/time_periods",
                "is not a non-empty sorted list of distinct periods",
            )
        order = _series_order(series, f"{at}/series")
        if previous is not None and order <= previous:
            raise FormatError(
                "format_invalid",
                at,
                "repeats a series or lists it before one it sorts after",
            )
        previous = order
        kept.append(KeptSeries(series=series, time_periods=periods))
    return tuple(kept)


def _series_order(
    series: Mapping[str, object], pointer: str
) -> tuple[tuple[str, int, str], ...]:
    """The key `kept_in` items sort by: the series' cells in column-name order,
    a null cell before a string and a string before an object, strings by code
    point and objects by the code points of their RFC 8785 (JCS) text."""
    order: list[tuple[str, int, str]] = []
    for column in sorted(series):
        cell = series[column]
        if cell is None:
            order.append((column, 0, ""))
        elif isinstance(cell, str):
            order.append((column, 1, cell))
        else:
            try:
                order.append((column, 2, jcs_text(cell)))
            except ValueError as error:
                raise FormatError(
                    "format_invalid", f"{pointer}/{column}", str(error)
                ) from None
    return tuple(order)


def version_statements(facts: Mapping[str, Any]) -> dict[str, Any]:
    """What a version's facts, or a saved file's record of them, state of where the
    version is cited, what it was computed from and which group totals it left out.
    A member of another shape is left out."""
    stated: dict[str, Any] = {}
    if isinstance(link := facts.get("cite_as"), str):
        stated["cite_as"] = link
    inputs = facts.get("inputs")
    if isinstance(inputs, Mapping) and all(
        isinstance(version, str) for version in inputs.values()
    ):
        stated["inputs"] = dict(inputs)
    if isinstance(periods := facts.get("resolved_periods"), Mapping):
        stated["resolved_periods"] = dict(periods)
    served = facts.get("party_totals_left_out")
    totals = [
        {"id": entry["id"], "label": entry["label"]}
        for entry in (served if isinstance(served, list) else ())
        if isinstance(entry, Mapping)
        and isinstance(entry.get("id"), str)
        and isinstance(entry.get("label"), str)
    ]
    if totals:
        stated["party_totals_left_out"] = totals
    return stated


def version_totals(
    versions: Iterable[tuple[str, Mapping[str, Any]]],
) -> tuple[PartyTotalsLeftOut, ...]:
    """The group totals `/v2` versions left out, one entry for each that left any,
    from its dataset id and what `version_statements` reads of it."""
    return tuple(
        PartyTotalsLeftOut(
            spec_id=dataset,
            role=None,
            entities=tuple(total["id"] for total in totals),
            every_provenance=True,
            labels={total["id"]: total["label"] for total in totals},
        )
        for dataset, stated in versions
        if (totals := stated.get("party_totals_left_out"))
    )


def _party_totals_object(entry: PartyTotalsLeftOut) -> dict[str, Any]:
    """An entry as a saved file keeps it: the served shape with its spec id."""
    obj: dict[str, Any] = {
        "spec_id": entry.spec_id,
        "role": entry.role,
        "entities": list(entry.entities),
    }
    if not entry.every_provenance:
        obj["provenance"] = entry.provenance
    if entry.kept_in:
        obj["kept_in"] = [
            {"series": dict(kept.series), "time_periods": list(kept.time_periods)}
            for kept in entry.kept_in
        ]
    return obj


def _load_party_totals(
    text: str, members: Sequence[AnyRefMember]
) -> tuple[PartyTotalsLeftOut, ...]:
    """A saved file's `dfo.party_totals_left_out`, whose entries name a dataset
    member of the ref or a root of a derived member (a derived member's own id
    is refused), in member order and then in the member's root order. A spec id can
    name several of these, so each entry takes the first one at or after the one
    the entry before it took, which finds an order whenever one exists."""
    pointer = "/dfo.party_totals_left_out"
    named = [
        spec_id
        for member in members
        for spec_id in (
            [root.spec_id for root in member.roots]
            if isinstance(member, DerivedRefMember)
            else [member_version(member)[0]]
        )
    ]
    loaded: list[PartyTotalsLeftOut] = []
    position = 0
    for index, item in enumerate(_array(decode_value(text, pointer), pointer)):
        at = f"{pointer}/{index}"
        obj = object_at(item, at)
        check_keys(
            obj,
            at,
            required=("spec_id", "role", "entities"),
            allowed=("provenance", "kept_in"),
        )
        spec_id = _string(obj["spec_id"], f"{at}/spec_id")
        try:
            position = named.index(spec_id, position)
        except ValueError:
            raise FormatError(
                "format_invalid",
                f"{at}/spec_id",
                "names a spec that is no member of dfo.ref or root of a derived "
                "member, or lists them out of order",
            ) from None
        loaded.append(read_party_totals(obj, at, spec_id=spec_id))
    return tuple(loaded)


def read_artifact(
    data: bytes,
    *,
    digest: str,
    spec_id: str,
    manifest: Mapping[str, Any],
) -> pa.Table:
    """An artifact's bytes as a table. The coverage of `manifest` counts its rows.

    Raises:
        ContractError: The bytes are not Parquet (`unexpected_response`), or
            break a rule `_artifact_fault` checks (`contract_violation`).
    """
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use
    import pyarrow.parquet as pq  # noqa: PLC0415 - pyarrow loads on first use

    name = f"The artifact {digest} of {spec_id}"
    try:
        table = pq.ParquetFile(pa.BufferReader(data)).read()
    # pyarrow raises OSError, outside ArrowException, for a damaged footer or page
    except (pa.ArrowException, OSError) as error:
        raise client_error(
            UNEXPECTED_RESPONSE, f"{name} is not a Parquet file this client reads"
        ) from error
    if (fault := _artifact_fault(table, manifest)) is None:
        return table
    raise client_error(CONTRACT_VIOLATION, f"{name} {fault}")


def _artifact_fault(table: pa.Table, manifest: Mapping[str, Any]) -> str | None:
    """What keeps a decoded artifact from being a dataset's table, or None.

    The server writes every column of an empty file as text, so the type of
    `value` is checked only when the file holds rows.
    """
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

    names = table.column_names
    if fault := _schema_fault(table.schema):
        return fault
    for column in REQUIRED_COLUMNS:
        if column not in names:
            return f"holds no {column} column"
    if table.num_rows == 0:
        if counted := counted_rows(manifest):
            return f"holds no rows, and its manifest counts {counted}"
        return None
    kind = table.schema.field("value").type
    if not (
        pa.types.is_integer(kind)
        or pa.types.is_floating(kind)
        or pa.types.is_decimal(kind)
        or pa.types.is_null(kind)
    ):
        return f"holds a value column of {kind}, not numbers"
    return None


def _schema_fault(schema: pa.Schema) -> str | None:
    """What keeps an artifact's columns from a dataset's table, or None: two
    columns of one name, or a column `_nesting_fault` refuses."""
    if len(set(schema.names)) != len(schema.names):
        return "holds two columns of one name"
    faults = ((column.name, _nesting_fault(column.type)) for column in schema)
    return next(
        (f"holds a column {name} {fault}" for name, fault in faults if fault), None
    )


def _nesting_fault(data_type: pa.DataType) -> str | None:
    """What keeps a column of `data_type` from a dataset's table, at any depth, or
    None: a nested type other than a list or a struct, such as a map, or a struct
    that names a field twice."""
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

    if pa.types.is_list(data_type) or pa.types.is_large_list(data_type):
        return _nesting_fault(data_type.value_type)
    if pa.types.is_struct(data_type):
        fields = [data_type.field(index) for index in range(data_type.num_fields)]
        if len({field.name for field in fields}) != len(fields):
            return "of structs that name a field twice"
        return next(
            filter(None, (_nesting_fault(field.type) for field in fields)), None
        )
    if pa.types.is_nested(data_type):
        return f"of {data_type}, which is no list or struct"
    return None


def saved_dataset(table: pa.Table, metadata: Mapping[bytes, bytes]) -> Dataset:
    """Rebuild a dataset from a file `Dataset.save` wrote.

    Raises:
        FormatError: The metadata is not a saved dataset's or is of a later
            format, at `/dfo.format_version`, or a `dfo.*` key is missing or
            breaks the saved format. The pointer starts with the key, as in
            `/dfo.dataset/missing`.
    """
    values = _saved_values(metadata)
    versions = tuple(
        str(version)
        for version in (
            SAVED_FORMAT_VERSION,
            SAVED_DERIVED_FORMAT_VERSION,
            SAVED_PER_FORMAT_VERSION,
            SAVED_VERSION_FORMAT_VERSION,
        )
    )
    if values.get("dfo.format_version") not in versions:
        raise FormatError(
            "format_invalid",
            "/dfo.format_version",
            "the file carries no dataset saved by this client's format versions "
            f"{', '.join(versions[:-1])} and {versions[-1]}; a later client reads it",
        )
    rest = decode(_saved_value(values, "dfo.dataset"), "/dfo.dataset")
    check_keys(rest, "/dfo.dataset", required=_SAVED_DATASET_KEYS)
    ref = DatasetRef.from_json(values["dfo.ref"]) if "dfo.ref" in values else None
    ref_members = ref.members if ref is not None else ()
    citations = _array(rest["member_citations"], "/dfo.dataset/member_citations")
    if len(citations) != len(ref_members):
        raise FormatError(
            "format_invalid",
            "/dfo.dataset/member_citations",
            f"holds {len(citations)} citations for the {len(ref_members)} members "
            "dfo.ref names",
        )
    pinned = _flag(rest, "pinned")
    held_until = _load_held_until(rest["held_until"])
    retentions = _load_saved_retention(
        values.get("dfo.retention"),
        len(ref_members),
        pinned=pinned,
        held_until=held_until,
    )
    version_files = _load_version_files(values.get("dfo.version_files"), ref_members)
    version_parts = _load_version_parts(values.get("dfo.version_parts"), ref_members)
    version_facts = _load_version_facts(values.get("dfo.version_facts"), ref_members)
    citation, member_citations = _load_attributions(
        values.get("dfo.attributions"),
        _load_citation(
            decode(_saved_value(values, "dfo.citation"), "/dfo.citation"),
            "/dfo.citation",
        ),
        [
            _load_citation(stored, f"/dfo.dataset/member_citations/{index}")
            for index, stored in enumerate(citations)
        ],
    )
    members = tuple(
        _saved_member(stored, cited, retention, version_file, parts, facts=facts)
        for stored, cited, retention, version_file, parts, facts in zip(
            ref_members,
            member_citations,
            retentions,
            version_files,
            version_parts,
            version_facts,
            strict=True,
        )
    )
    check_retention(pinned, held_until, members, "/dfo.dataset")
    member_rows = _load_member_rows(
        rest["member_rows"], members=len(members), rows=table.num_rows
    )
    # Only a derived dataset carries left-out series and steps.
    derived = any(isinstance(member, DerivedMember) for member in members)
    v2 = any(isinstance(member, VersionRefMember) for member in ref_members)
    version = values["dfo.format_version"]
    if v2:
        allowed, holds = (str(SAVED_VERSION_FORMAT_VERSION),), "holds /v2 versions"
    elif derived:
        allowed = (str(SAVED_DERIVED_FORMAT_VERSION), str(SAVED_PER_FORMAT_VERSION))
        holds = "holds a derived member"
    else:
        allowed, holds = (str(SAVED_FORMAT_VERSION),), "holds dataset members"
    if version not in allowed:
        raise FormatError(
            "format_invalid",
            "/dfo.format_version",
            f"is {version} for a file whose dfo.ref {holds}; it is "
            f"{' or '.join(allowed)}",
        )
    complete = _flag(rest, "complete")
    missing = tuple(
        _load_gap(item, pointer) for pointer, item in _items(rest, "missing")
    )
    check_complete(complete, missing, "/dfo.dataset")
    party_totals = (
        _load_party_totals(text, ref_members)
        if (text := values.get("dfo.party_totals_left_out")) is not None
        else version_totals(
            (member_version(member)[0], facts)
            for member, facts in zip(ref_members, version_facts, strict=True)
        )
    )
    return Dataset(
        sentence=_saved_value(values, "dfo.sentence"),
        members=members,
        citation=citation,
        warnings=tuple(
            Notice(
                **_strings(item, pointer, ("code", "severity", "message"), ("spec_id",))
            )
            for pointer, item in _items(rest, "warnings")
        ),
        departures=tuple(
            Departure(
                **_strings(
                    item, pointer, ("code", "text"), ("asked", "shown", "binding_ref")
                )
            )
            for pointer, item in _items(rest, "departures")
        ),
        requested_operations=tuple(
            _load_operation(item, pointer)
            for pointer, item in _items(rest, "requested_operations")
        ),
        assumptions=tuple(
            _load_assumption(item, pointer)
            for pointer, item in _items(rest, "assumptions")
        ),
        complete=complete,
        missing=missing,
        stale=_flag(rest, "stale"),
        layout_version=_string(rest["layout_version"], "/dfo.dataset/layout_version"),
        _table=table.replace_schema_metadata(None),
        _member_rows=member_rows,
        party_totals_left_out=party_totals,
        fetched_at=(
            _load_fetched_at(text)
            if (text := values.get("dfo.fetched_at")) is not None
            else None
        ),
        question=(
            _string(decode_value(text, "/dfo.question"), "/dfo.question")
            if (text := values.get("dfo.question")) is not None
            else None
        ),
        **(
            _load_derived(values, per=version == str(SAVED_PER_FORMAT_VERSION))
            if derived
            else {}
        ),
    )


def _load_version_files(
    text: str | None, members: Sequence[AnyRefMember]
) -> list[tuple[str, str] | None]:
    """A saved file's `dfo.version_files`, the digest and sentence of each
    version member, None for every other member. A file whose ref holds no
    version member carries none."""
    pointer = "/dfo.version_files"
    count = sum(isinstance(member, VersionRefMember) for member in members)
    if text is None:
        if count:
            raise FormatError("format_invalid", pointer, "missing")
        return [None] * len(members)
    entries = _array(decode_value(text, pointer), pointer)
    if len(entries) != count:
        raise FormatError(
            "format_invalid",
            pointer,
            f"holds {len(entries)} entries for the {count} /v2 versions dfo.ref names",
        )
    files = iter(
        _load_version_file(object_at(entry, f"{pointer}/{index}"), f"{pointer}/{index}")
        for index, entry in enumerate(entries)
    )
    return [
        next(files) if isinstance(member, VersionRefMember) else None
        for member in members
    ]


def _load_version_parts(
    text: str | None, members: Sequence[AnyRefMember]
) -> list[tuple[str, ...]]:
    """A saved file's `dfo.version_parts`, the words of the answer parts each
    version member answers, empty for every other member. A file whose members answer
    no part carries none."""
    if text is None:
        return [()] * len(members)
    pointer = "/dfo.version_parts"
    entries = _array(decode_value(text, pointer), pointer)
    count = sum(isinstance(member, VersionRefMember) for member in members)
    if len(entries) != count:
        raise FormatError(
            "format_invalid",
            pointer,
            f"holds {len(entries)} entries for the {count} /v2 versions dfo.ref names",
        )
    parts = iter(
        _load_parts(entry, f"{pointer}/{index}") for index, entry in enumerate(entries)
    )
    return [
        next(parts) if isinstance(member, VersionRefMember) else ()
        for member in members
    ]


def _load_version_facts(
    text: str | None, members: Sequence[AnyRefMember]
) -> list[Mapping[str, Any]]:
    """A saved file's `dfo.version_facts`, what each version member's facts state
    (`version_statements`), empty for every other member and where the file has none."""
    if text is None:
        return [{}] * len(members)
    pointer = "/dfo.version_facts"
    entries = _array(decode_value(text, pointer), pointer)
    count = sum(isinstance(member, VersionRefMember) for member in members)
    if len(entries) != count:
        raise FormatError(
            "format_invalid",
            pointer,
            f"holds {len(entries)} entries for the {count} /v2 versions dfo.ref names",
        )
    facts = iter(
        version_statements(object_at(entry, f"{pointer}/{index}"))
        for index, entry in enumerate(entries)
    )
    return [
        next(facts) if isinstance(member, VersionRefMember) else {}
        for member in members
    ]


def _load_saved_retention(
    text: str | None, members: int, *, pinned: bool, held_until: date | None
) -> list[_Retention]:
    """A saved file's `dfo.retention`, one retention per member. A file without
    it, such as one a client before 0.3.0 saved, reads every member as pinned
    when the dataset is pinned. Otherwise each member's `pinned` is unknown and
    its `held_until` is the dataset's, the earliest of its members' dates, so
    every member is held at least that long and the dataset reads the date it
    saved."""
    if text is None:
        return [(True, None) if pinned else (None, held_until)] * members
    pointer = "/dfo.retention"
    entries = _array(decode_value(text, pointer), pointer)
    if len(entries) != members:
        raise FormatError(
            "format_invalid",
            pointer,
            f"holds {len(entries)} entries for the {members} members dfo.ref names",
        )
    retentions: list[_Retention] = []
    for index, value in enumerate(entries):
        at = f"{pointer}/{index}"
        entry = object_at(value, at)
        _require(entry, at, ("pinned", "held_until"))
        retentions.append(_load_retention(entry, at))
    return retentions


def _load_fetched_at(text: str) -> datetime:
    """A saved `dfo.fetched_at`, a JSON string holding an ISO 8601 time with a
    zone, in UTC."""
    pointer = "/dfo.fetched_at"
    return _load_time(decode_value(text, pointer), pointer)


def _load_time(stored: object, pointer: str) -> datetime:
    """A stored ISO 8601 time with a zone, in UTC."""
    value = _string(stored, pointer)
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as error:
        raise FormatError("format_invalid", pointer, "not an ISO 8601 time") from error
    if moment.tzinfo is None:
        raise FormatError("format_invalid", pointer, "a time without a zone")
    return moment.astimezone(UTC)


def _saved_member(
    stored: AnyRefMember,
    citation: Citation,
    retention: _Retention = (None, None),
    version_file: tuple[str, str] | None = None,
    parts: tuple[str, ...] = (),
    *,
    facts: Mapping[str, Any] = MappingProxyType({}),
) -> Member | DerivedMember:
    """A saved ref's member as the dataset holds it, with its citation and
    retention, and for a version member the digest and sentence in
    `version_file`, the answer `parts` it answers and what its `facts` state."""
    pinned, held_until = retention
    if isinstance(stored, VersionRefMember):
        if version_file is None:
            raise FormatError(
                "format_invalid", "/dfo.version_files", "missing for a /v2 version"
            )
        digest, sentence = version_file
        stated = version_statements(facts)
        return Member(
            parts=parts,
            spec=Spec(stored.dataset, {}, sentence or None),
            content_version=stored.version,
            sentence=sentence,
            citation=citation,
            digest=digest,
            rendering=V2_RENDERING,
            pinned=pinned,
            held_until=held_until,
            cite_as=stated.get("cite_as"),
            inputs=stated.get("inputs"),
            resolved_periods=stated.get("resolved_periods"),
            _v2=True,
        )
    if isinstance(stored, RefMember):
        return Member(
            parts=stored.parts,
            spec=stored.spec,
            content_version=stored.content_version,
            sentence=stored.sentence,
            citation=citation,
            digest=stored.digest,
            rendering=stored.rendering,
            pinned=pinned,
            held_until=held_until,
        )
    return derived_member(stored, citation, pinned=pinned, held_until=held_until)


def _left_out_object(series: LeftOutSeries) -> dict[str, Any]:
    return {
        "coordinates": dict(series.coordinates),
        "step": {"verb": series.step.verb, "node": series.step.node},
        "side": series.side,
        "reason": series.reason,
        "rows": series.rows,
    }


def _load_derived(values: Mapping[str, str], *, per: bool) -> dict[str, Any]:
    """A saved file's `dfo.left_out` and `dfo.steps`, as the `Dataset` fields
    they fill; none when the file holds dataset versions. `per` says whether the
    file's format lets a step carry `per`."""
    loaded: dict[str, Any] = {}
    if (text := values.get("dfo.left_out")) is not None:
        series, complete = _load_left_out(decode(text, "/dfo.left_out"))
        loaded["left_out"] = series
        loaded["_left_out_complete"] = complete
    if (text := values.get("dfo.steps")) is not None:
        pointer = "/dfo.steps"
        loaded["_steps"] = tuple(
            _load_step(item, f"{pointer}/{index}", per=per)
            for index, item in enumerate(_array(decode_value(text, pointer), pointer))
        )
    return loaded


def _load_left_out(obj: Mapping[str, Any]) -> tuple[tuple[LeftOutSeries, ...], bool]:
    """A saved `dfo.left_out`: the dropped series and whether they are all."""
    pointer = "/dfo.left_out"
    check_keys(obj, pointer, required=("series", "complete"))
    complete = obj["complete"]
    if not isinstance(complete, bool):
        raise FormatError("format_invalid", f"{pointer}/complete", "not a boolean")
    items = _array(obj["series"], f"{pointer}/series")
    return (
        tuple(
            read_left_out_series(item, f"{pointer}/series/{index}")
            for index, item in enumerate(items)
        ),
        complete,
    )


def read_left_out_series(value: object, pointer: str) -> LeftOutSeries:
    """One dropped series as the derived manifest serves it and a saved file
    keeps it: `{coordinates, step: {verb, node}, side, reason, rows}`. A key
    outside that shape is ignored, so a member DFO adds reads as before.

    Raises:
        FormatError: A key of that shape is missing or of the wrong type;
            `pointer` locates it.
    """
    obj = object_at(value, pointer)
    _require(obj, pointer, ("coordinates", "step", "side", "reason", "rows"))
    coordinates = object_at(obj["coordinates"], f"{pointer}/coordinates")
    for key, item in coordinates.items():
        _string(item, f"{pointer}/coordinates/{key}")
    step = object_at(obj["step"], f"{pointer}/step")
    _require(step, f"{pointer}/step", ("verb", "node"))
    node = step["node"]
    if not is_integer(node) or node < 0:
        raise FormatError("format_invalid", f"{pointer}/step/node", "not a node index")
    rows = obj["rows"]
    if not is_integer(rows) or rows < 0:
        raise FormatError("format_invalid", f"{pointer}/rows", "not a row count")
    return LeftOutSeries(
        coordinates=dict(coordinates),
        step=LeftOutStep(
            verb=_string(step["verb"], f"{pointer}/step/verb"), node=int(node)
        ),
        side=_string(obj["side"], f"{pointer}/side"),
        reason=_string(obj["reason"], f"{pointer}/reason"),
        rows=int(rows),
    )


def _require(obj: Mapping[str, Any], pointer: str, keys: Sequence[str]) -> None:
    """Refuse a missing key of `keys`; any other key passes."""
    for key in keys:
        if key not in obj:
            raise FormatError("format_invalid", f"{pointer}/{key}", "missing")


def _load_step(value: object, pointer: str, *, per: bool) -> DerivedStep:
    obj = object_at(value, pointer)
    check_keys(
        obj,
        pointer,
        required=("verb", "by", "limit"),
        allowed=("per",) if per else (),
    )
    limit = obj["limit"]
    if limit is not None and not is_integer(limit):
        raise FormatError("format_invalid", f"{pointer}/limit", "not an integer")
    verb = _string(obj["verb"], f"{pointer}/verb")
    by = tuple(
        _string(item, f"{pointer}/by/{index}")
        for index, item in enumerate(_array(obj["by"], f"{pointer}/by"))
    )
    columns = ()
    if "per" in obj:
        items = _array(obj["per"], f"{pointer}/per")
        columns = _check_per(items, verb=verb, by=by, pointer=f"{pointer}/per")
    return DerivedStep(
        verb=verb,
        by=by,
        limit=None if limit is None else int(limit),
        per=columns,
    )


def _check_per(
    items: Sequence[object], *, verb: str, by: Sequence[str], pointer: str
) -> tuple[str, ...]:
    """Check a step's `per` and return it as a tuple. It must be a non-empty
    array of distinct, non-empty strings that names no column `by` names, on a
    rank step.

    Raises:
        FormatError: `per` breaks one of those rules, at `pointer`.
    """
    columns = tuple(
        _filled(item, f"{pointer}/{index}") for index, item in enumerate(items)
    )
    if not columns:
        raise FormatError("format_invalid", pointer, "is empty")
    if len(set(columns)) != len(columns):
        raise FormatError("format_invalid", pointer, "repeats a column")
    if verb != "rank":
        raise FormatError("format_invalid", pointer, "only a rank step has per")
    if shared := [column for column in columns if column in by]:
        raise FormatError(
            "format_invalid", pointer, f"names {shared[0]}, which by names"
        )
    return columns


# The keys a saved file's `dfo.dataset` object holds.
_SAVED_DATASET_KEYS = (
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
)


def _saved_values(metadata: Mapping[bytes, bytes]) -> dict[str, str]:
    """A saved file's `dfo.*` metadata, decoded as text."""
    values: dict[str, str] = {}
    for key, value in metadata.items():
        if not key.startswith(b"dfo."):
            continue
        name = key.decode(errors="replace")
        try:
            values[name] = value.decode()
        except UnicodeDecodeError as error:
            raise FormatError("format_invalid", f"/{name}", "not UTF-8") from error
    return values


def _saved_value(values: Mapping[str, str], key: str) -> str:
    if key not in values:
        raise FormatError("format_invalid", f"/{key}", "missing")
    return values[key]


def _items(obj: Mapping[str, Any], key: str) -> Iterator[tuple[str, Any]]:
    """Each item of the saved array `obj[key]`, with its pointer."""
    pointer = f"/dfo.dataset/{key}"
    for index, item in enumerate(_array(obj[key], pointer)):
        yield f"{pointer}/{index}", item


def _array(value: object, pointer: str) -> list[Any]:
    if not isinstance(value, list):
        raise FormatError("format_invalid", pointer, "not an array")
    return value


def _string(value: object, pointer: str) -> str:
    if not isinstance(value, str):
        raise FormatError("format_invalid", pointer, "not a string")
    return value


def _filled(value: object, pointer: str) -> str:
    """A non-empty string."""
    text = _string(value, pointer)
    if not text:
        raise FormatError("format_invalid", pointer, "an empty string")
    return text


def _flag(obj: Mapping[str, Any], key: str) -> bool:
    value = obj[key]
    if not isinstance(value, bool):
        raise FormatError("format_invalid", f"/dfo.dataset/{key}", "not a boolean")
    return value


def _strings(
    value: object,
    pointer: str,
    required: Sequence[str],
    optional: Sequence[str] = (),
    *,
    closed: bool = True,
) -> dict[str, Any]:
    """A saved object of string members, of which the optional ones may be null.
    A closed object refuses a key it does not name; an open one leaves it out."""
    obj = object_at(value, pointer)
    if closed:
        check_keys(obj, pointer, required=required, allowed=optional)
    else:
        _require(obj, pointer, required)
    named = {key: obj[key] for key in (*required, *optional) if key in obj}
    for key, item in named.items():
        if not (item is None and key in optional):
            _string(item, f"{pointer}/{key}")
    return named


def _load_member_rows(value: object, *, members: int, rows: int) -> tuple[int, ...]:
    """A saved file's row count per member: one non-negative integer per member
    of `dfo.ref`, summing to the file's `rows` when there are members."""
    pointer = "/dfo.dataset/member_rows"
    counts = _array(value, pointer)
    if not all(is_integer(count) and count >= 0 for count in counts):
        raise FormatError("format_invalid", pointer, "not non-negative integers")
    member_rows = tuple(int(count) for count in counts)
    if len(member_rows) != members:
        raise FormatError(
            "format_invalid",
            pointer,
            f"holds {len(member_rows)} counts for the {members} members dfo.ref names",
        )
    if member_rows and sum(member_rows) != rows:
        raise FormatError(
            "format_invalid",
            pointer,
            f"counts {sum(member_rows)} rows in a file of {rows}",
        )
    return member_rows


def _load_held_until(
    value: object, pointer: str = "/dfo.dataset/held_until"
) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(_string(value, pointer))
    except ValueError as error:
        raise FormatError("format_invalid", pointer, "not an ISO date") from error


def _load_operation(value: object, pointer: str) -> RequestedOperation:
    obj = dict(object_at(value, pointer))
    target_year = obj.pop("target_year", None)
    if target_year is not None and not is_integer(target_year):
        raise FormatError("format_invalid", f"{pointer}/target_year", "not an integer")
    return RequestedOperation(
        **_strings(obj, pointer, ("verb", "phrase"), ("over",)),
        target_year=None if target_year is None else int(target_year),
    )


def _load_assumption(value: object, pointer: str) -> Assumption:
    obj = dict(object_at(value, pointer))
    refs = _array(obj.pop("refs", None), f"{pointer}/refs")
    return Assumption(
        **_strings(obj, pointer, ("kind", "binding_ref", "text")),
        refs=tuple(
            _string(ref, f"{pointer}/refs/{index}") for index, ref in enumerate(refs)
        ),
    )


def _part_labels(members: Sequence[Member]) -> list[str]:
    """The `part` value of each member's rows: the words of the question it answers.

    Members that answer the same words, as in "aid to Kenya and aid to Ghana", take
    their sentences, which tell their rows apart.
    """
    words = ["; ".join(member.parts) for member in members]
    return [
        text if text and words.count(text) == 1 else member.sentence or text
        for text, member in zip(words, members, strict=True)
    ]


def _with_part(table: pa.Table, label: str) -> pa.Table:
    """`table` with the `part` column first, holding `label` on every row.

    Raises:
        ContractError: The member's file already holds a `part` column
            (`contract_violation`), so the stacked table could not tell them apart.
    """
    if PART_COLUMN in table.column_names:
        raise client_error(
            CONTRACT_VIOLATION,
            f"A member's file already holds a {PART_COLUMN!r} column, so the "
            "members cannot stack into one table",
        )
    import pyarrow as pa  # noqa: PLC0415 - pyarrow loads on first use

    column = pa.repeat(pa.scalar(label, pa.string()), table.num_rows)
    return table.add_column(0, PART_COLUMN, column)


def served_retention_state(manifest: Mapping[str, Any]) -> str | None:
    """The retention value a manifest serves, as given, or None."""
    retention = manifest.get("retention")
    state = retention.get("state") if isinstance(retention, Mapping) else None
    return state if isinstance(state, str) else None


def served_retention(manifest: Mapping[str, Any]) -> _Retention:
    """A version's retention as its manifest serves it: pinned with no date,
    or not pinned and held until the date the server gives, None when it gives
    none. A manifest without `retention` leaves both unknown, and a `pinned`
    that is not a boolean leaves it unknown."""
    retention = manifest.get("retention")
    if not isinstance(retention, Mapping):
        return None, None
    pinned = retention.get("pinned")
    if pinned is True:
        return True, None
    return (
        pinned if isinstance(pinned, bool) else None,
        read_held_until(retention.get("held_until")),
    )


def _merge_citations(citations: Iterable[Citation]) -> Citation:
    """One citation of every source and every text. Two sources are one when they
    share a `ref`, or a label where either has no `ref`, and no other member both
    state differs. The one kept has every member either states."""
    cited = list(citations)
    sources: list[CitationSource] = []
    for source in (source for citation in cited for source in citation.sources):
        for index, held in enumerate(sources):
            if _is_one_source(held, source):
                sources[index] = _filled_source(held, source)
                break
        else:
            sources.append(source)
    # A version built before `cite_text` was recorded is cited by its sources' labels.
    texts = (
        citation.text or "; ".join(_labels(citation.sources)) for citation in cited
    )
    stated = any(citation.text for citation in cited)
    return Citation(
        text="; ".join(_unique(text for text in texts if text)) if stated else "",
        sources=tuple(sources),
    )


_SOURCE_KEYS = ("ref", "licence", "licence_url", "url", "publisher", "attribution")


def _is_one_source(held: CitationSource, source: CitationSource) -> bool:
    if not (held.ref and source.ref) and held.label != source.label:
        return False
    pairs = ((getattr(held, key), getattr(source, key)) for key in _SOURCE_KEYS)
    return all(not a or not b or a == b for a, b in pairs)


def _filled_source(held: CitationSource, source: CitationSource) -> CitationSource:
    missing = {
        key: getattr(source, key)
        for key in ("label", *_SOURCE_KEYS)
        if not getattr(held, key)
    }
    return replace(held, **missing)


def _labels(sources: Iterable[CitationSource]) -> list[str]:
    """The sources' labels, each once."""
    return _unique(source.label for source in sources if source.label)


def _unique[T](items: Iterable[T]) -> list[T]:
    return list(dict.fromkeys(items))


def _unique_notices(notices: Iterable[Notice]) -> list[Notice]:
    """`notices` without repeats. Two that differ in `params` alone are both kept,
    since equality leaves `params` out and a `members_left_out` warning says only
    there which step left members out."""
    return list(
        {
            (notice, json.dumps(notice.params, sort_keys=True)): notice
            for notice in notices
        }.values()
    )


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


# The members of a source that a saved citation, whose sources are closed, leaves to
# `dfo.attributions`.
_ATTRIBUTION_KEYS = ("publisher", "attribution")


def _citation_object(citation: Citation) -> dict[str, Any]:
    """A citation as the provenance record holds it, each source with its
    publisher and attribution where it has them."""
    closed = _closed_citation_object(citation)
    return closed | {
        "sources": [
            source | stated
            for source, stated in zip(
                closed["sources"], _attributions_object(citation), strict=True
            )
        ]
    }


def _closed_citation_object(citation: Citation) -> dict[str, Any]:
    """A citation as a saved file holds it, in the keys every reader accepts."""
    return {
        "text": citation.text,
        "sources": [
            {
                key: value
                for key, value in asdict(source).items()
                if key not in _ATTRIBUTION_KEYS
            }
            for source in citation.sources
        ],
    }


def _attributions_object(citation: Citation) -> list[dict[str, str]]:
    """The publisher and attribution each source of a citation has, in its order."""
    return [
        {
            key: value
            for key in _ATTRIBUTION_KEYS
            if (value := getattr(source, key)) is not None
        }
        for source in citation.sources
    ]


def _load_attributions(
    text: str | None, citation: Citation, members: Sequence[Citation]
) -> tuple[Citation, list[Citation]]:
    """A saved file's citations, with what its `dfo.attributions` states of their
    sources. They are unchanged where the file has none."""
    if text is None:
        return citation, list(members)
    at = "/dfo.attributions"
    obj = object_at(decode_value(text, at), at)
    _require(obj, at, ("citation", "member_citations"))
    entries = _entries(obj["member_citations"], f"{at}/member_citations", len(members))
    return _attributed(citation, obj["citation"], f"{at}/citation"), [
        _attributed(member, entry, f"{at}/member_citations/{index}")
        for index, (member, entry) in enumerate(zip(members, entries, strict=True))
    ]


def _attributed(citation: Citation, value: object, pointer: str) -> Citation:
    entries = _entries(value, pointer, len(citation.sources))
    return replace(
        citation,
        sources=tuple(
            replace(
                source,
                **_strings(
                    entry, f"{pointer}/{index}", (), _ATTRIBUTION_KEYS, closed=False
                ),
            )
            for index, (source, entry) in enumerate(
                zip(citation.sources, entries, strict=True)
            )
        ),
    )


def _entries(value: object, pointer: str, count: int) -> Sequence[Any]:
    """A stored array of `count` entries."""
    entries = _array(value, pointer)
    if len(entries) != count:
        raise FormatError(
            "format_invalid", pointer, f"holds {len(entries)} entries for {count}"
        )
    return entries


def _load_citation(value: object, pointer: str, *, closed: bool = True) -> Citation:
    """A stored citation. A saved file's is closed; a provenance record's is
    open, so a key it or a source does not name is ignored."""
    obj = object_at(value, pointer)
    if closed:
        check_keys(obj, pointer, required=("text", "sources"))
    else:
        _require(obj, pointer, ("text", "sources"))
    sources = _array(obj["sources"], f"{pointer}/sources")
    return Citation(
        text=_string(obj["text"], f"{pointer}/text"),
        sources=tuple(
            CitationSource(
                **_strings(
                    source,
                    f"{pointer}/sources/{index}",
                    ("ref", "label"),
                    (
                        "licence",
                        "licence_url",
                        "url",
                        *(() if closed else _ATTRIBUTION_KEYS),
                    ),
                    closed=closed,
                )
            )
            for index, source in enumerate(sources)
        ),
    )


def _gap_object(gap: Gap) -> dict[str, Any]:
    return {
        "part_index": gap.part_index,
        "part": dict(gap.part.raw) or {"status": gap.part.status},
        "kind": gap.kind,
        "message": gap.message,
        "options": [
            {
                "label": option.label,
                "mentions": list(option.mentions),
                "data_query": option.data_query,
            }
            for option in gap.options
            if isinstance(option, Option)
        ],
    }


def _load_gap(value: object, pointer: str, *, closed: bool = True) -> Gap:
    """A stored gap. A candidates part's options are its candidates and a no_data
    part's are its `no_data.options`, read from the stored part as an answer
    reads them, so a loaded gap equals the live one, `entity_choice` included.
    A saved file's gap and its options are closed. A provenance record's are
    open, so a key they do not name is ignored."""
    obj = object_at(value, pointer)
    keys = ("part_index", "part", "kind", "message", "options")
    if closed:
        check_keys(obj, pointer, required=keys)
    else:
        _require(obj, pointer, keys)
    part_index = obj["part_index"]
    if not is_integer(part_index):
        raise FormatError("format_invalid", f"{pointer}/part_index", "not an integer")
    kind = obj["kind"]
    if not is_gap_kind(kind):
        raise FormatError("format_invalid", f"{pointer}/kind", "not a gap kind")
    try:
        part = parse_part(obj["part"], f"{pointer}/part")
    except ContractError as error:
        raise FormatError(
            "format_invalid", f"{pointer}/part", message_of(error)
        ) from error
    options: tuple[Candidate | Option, ...]
    if isinstance(part, CandidatesPart):
        options = part.candidates
    else:
        stored = tuple(
            _load_option(option, f"{pointer}/options/{index}", closed=closed)
            for index, option in enumerate(_array(obj["options"], f"{pointer}/options"))
        )
        options = part.options if isinstance(part, NoDataPart) else stored
    return Gap(
        part_index=int(part_index),
        part=part,
        kind=kind,
        message=_string(obj["message"], f"{pointer}/message"),
        options=options,
    )


def _load_option(value: object, pointer: str, *, closed: bool) -> Option:
    obj = object_at(value, pointer)
    keys = ("label", "mentions", "data_query")
    if closed:
        check_keys(obj, pointer, required=keys)
    else:
        _require(obj, pointer, keys)
    mentions = _array(obj["mentions"], f"{pointer}/mentions")
    return Option(
        label=_string(obj["label"], f"{pointer}/label"),
        mentions=tuple(
            _string(mention, f"{pointer}/mentions/{index}")
            for index, mention in enumerate(mentions)
        ),
        data_query=object_at(obj["data_query"], f"{pointer}/data_query"),
    )


def _shown_html(text: str) -> str:
    """`text` escaped for HTML, on one line without control characters."""
    return html.escape(single_line(text))


def _preview_html(table: pa.Table) -> str:
    preview = table.slice(0, _PREVIEW_ROWS).to_pylist()
    head = "".join(f"<th>{_shown_html(name)}</th>" for name in table.column_names)
    body = "".join(
        "<tr>"
        + "".join(
            f"<td>{_shown_html('' if value is None else str(value))}</td>"
            for value in row.values()
        )
        + "</tr>"
        for row in preview
    )
    more = (
        f"<p>{table.num_rows - _PREVIEW_ROWS:,} more rows</p>"
        if table.num_rows > _PREVIEW_ROWS
        else ""
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>{more}"
