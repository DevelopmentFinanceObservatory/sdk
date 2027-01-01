"""The DatasetRef format: a dataset's members and the exact versions a ref names.

The format is fixed, so a ref saved by one client or language loads in another.
Format 3 holds version members, each a dataset version named by its dataset and
version ids alone, and every fetch gives one. A file saved from DFO's `/api/v1` holds
one of the other two: format 1 holds dataset members, each a version of a built spec,
and format 2 derived members, each the frame a recipe of steps computed.
`Spec` and the JSON helpers this format uses live in `dfo._core.types`.
"""

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, fields
from datetime import date
from types import MappingProxyType
from typing import Any, Literal, Self, override

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import client_error
from dfo._core.text import single_line
from dfo._core.types import (
    CONTENT_VERSION,
    CUT_SPELLINGS,
    DIGEST,
    SPEC_ID,
    Citation,
    FormatError,
    Rendering,
    Spec,
    check_keys,
    clipped,
    decode,
    is_integer,
    is_text,
    load_spec,
    matches,
    object_at,
    party_totals_cut,
    spec_object,
)

# The ref format of dataset members, of derived members, and of version members.
DATASET_FORMAT = 1
DERIVED_FORMAT = 2
VERSION_FORMAT = 3
FORMATS = ("csv", "xlsx", "parquet")

OPS_ID = re.compile(r"ops_[0-9a-f]{32}")
DERIVED_VERSION = re.compile(r"ocv_[0-9a-f]{32}")
OUTPUT_DIGEST = re.compile(r"out_[0-9a-f]{32}")
NORMAL_FORM_HASH = re.compile(r"rnf_[0-9a-f]{32}")
REPLAY_KEY = re.compile(r"rpk_[0-9a-f]{32}")
EXECUTION_IDENTITY = re.compile(r"[0-9A-Za-z.+-]+\|[0-9A-Za-z.+-]+\|[0-9A-Za-z.+-]+")
PERIOD = re.compile(r"[0-9]{4}")
# The deepest level a root's groupby rolls a hierarchical axis up to.
MAX_GROUPBY_LEVEL = 99


@dataclass(frozen=True, slots=True)
class RefMember:
    """One member of a `DatasetRef`, the exact version of one reading.

    Attributes:
        parts: The variable text of each answer part the member answers, in query
            order. Empty for a spec fetched outside an answer.
        sentence: Search's sentence for the built reading.
        spec: The built reading.
        content_version: The version's id.
        digest: The SHA-256 digest of the stored artifact, `sha256:<hex>`.
        rendering: Which rendering the artifact is.
    """

    parts: tuple[str, ...]
    sentence: str
    spec: Spec
    content_version: str
    digest: str
    rendering: Rendering

    @override
    def __repr__(self) -> str:
        return single_line(f"RefMember({self.spec.spec_id} at {self.content_version})")


@dataclass(frozen=True, slots=True)
class VersionRefMember:
    """One member of a `DatasetRef` fetched through the `/v2` data path: a dataset
    version, named by its ids alone.

    `dfo.fetch(ref)` reads the version again at `GET /v2/datasets/{dataset}/
    versions/{version}`, and `dfo.fetch(ref, latest=True)` the dataset's latest
    version.

    Attributes:
        dataset: The dataset's id, `spec_<hex>`.
        version: The version's id, `cv_<hex>`.
        moved_from: The exact versions a fetch asked for that the server moved
            to this one, which holds the same rows. `same_data` counts a ref
            naming any of them as the same data, and `==` leaves them out. The
            stored format writes the served ids alone, so a ref read from JSON
            has none.
    """

    dataset: str
    version: str
    moved_from: tuple["VersionRefMember", ...] = field(default=(), compare=False)

    @override
    def __repr__(self) -> str:
        return single_line(f"VersionRefMember({self.dataset} at {self.version})")


type AnyRefMember = RefMember | DerivedRefMember | VersionRefMember
"""A member of a `DatasetRef`, of any of its kinds."""


