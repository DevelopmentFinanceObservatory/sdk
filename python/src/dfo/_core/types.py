"""The public data classes: specs, answer parts, candidates, gaps and graph nodes.

Every class is a frozen, slotted dataclass. A member holding the server's JSON
(`Spec.definition`, each `raw`) keeps the decoded value untouched, so posting it back
sends what the server sent, and stays out of equality and hashing. Each class prints
one line that names what it is and summarises its children, cutting long text with
"…" at `REPR_TEXT_MAX` characters.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import (
    Any,
    Literal,
    TypeGuard,
    get_args,
    override,
)

from dfo._core.base_error import DfoError
from dfo._core.json_text import jcs_text, loads
from dfo._core.text import single_line
from dfo._generated.error_map import GapKind as SearchGapKind
from dfo._generated.role_keys import FLOW_KEYS, ROLE_KEYS
from dfo._generated.wire import (
    AggregateNode,
    AssumptionKind,
    CodeNode,
    CodeSystemNode,
    ContinentalUnionNode,
    ContinentNode,
    CountryNode,
    DatasetNode,
    DepartureCode,
    GroupNode,
    NoDataReason,
    OrganisationNode,
    OtherNode,
    PlaceOtherNode,
    ProvenanceNode,
    Severity,
    SourceNode,
    StatVarNode,
    SubregionNode,
    UnitNode,
)

SPEC_ID = re.compile(r"spec_[0-9a-f]{32}")
CONTENT_VERSION = re.compile(r"cv_[0-9a-f]{32}")
OPERATION_ID = re.compile(r"op_[0-9a-f]{64}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

# A decoded JSON object as the server sent it.
type Wire = Mapping[str, Any]

# The column set a dataset build renders, `long` rows or the pipeline `frame`.
type Layout = Literal["long", "frame"]

# The periods a fetch asks for: every period, the latest, or (start_year, end_year).
type Window = Literal["all", "latest"] | tuple[int, int]

# The prices converted amounts hold: each year's own (`current`) or one base
# year's (`constant`).
type PriceBasis = Literal["current", "constant"]

# What a source row stands for: the row back to the part's first answer
# (`default`), a dataset that publishes the same quantity (`equivalent`), or
# another publisher of the answer's own series (`same_series`).
type SourceKind = Literal["default", "equivalent", "same_series"]

# Whether a source row can answer the question: `offered` or `greyed`.
type SourceStatus = Literal["offered", "greyed"]

# Who fixed the value an alternative offers: the question (`asked`), dfo-apis
# (`assumed`) or a described dataset (`held`).
type SettledBy = Literal["asked", "assumed", "held"]

# Why a greyed source row cannot answer the question.
type SourceReason = Literal[
    "source_excluded",
    "role_not_published",
    "no_counterpart",
    "not_declared",
    "measure_not_published",
    "facet_not_available",
    "no_data",
    "mint_failed",
]

# The gap kind the client adds to Search's: a status this client does not know.
type _ClientGapKind = Literal["unknown"]

# Why a part leaves a gap in an answer.
type GapKind = SearchGapKind | _ClientGapKind

_GAP_KINDS: frozenset[str] = frozenset(
    get_args(SearchGapKind.__value__) + get_args(_ClientGapKind.__value__)
)

# Each wire role with the caller key `entities=` takes for it.
_CALLER_KEYS: dict[str, str] = {wire: key for key, wire in ROLE_KEYS.items()}

# The most characters of one text, such as a label or a message, a repr quotes.
REPR_TEXT_MAX = 60

# The most options a gap's repr names before it counts the rest, and the widths
# of a gap's part label and of each option label, which keep its line within 200
# characters.
REPR_OPTIONS_MAX = 3
REPR_GAP_LABEL_MAX = 40
REPR_OPTION_LABEL_MAX = 30


def clipped(text: str, width: int = REPR_TEXT_MAX) -> str:
    """`text` cut to `width` characters, the last one "…", when it is longer."""
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def counted(count: int, noun: str, plural: str | None = None) -> str:
    """`1 warning`, `2 warnings`: the count with the noun in its number. `plural`
    spells a plural that is not the noun and `s`, such as `near matches`."""
    return f"{count} {noun}" if count == 1 else f"{count} {plural or noun + 's'}"


def _quoted(text: str | None) -> str | None:
    return None if text is None else f'"{clipped(text)}"'


def _joined(name: str, *items: str | None) -> str:
    """`Name(a, b)` from the items that are not None, on one line without
    control characters."""
    return single_line(
        f"{name}({', '.join(item for item in items if item is not None)})"
    )


type FormatErrorReason = Literal[
    "format_invalid", "definition_spec_id_mismatch", "repeated_spec_id"
]


class FormatError(DfoError, ValueError):
    """Stored JSON for a `DatasetRef`, a saved dataset or a bundle breaks its format.

    Its `code` equals `reason`, which names the fault.

    Attributes:
        reason: `format_invalid` when the JSON breaks the format's shape or a
            bundle's descriptor lists a file outside the bundle,
            `definition_spec_id_mismatch` when a definition names another spec, or
            `repeated_spec_id` when a ref holds one spec twice.
        pointer: A JSON Pointer to the offending value.
    """

    def __init__(self, reason: FormatErrorReason, pointer: str, detail: str) -> None:
        super().__init__(f"{pointer or '/'}: {detail}", code=reason)
        self.reason: FormatErrorReason = reason
        self.pointer = pointer


def _span(years: tuple[int, int] | None) -> str | None:
    return None if years is None else f"{years[0]}-{years[1]}"


@dataclass(frozen=True, slots=True)
class ConversionCurrency:
    """One currency a spec's amounts convert to, with the years each price
    basis covers.

    The years are those of the spec that carries the offer, so a fetch that
    narrows or widens its `window` can cover other years.

    Attributes:
        code: The ISO 4217 code `fetch(currency=...)` takes, such as `EUR`.
        noun: The currency's name in the plural, such as `euros`.
        current_years: The first and last year the amounts convert at current
            prices, or None when no year does.
        constant_years: The first and last year the amounts convert at
            constant prices, or None when no year does.
        base_years: The earliest and latest `base_year` constant prices take,
            or None when constant prices take none.
    """

    code: str
    noun: str
    current_years: tuple[int, int] | None = None
    constant_years: tuple[int, int] | None = None
    base_years: tuple[int, int] | None = None

    @override
    def __repr__(self) -> str:
        spans = (
            ("current", _span(self.current_years)),
            ("constant", _span(self.constant_years)),
            ("base", _span(self.base_years)),
        )
        return _joined(
            "ConversionCurrency",
            f"{self.code} {_quoted(self.noun)}",
            *(f"{name} {span}" for name, span in spans if span is not None),
        )


@dataclass(frozen=True, slots=True)
class UnitConversion:
    """The currencies and price bases a spec's amounts convert to.

    `fetch(spec, currency=..., price_basis=..., base_year=...)` asks for one.
    The server decides whether it converts. The offer describes the years of the
    spec that carries it.

    Attributes:
        currencies: The currencies, sorted by code as the server lists them.
        default_base_year: The base year Search reads constant prices at when a
            question names none. A fetch at constant prices names its own
            `base_year`. Pass this one to match Search.
    """

    currencies: tuple[ConversionCurrency, ...]
    default_base_year: int

    @override
    def __repr__(self) -> str:
        return _joined(
            "UnitConversion",
            counted(len(self.currencies), "currency", "currencies"),
            f"default base year {self.default_base_year}",
        )


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Spec:
    """One reading of a question, the unit the server builds a dataset from.

    Equal and hashed on `spec_id`. `definition` is the server's JSON for the spec,
    decoded and left as received, because the server needs its `identity` back as it
    sent it.

    Attributes:
        spec_id: The server's id for the reading.
        definition: The server's definition, `{schema_version, spec_id, identity}`.
        sentence: Search's sentence for the reading, when known.
        entity_groups: How Search resolved each role's group of places, keyed by
            role, when the spec came from an answer. It is posted back with its
            identity so Search reads the groups the same way.
        unit_conversion: The currencies and price bases the amounts convert to;
            see the property.
    """

    spec_id: str
    definition: Mapping[str, Any]
    sentence: str | None = None
    entity_groups: Mapping[str, Any] | None = None
    # `resolved.unit_conversion` as the server sent it, read on access so a
    # malformed offer breaks only the code that reads it.
    _unit_conversion: object = field(default=None, repr=False)
    # The offer once read, in a tuple of one; None until a read succeeds, so
    # each access to a malformed offer raises again.
    _offer: tuple[UnitConversion | None] | None = field(
        default=None, init=False, repr=False
    )

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Spec):
            return NotImplemented
        return self.spec_id == other.spec_id

    @override
    def __hash__(self) -> int:
        return hash(self.spec_id)

    @override
    def __repr__(self) -> str:
        return _joined("Spec", self.spec_id, _quoted(self.sentence))

    @property
    def unit_conversion(self) -> UnitConversion | None:
        """The currencies and price bases the amounts convert to, which
        `fetch(spec, currency=...)` asks for.

        None when the spec did not come from a Search answer, as for a dataset
        member's spec or one written by hand, or when its amounts convert to no
        currency, as for a debt stock. A fetch with `currency` works on a spec
        without an offer, and the server decides.

        Raises:
            ContractError: The server's offer is malformed
                (`contract_violation`), its pointer under the spec, as
                `/resolved/unit_conversion/currencies/0/code`. Only this
                property reads the offer, so Search and fetch work on a spec
                whose offer is malformed.
        """
        if self._offer is not None:
            return self._offer[0]
        # The parser builds this module's classes, so it is imported on use.
        from dfo._core.parse import parse_unit_conversion  # noqa: PLC0415

        offer = parse_unit_conversion(
            self._unit_conversion, "/resolved/unit_conversion"
        )
        # A frozen dataclass sets its own fields through `object.__setattr__`.
        object.__setattr__(self, "_offer", (offer,))
        return offer

    @property
    def roles(self) -> dict[str, tuple[str, ...] | None]:
        """The role keys `entities=` takes for this spec, each with the dcids the
        definition binds it to, or None when it binds none.

        The roles are those `definition.identity` binds in `entities` or lists
        in `open_roles`, each under its caller key: `place` for the place a
        measure is about, `origin` and `destination` for a flow's directions. A
        flow spec, one that names `origin` or `destination`, takes both. Empty
        when the definition names no role.
        """
        identity = self.definition.get("identity")
        identity = identity if isinstance(identity, Mapping) else {}
        bound = identity.get("entities")
        bound = bound if isinstance(bound, Mapping) else {}
        named = [*bound, *(identity.get("open_roles") or ())]
        if any(role in FLOW_KEYS for role in named):
            named.extend(FLOW_KEYS)
        return {
            _CALLER_KEYS.get(role, role): tuple(bound[role]) if role in bound else None
            for role in dict.fromkeys(named)
        }


@dataclass(frozen=True, slots=True)
class Notice:
    """A warning the server attached to an answer, a part or a dataset.

    Attributes:
        code: The warning's code in the platform registry.
        severity: `info`, `warn` or `degraded` for Search. The datasets surface may
            send others.
        message: The server's message.
        spec_id: The spec the warning concerns, when the server names one.
        params: The warning's parameters as a `/v2` answer gives them, such as
            the matched label of `loose_match`; empty for a `/api/v1` answer.
    """

    code: str
    severity: Severity | str
    message: str
    spec_id: str | None = None
    params: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @override
    def __repr__(self) -> str:
        return single_line(
            f"Notice({self.code}, {self.severity}: {clipped(self.message)})"
        )


@dataclass(frozen=True, slots=True)
class Departure:
    """A way the reading differs from what the question asked.

    Attributes:
        code: The departure's code, such as `closest_match`. Other values pass
            through.
        text: The server's sentence describing it.
        asked: What the question asked for, when the server names it.
        shown: What the reading shows instead, when the server names it.
        binding_ref: The binding the departure concerns, when there is one.
    """

    code: DepartureCode | str
    text: str
    asked: str | None = None
    shown: str | None = None
    binding_ref: str | None = None

    @override
    def __repr__(self) -> str:
        return single_line(f"Departure({self.code}: {clipped(self.text)})")


@dataclass(frozen=True, slots=True)
class RequestedOperation:
    """A computation the question asked for, which Search does not run.

    Attributes:
        verb: `rank`, `aggregate`, `growth`, `share_of`, `explain`, `forecast` or
            `report`.
        phrase: The question's wording for it, such as "top 5 donors".
        over: The axis it runs across, when the verb names one.
        target_year: The year a forecast projects to.
    """

    verb: str
    phrase: str
    over: str | None = None
    target_year: int | None = None

    @override
    def __repr__(self) -> str:
        over = f" over {self.over}" if self.over is not None else ""
        year = f" to {self.target_year}" if self.target_year is not None else ""
        return single_line(
            f'RequestedOperation({self.verb} "{clipped(self.phrase)}"{over}{year})'
        )


@dataclass(frozen=True, slots=True)
class Assumption:
    """A choice Search made for a reading that the question left open.

    Search's sentence for the reading states it in an "Assumed: ..." clause.

    Attributes:
        kind: `declared_default` for a default the variable declares, `open_role`
            for a role the question left open, or `place_scope` for how a place
            was read. Other values pass through.
        binding_ref: The binding the assumption settles, such as
            `how:dac2aAidType`.
        text: The assumption as the sentence words it, such as "official
            development assistance".
        refs: The graph ids the assumption binds, when it binds any.
    """

    kind: AssumptionKind | str
    binding_ref: str
    text: str
    refs: tuple[str, ...] = ()

    @override
    def __repr__(self) -> str:
        return single_line(
            f'Assumption({self.kind} {self.binding_ref}: "{clipped(self.text)}")'
        )


@dataclass(frozen=True, slots=True)
class Option:
    """One way to settle a part that awaits a choice of place or source.

    Attributes:
        label: The choice as the user reads it, such as "Congo [DRC]".
        mentions: The question's words the choice settles.
        data_query: The parsed question with the choice pinned, posted back to
            Search unchanged.
        entity_choice: For a choice of place, the index of the ambiguous wording
            this option settles, shared by that wording's options and its sentence
            slot. Two wordings can share one text, as "Congo" does in "aid from
            Congo to Congo", so a menu groups options by this index. None for
            any other option.
    """

    label: str
    mentions: tuple[str, ...]
    data_query: Mapping[str, Any] = field(compare=False)
    entity_choice: int | None = None

    @override
    def __repr__(self) -> str:
        return single_line(f'Option("{clipped(self.label)}")')


@dataclass(frozen=True, slots=True)
class Candidate:
    """One reading of a part that has several.

    `label`, `unit` and `source` split the sentence. The label is its heading, and
    the unit and source come from its byline. Choose it with `answer.choose`, or
    fetch its spec alone with `dfo.fetch(candidate.spec)`.

    Attributes:
        spec: The reading.
        sentence: Search's sentence for the reading.
        label: The sentence's heading, which tells the readings apart.
        source: The provenance the reading draws on.
        unit: The unit as the byline words it, such as "Current US dollars"; None
            when the byline names no unit.
        raw: The server's spec object, decoded and untouched.
        assumptions: What Search assumed for this reading, from the part's
            `reading_assumptions`. A pick posts them back to Search.
        reason: Why a `/v2` answer offers the reading, such as `nominated`;
            None when it gives no reason, and for a `/api/v1` answer.
        warnings: The warnings a `/v2` answer states on this reading alone, such
            as `observations_withdrawn` for one shown without its figures; empty
            for a `/api/v1` answer.
    """

    spec: Spec
    sentence: str | None
    label: str | None
    source: str | None
    unit: str | None
    raw: Mapping[str, Any] = field(compare=False)
    assumptions: tuple[Assumption, ...] = field(default=(), kw_only=True)
    reason: str | None = field(default=None, kw_only=True)
    warnings: tuple[Notice, ...] = field(default=(), kw_only=True)

    @override
    def __repr__(self) -> str:
        return _joined("Candidate", _quoted(option_label(self)), self.source)


@dataclass(frozen=True, slots=True)
class PartSource:
    """One source a part's answer can read from, as Search lists it in the part's
    `sources`.

    Follow an offered row with `answer.follow`, which posts its `request` to
    Search and returns the answer from that source. The current row and a greyed
    row carry no request.

    Attributes:
        key: The source's ref, unique within the part's rows, such as
            "provenance/OECDDAC2A"; "default" for the row back to the part's
            first answer.
        label: The source's name, such as "OECD DAC2a".
        kind: `default`, `equivalent` (a dataset that publishes the same
            quantity, whose series can differ) or `same_series` (another
            publisher of the answer's own series); another string from a newer
            server.
        status: `offered` when the row is current or can be followed, or
            `greyed` when the source cannot answer the question; another
            string from a newer server.
        current: Whether the part's answer reads from this source.
        reason: Why a greyed row cannot answer, such as `role_not_published`;
            None on an offered row.
        measure_label: The measure an answer from this source shows, such as
            "gross disbursements"; None on a greyed row.
        measure_differs: Whether that measure differs from the part's first
            answer's.
        caveats: Codes for how the source's figures differ from the first
            answer's beyond the measure, such as `concept_narrower`.
        request: The Search input `answer.follow` posts, a read-only copy of
            the one the server sent, its objects mappings and its arrays
            tuples; None on the current row and on a greyed row.
        raw: A read-only copy of the server's row object, decoded and
            untouched, which `answer.follow` matches a key or label against.
    """

    key: str
    label: str
    kind: SourceKind | str
    status: SourceStatus | str
    current: bool = False
    reason: SourceReason | str | None = None
    measure_label: str | None = None
    measure_differs: bool = False
    caveats: tuple[str, ...] = ()
    request: Mapping[str, Any] | None = field(default=None, compare=False)
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @override
    def __repr__(self) -> str:
        state = "current" if self.current else self.reason or self.status
        differs = (
            f"measure differs: {clipped(self.measure_label or '')}".rstrip()
            if self.measure_differs
            else None
        )
        caveats = counted(len(self.caveats), "caveat") if self.caveats else None
        key = f"key={_quoted(self.key)}" if self.label and self.key else None
        return _joined(
            "PartSource", _quoted(self.label or self.key), key, state, differs, caveats
        )


@dataclass(frozen=True, slots=True)
class Alternative:
    """Another reading a `/v2` answer offers beside a part, by its relation to
    the part.

    Attributes:
        relation: `measure` (another measure of the same quantity), `related`
            (a related quantity), `nearest` (the nearest reading that holds
            data), `alternate` (another reading of the words), `scope` (another
            value on one of the part's axes) or `edit` (a change to ask for);
            another string from a newer server.
        label: The reading as the user reads it.
        dataset: The id of the dataset the reading names, when it names one.
        axis: The axis a `scope` or `measure` alternative varies, such as
            `unit`.
        about: The binding the alternative concerns, such as `unit:`.
        sentence: Search's sentence for the reading, when given.
        reason: Why the alternative is offered or, for one not available, why
            not.
        node: The graph node the alternative binds, when it names one.
        active: For a `scope` alternative, whether the part reads it now.
        available: For a `scope` alternative, whether it can be read.
        settled_by: Who fixed the value, on a `scope` alternative of the unit
            axis and any other alternative that carries it: `asked` (the
            question fixed it), `assumed` (dfo-apis chose it) or `held` (a
            described dataset holds it); another string from a newer server;
            None where the server leaves it out.
        caveats: Codes for how the alternative's figures differ.
        rows: The rows the reading holds, when the server counts them.
        rows_exact: Whether `rows` is exact.
        raw: The server's alternative object, decoded and untouched; an `edit`
            alternative's `edit` and `ask` are here.

    Two alternatives are equal when every attribute is, `raw` compared as
    canonical JSON, so the order of its members does not count, as the
    TypeScript client compares them.
    """

    relation: str
    label: str
    dataset: str | None = None
    axis: str | None = None
    about: str | None = None
    sentence: str | None = None
    reason: str | None = None
    node: str | None = None
    active: bool | None = None
    available: bool | None = None
    settled_by: SettledBy | str | None = None
    caveats: tuple[str, ...] = ()
    rows: int | None = None
    rows_exact: bool | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Alternative):
            return NotImplemented
        return _compared(self) == _compared(other)

    @override
    def __hash__(self) -> int:
        # `raw` is left out, so equal alternatives hash equal.
        return hash(_compared(self)[:-1])

    @override
    def __repr__(self) -> str:
        return _joined("Alternative", self.relation, _quoted(self.label), self.dataset)


def _compared(alternative: Alternative) -> tuple[object, ...]:
    """What `Alternative` equality compares: each attribute, and `raw` as
    canonical JSON, or as it is when JSON has no form for it."""
    try:
        raw: object = jcs_text(alternative.raw)
    except (TypeError, ValueError):
        raw = alternative.raw
    return (
        *(
            getattr(alternative, each.name)
            for each in fields(alternative)
            if each.compare
        ),
        raw,
    )


@dataclass(frozen=True, slots=True)
class NextRequest:
    """A request a `/v2` refusal names as the one to make next.

    Attributes:
        method: The HTTP method, such as `GET`.
        href: The path or URL to send it to, such as `/v2`.
        body: The JSON body to send as it is, when the request is ready to send.
        body_schema: The name of the request schema the caller writes the body
            to, such as `DatasetCreateRequest`, when the request is a template.
            A POST or PATCH holds exactly one of `body` and `body_schema`.
    """

    method: str
    href: str
    body: Mapping[str, Any] | None = field(default=None, compare=False)
    body_schema: str | None = field(default=None, compare=False)

    @override
    def __repr__(self) -> str:
        return _joined("NextRequest", f"{self.method} {self.href}")


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why a `/v2` answer, or one of its parts, holds no reading.

    Attributes:
        code: The refusal's code, such as `catalogue_question`.
        action: `retry`, `fix` or `stop`: whether asking again can help.
        detail: The server's explanation.
        next: The requests the refusal names as the ones to make next.
        alternatives: The readings the refusal offers instead.
    """

    code: str
    action: str
    detail: str | None = None
    next: tuple[NextRequest, ...] = ()
    alternatives: tuple[Alternative, ...] = ()

    @override
    def __repr__(self) -> str:
        return _joined("Refusal", self.code, self.action)


# `match_args=False` on every part keeps the dataclass from declaring an empty
# `__match_args__` on `Part`, which type checkers would hold each subclass to, and
# `repr=False` on each subclass keeps `Part.__repr__` in place of a generated one.
@dataclass(frozen=True, slots=True, kw_only=True, match_args=False)
class Part:
    """One part of an answer, the reading or lack of one for one variable asked.

    Attributes:
        status: The server's part status.
        variable_text: The question's words for the variable.
        sentence: Search's sentence for this part.
        separate: Whether the part was asked to be compared with the others.
        warnings: The part's own warnings.
        departures: How the part's reading differs from the question.
        operations: Computations the part asked for, which Search does not run.
        assumptions: What Search assumed to read the part, as its sentence
            states them.
        sources: The sources the part's answer can read from, in Search's
            order; `answer.follow` follows an offered one. Empty when Search
            lists none.
        alternatives: The other readings a `/v2` answer offers beside the
            part, in the server's order; empty for a `/api/v1` answer.
        alternatives_truncated: Whether the server left out alternatives it
            found.
        raw: The server's part object, decoded and untouched.
    """

    status: str
    variable_text: str | None = None
    sentence: str | None = None
    separate: bool = False
    warnings: tuple[Notice, ...] = ()
    departures: tuple[Departure, ...] = ()
    operations: tuple[RequestedOperation, ...] = ()
    assumptions: tuple[Assumption, ...] = ()
    sources: tuple[PartSource, ...] = ()
    alternatives: tuple[Alternative, ...] = ()
    alternatives_truncated: bool = False
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @override
    def __repr__(self) -> str:
        warnings = counted(len(self.warnings), "warning") if self.warnings else None
        return _joined(
            type(self).__name__, _quoted(self.variable_text), *self._shown(), warnings
        )

    def _shown(self) -> tuple[str | None, ...]:
        """What the repr shows between the variable's words and the warnings."""
        return (self.status,)


@dataclass(frozen=True, slots=True, kw_only=True, match_args=False, repr=False)
class DefinitePart(Part):
    """A part with one reading. Matches as `DefinitePart(spec)`."""

    __match_args__ = ("spec",)
    spec: Spec

    @override
    def _shown(self) -> tuple[str | None, ...]:
        return (self.spec.spec_id,)


@dataclass(frozen=True, slots=True, kw_only=True, match_args=False, repr=False)
class CandidatesPart(Part):
    """A part with several readings to choose from, in the server's order.

    Matches as `CandidatesPart(candidates)`. `truncated` is True when the server
    left out readings it found.
    """

    __match_args__ = ("candidates",)
    candidates: tuple[Candidate, ...]
    truncated: bool = False

    @override
    def _shown(self) -> tuple[str | None, ...]:
        return (
            counted(len(self.candidates), "candidate"),
            "truncated" if self.truncated else None,
        )


@dataclass(frozen=True, slots=True, kw_only=True, match_args=False, repr=False)
class NoDataPart(Part):
    """A part with no reading. Matches as `NoDataPart(reason)`.

    `options` lists the choices that settle the part, when it awaits a choice of
    place or source. It is empty otherwise. `refusal` is the refusal of a
    `/v2` answer's part, whose code is `reason`; None for a `/api/v1` answer.
    """

    __match_args__ = ("reason",)
    reason: NoDataReason | str
    message: str | None = None
    options: tuple[Option, ...] = ()
    refusal: Refusal | None = None

    @override
    def _shown(self) -> tuple[str | None, ...]:
        return (
            self.reason,
            counted(len(self.options), "option") if self.options else None,
        )


@dataclass(frozen=True, slots=True, kw_only=True, match_args=False, repr=False)
class UnsupportedPart(Part):
    """A part understood but not supported. Matches as `UnsupportedPart(reason)`.

    `reason` is the refusal code. `message` is the server's explanation.
    `refusal` is the refusal of a `/v2` answer's part; None for a `/api/v1`
    answer.
    """

    __match_args__ = ("reason",)
    reason: str
    message: str | None = None
    refusal: Refusal | None = None

    @override
    def _shown(self) -> tuple[str | None, ...]:
        return (self.reason,)


@dataclass(frozen=True, slots=True, kw_only=True, match_args=False, repr=False)
class UnknownPart(Part):
    """A part whose status this client does not know.

    Matches as `UnknownPart(status, raw)`.
    """

    __match_args__ = ("status", "raw")

    @override
    def _shown(self) -> tuple[str | None, ...]:
        return (f'status "{clipped(self.status)}"',)


@dataclass(frozen=True, slots=True)
class Gap:
    """A part that stops an answer from building a complete dataset.

    Attributes:
        part_index: The part's position in the answer.
        part: The part.
        kind: `choice`, `no_data`, `not_understood`, `unsupported`, `timed_out` or
            `unknown`.
        message: What the user reads about it.
        options: The choices that settle it: a candidates part's candidates, or
            a no_data part's options of place or source. Empty when nothing
            settles it.
    """

    part_index: int
    part: Part
    kind: GapKind
    message: str
    options: tuple[Candidate | Option, ...] = ()

    @override
    def __repr__(self) -> str:
        part = f"part {self.part_index}"
        if self.part.variable_text is not None:
            part += f' "{clipped(self.part.variable_text, REPR_GAP_LABEL_MAX)}"'
        if not self.options:
            return single_line(f"Gap({part}, {self.kind})")
        shown = [
            clipped(option_label(option), REPR_OPTION_LABEL_MAX)
            for option in self.options[:REPR_OPTIONS_MAX]
        ]
        if (rest := len(self.options) - REPR_OPTIONS_MAX) > 0:
            shown.append(f"+{rest} more")
        options = counted(len(self.options), "option")
        return single_line(f"Gap({part}, {self.kind}, {options}: {' | '.join(shown)})")


@dataclass(frozen=True, slots=True)
class CitationSource:
    """One source a dataset cites.

    Attributes:
        ref: The source's id in the graph.
        label: The source's name.
        licence: The licence's name, when the source declares one.
        licence_url: Where the licence is published.
        url: Where the source publishes the data.
    """

    ref: str
    label: str
    licence: str | None = None
    licence_url: str | None = None
    url: str | None = None

    @override
    def __repr__(self) -> str:
        return _joined("CitationSource", _quoted(self.label), self.licence)


@dataclass(frozen=True, slots=True)
class Citation:
    """How to cite a dataset, as the citation text and the sources behind it."""

    text: str
    sources: tuple[CitationSource, ...] = ()

    @override
    def __repr__(self) -> str:
        sources = counted(len(self.sources), "source")
        return single_line(f"Citation({_quoted(self.text)}, {sources})")


# The two spellings of the party-totals cut in a rendering object, each with the
# one value it takes there: `without_party_totals` is the spelling refs and
# served renderings carry, `party_totals` the request spelling.
CUT_SPELLINGS: Mapping[str, bool] = {
    "without_party_totals": True,
    "party_totals": False,
}

# The members of a manifest artifact's `rendering` object a ref's selector holds.
# `Rendering.matches` compares all but the cut's spellings.
RENDERING_SELECTORS = frozenset({"format", "bundle", "layout", *CUT_SPELLINGS})


def party_totals_cut(rendering: Mapping[str, Any], /) -> bool | None:
    """Whether a rendering object is the party-totals cut, in either spelling.

    `without_party_totals: true` and `party_totals: false` each name the cut,
    alone or together, and a rendering with neither keeps every total. A
    spelling with its other value, such as `party_totals: true`, names no
    rendering a server records, so the answer is None, and a pair that
    disagrees always holds one of those.
    """
    if any(
        key in rendering and rendering[key] is not cut
        for key, cut in CUT_SPELLINGS.items()
    ):
        return None
    return any(key in rendering for key in CUT_SPELLINGS)


@dataclass(frozen=True, slots=True)
class Rendering:
    """Which rendering of a version an artifact is, as a ref stores it.

    Attributes:
        format: `csv`, `xlsx` or `parquet`.
        bundle: Whether the artifact is a bundle with its descriptor.
        layout: `frame` for the pipeline frame, None for the long layout.
        without_party_totals: Whether the rows leave out the parties the code
            index declares totals.
    """

    format: str
    bundle: bool
    layout: Literal["frame"] | None = None
    without_party_totals: bool = False

    def to_object(self) -> dict[str, Any]:
        """The rendering as a ref's artifact holds it.

        `layout` is written only when set and `without_party_totals` only when
        true, as the server records it, so a plain rendering's JSON has neither.
        Clients older than 0.2.0 read the cut in that spelling alone.
        """
        obj = self._selector()
        if self.without_party_totals:
            obj["without_party_totals"] = True
        return obj

    def to_options(self) -> dict[str, Any]:
        """The rendering as a build request's `options` post it.

        The cut posts its request spelling, `party_totals: false`, and a plain
        rendering posts no cut key.
        """
        obj = self._selector()
        if self.without_party_totals:
            obj["party_totals"] = False
        return obj

    def _selector(self) -> dict[str, Any]:
        obj: dict[str, Any] = {"format": self.format, "bundle": self.bundle}
        if self.layout is not None:
            obj["layout"] = self.layout
        return obj

    def matches(self, rendering: Mapping[str, Any], /) -> bool:
        """Whether a manifest artifact's `rendering` object is this rendering.

        The server's object carries more members than the selector, so it matches
        on format, bundle and whether its layout is the frame. Whether it leaves
        party totals out plays no part: the build request names that, and a cut
        that leaves nothing out answers the plain version.
        """
        return (
            rendering.get("format") == self.format
            and rendering.get("bundle") is self.bundle
            and (rendering.get("layout") == "frame") == (self.layout == "frame")
        )


def shown_text(text: str, /) -> str:
    """Text as an answer prints a choice: on one line, trimmed, without closing
    full stops. `choose` reads a caller's key the same way, so a label or line
    copied from either client's printout names its choice."""
    return single_line(text).strip().rstrip(".")


def option_line(option: Candidate | Option, /) -> str:
    """A choice as an answer prints it: a candidate's label, its sentence standing
    in for a missing one, then its source and unit, joined by ` · `; or a place
    or source option's label. Each piece is on one line, the label in
    `shown_text`'s form."""
    if isinstance(option, Option):
        return shown_text(option.label)
    label = shown_text(option.label or option.sentence or "")
    return " · ".join(
        single_line(text) for text in (label, option.source, option.unit) if text
    )


def option_label(option: Candidate | Option, /) -> str:
    """How a repr names a choice: its label, else its sentence, each in
    `shown_text`'s form, else its spec id."""
    if isinstance(option, Option):
        return shown_text(option.label)
    return shown_text(option.label or option.sentence or "") or option.spec.spec_id


def spec_object(spec: Spec) -> dict[str, Any]:
    """The spec as a ref member stores it, `{spec_id, definition}`."""
    return {"spec_id": spec.spec_id, "definition": spec.definition}


def is_gap_kind(value: object) -> TypeGuard[GapKind]:
    return isinstance(value, str) and value in _GAP_KINDS


def decode(text: str | bytes, pointer: str = "") -> Mapping[str, Any]:
    """A stored JSON object. `NaN` and `Infinity` are refused, as JSON has neither.

    Args:
        text: The stored JSON.
        pointer: Where the JSON sits in a larger document, prefixed to the
            pointer of an error.

    Raises:
        FormatError: The text is not JSON, nests deeper than `JSON_MAX_DEPTH`
            levels, or is not an object.
    """
    return object_at(decode_value(text, pointer), pointer)


def decode_value(text: str | bytes, pointer: str = "") -> object:
    """A stored JSON value of any kind, read as `decode` reads an object.

    Raises:
        FormatError: The text is not JSON, or nests deeper than `JSON_MAX_DEPTH`
            levels.
    """
    try:
        return loads(text)
    except ValueError as error:  # not JSON, nested too deeply, or not UTF-8
        raise FormatError("format_invalid", pointer, f"not JSON: {error}") from error


def is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def is_integer(value: object) -> bool:
    """Whether a decoded JSON value is an integer: a number with no fractional
    part, `1.0` included, that is not a boolean."""
    if isinstance(value, float):
        return value.is_integer()
    return isinstance(value, int) and not isinstance(value, bool)


def matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def object_at(value: object, pointer: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise FormatError("format_invalid", pointer, "not an object")
    return value


def check_keys(
    obj: Mapping[str, Any],
    pointer: str,
    *,
    required: Sequence[str],
    allowed: Sequence[str] = (),
) -> None:
    for key in required:
        if key not in obj:
            raise FormatError("format_invalid", f"{pointer}/{key}", "missing")
    for key in obj:
        if key not in required and key not in allowed:
            raise FormatError("format_invalid", f"{pointer}/{key}", "not in the format")


def load_spec(value: object, pointer: str) -> Spec:
    """The spec a stored `{spec_id, definition}` object names."""
    obj = object_at(value, pointer)
    check_keys(obj, pointer, required=("spec_id", "definition"))
    spec_id = obj["spec_id"]
    if not matches(SPEC_ID, spec_id):
        raise FormatError("format_invalid", f"{pointer}/spec_id", "not a spec id")
    spec = load_definition(obj["definition"], f"{pointer}/definition")
    if spec.spec_id != spec_id:
        raise FormatError(
            "definition_spec_id_mismatch",
            f"{pointer}/definition/spec_id",
            f"names {spec.spec_id}, not {spec_id}",
        )
    return spec


def load_definition(value: object, pointer: str) -> Spec:
    """The spec a stored definition, `{schema_version, spec_id, identity}`, names."""
    definition = object_at(value, pointer)
    check_keys(definition, pointer, required=("schema_version", "spec_id", "identity"))
    if not is_integer(definition["schema_version"]):
        raise FormatError(
            "format_invalid", f"{pointer}/schema_version", "not an integer"
        )
    object_at(definition["identity"], f"{pointer}/identity")
    if not matches(SPEC_ID, definition["spec_id"]):
        raise FormatError("format_invalid", f"{pointer}/spec_id", "not a spec id")
    return Spec(definition["spec_id"], definition)


type GraphNode = (
    StatVarNode
    | CodeSystemNode
    | CodeNode
    | GroupNode
    | CountryNode
    | ContinentNode
    | SubregionNode
    | ContinentalUnionNode
    | PlaceOtherNode
    | OrganisationNode
    | AggregateNode
    | UnitNode
    | SourceNode
    | DatasetNode
    | ProvenanceNode
    | OtherNode
)
"""One graph node as the server sends it, told apart by its `kind`."""


# The data path a client fetches a dataset id through.
type DataApi = Literal["v1", "v2"]

# The Search path a client posts `search` through.
type SearchApi = Literal["v1", "v2"]


type ComponentApi = Literal["v1", "v2"]
"""Selects the API used by component and sharing operations."""


type GraphApi = Literal["v1", "v2"]
"""Selects the API used by graph lookups."""
