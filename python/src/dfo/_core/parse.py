"""Read decoded JSON into the public data classes.

`parse_part` reads a part of an answer in the form a saved dataset holds a gap's
part, and `parse_notices` and `parse_citation` read the warnings and citation of a
dataset version. The parser reads the plain dicts `json.loads` returns. It checks
the members the client acts on through `require`, which raises `ContractError` with
the JSON Pointer of a member that is missing, null or of another JSON type, and
reads everything else tolerantly: an unknown member is ignored, a member of another
JSON type reads as absent, an unknown enum value passes through as a string, and a
part with an unknown status becomes `UnknownPart`.
"""

from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final, Literal

from dfo._core.codes import CONTRACT_VIOLATION
from dfo._core.errors import ContractError, client_error
from dfo._core.json_text import frozen_object
from dfo._core.types import (
    Assumption,
    Candidate,
    CandidatesPart,
    Citation,
    CitationSource,
    DefinitePart,
    Departure,
    NoDataPart,
    Notice,
    Option,
    Part,
    PartSource,
    RequestedOperation,
    Spec,
    UnknownPart,
    UnsupportedPart,
    Wire,
    is_integer,
)

type JsonType = Literal["string", "integer", "array", "object"]

# The members each object of a saved part must hold, with the JSON type of each.
_REQUIRED: Final[Mapping[str, tuple[tuple[str, JsonType], ...]]] = {
    "DefinitePart": (("status", "string"), ("spec", "object")),
    "CandidatesPart": (("status", "string"), ("candidates", "object")),
    "CandidateSet": (("specs", "array"),),
    "NoDataPart": (("status", "string"), ("no_data", "object")),
    "NoData": (("reason", "string"),),
    "UnsupportedPart": (("status", "string"), ("unsupported", "object")),
    "Unsupported": (("code", "string"),),
    "Spec": (("spec_id", "string"), ("definition", "object"), ("resolved", "object")),
    "SpecDefinition": (("spec_id", "string"), ("identity", "object")),
}

# Whether a decoded JSON value has each type.
_IS_TYPE: Final[Mapping[JsonType, Callable[[object], bool]]] = {
    "string": lambda value: isinstance(value, str),
    "integer": is_integer,
    "array": lambda value: isinstance(value, list),
    "object": lambda value: isinstance(value, Mapping),
}


def require(obj: object, schema: str, pointer: str = "", /) -> Mapping[str, Any]:
    """Return `obj` when it is an object carrying `schema`'s required members.

    Args:
        obj: A value decoded from a response body.
        schema: The object `obj` is read as, a name in `_REQUIRED`.
        pointer: The JSON Pointer of `obj` in the response body.

    Returns:
        `obj`, typed as an object.

    Raises:
        ContractError: `obj` is not an object, or a required member is missing,
            null or of another JSON type; the error's `pointer` names `obj` or
            that member.
    """
    return require_members(obj, schema, _REQUIRED[schema], pointer)


def require_members(
    obj: object,
    schema: str,
    members: Iterable[tuple[str, JsonType]],
    pointer: str = "",
    /,
) -> Mapping[str, Any]:
    """Return `obj` when it is an object carrying each of `members` as its JSON type.

    `require` checks an object `_REQUIRED` lists. A lookup names the members of
    the schema its response has.

    Raises:
        ContractError: As `require` does.
    """
    if not isinstance(obj, Mapping):
        raise violation(
            f"{schema} at {pointer or '/'} is not an object in the response",
            pointer=pointer,
        )
    for member, json_type in members:
        value = obj.get(member)
        if value is None:
            raise violation(
                f"{schema}.{member} is missing or null at {pointer}/{member} in "
                "the response; upgrade development-finance",
                pointer=f"{pointer}/{member}",
            )
        if not _IS_TYPE[json_type](value):
            raise violation(
                f"{schema}.{member} is not an {json_type} at {pointer}/{member} "
                "in the response; upgrade development-finance",
                pointer=f"{pointer}/{member}",
            )
    return obj


