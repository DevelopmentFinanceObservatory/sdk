"""The answer format: an answer as JSON, which `answer.to_json()` writes and
`Answer.from_json` reads, the same in every DFO client.

An answer to a question in words is `{"format_version": 1, "question": ...,
"answer": ...}`. An answer that carries codes holds `"codes": [...]` beside the
same members: the series code each part's reading is checked against, one per
part in part order, each trimmed as `search(codes=...)` trims it, so an answer
read back checks each reading against the code the caller asked for. Codes that
`search(codes=...)` takes, distinct and none null, as an answer to a search by
codes holds them, are format 2. Codes with a null, for a part checked against
none, or with one code for two parts, as a choice or follow can carry them, are
format 3, which a reader of formats 1 and 2 alone refuses. The writer uses the
lowest format that holds the answer. `question` is the question asked, or null.
`answer` is the Search response body cut to the members a client reads, which
`KEPT` lists, with the answer's trace id as its `trace_id` when it has one. The
cut drops what no read rule names,
such as each spec's `resolved.trace` and slots, the sentence-plan tokens'
references, part timings, and the diagnostics beyond `timed_out` and `warnings`.
A member the cut keeps holds the value the response held, malformed or not, so
the body reads back as the response read.

An answer from `/v2/search/resolve` is format 4: the same three members with
the `/v2` answer whole as `answer`, and `codes` when the answer carries them,
held as format 3 holds them. `v1_request` is the `/api/v1` Search input a fetch
that narrows, converts or stacks the answer asks: an object for a search by
codes, and null for an answer a choice or follow settled, which no `/api/v1`
search asks again. Without it, the question in words, if any, is that input. A
reader of formats 1 to 3 alone refuses format 4.
"""

from collections.abc import Mapping, Sequence
from types import EllipsisType
from typing import Any, Final, Literal

from dfo._core.base_error import message_of
from dfo._core.errors import InvalidRequestError
from dfo._core.text import WHITESPACE, cited, is_token
from dfo._core.types import FormatError, check_keys, decode, is_integer
from dfo._search.structured import checked_codes

FORMAT_VERSION: Final = 1
# The format of an answer whose codes `search(codes=...)` takes: distinct, none
# null.
CODES_FORMAT_VERSION: Final = 2
# The format of an answer whose codes hold a null or one code for two parts.
PART_CODES_FORMAT_VERSION: Final = 3
# The format of an answer from `/v2/search/resolve`.
V2_FORMAT_VERSION: Final = 4

# The members a cut keeps under one object: True keeps the member's value whole,
# and a nested table keeps only its members, of the object the member holds or of
# each object item of the array it holds.
type Kept = Mapping[str, Literal[True] | Kept]

_SPEC: Kept = {
    "spec_id": True,
    "definition": True,
    "resolved": {
        "rendered_sentence": True,
        "entity_groups": True,
        "unit_conversion": True,
        "stat_vars": {"source_codes": True},
        "sentence_plan": {"segment": True, "kind": True, "axis": True, "text": True},
        "facets": {"provenance": {"label": True}},
    },
}

_PART: Kept = {
    "status": True,
    "variable_text": True,
    "rendered_sentence": True,
    "separate": True,
    "restatement": True,
    "operations": True,
    "assumptions": True,
    "reading_assumptions": True,
    "departures": True,
    "warnings": True,
    "sources": True,
    "entry": True,
    "reading_entries": True,
    "spec": _SPEC,
    "candidates": {"specs": _SPEC, "ordering": True, "truncated": True},
    "no_data": {
        "reason": True,
        "message": True,
        "options": {"label": True, "mentions": True, "data_query": True},
    },
    "unsupported": {"code": True, "detail": True},
}

# The members of a Search response body that a client reads.
KEPT: Final[Kept] = {
    "kind": True,
    "status": True,
    "rendered_sentence": True,
    "reason": True,
    "parts": _PART,
    "diagnostics": {"timed_out": True, "warnings": True},
}

_MEMBERS = ("format_version", "question", "answer")
_CODES = "codes"
_V1_REQUEST = "v1_request"


def cut(value: object, kept: Kept, /) -> object:
    """`value` with only the members `kept` names: an object's, or each object
    item's of an array. Any other value stays as it is."""
    if isinstance(value, list):
        return [cut(item, kept) for item in value]
    if not isinstance(value, Mapping):
        return value
    out: dict[str, Any] = {}
    for member, child in value.items():
        rule = kept.get(member)
        if rule is None:
            continue
        out[member] = child if rule is True else cut(child, rule)
    return out


def answer_json(
    question: str | None,
    body: Mapping[str, Any],
    trace_id: str | None,
    codes: Sequence[str | None] | None,
    /,
) -> dict[str, Any]:
    """A Search response body in the answer format, its trace id `trace_id`, and
    `codes` the series code each part is checked against, or None for a question
    in words."""
    answer = cut(body, KEPT)
    assert isinstance(answer, dict)
    if trace_id is not None:
        answer["trace_id"] = trace_id
    if codes is None:
        return {
            "format_version": FORMAT_VERSION,
            "question": question,
            "answer": answer,
        }
    return {
        "format_version": CODES_FORMAT_VERSION
        if _searchable(codes)
        else PART_CODES_FORMAT_VERSION,
        "question": question,
        "answer": answer,
        _CODES: list(codes),
    }


def _searchable(codes: Sequence[str | None]) -> bool:
    """Whether `search(codes=...)` takes the codes, as format 2 holds them."""
    try:
        checked_codes(list(codes))
    except InvalidRequestError:
        return False
    return True


