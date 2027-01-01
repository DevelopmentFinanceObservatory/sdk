"""What cards and shares are: the values `dfo.cards`, `dfo.share` and
`dfo.history` return, and how the client reads a share's name, slot and moment.

A `Card` is one chart, table, headline number or source note DFO stores and
draws from one frame. A `Share` publishes cards under one `/s/<code>` link, one
card per numbered slot: a live share follows new data and takes new cards under
the same URLs, and a snapshot keeps the versions its cards drew when it was
made. A `Served` is one frame a share's slot served, as `dfo.history` lists it.
`dfo.fetch(share)` reads the frame a slot shows, which `ShownFrame` names.

Every value here is plain data with no client, so it pickles and compares like any
frozen dataclass. This module is sync and shared by both clients.
"""

import re
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any, Literal, override
from urllib.parse import urlsplit

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import client_error
from dfo._core.refs import DatasetRef, member_version
from dfo._core.text import single_line
from dfo._core.types import CitationSource, clipped
from dfo._datasets.dataset import Dataset, day_text

type CardKind = Literal["line", "bar", "table", "stat", "source"]
"""What a card draws: a line chart, a bar chart, a table, a headline number, or
the source and citation of its data."""

type Source = Dataset | DatasetRef
"""What a card draws: a Dataset, or a ref of one version."""

type StatChange = Literal["percent", "difference"]
"""How a stat card works out its change since `compare_to`: `percent`, the
difference as a percentage of the earlier year's value, where 25.0 is a 25%
rise; or `difference`, the shown value minus the earlier, in the data's unit."""

# A share id as DFO mints it, or keeps it from a website share.
SHARE_ID = re.compile(r"[A-Za-z0-9]{8}")
# The share pages whose last path segment is the share id.
_SHARE_PAGES = ("s", "embed")

_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


type CardSelection = Mapping[str, str | Sequence[str]]
"""The frame coordinates a card binds, by column name."""


@dataclass(frozen=True, slots=True)
class ComponentCitation:
    """The citation text and the permanent URL of the cited version, and its
    sources, each with the `attribution` its publisher asks for."""

    text: str
    url: str
    sources: tuple[CitationSource, ...] = ()


@dataclass(frozen=True, slots=True)
class Card:
    """A card DFO stores and draws from one frame.

    Attributes:
        id: The card's id, `comp_<...>`.
        revision: The card revision this value names, 1 for a new card.
        kind: What the card draws.
        ref: The exact version the card draws, which `dfo.fetch(card.ref)`
            reads back.
        title: The title the card shows, DFO's own when none was given. None
            for a source card, which shows no title.
    """

    id: str
    revision: int
    kind: CardKind
    ref: DatasetRef
    title: str | None

    @override
    def __repr__(self) -> str:
        (member,) = self.ref.members
        spec_id, content_version = member_version(member)
        title = f', "{clipped(self.title)}"' if self.title else ""
        return single_line(
            f"Card({self.kind} {self.id}{title}, draws {spec_id} at {content_version})"
        )


class _Copies:
    """The slot where a `Share` keeps the ids of the copies of cards share calls
    made for its page, which `unshare` withdraws. It stands outside the
    dataclass fields, so `fields`, `asdict`, the repr and equality leave it out.
    A `Share` that a replace or a snapshot of another returned holds the same list."""

    __slots__ = ("_copies",)
    _copies: list[str]


@dataclass(frozen=True, slots=True)
class Share(_Copies):
    """Cards published under one link, each in a numbered slot.

    Attributes:
        id: The page's id, `comp_<...>`.
        url: The share's page, `/s/<code>`, which names it by its eight-character
            code.
        embed_url: The share's embeddable page, `/embed/<code>`.
        data_urls: Public CSV URLs, in slot order. A live URL follows its slot
            through replacement. It answers not found when the slot is empty and
            stops serving when the page is withdrawn. A snapshot URL names the
            saved drawing. A slot that shows a note has no URL here, nor has a
            snapshot's slot whose card is unavailable, so an index in this tuple
            can differ from the slot's number. The `slot` value in each URL is
            the slot's number, and `dfo.fetch(share, slot=n)` reads slot n.
        revision: The share revision this value names, 1 for a new share.
        latest: True for a live share, which follows new data and takes new
            cards; False for a snapshot, which keeps the versions its cards
            drew when it was made.
    """

    id: str
    url: str
    embed_url: str
    data_urls: tuple[str, ...]
    revision: int
    latest: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "_copies", [])

    @override
    def __getstate__(self) -> list[Any]:
        return [*(getattr(self, one.name) for one in fields(self)), self._copies]

    def __setstate__(self, state: list[Any]) -> None:
        # A pickle written without the copies ends at the last field.
        names = [one.name for one in fields(self)]
        for name, value in zip([*names, "_copies"], [*state, []], strict=False):
            object.__setattr__(self, name, value)

    @override
    def __repr__(self) -> str:
        mode = "live" if self.latest else "snapshot"
        slots = len(self.data_urls)
        return single_line(
            f"Share({mode} {clipped(self.url)}, {slots} slot"
            f"{'' if slots == 1 else 's'}, revision {self.revision})"
        )