def parse_part(part: object, pointer: str = "", /) -> Part:
    """One answer part, read by its `status`.

    Args:
        part: The decoded part.
        pointer: The part's JSON Pointer in the response body.

    Raises:
        ContractError: The part is not an object, has no status, or lacks a
            member its status requires.
    """
    if not isinstance(part, Mapping):
        raise violation(
            f"the part at {pointer or '/'} is not an object", pointer=pointer
        )
    status = part.get("status")
    if not isinstance(status, str):
        raise violation(
            f"the part at {pointer or '/'} has no status, or one that is not a string",
            pointer=f"{pointer}/status",
        )
    reader = _PART_READERS.get(status)
    if reader is None:
        return UnknownPart(**_part_fields(part, status))
    return reader(part, pointer)


def parse_spec(spec: object, pointer: str = "", /) -> Spec:
    """A spec, with Search's sentence for it when the response carries one.

    Raises:
        ContractError: `spec_id`, `definition`, `resolved` or `definition.identity`
            is missing, null or of another JSON type, or `definition.spec_id` is
            not the spec's `spec_id`.
    """
    spec = require(spec, "Spec", pointer)
    definition = require(spec["definition"], "SpecDefinition", f"{pointer}/definition")
    if definition["spec_id"] != spec["spec_id"]:
        raise violation(
            f"Spec.definition.spec_id is {definition['spec_id']}, "
            f"not the spec's {spec['spec_id']}",
            pointer=f"{pointer}/definition/spec_id",
        )
    sentence = _optional_text(spec["resolved"].get("rendered_sentence"))
    return Spec(spec["spec_id"], definition, sentence)


def parse_candidate(
    spec: object,
    pointer: str = "",
    /,
    *,
    reading_assumptions: Wire | None = None,
    warnings: object = None,
) -> Candidate:
    """One reading of a candidates part, from its full spec.

    The label is the sentence's heading segment, and the unit is the byline's unit
    slot, so a label, unit and source read together say what the sentence says.
    `reading_assumptions` is the part's map of each reading's assumptions by
    `spec_id`, and `warnings` the list of its own warnings, which only a gap
    of a `/v2` answer holds.

    Raises:
        ContractError: `spec_id`, `definition`, `resolved` or `definition.identity`
            is missing, null or of another JSON type, or `definition.spec_id` is
            not the spec's `spec_id`.
    """
    spec = require(spec, "Spec", pointer)
    parsed = parse_spec(spec, pointer)
    resolved = spec["resolved"]
    tokens = [
        token
        for token in _list(resolved.get("sentence_plan"))
        if isinstance(token, Mapping)
    ]
    heading = "".join(
        _text(token.get("text")) for token in tokens if _segment(token) == "heading"
    ).strip()
    unit = next(
        (
            token["text"]
            for token in tokens
            if _segment(token) == "byline"
            and token.get("kind") == "slot"
            and token.get("axis") == "unit"
            and _text(token.get("text"))
        ),
        None,
    )
    provenance = _object(_object(resolved.get("facets")).get("provenance"))
    return Candidate(
        spec=parsed,
        sentence=parsed.sentence,
        label=heading or parsed.sentence or None,
        source=_optional_text(provenance.get("label")),
        unit=unit,
        raw=spec,
        assumptions=parse_assumptions((reading_assumptions or {}).get(parsed.spec_id)),
        warnings=parse_notices(warnings),
    )


def parse_notices(warnings: object, /) -> tuple[Notice, ...]:
    """Search's or the datasets surface's warnings, from either's warning list."""
    return tuple(
        Notice(
            code=_text(warning.get("code")),
            severity=_text(warning.get("severity")),
            message=_text(warning.get("message")),
            spec_id=_optional_text(warning.get("spec_id")),
            params=_object(warning.get("params")),
        )
        for warning in _objects(warnings)
    )


