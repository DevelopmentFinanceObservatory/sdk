"""Decode JSON text with a nesting bound of the client's own.

`json.loads` recurses once per level of nesting, and where it gives up depends on
the platform's C stack. On some builds a body nested 100,000 levels deep raises
`RecursionError`, and on others it parses. `loads` refuses text nested deeper than
`JSON_MAX_DEPTH` before the parser sees it, so every platform refuses the same
text with a `ValueError`, which each caller already reads as text that is not
JSON.

Bytes are decoded as strict UTF-8 first, with one leading byte order mark
allowed, as RFC 8259 asks of JSON exchanged between systems. `json.loads` would
otherwise detect UTF-16 and UTF-32 on its own, and the depth scan, which reads
the decoded text, would miss the brackets of a body in either. `NaN`,
`Infinity` and `-Infinity` are refused, as JSON has none of them.

`jcs_text` writes a value as RFC 8785 (JCS) canonical JSON, the text the
contract orders unit objects by.
"""

import json
import re
from collections.abc import Mapping
from decimal import Decimal
from itertools import accumulate
from math import isfinite
from types import MappingProxyType
from typing import Any, Never

# The deepest response body recorded under contract/scenarios nests 14 levels, so
# 256 leaves over 18 times that as headroom, and stays far inside the C stack and
# the interpreter's default recursion limit of 1000.
JSON_MAX_DEPTH = 256

# The scan drops every escape, then every byte but quotes and brackets, which
# leaves each string as the brackets it holds between two quotes. Two adjacent
# quotes enclose nothing, so dropping them first leaves the strings to remove
# few. A string with no closing quote runs to the end of the text. Each step is
# one pass over its input, so the scan is linear on any text. In UTF-8 no byte of
# a multibyte character is a quote, backslash or bracket, so the bytes scan as
# the text they decode to.
_ESCAPE = re.compile(rb"\\.", re.DOTALL)
_NOT_QUOTE_OR_BRACKET = bytes(range(256)).translate(None, b'"[]{}')
_STRING = re.compile(rb'"[^"]*"?')
_STEP = {ord("["): 1, ord("{"): 1, ord("]"): -1, ord("}"): -1}


def too_deep(text: str | bytes, /) -> bool:
    """Whether `text`, text or UTF-8 bytes, opens more than `JSON_MAX_DEPTH`
    arrays or objects at once."""
    if len(text) <= JSON_MAX_DEPTH:
        return False
    data = text.encode(errors="surrogatepass") if isinstance(text, str) else text
    quoted = _ESCAPE.sub(b"", data).translate(None, _NOT_QUOTE_OR_BRACKET)
    brackets = _STRING.sub(b"", quoted.replace(b'""', b""))
    return max(accumulate(map(_STEP.__getitem__, brackets)), default=0) > JSON_MAX_DEPTH


def _no_constant(name: str) -> Never:
    raise ValueError(f"{name} is not a JSON number")


def loads(text: str | bytes, /) -> Any:
    """`json.loads(text)` for UTF-8 JSON, refusing text nested deeper than
    `JSON_MAX_DEPTH` and the constants `NaN`, `Infinity` and `-Infinity`.

    Raises:
        ValueError: The text is not JSON, is nested too deeply, holds one of
            those constants, or is bytes that are not UTF-8.
    """
    decoded = text.decode("utf-8-sig") if isinstance(text, bytes) else text
    if too_deep(text):
        raise ValueError(f"nested deeper than {JSON_MAX_DEPTH} levels")
    return json.loads(decoded, parse_constant=_no_constant)


def frozen_json(value: object, /) -> object:
    """A read-only deep copy of `value`, decoded JSON: each object a
    `MappingProxyType` over a new dict and each array a tuple, so no edit
    through the copy, or to `value`, reaches the other."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: frozen_json(item) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(frozen_json(item) for item in value)
    return value


def frozen_object(value: Mapping[str, Any], /) -> Mapping[str, Any]:
    """`frozen_json` of a decoded JSON object."""
    return MappingProxyType({key: frozen_json(item) for key, item in value.items()})


def thawed_json(value: object, /) -> object:
    """A plain deep copy of decoded JSON that `frozen_json` may have frozen: each
    object a new dict and each array a new list, ready to post."""
    if isinstance(value, Mapping):
        return {key: thawed_json(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [thawed_json(item) for item in value]
    return value


def jcs_text(value: object, /) -> str:
    """`value`, decoded JSON, as RFC 8785 (JCS) text: object members sorted by
    the UTF-16 code units of their names, no whitespace, strings escaped as
    `json.dumps` escapes them without `ensure_ascii`, and numbers as ECMAScript
    writes a double.

    Raises:
        ValueError: The value holds a number that is not finite, or something
            JSON has no form for.
    """
    match value:
        case None | bool() | str():
            return json.dumps(value, ensure_ascii=False)
        case int() | float():
            try:
                return _jcs_number(float(value))
            except OverflowError:
                raise ValueError(f"{value} is past a double's range") from None
        case dict():
            members = sorted(value.items(), key=lambda item: _utf16(item[0]))
            return (
                "{"
                + ",".join(
                    f"{json.dumps(name, ensure_ascii=False)}:{jcs_text(item)}"
                    for name, item in members
                )
                + "}"
            )
        case list() | tuple():
            return "[" + ",".join(jcs_text(item) for item in value) + "]"
    raise ValueError(f"{type(value).__name__} has no JSON form")


def _utf16(name: object) -> bytes:
    if not isinstance(name, str):
        raise ValueError("an object member name is not a string")
    return name.encode("utf-16-be", errors="surrogatepass")


def _jcs_number(number: float) -> str:
    """`number` as ECMAScript's `Number.prototype.toString` writes it, which
    RFC 8785 adopts. It writes the shortest digits that round-trip, in fixed
    notation from 1e-6 up to 1e21 and in exponent notation outside it."""
    if not isfinite(number):
        raise ValueError(f"{number} is not a JSON number")
    if number == 0:
        return "0"
    sign = "-" if number < 0 else ""
    _, digit_tuple, exponent = Decimal(repr(abs(number))).as_tuple()
    digits = "".join(map(str, digit_tuple)).rstrip("0")
    if not isinstance(exponent, int):  # pragma: no cover - finite numbers only
        raise ValueError(f"{number} is not a JSON number")
    # The value is 0.digits times 10 to the power `point`.
    point = exponent + len(digit_tuple)
    count = len(digits)
    if count <= point <= 21:
        return sign + digits + "0" * (point - count)
    if 0 < point <= 21:
        return f"{sign}{digits[:point]}.{digits[point:]}"
    if -6 < point <= 0:
        return f"{sign}0.{'0' * -point}{digits}"
    power = point - 1
    mantissa = digits if count == 1 else f"{digits[0]}.{digits[1:]}"
    return f"{sign}{mantissa}e{'+' if power > 0 else '-'}{abs(power)}"