type ShareTarget = Share | str
"""A share: the `Share` a share call returned, or the URL of its page or embed."""


@dataclass(frozen=True, slots=True)
class Served:
    """One frame a share's slot served, as `dfo.history` lists it, or the moment
    a replace left a slot with no card.

    An empty entry has `card_id`, `card_revision`, `spec_id` and
    `content_version` all None. A later replace that fills the slot adds an entry
    after it.

    Attributes:
        slot: The slot that served it, from 1.
        card_id: The card the slot showed, or None when it showed no card.
        card_revision: The card revision the slot showed, or None.
        spec_id: The frame's spec id, `spec_<hex>` or `ops_<hex>`, or None.
        content_version: The frame's version, `cv_<hex>` or `ocv_<hex>`, or None.
        first_served: When a read first served the frame, or when the replace
            emptied the slot.
        fetchable: Whether the frame can still be fetched.
    """

    slot: int
    card_id: str | None
    card_revision: int | None
    spec_id: str | None
    content_version: str | None
    first_served: datetime
    fetchable: bool

    @override
    def __repr__(self) -> str:
        served = _day(self.first_served.date())
        if self.card_id is None:
            return single_line(f"Served(slot {self.slot} showed no card from {served})")
        keep = "fetchable" if self.fetchable else "no longer fetchable"
        return single_line(
            f"Served(slot {self.slot} {self.card_id} from {served}: "
            f"{self.spec_id} at {self.content_version} · {keep})"
        )


type Moment = date | datetime | str
"""A moment `dfo.fetch(share, as_of=...)` reads a share at: a date, a datetime
with its time zone, a `YYYY-MM-DD` day, or an RFC 3339 date-time string with
its offset."""


@dataclass(frozen=True, slots=True)
class ShownFrame:
    """The frame one slot of a share shows, and the card that shows it.

    Attributes:
        share_id: The share's id.
        slot: The slot, from 1.
        title: The title the slot's card shows, or None.
        spec_id: The frame's spec id, `spec_<hex>` or `ops_<hex>`.
        content_version: The frame's version, `cv_<hex>` or `ocv_<hex>`.
        on: The day the fetch asked about, or the day it read what the slot
            shows now, in UTC.
        newer_now: Whether the slot can show another frame now: True for an
            `as_of` read of a live share, False when the read was of what the
            slot shows now or of a snapshot, which keeps its frames.
    """

    share_id: str
    slot: int
    title: str | None
    spec_id: str
    content_version: str
    on: date
    newer_now: bool = False

    def line(self) -> str:
        """The frame as a Dataset's repr names it, as
        `share k3Qx8vTa, slot 2 "Malaria grants", on 3 October 2026`."""
        title = f' "{clipped(self.title)}"' if self.title else ""
        return f"share {self.share_id}, slot {self.slot}{title}, on {day_text(self.on)}"


