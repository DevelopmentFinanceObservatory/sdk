"""The arguments that change a dataset, checked before any request, and the readers
of a reply's body and dates. It does no I/O, and both clients share it."""

import hashlib
import inspect
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, TypeGuard

import httpx2

from dfo._core.codes import (
    INVALID_ARGUMENT,
    UNEXPECTED_RESPONSE,
)
from dfo._core.errors import client_error
from dfo._core.json_text import loads
from dfo._core.lookup_results import Match, Node, NodeMember
from dfo._core.refusals import sent_key, trace_id_of
from dfo._core.text import capped, cited, redacted_json
from dfo._core.types import (
    PriceBasis,
    Window,
    Wire,
)

# The years a window range may name. The server takes any integer JSON carries
# exactly, and a year outside these builds an identity Search cannot resolve back.
WINDOW_FIRST_YEAR = 1000
WINDOW_LAST_YEAR = 2200

# A currency `fetch(currency=...)` takes: an ISO 4217 code, as the server reads it.
_CURRENCY = re.compile(r"[A-Z]{3}")

# The `/v2` role each role key of a search, an edit or a calculation names. Any other
# key is sent as given.
V2_ROLES = {"origin": "provider", "destination": "recipient"}

_PRICE_BASES: tuple[PriceBasis, ...] = ("current", "constant")


def check_strict(strict: object) -> None:
    """Refuse a `strict` that is not a bool.

    Raises:
        InvalidRequestError: It is not (`invalid_argument`).
    """
    if not isinstance(strict, bool):
        raise client_error(INVALID_ARGUMENT, f"strict is True or False, not {strict!r}")


def scope(
    *,
    window: Window | None = None,
    entities: Mapping[str, Sequence[str]] | None = None,
    facets: Mapping[str, str | None] | None = None,
) -> dict[str, Any] | None:
    """The build request's `scope` for the narrowing a fetch asks for.

    Args:
        window: `"all"`, `"latest"` or `(start_year, end_year)`.
        entities: Role names bound to dcids, such as `{"destination": ["country/NGA"]}`.
        facets: Facet axes (`provenance`, `measurementMethod`, `unit`) bound to a
            ref; None binds the facets that declare no value on the axis. An
            empty map names no axis.

    Returns:
        The scope object, or None when the fetch narrows nothing.

    Raises:
        InvalidRequestError: The window is neither a known kind nor a pair of
            years from `WINDOW_FIRST_YEAR` to `WINDOW_LAST_YEAR`, start first;
            `entities` is not a map of role names to non-empty sequences of
            dcids; or `facets` is not a map of axis names to refs or None
            (`invalid_argument`).
    """
    result: dict[str, Any] = {}
    if window is not None:
        result["window"] = _window(window)
    if entities is not None:
        result["entities"] = _entities(entities)
    if facets is not None and _names("facets", facets):
        result["facets"] = {
            axis: {"ref": _ref(axis, ref)} for axis, ref in facets.items()
        }
    return result or None


type EntityId = str | Node | NodeMember | Match
"""What a role binds: a dcid, or a node, member or found match of `lookup`."""

type Entities = Mapping[
    str,
    list[str]
    | list[Node]
    | list[NodeMember]
    | list[Match]
    | list[EntityId]
    | tuple[EntityId, ...]
    | None,
]
"""A fetch's `entities`: role keys, such as `recipient`, bound to dcids or to what
`lookup` returns, or to None to drop the role. A list of one kind is spelled out,
since a `list[Match]` is no `list[EntityId]` to a type checker."""


def dcid_of(bound: object, where: str) -> Any:
    """The dcid `bound` names when it is a `Node`, a `NodeMember` or a found
    `Match`; any other value as it is, for the caller to check.

    Args:
        bound: One value a role or column is bound to.
        where: What holds it, as a refusal names it, such as
            `entities['recipient']`.

    Raises:
        InvalidRequestError: A match was not found, and the message names the ids
            of its choices; or `bound` is an awaitable, such as
            `AsyncClient.lookup.resolve(...)` without its `await`
            (`invalid_argument`).
    """
    if isinstance(bound, Node | NodeMember):
        return bound.id
    if inspect.isawaitable(bound):
        if inspect.iscoroutine(bound):
            bound.close()  # it never runs, so Python need not warn
        raise client_error(
            INVALID_ARGUMENT,
            f"{where} holds an awaitable, not what it returns. Await "
            "client.lookup.resolve(...) before passing its result.",
        )
    if not isinstance(bound, Match):
        return bound
    if bound.status == "found" and bound.node is not None:
        return bound.node.id
    fix = (
        f"pass the id you mean: {', '.join(node.id for node in bound.choices)}"
        if bound.choices
        else "look up another name, or pass an id"
    )
    raise client_error(
        INVALID_ARGUMENT,
        f"{where} holds a match that names no one node: {cited(bound.name)} is "
        f"{bound.status.replace('_', ' ')}; {fix}.",
    )