@dataclass(frozen=True, slots=True)
class Member:
    """One reading inside a dataset, with its version and citation.

    Attributes:
        parts: The variable text of each answer part the member answers, in query
            order. Empty for a spec fetched outside an answer.
        spec: The built reading.
        content_version: The version's id.
        sentence: Search's sentence for the built reading.
        citation: How to cite the member's data.
        digest: The SHA-256 digest of the artifact the data came from.
        rendering: Which rendering the artifact is.
        pinned: Whether DFO keeps the version without a time limit. None when
            the client does not know, as for a file saved by a client before
            0.3.0.
        held_until: The date the version can still be fetched without being
            pinned. None when it is pinned, the server did not say, or the
            client does not know.
        retention: The server's retention value for the version: `temporary`,
            `kept` or `permanent`, or another value a newer server states, as
            given. A version with a value this client does not list is read as
            `temporary` with no known expiry, so it is not pinned and has no
            `held_until`. None when the facts state none; a saved file does not
            keep it.
        cite_as: The permanent link to cite the version by, or None when the
            facts give none.
        inputs: For a dataset DFO computed, the version each of its inputs was
            read at, by input name. None for any other.
        resolved_periods: For a dataset DFO computed over relative periods, the
            `period` they count from, the `rule` that chose it and the series it
            `left_out`, and the year each growth starts `from`, as `/v2` states
            them. None for any other.
    """

    parts: tuple[str, ...]
    spec: Spec
    content_version: str
    sentence: str
    citation: Citation
    digest: str
    rendering: Rendering
    pinned: bool | None = None
    held_until: date | None = None
    retention: str | None = field(default=None, compare=False)
    cite_as: str | None = None
    inputs: Mapping[str, str] | None = field(default=None, hash=False)
    resolved_periods: Mapping[str, Any] | None = field(default=None, hash=False)
    # Whether the version came through the `/v2` data path, so its ref member
    # is a `VersionRefMember`.
    _v2: bool = field(default=False, repr=False)
    # The exact versions a `/v2` fetch asked for that the server moved to this
    # one. A saved file keeps the served ids alone.
    _moved_from: tuple[VersionRefMember, ...] = field(
        default=(), repr=False, compare=False
    )

    @override
    def __repr__(self) -> str:
        version = f"{self.spec.spec_id} at {self.content_version}"
        sources = "; ".join(source.label for source in self.citation.sources)
        return single_line(
            f"Member({version}, {clipped(sources)})"
            if sources
            else f"Member({version})"
        )

    def ref_member(self) -> RefMember | VersionRefMember:
        """The member as a `DatasetRef` stores it: a `VersionRefMember` for a
        version fetched through the `/v2` data path."""
        if self._v2:
            return VersionRefMember(
                dataset=self.spec.spec_id,
                version=self.content_version,
                moved_from=self._moved_from,
            )
        return RefMember(
            parts=self.parts,
            sentence=self.sentence,
            spec=self.spec,
            content_version=self.content_version,
            digest=self.digest,
            rendering=self.rendering,
        )


@dataclass(frozen=True, slots=True)
class DerivedSpec:
    """The recipe a derived member's frame comes from, as DFO names it.

    Attributes:
        spec_id: The recipe's id, `ops_<hex>`.
        normal_form_hash: Names the computation whatever data it ran on,
            `rnf_<hex>`.
        replay_key: Names the computation on these roots under this execution
            identity, `rpk_<hex>`.
    """

    spec_id: str
    normal_form_hash: str
    replay_key: str