def parse_sources(sources: object, /) -> tuple[PartSource, ...]:
    """A part's source rows, one per item of its `sources` list in order, so a
    row's index is its index in the response. A list that is not one reads as
    none, an item that is not an object reads as a row with no members, and a
    member of another JSON type reads as absent: a `key`, `label`, `kind` or
    `status` as "", and a `request` that is not an object as None. A row's
    `raw` and `request` are read-only deep copies, so an edit to the decoded
    body leaves the row `follow` matches and what it posts as the server sent
    them."""
    rows = []
    for item in _list(sources):
        row = frozen_object(_object(item))
        request = row.get("request")
        rows.append(
            PartSource(
                key=_text(row.get("key")),
                label=_text(row.get("label")),
                kind=_text(row.get("kind")),
                status=_text(row.get("status")),
                current=row.get("current") is True,
                reason=_optional_text(row.get("reason")),
                measure_label=_optional_text(row.get("measure_label")),
                measure_differs=row.get("measure_differs") is True,
                caveats=tuple(
                    code for code in _list(row.get("caveats")) if isinstance(code, str)
                ),
                request=request if isinstance(request, Mapping) else None,
                raw=row,
            )
        )
    return tuple(rows)


def parse_departures(departures: object, /) -> tuple[Departure, ...]:
    """A part's departures."""
    return tuple(
        Departure(
            code=_text(departure.get("code")),
            text=_text(departure.get("text")),
            asked=_optional_text(departure.get("asked")),
            shown=_optional_text(departure.get("shown")),
            binding_ref=_optional_text(departure.get("binding_ref")),
        )
        for departure in _objects(departures)
    )


def parse_assumptions(assumptions: object, /) -> tuple[Assumption, ...]:
    """What Search assumed for a reading, from a list of the wire's assumptions."""
    return tuple(
        Assumption(
            kind=read["kind"],
            binding_ref=read["binding_ref"],
            text=read["text"],
            refs=tuple(read.get("refs", ())),
        )
        for read in read_items(assumptions, read_assumption)
    )


def parse_operations(operations: object, /) -> tuple[RequestedOperation, ...]:
    """The computations a part asked for."""
    return tuple(
        RequestedOperation(
            verb=read["verb"],
            phrase=read["phrase"],
            over=read.get("over"),
            target_year=read.get("target_year"),
        )
        for read in read_items(operations, read_requested_operation)
    )


def read_assumption(item: object, /) -> dict[str, Any] | None:
    """An `Assumption` item as the client reads it, or None when it does not read.

    The item reads when it is an object whose `kind`, `binding_ref` and `text` are
    strings. The read form holds those members, and `refs` as its string items when
    the item holds `refs` as a list.
    """
    if (
        not isinstance(item, Mapping)
        or (read := _required_strings(item, "kind", "binding_ref", "text")) is None
    ):
        return None
    if isinstance(refs := item.get("refs"), list):
        read["refs"] = [ref for ref in refs if isinstance(ref, str)]
    return read


def read_requested_operation(item: object, /) -> dict[str, Any] | None:
    """An `Operation` item as the client reads it, or None when it does not read.

    The item reads when it is an object whose `verb` and `phrase` are strings. The
    read form holds those members, `over` when the item holds it as a string or
    null, and `target_year` when the item holds it as null or as a number other
    than a boolean with no fractional part, read as that integer, so `2020.0`
    reads as `2020`.
    """
    if (
        not isinstance(item, Mapping)
        or (read := _required_strings(item, "verb", "phrase")) is None
    ):
        return None
    if "over" in item and ((over := item["over"]) is None or isinstance(over, str)):
        read["over"] = over
    if "target_year" in item:
        year = item["target_year"]
        if year is None or is_integer(year):
            read["target_year"] = None if year is None else int(year)
    return read


def read_items(
    value: object, read: Callable[[object], dict[str, Any] | None], /
) -> list[dict[str, Any]]:
    """The read forms of a wire list's items that `read` reads, in order; none when
    the value is not a list."""
    return [found for item in _list(value) if (found := read(item)) is not None]


def parse_citation(citation: object, /) -> Citation:
    """A manifest's citation, with each source's licence and attribution."""
    obj = _object(citation)
    return Citation(
        text=_text(obj.get("text")),
        sources=tuple(
            CitationSource(
                ref=_text(source.get("ref")),
                label=_text(source.get("label")),
                licence=_optional_text(source.get("licence")),
                licence_url=_optional_text(source.get("licence_url")),
                url=_optional_text(source.get("url")),
                publisher=_optional_text(source.get("publisher")),
                attribution=_optional_text(source.get("attribution")),
            )
            for source in _objects(obj.get("sources"))
        ),
    )