def listed_entities(entities: Entities | None) -> Mapping[str, list[str] | None] | None:
    """`entities` with each role's sequence or one-shot iterator, such as a
    generator, read into a list once, so the role can be read more than once, and
    each node, member and found match replaced by its dcid (`dcid_of`). Text, bytes,
    values that are not iterable and a value that is not a map pass through, for
    `scope` to refuse.

    Raises:
        InvalidRequestError: A role is bound to a set, a map, a map's view or
            another collection with no fixed order, whose entities would post in
            an order that changes between runs, or holds what `dcid_of` refuses
            (`invalid_argument`).
    """
    if not isinstance(entities, Mapping):
        return entities
    listed: dict[str, Any] = {}
    for role, bound in entities.items():
        if isinstance(bound, str | bytes) or not isinstance(bound, Iterable):
            listed[role] = bound
        elif isinstance(bound, Sequence | Iterator):
            listed[role] = [dcid_of(each, f"entities[{role!r}]") for each in bound]
        else:
            raise client_error(
                INVALID_ARGUMENT,
                f"entities[{role!r}] is a {type(bound).__name__}, whose order is not "
                "fixed; bind the role to a list of its entities in the order you "
                "mean, such as ['country/KEN', 'country/NGA']",
            )
    return listed


def _window(window: Window) -> dict[str, Any]:
    if window in ("all", "latest"):
        return {"kind": window}
    match window:
        case (start, end) if _is_year(start) and _is_year(end):
            if start < WINDOW_FIRST_YEAR or end > WINDOW_LAST_YEAR:
                raise client_error(
                    INVALID_ARGUMENT,
                    f"window years run from {WINDOW_FIRST_YEAR} to "
                    f"{WINDOW_LAST_YEAR}, not {cited(window)}.",
                )
            if start > end:
                raise client_error(
                    INVALID_ARGUMENT,
                    "window is (start_year, end_year), start_year first, not "
                    f"{cited(window)}.",
                )
            return {"kind": "range", "start_year": start, "end_year": end}
    year = _one_year(window)
    hint = "." if year is None else f"; for one year use window=({year}, {year})."
    raise client_error(
        INVALID_ARGUMENT,
        f'window is "all", "latest" or (start_year, end_year), not '
        f"{cited(window)}{hint}",
    )


def _is_year(value: object) -> TypeGuard[int]:
    """Whether `value` is an integer, which a bool is not."""
    return isinstance(value, int) and not isinstance(value, bool)


def _one_year(window: object) -> int | None:
    """The year a window names on its own: an integer, a string of up to four
    digits, or a list or tuple of one."""
    only = (
        window[0] if isinstance(window, list | tuple) and len(window) == 1 else window
    )
    if _is_year(only):
        return only
    if isinstance(only, str) and re.fullmatch(r"[0-9]{1,4}", only):
        return int(only)
    return None


def _names(argument: str, value: object) -> Mapping[str, object]:
    """`value` when it is a map keyed by non-empty names, such as role names.

    Raises:
        InvalidRequestError: It is not (`invalid_argument`).
    """
    if not isinstance(value, Mapping):
        raise client_error(
            INVALID_ARGUMENT,
            f"{argument} is a map of names, such as {{'recipient': ...}}, not "
            f"{value!r}",
        )
    for name in value:
        if not isinstance(name, str) or not name:
            raise client_error(
                INVALID_ARGUMENT, f"{argument} names a key {name!r}; a key is a name"
            )
    return value