@dataclass(frozen=True, slots=True)
class Groupby:
    """The sum a recipe read a root with, as DFO records it: one row per distinct
    combination of the columns `by` keeps, every other summable axis summed away.
    A breakdown or a sum over StatVars reads a root this way.

    Attributes:
        by: The columns the sum keeps, such as `("time_period", "crsPurpose")`.
        op: `sum`.
        levels: The depth each kept hierarchical axis it names was rolled up to
            before the sum, 0 being the root codes, or None when none was. An
            empty mapping becomes None, and the mapping is read-only with its
            axes sorted, so key order leaves equality, the hash and the JSON alone.
    """

    by: tuple[str, ...]
    op: Literal["sum"]
    levels: Mapping[str, int] | None = None

    def __post_init__(self) -> None:
        levels = (
            MappingProxyType(dict(sorted(self.levels.items()))) if self.levels else None
        )
        object.__setattr__(self, "by", tuple(self.by))
        object.__setattr__(self, "levels", levels)

    @override
    def __hash__(self) -> int:
        levels = tuple(self.levels.items()) if self.levels else None
        return hash((self.by, self.op, levels))

    @override
    def __reduce__(self) -> tuple[Any, ...]:
        # A mappingproxy does not pickle, so the groupby pickles as its arguments.
        levels = dict(self.levels) if self.levels else None
        return (Groupby, (self.by, self.op, levels))

    def to_object(self) -> dict[str, Any]:
        """The groupby as a ref's root rendering holds it, `levels` only when set."""
        obj: dict[str, Any] = {"by": list(self.by), "op": self.op}
        if self.levels:
            obj["levels"] = dict(self.levels)
        return obj


@dataclass(frozen=True, slots=True)
class Root:
    """A dataset version a recipe ran on, with the rendering it read.

    Attributes:
        spec_id: The dataset's spec id, `spec_<hex>`.
        content_version: The version's id, `cv_<hex>`.
        rendering: The rendering the recipe read.
        groupby: The sum the recipe read the root with, or None for a root read
            as stored.
    """

    spec_id: str
    content_version: str
    rendering: Rendering
    groupby: Groupby | None = None

    def rendering_object(self) -> dict[str, Any]:
        """The root's rendering as a ref holds it, with `groupby` when set."""
        obj = self.rendering.to_object()
        if self.groupby is not None:
            obj["groupby"] = self.groupby.to_object()
        return obj


@dataclass(frozen=True, slots=True)
class ResolvedPeriod:
    """A period a recipe states relative to the latest period, with the year it
    resolved to.

    Attributes:
        anchor: What the offset counts from, `latest`.
        offset: Periods before the anchor, 0 or below.
        rule: How the latest period was settled, `half1`: the newest period at
            least half the series hold.
        period: The year the period resolved to.
    """

    anchor: Literal["latest"]
    offset: int
    rule: Literal["half1"]
    period: str


@dataclass(frozen=True, slots=True)
class DerivedRefMember:
    """One derived member of a `DatasetRef`: the frame an analysis recipe computed.

    DFO computes every field; a client copies them from the server's answer.

    Attributes:
        parts: The variable text of each answer part the member answers, in query
            order. Empty for a derived member, which no answer part names.
        sentence: The server's sentence for the derived frame.
        spec: The recipe.
        content_version: The frame's version, `ocv_<hex>`.
        output_digest: The digest of the frame's output alone, `out_<hex>`, which
            `DatasetRef.same_data` compares.
        roots: The dataset versions the recipe ran on.
        execution_identity: The engine, frame grammar and reduction policy versions
            that ran the recipe, joined by `|`.
        resolved_periods: Each period the recipe states relative to the latest,
            resolved. Empty for a recipe that states none.
        digest: The SHA-256 digest of the stored artifact, `sha256:<hex>`.
        rendering: Which rendering the artifact is.
    """

    parts: tuple[str, ...]
    sentence: str
    spec: DerivedSpec
    content_version: str
    output_digest: str
    roots: tuple[Root, ...]
    execution_identity: str
    resolved_periods: tuple[ResolvedPeriod, ...]
    digest: str
    rendering: Rendering

    @override
    def __repr__(self) -> str:
        return single_line(
            f"DerivedRefMember({self.spec.spec_id} at {self.content_version})"
        )


