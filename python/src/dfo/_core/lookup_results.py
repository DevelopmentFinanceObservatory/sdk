"""The result of a code lookup: a code's registry entry.

`Code` is a frozen, slotted dataclass read from a decoded response, which
it keeps untouched as `raw`, out of equality and hashing.
`str()` gives the one line a person reads, and `repr()` wraps that line in the
class's name. A line holds at most `LINE_MAX` characters.
"""

from dataclasses import dataclass, field
from typing import override

from dfo._core.text import single_line
from dfo._core.types import Wire, clipped

# The most characters `str()` gives, which leaves room for the class name and
# its parentheses within the 200 characters of a repr line.
LINE_MAX = 180


def _line(text: str) -> str:
    return clipped(single_line(text), LINE_MAX)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


@dataclass(frozen=True, slots=True)
class Code:
    """A code's entry in the platform registry, which says what a refusal or
    warning with that code means.

    Attributes:
        code: The code, such as `spec_not_found`.
        definition: What the code means, when the registry defines it.
        raw: The server's entry, as decoded: its title, classification and the
            routes that send it.
    """

    code: str
    definition: str | None
    raw: Wire = field(compare=False)

    @override
    def __str__(self) -> str:
        if self.definition is None:
            return _line(self.code)
        return _line(f"{self.code}: {self.definition}")

    @override
    def __repr__(self) -> str:
        return f"Code({self})"


def read_code(body: Wire) -> Code:
    """The registry entry a code response holds."""
    return Code(body["code"], _text(body.get("definition")), body)