def _entities(entities: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    bound = {}
    for role, dcids in _names("entities", entities).items():
        if isinstance(dcids, str):
            raise client_error(
                INVALID_ARGUMENT,
                f"entities[{role!r}] is a string; bind the role to a list of dcids, "
                f"such as [{dcids!r}]",
            )
        listed = dcids_of(dcids)
        if listed is None:
            raise client_error(
                INVALID_ARGUMENT,
                f"entities[{role!r}] is a list of dcids, such as ['country/NGA'], "
                f"not {dcids!r}; bind the role to None to drop it",
            )
        bound[role] = listed
    return bound


def dcids_of(value: object) -> list[str] | None:
    """A role's dcids, each without surrounding white space, which no dcid holds;
    None unless `value` is a non-empty sequence of strings that are not empty once
    stripped."""
    if isinstance(value, str) or not isinstance(value, Iterable):
        return None
    dcids = [dcid.strip() if isinstance(dcid, str) else "" for dcid in value]
    return dcids if dcids and all(dcids) else None


def _ref(axis: str, ref: object) -> str | None:
    if ref is None or (isinstance(ref, str) and ref):
        return ref
    raise client_error(
        INVALID_ARGUMENT,
        f"facets[{axis!r}] is a ref or None, not {ref!r}",
    )


@dataclass(frozen=True, slots=True)
class UnitRequest:
    """The currency and price basis a fetch converts its readings to.

    Attributes:
        currency: The ISO 4217 code, such as `EUR`.
        price_basis: `current` or `constant`.
        base_year: The base year of constant prices, or None for current prices.
    """

    currency: str
    price_basis: PriceBasis
    base_year: int | None = None

    def to_wire(self) -> dict[str, Any]:
        """The request as the unit facet of an identity holds it, with
        `price_basis` under its wire name `prices`."""
        wire: dict[str, Any] = {"currency": self.currency, "prices": self.price_basis}
        if self.base_year is not None:
            wire["base_year"] = self.base_year
        return wire


def unit_request(
    *,
    currency: object,
    price_basis: object,
    base_year: object,
    facets: object = None,
) -> UnitRequest | None:
    """The conversion a fetch's `currency`, `price_basis` and `base_year` ask
    for, or None when `currency` is None and so are the other two.

    Raises:
        InvalidRequestError: `price_basis` or `base_year` is given without
            `currency`; `currency` is not three capital letters; `price_basis`
            is neither `current` nor `constant`; `base_year` is not an int, is
            missing for constant prices or is given for current ones; or
            `facets` binds the unit as well (`invalid_argument`).
    """
    if currency is None:
        if price_basis is not None or base_year is not None:
            raise client_error(
                INVALID_ARGUMENT,
                "price_basis and base_year convert to a currency; name it as well, "
                'such as currency="EUR"',
            )
        return None
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        raise client_error(
            INVALID_ARGUMENT,
            "currency is an ISO 4217 code of three capital letters, such as "
            f'"EUR", not {_shown(currency)}',
        )
    if price_basis is None:
        price_basis = "current"
    if price_basis not in _PRICE_BASES:
        raise client_error(
            INVALID_ARGUMENT,
            f'price_basis is "current" or "constant", not {_shown(price_basis)}',
        )
    if base_year is not None and (
        not isinstance(base_year, int) or isinstance(base_year, bool)
    ):
        raise client_error(
            INVALID_ARGUMENT,
            f"base_year is a year as an int, such as 2022, not {_shown(base_year)}",
        )
    if price_basis == "constant" and base_year is None:
        raise client_error(
            INVALID_ARGUMENT,
            'price_basis="constant" takes a base_year, such as base_year=2022',
        )
    if price_basis == "current" and base_year is not None:
        raise client_error(
            INVALID_ARGUMENT,
            'base_year goes with price_basis="constant"; current prices convert '
            "each year at its own rate and take none",
        )
    if isinstance(facets, Mapping) and "unit" in facets:
        raise client_error(
            INVALID_ARGUMENT,
            'facets["unit"] and currency both set the unit; pass one of them',
        )
    return UnitRequest(
        currency,
        "constant" if price_basis == "constant" else "current",
        base_year,
    )


def _shown(value: object, /) -> str:
    """A caller's value as a refusal quotes it, cut to `MESSAGE_TEXT_MAX`
    characters."""
    return cited(capped(value)) if isinstance(value, str) else capped(cited(value))


# The forms `read_held_until` reads, as the TypeScript client's `heldUntilOf`
# reads them: a date, `2026-11-18`, or a date-time with seconds, an optional
# fraction and an optional `Z` or `±HH:MM` offset, `2026-11-18T23:30:00.5-05:00`.
_HELD_UNTIL = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"(?:T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.[0-9]+)?"
    r"(?:Z|[+-]([0-9]{2}):([0-9]{2}))?)?"
)


def read_held_until(value: object) -> date | None:
    """A retention's `held_until` as the date it writes, in its own offset, or
    None when it is no string, is in another form than `_HELD_UNTIL`, or names
    a date or time that does not exist, as `2026-02-30` or `T25:00:00`."""
    if not isinstance(value, str) or (found := _HELD_UNTIL.fullmatch(value)) is None:
        return None
    # An absent time or offset reads as 0, which is in range.
    year, month, day, hour, minute, second, offset_hour, offset_minute = (
        int(group or 0) for group in found.groups()
    )
    if (
        hour > 23
        or minute > 59
        or second > 59
        or offset_hour > 23
        or offset_minute > 59
    ):
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def counted_rows(manifest: Wire) -> int:
    """The rows a manifest's coverage counts, or 0 when it counts none or says no
    count."""
    coverage = manifest.get("coverage")
    rows = coverage.get("rows") if isinstance(coverage, Mapping) else None
    return rows if type(rows) is int and rows > 0 else 0


def sha256_digest(data: bytes, /) -> str:
    """The digest of `data` as the server writes it, `sha256:<hex>`."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def response_json(response: httpx2.Response) -> Any:
    """The decoded JSON body of a response the client acts on, with the key its
    request carried redacted in every string and member name.

    Raises:
        ContractError: The body is not JSON.
    """
    try:
        body = loads(response.content)
    except ValueError as error:  # not JSON, or nested past JSON_MAX_DEPTH
        raise client_error(
            UNEXPECTED_RESPONSE,
            f"{response.request.method} {response.request.url.path} answered "
            f"HTTP {response.status_code} with a body that is not JSON",
            status=response.status_code,
            trace_id=trace_id_of(response),
        ) from error
    return redacted_json(body, sent_key(response))