def question_request(question: str | None, /) -> dict[str, str] | None:
    """The `/api/v1` Search input a question in words stands for; None
    without one."""
    return None if question is None else {"kind": "raw_text", "query": question}


def read_answer_json(
    text: str | bytes, /
) -> tuple[str | None, Mapping[str, Any], str | None, tuple[str | None, ...] | None]:
    """`read_versioned_answer_json` without the format version and the
    `/api/v1` input."""
    return read_versioned_answer_json(text)[1:5]


def read_versioned_answer_json(
    text: str | bytes, /
) -> tuple[
    int,
    str | None,
    Mapping[str, Any],
    str | None,
    tuple[str | None, ...] | None,
    Mapping[str, Any] | EllipsisType | None,
]:
    """The format version, the question, the body, its trace id, the codes its
    parts were asked by, and the `/api/v1` input, from text in the answer
    format. The codes are None when the text holds none, and the input `...`
    when it holds no `v1_request`.

    The body is not checked here; the caller reads it as a Search response, a
    `/v2` answer at format 4.

    Raises:
        FormatError: The text is not JSON or not an object, lacks a member of the
            format or holds another, its `format_version` is not 1, 2, 3 or 4,
            it holds `codes` at format 1 or lacks them at format 2 or 3, its
            `question` is not a string or null, its `answer` is not an object,
            or its `codes` do not hold one per part of the answer: at format 2
            codes `search(codes=...)` takes, distinct and none null, and at
            formats 3 and 4 non-blank strings or nulls, or it holds a
            `v1_request` outside format 4 or one that is not an object or null
            (`format_invalid`).
    """
    obj = decode(text)
    check_keys(obj, "", required=_MEMBERS, allowed=(_CODES, _V1_REQUEST))
    version = obj["format_version"]
    if not is_integer(version) or version not in _VERSIONS:
        raise FormatError(
            "format_invalid",
            "/format_version",
            f"not {FORMAT_VERSION}, {CODES_FORMAT_VERSION}, "
            f"{PART_CODES_FORMAT_VERSION} or {V2_FORMAT_VERSION}",
        )
    if version in (CODES_FORMAT_VERSION, PART_CODES_FORMAT_VERSION) and (
        _CODES not in obj
    ):
        raise FormatError("format_invalid", f"/{_CODES}", "missing")
    if version == FORMAT_VERSION and _CODES in obj:
        raise FormatError(
            "format_invalid", f"/{_CODES}", f"not in format {FORMAT_VERSION}"
        )
    v1_request = obj.get(_V1_REQUEST, ...)
    if v1_request is not ... and version != V2_FORMAT_VERSION:
        raise FormatError(
            "format_invalid", f"/{_V1_REQUEST}", f"not in format {version}"
        )
    if (
        v1_request is not ...
        and v1_request is not None
        and not isinstance(v1_request, dict)
    ):
        raise FormatError("format_invalid", f"/{_V1_REQUEST}", "not an object or null")
    question = obj["question"]
    if question is not None and not isinstance(question, str):
        raise FormatError("format_invalid", "/question", "not a string or null")
    body = obj["answer"]
    if not isinstance(body, dict):
        raise FormatError("format_invalid", "/answer", "not an object")
    trace_id = body.get("trace_id")
    if not isinstance(trace_id, str) or not is_token(trace_id):
        trace_id = None
    codes = (
        None
        if _CODES not in obj
        else _read_search_codes(obj[_CODES], body)
        if version == CODES_FORMAT_VERSION
        else _read_part_codes(obj[_CODES], body)
    )
    return version, question, body, trace_id, codes, v1_request


_VERSIONS: Final = (
    FORMAT_VERSION,
    CODES_FORMAT_VERSION,
    PART_CODES_FORMAT_VERSION,
    V2_FORMAT_VERSION,
)


def _read_search_codes(value: object, body: Mapping[str, Any]) -> tuple[str, ...]:
    """Format 2's `codes` member, read as `search(codes=...)` reads codes, one
    per part of `body`."""
    try:
        codes = checked_codes(value)
    except InvalidRequestError as error:
        raise FormatError("format_invalid", f"/{_CODES}", message_of(error)) from error
    return _per_part(tuple(codes), body)


def _read_part_codes(value: object, body: Mapping[str, Any]) -> tuple[str | None, ...]:
    """Format 3's `codes` member, one per part of `body`: each code trimmed as
    `search(codes=...)` trims it, or None."""
    pointer = f"/{_CODES}"
    if not isinstance(value, list):
        raise FormatError("format_invalid", pointer, f"not a list: {cited(value)}")
    codes: list[str | None] = []
    for given in value:
        code = given.strip(WHITESPACE) if isinstance(given, str) else None
        if given is not None and not code:
            raise FormatError(
                "format_invalid",
                pointer,
                f"holds {cited(given)}; each code is a non-empty string or null",
            )
        codes.append(code)
    return _per_part(tuple(codes), body)


def _per_part[T: str | None](
    codes: tuple[T, ...], body: Mapping[str, Any]
) -> tuple[T, ...]:
    """The codes, refused unless they are one per part of `body`."""
    parts = body.get("parts")
    count = len(parts) if isinstance(parts, list) else 0
    if count != len(codes):
        raise FormatError(
            "format_invalid",
            f"/{_CODES}",
            f"holds {len(codes)} codes for {count} parts; it holds one per part",
        )
    return codes