@dataclass(frozen=True, slots=True)
class DerivedMember:
    """One derived frame inside a dataset, with its version and citation.

    Attributes:
        parts: As `DerivedRefMember.parts`.
        sentence: The server's sentence for the derived frame.
        spec: The recipe.
        content_version: The frame's version, `ocv_<hex>`.
        output_digest: The digest of the frame's output alone.
        roots: The dataset versions the recipe ran on.
        execution_identity: The versions that ran the recipe, joined by `|`.
        resolved_periods: Each relative period of the recipe, resolved.
        citation: How to cite the frame's data.
        digest: The SHA-256 digest of the artifact the data came from.
        rendering: Which rendering the artifact is.
        pinned: As `Member.pinned`.
        held_until: As `Member.held_until`.
    """

    parts: tuple[str, ...]
    sentence: str
    spec: DerivedSpec
    content_version: str
    output_digest: str
    roots: tuple[Root, ...]
    execution_identity: str
    resolved_periods: tuple[ResolvedPeriod, ...]
    citation: Citation
    digest: str
    rendering: Rendering
    pinned: bool | None = None
    held_until: date | None = None

    @override
    def __repr__(self) -> str:
        return single_line(
            f"DerivedMember({self.spec.spec_id} at {self.content_version})"
        )

    def ref_member(self) -> DerivedRefMember:
        """The member as a `DatasetRef` stores it."""
        return DerivedRefMember(**_derived_fields(self))


def derived_member(
    member: DerivedRefMember,
    citation: Citation,
    *,
    pinned: bool | None = None,
    held_until: date | None = None,
) -> DerivedMember:
    """A derived ref member as a dataset holds it, with its citation and
    retention."""
    return DerivedMember(
        **_derived_fields(member),
        citation=citation,
        pinned=pinned,
        held_until=held_until,
    )


def _derived_fields(member: DerivedRefMember | DerivedMember) -> dict[str, Any]:
    """Every field a derived ref member holds, by name."""
    return {
        field.name: getattr(member, field.name) for field in fields(DerivedRefMember)
    }


