"""Years stated relative to the newest year the data holds.

`latest_year(offset)` names a year counted back from the newest year at least half
the series hold. A card's window sends it as `{"anchor": "latest", "offset": n}`, and
DFO settles it each time the card is drawn, so a card over
`(latest_year(-4), latest_year())` moves forward when a source publishes a new year.
"""

from dataclasses import dataclass
from typing import Any, override

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import client_error

# The furthest back an offset reaches.
MIN_OFFSET = -9999


@dataclass(frozen=True, slots=True)
class LatestYear:
    """A year counted back from the newest year at least half the series hold.

    Attributes:
        offset: Years before the newest, 0 or below: 0 is the newest year and -1
            the year before it.
    """

    offset: int = 0

    @override
    def __repr__(self) -> str:
        return f"latest_year({self.offset})" if self.offset else "latest_year()"


type Year = int | LatestYear
"""A year a card takes: a number, or one `latest_year` counts back."""


def latest_year(offset: int = 0) -> LatestYear:
    """A year counted back from the newest year at least half the series hold.

    DFO settles the year each time it draws the card that holds it, so
    `(latest_year(-9), latest_year())` stays the last ten years as sources
    publish. It is accepted wherever a card takes a year.

    Args:
        offset: Years before the newest, 0 or below.

    Raises:
        InvalidRequestError: `offset` is not an integer from -9999 to 0
            (`invalid_argument`).
    """
    if (
        not isinstance(offset, int)
        or isinstance(offset, bool)
        or not MIN_OFFSET <= offset <= 0
    ):
        raise client_error(
            INVALID_ARGUMENT,
            "latest_year takes an offset from -9999 to 0 years before the newest, "
            f"such as latest_year(-4), not {offset!r}",
        )
    return LatestYear(offset)


def period_object(year: object, name: str) -> str | dict[str, Any]:
    """`year` as a card's argument: a four-digit year as text, or a latest
    year as its rolling reference.

    Raises:
        InvalidRequestError: `year` is neither an integer from 1000 to 9999 nor a
            `latest_year(...)` (`invalid_argument`). `name` names the argument.
    """
    if isinstance(year, LatestYear):
        return {"anchor": "latest", "offset": year.offset}
    if isinstance(year, int) and not isinstance(year, bool) and 1000 <= year <= 9999:
        return f"{year}"
    raise client_error(
        INVALID_ARGUMENT,
        f"{name} holds years such as 2020 or latest_year(-4), not {year!r}",
    )
