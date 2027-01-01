"""The answer format: an answer as JSON, which `answer.to_json()` writes and
`Answer.from_json` reads, the same in every DFO client.

An answer is `{"format_version": 4, "question": ..., "answer": ...}`. `question`
is the question asked, or null, and `answer` is Search's response whole, with the
answer's trace id as its `trace_id` when it has one. An answer that carries codes
holds `"codes": [...]` beside the same members: the series code each part's
reading is checked against, one per part in part order, each trimmed as
`search(codes=...)` trims it, or null for a part checked against none.

Formats 1 to 3 hold answers from DFO's `/api/v1`. They name no `/v2` dataset, so
the reader refuses them and asks for the question again.
"""

from collections.abc import Mapping
from typing import Any, Final

from dfo._core.text import WHITESPACE, cited, is_token
from dfo._core.types import FormatError, check_keys, decode, is_integer

FORMAT_VERSION: Final = 4
# The formats of an answer from `/api/v1`.
_V1_FORMATS = (1, 2, 3)

_MEMBERS = ("format_version", "question", "answer")
_CODES = "codes"


def read_answer_json(
    text: str | bytes, /
) -> tuple[str | None, Mapping[str, Any], str | None, tuple[str | None, ...] | None]:
    """The question, the body, its trace id and the codes its parts were asked by,
    from text in the answer format. The codes are None when the text holds none.

    The body is not checked here; the caller reads it as a Search response.

    Raises:
        FormatError: The text is not JSON or not an object, lacks a member of the
            format or holds another, its `format_version` is not 4, its
            `question` is not a string or null, its `answer` is not an object,
            or its `codes` do not hold one non-blank string or null per part of
            the answer (`format_invalid`).
    """
    obj = decode(text)
    version = obj.get("format_version")
    if is_integer(version) and version in _V1_FORMATS:
        raise FormatError(
            "format_invalid",
            "/format_version",
            f"{version}, an answer from DFO's /api/v1, which DFO does not serve; "
            "ask the question again with search",
        )
    check_keys(obj, "", required=_MEMBERS, allowed=(_CODES,))
    if not is_integer(version) or version != FORMAT_VERSION:
        raise FormatError(
            "format_invalid",
            "/format_version",
            f"not {FORMAT_VERSION}; a later client reads it",
        )
    question = obj["question"]
    if question is not None and not isinstance(question, str):
        raise FormatError("format_invalid", "/question", "not a string or null")
    body = obj["answer"]
    if not isinstance(body, dict):
        raise FormatError("format_invalid", "/answer", "not an object")
    trace_id = body.get("trace_id")
    if not isinstance(trace_id, str) or not is_token(trace_id):
        trace_id = None
    codes = _read_part_codes(obj[_CODES], body) if _CODES in obj else None
    return question, body, trace_id, codes


def _read_part_codes(value: object, body: Mapping[str, Any]) -> tuple[str | None, ...]:
    """The `codes` member, one per part of `body`: each code trimmed as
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
