"""Checks on text the client sends or shows: keys, header values, URLs and messages.

A fault names the kind of character and its 1-based position, so an error can say where
a key or header breaks without quoting it.
"""

import ipaddress
import json
import re
import unicodedata
from typing import Any, Final
from urllib.parse import unquote, urlsplit

# The most characters of server text a message quotes. A refusal's `detail` keeps the
# whole text.
MESSAGE_TEXT_MAX = 1000

# `printable` can drop only characters outside this set, by their Unicode category or
# the table below.
_MAYBE_UNPRINTABLE = re.compile(r"[^\t\n\x20-\x7e]")
# Controls (C0, DEL and C1) and format characters, such as the zero-width space and the
# bidirectional controls.
_UNPRINTABLE_CATEGORIES = frozenset({"Cc", "Cf"})
_LINE_BREAKS = str.maketrans("\t\n", "  ")
# The Default_Ignorable_Code_Point ranges of DerivedCoreProperties.txt, Unicode 17.0,
# which draw nothing whatever their category. `unicodedata` does not expose the
# property.
_DEFAULT_IGNORABLE_RANGES = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
_DEFAULT_IGNORABLE = re.compile(
    "["
    + "".join(f"{chr(first)}-{chr(last)}" for first, last in _DEFAULT_IGNORABLE_RANGES)
    + "]"
)
_OUTSIDE_KEY = re.compile(r"[^\x21-\x7e]")
_OUTSIDE_HEADER = re.compile(r"[^\t\x20-\x7e]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SEGMENT_SEPARATOR = re.compile(r"[/\\]|%2[fF]|%5[cC]")
_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")


def printable(text: str, /) -> str:
    """Return `text` without the characters that steer a terminal, reorder text or draw
    nothing. Tab and line feed stay."""
    return _MAYBE_UNPRINTABLE.sub(_drop_unprintable, text)


def single_line(text: str, /) -> str:
    return printable(text).translate(_LINE_BREAKS)


def _drop_unprintable(found: re.Match[str]) -> str:
    char = found[0]
    if unicodedata.category(char) in _UNPRINTABLE_CATEGORIES:
        return ""
    return "" if _DEFAULT_IGNORABLE.fullmatch(char) else char


def key_fault(value: str, /) -> str | None:
    return _fault(_OUTSIDE_KEY.search(value))


def header_fault(value: str, /) -> str | None:
    return _fault(_OUTSIDE_HEADER.search(value))


def _fault(found: re.Match[str] | None) -> str | None:
    if found is None:
        return None
    char = found[0]
    if char in "\r\n":
        kind = "a line break"
    elif char in " \t":
        kind = "whitespace"
    elif char > "\x7f":
        kind = "a non-ASCII character"
    else:
        kind = "a control character"
    return f"{kind} at character {found.start() + 1}"


def control_fault(value: str, /) -> str | None:
    return _fault(_CONTROL.search(value))


def has_dot_segment(path: str, /) -> bool:
    """Whether a URL path has a `.` or `..` segment, which a server resolves to another
    path. The dots and the slashes or backslashes around them may be percent-encoded."""
    segments = _SEGMENT_SEPARATOR.split(path)
    return any(unquote(segment) in {".", ".."} for segment in segments)


def redacted(text: str, key: str | None, /) -> str:
    """Return `text` with every copy of `key` replaced by `[redacted]`.

    A copy with characters inside it that `printable` drops counts too, since the text
    shown would join it back into the key. Text with such a copy comes back as
    `printable` gives it. A key split by a tab or line feed shows as two pieces and
    stays as it is.
    """
    if not key:
        return text
    text = text.replace(key, "[redacted]")
    shown = printable(text)
    return shown.replace(key, "[redacted]") if key in shown else text


def capped(text: str, /) -> str:
    if len(text) <= MESSAGE_TEXT_MAX:
        return text
    return text[:MESSAGE_TEXT_MAX] + "…"


def cited(value: object, /) -> str:
    """How a message quotes a caller's value: a string as JSON writes it, so `"congo
    [drc]"` reads the same in both clients, and anything else as Python writes it."""
    return (
        json.dumps(value, ensure_ascii=False) if isinstance(value, str) else repr(value)
    )


def redacted_json(value: Any, key: str | None, /) -> Any:
    """A copy of decoded JSON `value` with `key` redacted in every string and member
    name at any depth, or `value` itself when `key` is None or empty."""
    if not key:
        return value
    if isinstance(value, str):
        return redacted(value, key)
    if not isinstance(value, dict | list):
        return value
    top = _redacted_copy(value, key)
    pending = [top]
    while pending:
        container = pending.pop()
        slots = (
            list(container.items())
            if isinstance(container, dict)
            else list(enumerate(container))
        )
        for slot, item in slots:
            if isinstance(item, str):
                container[slot] = redacted(item, key)
            elif isinstance(item, dict | list):
                container[slot] = inner = _redacted_copy(item, key)
                pending.append(inner)
    return top


def _redacted_copy(container: dict[Any, Any] | list[Any], key: str) -> Any:
    if isinstance(container, dict):
        return {redacted(name, key): item for name, item in container.items()}
    return list(container)


def quoted(value: object, key: str | None, /) -> str:
    return capped(repr(redacted_json(value, key)))


# The characters ECMAScript's `String.prototype.trim` removes, which the TypeScript
# client's `WHITESPACE` lists. `str.strip()` removes another set, with U+0085 and U+001C
# to U+001F but without U+FEFF, so text both clients trim is stripped of these.
WHITESPACE: Final = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
    "\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def is_token(value: str, /) -> bool:
    """Whether `value` is an HTTP token, as a header name or a trace id must be."""
    return _TOKEN.fullmatch(value) is not None


_DEFAULT_PORTS = {"http": 80, "https": 443}


def origin_of(url: str, /) -> str | None:
    """The origin `url` names, as `scheme://host[:port]`, or None.

    It is normalised, so `https://Host.:443` and `https://host` share an origin. A URL
    with userinfo, no host or a port that does not parse names no origin the client
    sends to.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if "@" in parts.netloc or not parts.hostname:
        return None
    host = parts.hostname.rstrip(".")
    if ":" in host:
        host = f"[{_ipv6(host) or host}]"
    scheme = parts.scheme.lower()
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{port}"
    return f"{scheme}://{host}"


_ABSOLUTE_URL = re.compile(r"(https?)://([^/?#]*)(.*)", re.IGNORECASE | re.DOTALL)
_PORT = re.compile(r"[0-9]*")


def same_origin_url(reference: str, origin: str, /) -> str | None:
    r"""The absolute URL a URL the server named resolves to on `origin`, or None.

    The rule reads the text as written. A reference that starts with exactly one `/`,
    not followed by `/` or `\`, is a path on `origin`. An `http://` or `https://` URL is
    accepted when its authority has no `@`, `%` or `\`, its scheme and ASCII host match
    `origin` in any case, with no trailing dot, its port matches or, when `origin` names
    none, is absent, empty or the scheme's default, and its path is empty or starts with
    `/`. Any other reference is refused, a scheme-relative `//host` and a relative `x/y`
    among them, and so is one with a control character or a dot segment in its path.
    """
    if control_fault(reference) is not None:
        return None
    if reference.startswith("/"):
        if reference[1:2] in {"/", "\\"}:
            return None
        rest = reference
    elif found := _ABSOLUTE_URL.fullmatch(reference):
        scheme, authority, rest = found.groups()
        if _authority_origin(scheme, authority) != origin:
            return None
    else:
        return None
    if has_dot_segment(re.split(r"[?#]", rest, maxsplit=1)[0]):
        return None
    return origin + (rest if rest.startswith("/") else "/" + rest)


def authority_parts(authority: str, /) -> tuple[str, str | None] | None:
    """The host and the port an authority writes, or None.

    An IPv6 host takes its compressed form in brackets. The port is empty when a `:`
    ends the authority, and None when no `:` follows the host.
    """
    if not authority.isascii():
        return None
    if authority.startswith("["):
        literal, bracket, rest = authority[1:].partition("]")
        if not bracket or (rest and not rest.startswith(":")):
            return None
        if (address := _ipv6(literal)) is None:
            return None
        host, colon, port = f"[{address}]", rest[:1], rest[1:]
    else:
        host, colon, port = authority.partition(":")
    if not host or not _PORT.fullmatch(port):
        return None
    return host, port if colon else None


def _authority_origin(scheme: str, authority: str) -> str | None:
    r"""The origin `scheme://authority` names, or None when the authority has `@`, `%` or
    `\`, or no valid host and port."""
    if any(char in authority for char in "@%\\"):
        return None
    if (parts := authority_parts(authority)) is None:
        return None
    host, port = parts
    scheme = scheme.lower()
    number = int(port) if port else _DEFAULT_PORTS[scheme]
    if number > 65535:
        return None
    suffix = "" if number == _DEFAULT_PORTS[scheme] else f":{number}"
    return f"{scheme}://{host.lower()}{suffix}"


def _ipv6(literal: str) -> str | None:
    """An IPv6 address in its compressed form, so that two spellings of one address name
    one origin, or None when `literal` is not one."""
    try:
        return ipaddress.IPv6Address(literal).compressed
    except ValueError:
        return None