@dataclass(frozen=True, slots=True, eq=False)
class DatasetRef:
    """The exact versions a dataset holds, in the format every DFO client reads.

    The format is fixed, so a ref saved by one client or language loads in another.
    A ref holds members of one kind. A ref of version members names one or more
    dataset versions. `dfo.fetch(ref)` fetches them into one Dataset, a member each
    in the ref's order, and `dfo.fetch(ref, latest=True)` fetches the latest
    versions of their datasets. A ref of dataset or derived members was saved from
    DFO's `/api/v1`. `dfo.fetch` reads each version DFO kept, one that was pinned or
    cited, whose ref names it by its own ids, and raises for any other.

    Two refs are equal when they name the same specs at the same versions in the
    same renderings, in order, a derived member the same recipe, and a version
    member the same dataset version. Digests, sentences and parts stay out, since a
    version rendered again holds the same data. `same_data` asks the other question:
    whether two refs hold the same output.

    Attributes:
        members: One member per distinct built spec or recipe.

    Raises:
        InvalidRequestError: A member is not a `RefMember`, a `DerivedRefMember`
            or a `VersionRefMember`, or the members mix kinds
            (`invalid_argument`).
    """

    members: tuple[AnyRefMember, ...]

    def __post_init__(self) -> None:
        for member in self.members:
            if not isinstance(member, RefMember | DerivedRefMember | VersionRefMember):
                raise client_error(
                    INVALID_ARGUMENT,
                    "A DatasetRef holds RefMember, DerivedRefMember or "
                    f"VersionRefMember members, not {type(member).__name__}; build "
                    "one from a dataset's members with DatasetRef.of",
                    builtin=TypeError,
                )
        kinds = {type(member) for member in self.members}
        if len(kinds) > 1:
            raise client_error(
                INVALID_ARGUMENT,
                "A DatasetRef holds dataset, derived or version members, one kind "
                "per ref",
                builtin=ValueError,
            )

    def _versions(self) -> tuple[tuple[object, ...], ...]:
        return tuple(_identity(member) for member in self.members)

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DatasetRef):
            return NotImplemented
        return self._versions() == other._versions()

    @override
    def __hash__(self) -> int:
        return hash(self._versions())

    @override
    def __repr__(self) -> str:
        count = len(self.members)
        versions = ", ".join(
            "{} at {}".format(*member_version(member)) for member in self.members
        )
        noun = "member" if count == 1 else "members"
        return single_line(f"DatasetRef({count} {noun}: {versions}, exact)")

    @classmethod
    def of(cls, members: Iterable[Member | DerivedMember], /) -> Self:
        """The ref to a dataset's members."""
        return cls(tuple(member.ref_member() for member in members))

    def same_data(self, other: "DatasetRef", /) -> bool:
        """Whether `other` holds the same output as this ref.

        The refs hold as many members, and at each position both members are
        derived members with the same output digest, both are dataset members
        with the same version and the same party-totals cut, or one is a version
        member and the other names its version, or a version the server moved to
        it, as `moved_from` records it. Recipes, roots,
        execution identities, layouts and file formats stay out, so an engine
        release or an upstream rebuild that moves no number keeps it true.

        Raises:
            InvalidRequestError: `other` is not a `DatasetRef`
                (`invalid_argument`).
        """
        if not isinstance(other, DatasetRef):
            raise client_error(
                INVALID_ARGUMENT,
                f"same_data compares two DatasetRefs, not {type(other).__name__}; "
                "read a saved ref with DatasetRef.from_json first",
            )
        return len(self.members) == len(other.members) and all(
            _same_output(mine, theirs)
            for mine, theirs in zip(self.members, other.members, strict=True)
        )

    def to_json(self) -> str:
        """The ref as JSON, read back by `DatasetRef.from_json` in any DFO client.

        A ref of dataset members is written in format 1, a ref of derived
        members in format 2, and a ref of version members in format 3.
        """
        return json.dumps(ref_object(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str | bytes, /) -> Self:
        """Load a ref written by any DFO client.

        Raises:
            FormatError: The JSON breaks the ref format, a member's definition names
                another spec, or two members hold one spec.
        """
        return cls(_load_ref_members(decode(text), ""))


def ref_object(ref: DatasetRef) -> dict[str, Any]:
    """The ref as the JSON object `DatasetRef.to_json` writes: format 1 for
    dataset members, format 2 for derived members, format 3 for version
    members."""
    match ref.members:
        case (DerivedRefMember(), *_):
            version = DERIVED_FORMAT
        case (VersionRefMember(), *_):
            version = VERSION_FORMAT
        case _:
            version = DATASET_FORMAT
    return {
        "format_version": version,
        "members": [_member_object(member) for member in ref.members],
    }


def member_version(member: AnyRefMember) -> tuple[str, str]:
    """The spec or dataset id and the version id a ref member names."""
    if isinstance(member, VersionRefMember):
        return member.dataset, member.version
    return member.spec.spec_id, member.content_version


def load_ref(value: object, pointer: str) -> DatasetRef:
    """A ref stored as a decoded JSON object at `pointer` in a larger document.

    Raises:
        FormatError: As `DatasetRef.from_json` raises, its pointer under `pointer`.
    """
    return DatasetRef(_load_ref_members(object_at(value, pointer), pointer))


def _load_ref_members(obj: Mapping[str, Any], pointer: str) -> tuple[AnyRefMember, ...]:
    check_keys(obj, pointer, required=("format_version", "members"))
    version = obj["format_version"]
    formats = (DATASET_FORMAT, DERIVED_FORMAT, VERSION_FORMAT)
    if version not in formats or isinstance(version, bool):
        raise FormatError(
            "format_invalid",
            f"{pointer}/format_version",
            f"not {DATASET_FORMAT}, {DERIVED_FORMAT} or {VERSION_FORMAT}",
        )
    members = obj["members"]
    if not isinstance(members, list) or not members:
        raise FormatError(
            "format_invalid", f"{pointer}/members", "not a non-empty array"
        )
    pointers = [f"{pointer}/members/{index}" for index in range(len(members))]
    loaded = tuple(map(_MEMBER_LOADERS[int(version)], members, pointers))
    seen: set[str] = set()
    for index, member in enumerate(loaded):
        spec_id = member_version(member)[0]
        if spec_id in seen:
            at = "dataset" if isinstance(member, VersionRefMember) else "spec/spec_id"
            raise FormatError(
                "repeated_spec_id",
                f"{pointer}/members/{index}/{at}",
                f"{spec_id} is already a member",
            )
        seen.add(spec_id)
    return loaded


def _identity(member: AnyRefMember) -> tuple[object, ...]:
    """What `==` compares a member on: its spec, version and rendering, a
    derived member's recipe, and a version member's ids."""
    if isinstance(member, VersionRefMember):
        return (VersionRefMember, member.dataset, member.version)
    versions = (member.spec.spec_id, member.content_version, member.rendering)
    if isinstance(member, DerivedRefMember):
        return (*versions, member.spec.normal_form_hash, member.spec.replay_key)
    return versions


def _moved_to(source: AnyRefMember, target: AnyRefMember) -> bool:
    """Whether `source` is version member `target`, or one the server moved to it."""
    if not isinstance(target, VersionRefMember):
        return False
    dataset, version = member_version(source)
    return version == target.version or any(
        (move.dataset, move.version) == (dataset, version) for move in target.moved_from
    )


def _same_output(mine: AnyRefMember, theirs: AnyRefMember) -> bool:
    if isinstance(mine, VersionRefMember) or isinstance(theirs, VersionRefMember):
        return _moved_to(mine, theirs) or _moved_to(theirs, mine)
    if isinstance(mine, DerivedRefMember) and isinstance(theirs, DerivedRefMember):
        return mine.output_digest == theirs.output_digest
    if isinstance(mine, RefMember) and isinstance(theirs, RefMember):
        return (
            mine.content_version == theirs.content_version
            and mine.rendering.without_party_totals
            is theirs.rendering.without_party_totals
        )
    return False


def _member_object(member: AnyRefMember) -> dict[str, Any]:
    if isinstance(member, VersionRefMember):
        return {"dataset": member.dataset, "version": member.version}
    artifact = {"digest": member.digest, "rendering": member.rendering.to_object()}
    if isinstance(member, RefMember):
        return {
            "parts": list(member.parts),
            "sentence": member.sentence,
            "spec": spec_object(member.spec),
            "content_version": member.content_version,
            "artifact": artifact,
        }
    return {
        "parts": list(member.parts),
        "sentence": member.sentence,
        "spec": {
            "spec_id": member.spec.spec_id,
            "recipe": {
                "normal_form_hash": member.spec.normal_form_hash,
                "replay_key": member.spec.replay_key,
            },
        },
        "content_version": member.content_version,
        "output_digest": member.output_digest,
        "roots": [
            {
                "spec_id": root.spec_id,
                "content_version": root.content_version,
                "rendering": root.rendering_object(),
            }
            for root in member.roots
        ],
        "execution_identity": member.execution_identity,
        "resolved_periods": [
            {
                "anchor": period.anchor,
                "offset": period.offset,
                "rule": period.rule,
                "period": period.period,
            }
            for period in member.resolved_periods
        ],
        "artifact": artifact,
    }


def _load_rendering(value: object, pointer: str) -> Rendering:
    obj = object_at(value, pointer)
    check_keys(
        obj,
        pointer,
        required=("format", "bundle"),
        allowed=("layout", *CUT_SPELLINGS),
    )
    if obj["format"] not in FORMATS:
        raise FormatError("format_invalid", f"{pointer}/format", "not a known format")
    if not isinstance(obj["bundle"], bool):
        raise FormatError("format_invalid", f"{pointer}/bundle", "not a boolean")
    if "layout" in obj and obj["layout"] != "frame":
        raise FormatError("format_invalid", f"{pointer}/layout", 'not "frame"')
    cut = party_totals_cut(obj)
    if cut is None:
        key, value = next(
            (key, value)
            for key, value in CUT_SPELLINGS.items()
            if key in obj and obj[key] is not value
        )
        raise FormatError(
            "format_invalid", f"{pointer}/{key}", f"not {str(value).lower()}"
        )
    return Rendering(
        obj["format"],
        obj["bundle"],
        "frame" if "layout" in obj else None,
        without_party_totals=cut,
    )


def _matching(pattern: re.Pattern[str], value: object, pointer: str, what: str) -> str:
    """`value` when it is a string `pattern` matches in full."""
    if not matches(pattern, value):
        raise FormatError("format_invalid", pointer, f"not {what}")
    assert isinstance(value, str)
    return value


def _load_text(obj: Mapping[str, Any], pointer: str) -> tuple[tuple[str, ...], str]:
    """A member's `parts` and `sentence`."""
    parts = obj["parts"]
    if not isinstance(parts, list) or not all(is_text(part) for part in parts):
        raise FormatError(
            "format_invalid", f"{pointer}/parts", "not an array of non-empty strings"
        )
    if not is_text(obj["sentence"]):
        raise FormatError(
            "format_invalid", f"{pointer}/sentence", "not a non-empty string"
        )
    return tuple(parts), obj["sentence"]


def _load_artifact(value: object, pointer: str) -> tuple[str, Rendering]:
    """A member's artifact digest and rendering."""
    artifact = object_at(value, pointer)
    check_keys(artifact, pointer, required=("digest", "rendering"))
    digest = _matching(DIGEST, artifact["digest"], f"{pointer}/digest", "a digest")
    return digest, _load_rendering(artifact["rendering"], f"{pointer}/rendering")


def _load_member(value: object, pointer: str) -> RefMember:
    obj = object_at(value, pointer)
    check_keys(
        obj,
        pointer,
        required=("parts", "sentence", "spec", "content_version", "artifact"),
    )
    parts, sentence = _load_text(obj, pointer)
    spec = load_spec(obj["spec"], f"{pointer}/spec")
    content_version = _matching(
        CONTENT_VERSION,
        obj["content_version"],
        f"{pointer}/content_version",
        "a content version",
    )
    digest, rendering = _load_artifact(obj["artifact"], f"{pointer}/artifact")
    return RefMember(
        parts=parts,
        sentence=sentence,
        spec=Spec(spec.spec_id, spec.definition, sentence),
        content_version=content_version,
        digest=digest,
        rendering=rendering,
    )


def _load_derived_member(value: object, pointer: str) -> DerivedRefMember:
    obj = object_at(value, pointer)
    check_keys(
        obj,
        pointer,
        required=(
            "parts",
            "sentence",
            "spec",
            "content_version",
            "output_digest",
            "roots",
            "execution_identity",
            "resolved_periods",
            "artifact",
        ),
    )
    parts, sentence = _load_text(obj, pointer)
    if parts:
        raise FormatError("format_invalid", f"{pointer}/parts", "not empty")
    digest, rendering = _load_artifact(obj["artifact"], f"{pointer}/artifact")
    return DerivedRefMember(
        parts=parts,
        sentence=sentence,
        spec=_load_derived_spec(obj["spec"], f"{pointer}/spec"),
        content_version=_matching(
            DERIVED_VERSION,
            obj["content_version"],
            f"{pointer}/content_version",
            "a derived version",
        ),
        output_digest=_matching(
            OUTPUT_DIGEST,
            obj["output_digest"],
            f"{pointer}/output_digest",
            "an output digest",
        ),
        roots=_unique_items(
            obj["roots"], f"{pointer}/roots", _load_root, non_empty=True
        ),
        execution_identity=_matching(
            EXECUTION_IDENTITY,
            obj["execution_identity"],
            f"{pointer}/execution_identity",
            "an execution identity",
        ),
        resolved_periods=_unique_items(
            obj["resolved_periods"],
            f"{pointer}/resolved_periods",
            _load_resolved_period,
            non_empty=False,
        ),
        digest=digest,
        rendering=rendering,
    )


def _load_version_member(value: object, pointer: str) -> VersionRefMember:
    obj = object_at(value, pointer)
    check_keys(obj, pointer, required=("dataset", "version"))
    return VersionRefMember(
        dataset=_matching(SPEC_ID, obj["dataset"], f"{pointer}/dataset", "a spec id"),
        version=_matching(
            CONTENT_VERSION, obj["version"], f"{pointer}/version", "a content version"
        ),
    )


# The loader of one member, by the ref's format version.
_MEMBER_LOADERS: dict[int, Callable[[object, str], AnyRefMember]] = {
    DATASET_FORMAT: _load_member,
    DERIVED_FORMAT: _load_derived_member,
    VERSION_FORMAT: _load_version_member,
}


def _load_derived_spec(value: object, pointer: str) -> DerivedSpec:
    obj = object_at(value, pointer)
    check_keys(obj, pointer, required=("spec_id", "recipe"))
    recipe = object_at(obj["recipe"], f"{pointer}/recipe")
    check_keys(recipe, f"{pointer}/recipe", required=("normal_form_hash", "replay_key"))
    return DerivedSpec(
        spec_id=_matching(OPS_ID, obj["spec_id"], f"{pointer}/spec_id", "a recipe id"),
        normal_form_hash=_matching(
            NORMAL_FORM_HASH,
            recipe["normal_form_hash"],
            f"{pointer}/recipe/normal_form_hash",
            "a normal form hash",
        ),
        replay_key=_matching(
            REPLAY_KEY,
            recipe["replay_key"],
            f"{pointer}/recipe/replay_key",
            "a replay key",
        ),
    )


def _unique_items[T](
    value: object,
    pointer: str,
    load: Callable[[object, str], T],
    *,
    non_empty: bool,
) -> tuple[T, ...]:
    """The items of a stored array, each loaded and none repeated."""
    if not isinstance(value, list) or (non_empty and not value):
        noun = "a non-empty array" if non_empty else "an array"
        raise FormatError("format_invalid", pointer, f"not {noun}")
    items = tuple(load(item, f"{pointer}/{index}") for index, item in enumerate(value))
    for index, item in enumerate(items):
        if item in items[:index]:
            raise FormatError("format_invalid", f"{pointer}/{index}", "repeated")
    return items


def _load_root(value: object, pointer: str) -> Root:
    obj = object_at(value, pointer)
    check_keys(obj, pointer, required=("spec_id", "content_version", "rendering"))
    rendering = object_at(obj["rendering"], f"{pointer}/rendering")
    selector = {key: item for key, item in rendering.items() if key != "groupby"}
    return Root(
        spec_id=_matching(SPEC_ID, obj["spec_id"], f"{pointer}/spec_id", "a spec id"),
        content_version=_matching(
            CONTENT_VERSION,
            obj["content_version"],
            f"{pointer}/content_version",
            "a content version",
        ),
        rendering=_load_rendering(selector, f"{pointer}/rendering"),
        groupby=(
            _load_groupby(rendering["groupby"], f"{pointer}/rendering/groupby")
            if "groupby" in rendering
            else None
        ),
    )


def _load_groupby(value: object, pointer: str) -> Groupby:
    obj = object_at(value, pointer)
    check_keys(obj, pointer, required=("by", "op"), allowed=("levels",))
    by = obj["by"]
    if not isinstance(by, list) or not by or not all(is_text(name) for name in by):
        raise FormatError(
            "format_invalid", f"{pointer}/by", "not a non-empty array of names"
        )
    if len(set(by)) < len(by):
        raise FormatError("format_invalid", f"{pointer}/by", "names a column twice")
    if obj["op"] != "sum":
        raise FormatError("format_invalid", f"{pointer}/op", 'not "sum"')
    if "levels" not in obj:
        return Groupby(by=tuple(by), op="sum")
    levels = object_at(obj["levels"], f"{pointer}/levels")
    if not levels:
        raise FormatError("format_invalid", f"{pointer}/levels", "empty")
    for axis, depth in levels.items():
        if not is_integer(depth) or not 0 <= depth <= MAX_GROUPBY_LEVEL:
            raise FormatError(
                "format_invalid",
                f"{pointer}/levels/{axis}",
                f"not an integer from 0 to {MAX_GROUPBY_LEVEL}",
            )
    return Groupby(
        by=tuple(by),
        op="sum",
        levels={axis: int(depth) for axis, depth in levels.items()},
    )


def _load_resolved_period(value: object, pointer: str) -> ResolvedPeriod:
    obj = object_at(value, pointer)
    check_keys(obj, pointer, required=("anchor", "offset", "rule", "period"))
    if obj["anchor"] != "latest":
        raise FormatError("format_invalid", f"{pointer}/anchor", 'not "latest"')
    offset = obj["offset"]
    if not is_integer(offset) or offset > 0:
        raise FormatError(
            "format_invalid", f"{pointer}/offset", "not an integer of 0 or below"
        )
    if obj["rule"] != "half1":
        raise FormatError("format_invalid", f"{pointer}/rule", 'not "half1"')
    return ResolvedPeriod(
        anchor="latest",
        offset=int(offset),
        rule="half1",
        period=_matching(PERIOD, obj["period"], f"{pointer}/period", "a year"),
    )