def _day(day: date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def share_id_in(target: object) -> str | None:
    """The id of the share `target` names: a `Share`, or the URL of its page or
    embed, such as `https://developmentfinance.org/s/k3Qx8vTa`; None when it is
    neither. From a URL it can be the page's code, which the API redirects to
    the page."""
    if isinstance(target, Share):
        return target.id
    if isinstance(target, str):
        segments = urlsplit(target).path.rstrip("/").split("/")
        if (
            len(segments) >= 2
            and segments[-2] in _SHARE_PAGES
            and (
                SHARE_ID.fullmatch(segments[-1])
                or re.fullmatch(r"comp_[0-9A-HJKMNP-TV-Z]{26}", segments[-1])
            )
        ):
            return segments[-1]
    return None


def share_id_of(target: object, caller: str) -> str:
    """The id of the share `target` names, as `share_id_in` reads it.

    Raises:
        InvalidRequestError: `target` names no share (`invalid_argument`).
    """
    share_id = share_id_in(target)
    if share_id is not None:
        return share_id
    raise client_error(
        INVALID_ARGUMENT,
        "A share is named by the Share a share call returned, or its URL, such as "
        f"'https://developmentfinance.org/s/k3Qx8vTa', not {target!r}; "
        f"{caller}.share(cards, latest=True) makes one",
    )


# The text forms `as_of` takes, the same in both clients: a day, or an RFC 3339
# date-time with its offset, `T` and `Z` in either case.
# re.ASCII, so `\d` matches the ASCII digits alone, as JavaScript's does.
_AS_OF_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})", re.ASCII)
_AS_OF_MOMENT = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?"
    r"(?:([Zz])|([+-])(\d{2}):(\d{2}))",
    re.ASCII,
)


def as_of_instant(as_of: object) -> tuple[datetime, date]:
    """The moment `as_of` names, to the microsecond, and its day.

    A date reads as the last microsecond of that day in UTC, so it names what
    the share showed on that day; a datetime must carry its time zone. Text is
    a day, `YYYY-MM-DD`, read as a date, or an RFC 3339 date-time with its
    offset, such as `2026-10-28T10:00:00Z`, whose day is the date it writes.

    Raises:
        InvalidRequestError: `as_of` is none of those (`invalid_argument`).
    """
    if isinstance(as_of, str):
        as_of = _written_moment(as_of) or as_of
    if isinstance(as_of, datetime) and as_of.tzinfo is not None:
        return as_of, as_of.date()
    if isinstance(as_of, date) and not isinstance(as_of, datetime):
        return datetime.combine(as_of, time.max, tzinfo=UTC), as_of
    raise client_error(
        INVALID_ARGUMENT,
        "as_of is a date, a datetime with a time zone, a date such as "
        "'2026-10-28' or an RFC 3339 date-time such as '2026-10-28T10:00:00Z', "
        f"not {as_of!r}",
    )


def _written_moment(text: str) -> date | datetime | None:
    """`text` as a day, else an RFC 3339 date-time, else None when it is
    neither or names a day or time that does not exist."""
    if found := _AS_OF_DAY.fullmatch(text):
        with suppress(ValueError):
            return date(*map(int, found.groups()))
        return None
    found = _AS_OF_MOMENT.fullmatch(text)
    if found is None:
        return None
    year, month, day, hour, minute, second, fraction, utc, sign, *offset = (
        found.groups()
    )
    hours, minutes = (0, 0) if utc else map(int, offset)
    if minutes > 59:
        return None
    shift = timedelta(hours=hours, minutes=minutes) * (-1 if sign == "-" else 1)
    microseconds = int((fraction or "").ljust(6, "0")[:6])
    with suppress(ValueError):
        return datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(second),
            microseconds,
            tzinfo=timezone(shift),
        )
    return None


def check_slot(slot: object) -> None:
    """Refuse a `slot` that is neither None nor a slot number from 1.

    Raises:
        InvalidRequestError: It is not (`invalid_argument`).
    """
    if slot is None or (
        isinstance(slot, int) and not isinstance(slot, bool) and slot >= 1
    ):
        return
    raise client_error(
        INVALID_ARGUMENT,
        "slot is numbered from 1, as a share's data URLs are, so slot=1 is the "
        f"first card, not {slot!r}",
    )


def chosen_slot(slot: int | None, count: int, share_id: str) -> int:
    """The slot a share fetch reads: `slot`, or the only one of a share of one.

    Raises:
        InvalidRequestError: The share has several slots and `slot` is None, or
            `slot` is past its last (`invalid_argument`).
    """
    if slot is None and count == 1:
        return 1
    if slot is not None and slot <= count:
        return slot
    held = f"Share {share_id} has {count} slot{'' if count == 1 else 's'}"
    if slot is not None:
        held += f" and no slot {slot}"
    picks = "slot=1" if count == 1 else f"slot=1 to slot={count}"
    raise client_error(
        INVALID_ARGUMENT,
        f"{held}; slots are numbered from 1 as its data URLs are, so pick one "
        f"with {picks}",
    )