def violation(message: str, /, *, pointer: str | None = None) -> ContractError:
    """A `contract_violation` error, naming the member at fault by `pointer`."""
    error = client_error(CONTRACT_VIOLATION, message)
    error.pointer = pointer
    return error


def _definite(part: Wire, pointer: str) -> DefinitePart:
    spec = parse_spec(require(part, "DefinitePart", pointer)["spec"], f"{pointer}/spec")
    fields = _part_fields(part, "definite")
    fields["sentence"] = spec.sentence
    return DefinitePart(spec=spec, **fields)


def _candidates(part: Wire, pointer: str) -> CandidatesPart:
    candidate_set = require(
        require(part, "CandidatesPart", pointer)["candidates"],
        "CandidateSet",
        f"{pointer}/candidates",
    )
    specs = candidate_set["specs"]
    reading_assumptions = _object(part.get("reading_assumptions"))
    saved = _object(part["candidates"]).get("warnings")
    # One list per spec, in the order of `specs`.
    warnings = saved if isinstance(saved, list) else []
    return CandidatesPart(
        candidates=tuple(
            parse_candidate(
                spec,
                f"{pointer}/candidates/specs/{index}",
                reading_assumptions=reading_assumptions,
                warnings=warnings[index] if index < len(warnings) else None,
            )
            for index, spec in enumerate(specs)
        ),
        truncated=candidate_set.get("truncated") is True,
        **_part_fields(part, "candidates"),
    )


def _no_data(part: Wire, pointer: str) -> NoDataPart:
    no_data = require(
        require(part, "NoDataPart", pointer)["no_data"], "NoData", f"{pointer}/no_data"
    )
    return NoDataPart(
        reason=_text(no_data["reason"]),
        message=_optional_text(no_data.get("message")),
        options=tuple(_option(option) for option in _objects(no_data.get("options"))),
        **_part_fields(part, "no_data"),
    )


def _unsupported(part: Wire, pointer: str) -> UnsupportedPart:
    unsupported = require(
        require(part, "UnsupportedPart", pointer)["unsupported"],
        "Unsupported",
        f"{pointer}/unsupported",
    )
    return UnsupportedPart(
        reason=_text(unsupported["code"]),
        message=_optional_text(unsupported.get("detail")),
        **_part_fields(part, "unsupported"),
    )


_PART_READERS: Mapping[str, Callable[[Wire, str], Part]] = {
    "definite": _definite,
    "candidates": _candidates,
    "no_data": _no_data,
    "unsupported": _unsupported,
}


def _part_fields(part: Wire, status: str) -> dict[str, Any]:
    """The members every part status shares, as `Part` keyword arguments."""
    return {
        "status": status,
        "variable_text": _optional_text(part.get("variable_text")),
        "sentence": _optional_text(part.get("rendered_sentence")),
        "separate": part.get("separate") is True,
        "warnings": parse_notices(part.get("warnings")),
        "departures": parse_departures(part.get("departures")),
        "operations": parse_operations(part.get("operations")),
        "assumptions": parse_assumptions(part.get("assumptions")),
        "sources": parse_sources(part.get("sources")),
        "raw": part,
    }


def _option(option: Wire) -> Option:
    return Option(
        label=_text(option.get("label")),
        mentions=tuple(
            mention
            for mention in _list(option.get("mentions"))
            if isinstance(mention, str)
        ),
        data_query=_object(option.get("data_query")),
        entity_choice=_optional_index(option.get("entity_choice")),
    )


def _segment(token: Wire) -> str:
    """A sentence-plan token's segment, or the heading when it is missing or not a
    string."""
    segment = token.get("segment")
    return segment if isinstance(segment, str) else "heading"


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _optional_index(value: object) -> int | None:
    """A non-negative JSON integer as an int, or None for any other value."""
    if isinstance(value, int | float) and is_integer(value) and value >= 0:
        return int(value)
    return None


def _object(value: object) -> Wire:
    return value if isinstance(value, Mapping) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _objects(value: object) -> list[Wire]:
    return [item for item in _list(value) if isinstance(item, Mapping)]


def _required_strings(item: Wire, *names: str) -> dict[str, Any] | None:
    """`item`'s members `names`, or None when one is not a string."""
    if not all(isinstance(item.get(name), str) for name in names):
        return None
    return {name: item[name] for name in names}
