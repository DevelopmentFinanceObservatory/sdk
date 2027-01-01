"""Cards: charts, tables, headline numbers and source notes DFO stores and draws.

Each call stores one component through `dfo._datasets.components` and returns its
`Card`. A card draws the dataset version a Dataset holds or a `DatasetRef` names,
every series of it unless `select` binds columns to values. Data DFO computed for
an analysis is refused before any request.

A window is `{start, end}`, each side a year as text or a latest year as
`{anchor: "latest", offset}`, which DFO settles each time the card is drawn. A
stat card shows the value of one year, so it sends `year` as both ends of its
window; with `compare_to` its window runs from `compare_to` to `year`, and its
`change` names those two years as its basis.

`AsyncCards` holds the `client.cards` calls.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import client_error
from dfo._core.periods import Year, period_object
from dfo._core.refs import DatasetRef
from dfo._datasets.components import cite_version, create_card_v2, stored_version
from dfo._datasets.dataset import Dataset
from dfo._datasets.publication import (
    Card,
    CardKind,
    CardSelection,
    ComponentCitation,
    Source,
    StatChange,
)
from dfo._http.transport import AsyncTransport

# The column every frame names its variable in.
_STAT_VAR = "stat_var"


async def create_card(
    transport: AsyncTransport,
    kind: CardKind,
    data: object,
    intent: Mapping[str, Any],
) -> Card:
    """Store a card of `kind` drawing `data`, with the intent's other members.

    Raises:
        InvalidRequestError: `data` is not a Dataset or ref of one version
            with rows (`invalid_argument`), and no request is sent; or DFO
            refused the intent.
        QuotaExceededError: The daily card allowance is spent
            (`allowance_exhausted`); `retry_after` says when it resets.
    """
    return await create_card_v2(
        transport,
        kind,
        _one_version(data, transport.caller),
        intent,
        deadline=transport.deadline(transport.timeout),
    )


def _one_version(data: object, caller: str) -> DatasetRef:
    """The ref of the one version `data` holds."""
    if isinstance(data, Dataset):
        if not data.members:
            raise client_error(
                INVALID_ARGUMENT,
                "A website bundle opened from a folder names no version, so DFO "
                "cannot draw it; fetch the dataset, then make the card",
            )
        if len(data) == 0:
            raise client_error(
                INVALID_ARGUMENT, "The Dataset holds no rows, so a card draws nothing"
            )
        data = data.ref
    if not isinstance(data, DatasetRef):
        raise client_error(
            INVALID_ARGUMENT,
            "A card draws a Dataset or a DatasetRef of one version, not "
            f"{type(data).__name__}; fetch it first with {caller}.fetch(...)",
        )
    if len(data.members) != 1:
        raise client_error(
            INVALID_ARGUMENT,
            f"A card draws one reading, and this one holds {len(data.members)}; "
            f"fetch one with {caller}.fetch(DatasetRef((data.ref.members[0],)))",
        )
    return data


def _variable_ref(variable: str) -> str:
    """`variable` as a card's `select` names it, `dcid:` first. The rows of a
    fetch name it without the prefix."""
    return f"dcid:{variable.removeprefix('dcid:')}"


def card_window(window: object) -> dict[str, Any]:
    """A card's `(first_year, last_year)` as its intent's window.

    Raises:
        InvalidRequestError: `window` is not a pair of years
            (`invalid_argument`).
    """
    if not isinstance(window, tuple) or len(window) != 2:
        raise client_error(
            INVALID_ARGUMENT,
            "window is (first_year, last_year), such as (latest_year(-9), "
            f"latest_year()), not {window!r}",
        )
    start, end = window
    return {
        "start": period_object(start, "window"),
        "end": period_object(end, "window"),
    }


def _titled(title: object) -> dict[str, Any]:
    if title is None:
        return {}
    if not isinstance(title, str) or not title.strip():
        raise client_error(INVALID_ARGUMENT, f"title is non-empty text, not {title!r}")
    return {"title": title}


def _windowed(window: object) -> dict[str, Any]:
    return {} if window is None else {"window": card_window(window)}


def _selected(select: CardSelection | None) -> dict[str, Any]:
    if select is None:
        return {}
    if not isinstance(select, Mapping):
        raise client_error(
            INVALID_ARGUMENT, "select maps frame columns to one or more values"
        )
    selected: dict[str, str | list[str]] = {}
    for key, values in select.items():
        if not isinstance(key, str) or not key:
            raise client_error(
                INVALID_ARGUMENT, "select names a non-empty frame column"
            )
        if isinstance(values, str) and values:
            selected[key] = _variable_ref(values) if key == _STAT_VAR else values
        elif (
            isinstance(values, Sequence)
            and values
            and all(isinstance(value, str) and value for value in values)
        ):
            selected[key] = [
                _variable_ref(value) if key == _STAT_VAR else value for value in values
            ]
        else:
            raise client_error(
                INVALID_ARGUMENT,
                f"The select for {key} needs one or more non-empty values",
            )
    return {"select": selected} if selected else {}


def stat_intent(
    *, year: object, compare_to: object, change: object, title: object
) -> dict[str, Any]:
    """A stat card's window and change.

    Raises:
        InvalidRequestError: `compare_to` is given without `year`, `change` is
            not a `StatChange`, or a year is malformed (`invalid_argument`).
    """
    if change not in ("difference", "percent"):
        raise client_error(
            INVALID_ARGUMENT,
            f"change is 'difference' or 'percent', not {change!r}",
        )
    intent = _titled(title)
    if compare_to is None:
        if change != "difference":
            raise client_error(
                INVALID_ARGUMENT,
                "change needs compare_to, the year the change counts from",
            )
        if year is not None:
            shown = period_object(year, "year")
            intent["window"] = {"start": shown, "end": shown}
        return intent
    if year is None:
        raise client_error(
            INVALID_ARGUMENT,
            "compare_to needs year, the year the change counts to, such as "
            "year=latest_year(), compare_to=latest_year(-1)",
        )
    start, end = period_object(compare_to, "compare_to"), period_object(year, "year")
    basis: dict[str, Any] = {"basis": [start, end]}
    if change == "percent":
        basis["derivation"] = "percent_change"
    return {**intent, "window": {"start": start, "end": end}, "change": basis}


class AsyncCards:
    """Cards DFO stores and draws, each from one Dataset or ref.

    A card draws every series of the version it is given, unless `select` names
    some.
    """

    def __init__(self, transport: AsyncTransport) -> None:
        """Store cards through `transport`."""
        self._transport = transport

    def __repr__(self) -> str:
        return f"<{type(self).__name__}: line, bar, table, stat, source>"

    async def line(
        self,
        data: Source,
        /,
        *,
        window: tuple[Year, Year] | None = None,
        title: str | None = None,
        select: CardSelection | None = None,
    ) -> Card:
        """A line chart with one line per series, over time.

        Args:
            data: A Dataset, or a ref of one version.
            window: The first and last years drawn, such as
                `(latest_year(-9), latest_year())`; None draws every year.
            title: The chart's title; None lets DFO title it.
            select: Frame columns and the values to draw, such as
                `{"recipient": ["country/KEN"]}`.

        Raises:
            InvalidRequestError: `data` holds no version, several, or no rows,
                or an argument is malformed (`invalid_argument`), and no request
                is sent; or DFO refused the card, such as one whose series vary
                along two roles.
            QuotaExceededError: The daily card allowance is spent
                (`allowance_exhausted`); `retry_after` says when it resets.
        """
        intent = {**_windowed(window), **_titled(title), **_selected(select)}
        return await create_card(self._transport, "line", data, intent)

    async def bar(
        self,
        data: Source,
        /,
        *,
        window: tuple[Year, Year] | None = None,
        title: str | None = None,
        select: CardSelection | None = None,
    ) -> Card:
        """A bar chart that compares the series' members or the years.

        Takes `line`'s arguments.
        """
        intent = {**_windowed(window), **_titled(title), **_selected(select)}
        return await create_card(self._transport, "bar", data, intent)

    async def table(
        self,
        data: Source,
        /,
        *,
        window: tuple[Year, Year] | None = None,
        title: str | None = None,
        select: CardSelection | None = None,
    ) -> Card:
        """A table of every series over the years.

        Takes `line`'s arguments.
        """
        intent = {**_windowed(window), **_titled(title), **_selected(select)}
        return await create_card(self._transport, "table", data, intent)

    async def stat(
        self,
        data: Source,
        /,
        *,
        year: Year | None = None,
        compare_to: Year | None = None,
        change: StatChange = "difference",
        title: str | None = None,
        select: CardSelection | None = None,
    ) -> Card:
        """One headline value of a single series, with its change since another
        year.

        Args:
            data: A Dataset or ref of one series.
            year: The year shown, such as `latest_year()`; None shows the newest
                year the series holds.
            compare_to: The year the change counts from, such as
                `latest_year(-1)`; None shows no change.
            change: `difference`, the default, the shown value minus the
                earlier, in the data's unit; or `percent`, that difference as a
                percentage of the earlier value, where 25.0 is a 25% rise.
            title: The card's title; None lets DFO title it.
            select: Frame columns and values that identify the single series.

        Raises:
            InvalidRequestError: `compare_to` is given without `year`, or
                `change` without `compare_to` (`invalid_argument`), and no
                request is sent; or DFO refused the card, such as one whose
                years hold no value.
            QuotaExceededError: The daily card allowance is spent
                (`allowance_exhausted`); `retry_after` says when it resets.
        """
        intent = stat_intent(
            year=year, compare_to=compare_to, change=change, title=title
        )
        return await create_card(
            self._transport, "stat", data, {**intent, **_selected(select)}
        )

    async def keep(self, data: Source, /) -> Card:
        """Create an unpublished source component for the dataset's exact version."""
        transport = self._transport
        return await create_card_v2(
            transport,
            "source",
            _one_version(data, transport.caller),
            {},
            published=False,
            deadline=transport.deadline(transport.timeout),
        )

    async def cite(self, data: Source, /) -> ComponentCitation:
        """Cite the exact version and return its citation and permanent link."""
        transport = self._transport
        dataset, version = stored_version(_one_version(data, transport.caller))
        return await cite_version(
            transport,
            dataset,
            version,
            deadline=transport.deadline(transport.timeout),
        )

    async def source(self, data: Source, /) -> Card:
        """The source, licence, dates and citation of a version's data.

        Raises:
            InvalidRequestError: `data` holds no version, several, or no rows
                (`invalid_argument`), and no request is sent.
            QuotaExceededError: The daily card allowance is spent
                (`allowance_exhausted`); `retry_after` says when it resets.
        """
        return await create_card(self._transport, "source", data, {})
