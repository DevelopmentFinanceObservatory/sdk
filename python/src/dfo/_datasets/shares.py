"""Shares: cards published under one link that follows new data or stays fixed.

`share` posts `{cards: [{component_id, revision}], latest, write_token}` to
`POST /presentation/shares`, which answers 201 with the share's page, embed and
per-slot data URLs and the `shw_` write token. The client mints the token
(`shw_` and 22 URL-safe base64 characters), which keys the create: a retry with
the same token and body after a reply lost in transit answers the first share,
so the create keeps the transport's retries. Each new share counts against a
daily allowance per caller, refused 429 `allowance_exhausted` once spent; a
retry answered with the first share spends none.

The routes that change a share send its token in `x-dfo-write-token`, and DFO
checks it before anything else: none refuses 403 `write_token_required`, which
the client raises saying to pass `write_token=`, another share's 403
`write_token_invalid`. DFO returns the token only when the share is made, and
the client keeps it nowhere but on that `Share`.

- `share(cards, latest=True, replace=share)` sends `PUT /presentation/shares/{id}`
  `{cards}`: slot n shows the nth card, and slots past the last card stay empty,
  so every slot keeps its URLs. A snapshot refuses 409 `share_not_replaceable`.
- `snapshot(share)` sends `POST /presentation/shares/{id}/snapshot`, which fixes a
  live share as a snapshot in place, each slot keeping the frame it serves now.
  A snapshot answers as it is. No route turns a snapshot live.
- `unshare(share)` sends `DELETE /presentation/shares/{id}`, which answers 204,
  and answers 204 again to a token holder who deletes it once more.
- `history(share)` reads the public `GET /presentation/shares/{id}/history`:
  every frame the share's slots served, newest first, and each moment a replace
  left a slot without a card. It follows the reply's `next` cursor, passed as
  `before`, until it is null, so a long history is read whole.

`shown_frame(share, slot=, as_of=)` finds the frame one slot shows, for
`dfo.fetch(share)`. It reads the share's slot count and whether it is live from
the public `GET /presentation/shares/{id}`, for a `Share` as for a URL, since a
replace or a snapshot since the `Share` was returned changes both. Without `as_of` it reads
the slot's card from `GET /presentation/shares/{id}/slots/{n}`, drawn on the
frame the slot serves now, which its `resolved_payload.provenance.inputs` name,
and names the day of the read in UTC. With `as_of` it reads the history, takes the newest frame the slot first
served on or before that moment, the one the history lists first of entries
served in one millisecond, and reads that card revision's title from
`GET /presentation/components/{id}?revision=n`. It reads history pages only
until one holds that entry. When that entry is an empty
slot it raises `not_found` without requesting a frame.

A share id that names no share, or one taken down, refuses 404 `not_found`.

With `component_api="v2"` each call goes to `dfo._datasets.components`, which the
account key authorises, so a `write_token` argument is refused and the token a
`Share` carries is left unsent. One deadline, the client's `timeout`, bounds the
whole call.
"""

import secrets
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime

import httpx2

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.deprecations import warn_v1
from dfo._core.errors import DfoError, NotFoundError, client_error, recast
from dfo._core.refusals import describing, trace_id_of
from dfo._datasets.build import response_json
from dfo._datasets.components import (
    LegacyShareNotMappedError,
    history_v2,
    share_v2,
    shown_frame_v2,
    snapshot_v2,
    withdraw_v2,
)
from dfo._datasets.publication import (
    Card,
    Served,
    Share,
    ShownFrame,
    as_of_moment,
    card_title,
    check_cursor,
    check_slot,
    chosen_slot,
    read_history,
    read_share,
    read_shown_card,
    read_slot_count,
    share_id_of,
    to_millisecond,
    write_token_of,
)
from dfo._http.transport import AsyncTransport

SHARES_PATH = "/presentation/shares"
WRITE_TOKEN_HEADER = "x-dfo-write-token"


def _refuse_write_token(write_token: object) -> None:
    """Refuse a token passed to a `/v2` call, which the account key authorises.

    Raises:
        InvalidRequestError: A token was passed (`invalid_argument`).
    """
    if write_token is not None:
        raise client_error(
            INVALID_ARGUMENT,
            'With component_api="v2" the account key authorises a change to a '
            "share, so leave write_token out",
        )


async def share(
    transport: AsyncTransport,
    cards: object,
    *,
    latest: object,
    replace: object = None,
    write_token: object = None,
) -> Share:
    """Publish `cards` as a new share, or give the live share `replace` names
    these cards under its URLs.

    Raises:
        InvalidRequestError: `cards` is not a Card or a non-empty list of them,
            `latest` is not a bool, `replace` is given with `latest=False`, or
            `replace` or `write_token` is malformed (`invalid_argument`), and
            no request is sent; or DFO refused the token
            (`write_token_required`) or the share (`share_not_replaceable`).
        PermissionDeniedError: The token is not the share's
            (`write_token_invalid`).
        QuotaExceededError: The daily share allowance is spent
            (`allowance_exhausted`).
    """
    if transport.component_base_url is not None:
        _refuse_write_token(write_token)
        return await share_v2(
            transport,
            cards,
            latest=latest,
            replace=replace,
            deadline=transport.deadline(transport.timeout),
        )
    shown = _shown_cards(cards, transport.caller)
    if not isinstance(latest, bool):
        raise client_error(
            INVALID_ARGUMENT,
            "latest is True for a share that follows new data or False for a "
            f"snapshot that keeps today's versions, not {latest!r}",
        )
    if replace is None:
        if write_token is not None:
            raise client_error(
                INVALID_ARGUMENT,
                "write_token goes with replace=, the share whose cards it replaces",
            )
        warn_v1("share", "component")
        token = "shw_" + secrets.token_urlsafe(16)
        response = await transport.request(
            "POST",
            SHARES_PATH,
            json={"cards": shown, "latest": latest, "write_token": token},
        )
        return _share(response, f"POST {SHARES_PATH}", token)
    share_id = share_id_of(replace, transport.caller)
    if not latest:
        raise client_error(
            INVALID_ARGUMENT,
            "replace= gives a live share new cards, so it takes latest=True; "
            f"{transport.caller}.snapshot(share) fixes a live share as it shows now",
        )
    token = write_token_of(replace, write_token)
    path = f"{SHARES_PATH}/{share_id}"
    warn_v1("share(replace=)", "component")
    response = await _change(
        transport, "PUT", path, share_id, token, json={"cards": shown}
    )
    return _share(response, f"PUT {path}", token)


async def snapshot(
    transport: AsyncTransport, target: object, *, write_token: object = None
) -> Share:
    """Fix the live share `target` names as a snapshot, under the same URLs.

    Raises:
        InvalidRequestError: `target` or `write_token` is malformed
            (`invalid_argument`), and no request is sent; or no token was given
            (`write_token_required`).
        PermissionDeniedError: The token is not the share's
            (`write_token_invalid`).
    """
    if transport.component_base_url is not None:
        _refuse_write_token(write_token)
        return await snapshot_v2(
            transport, target, deadline=transport.deadline(transport.timeout)
        )
    share_id = share_id_of(target, transport.caller)
    token = write_token_of(target, write_token)
    path = f"{SHARES_PATH}/{share_id}/snapshot"
    warn_v1("snapshot", "component")
    response = await _change(transport, "POST", path, share_id, token)
    return _share(response, f"POST {path}", token)


async def unshare(
    transport: AsyncTransport, target: object, *, write_token: object = None
) -> None:
    """Take the share `target` names down. A token holder who takes it down
    again succeeds, so a retry is safe.

    Raises:
        InvalidRequestError: `target` or `write_token` is malformed
            (`invalid_argument`), and no request is sent; or no token was given
            (`write_token_required`).
        PermissionDeniedError: The token is not the share's
            (`write_token_invalid`).
        NotFoundError: No share has that id (`not_found`).
    """
    if transport.component_base_url is not None:
        _refuse_write_token(write_token)
        return await withdraw_v2(
            transport, target, deadline=transport.deadline(transport.timeout)
        )
    share_id = share_id_of(target, transport.caller)
    token = write_token_of(target, write_token)
    warn_v1("unshare", "component")
    await _change(transport, "DELETE", f"{SHARES_PATH}/{share_id}", share_id, token)


async def history(
    transport: AsyncTransport, target: object, *, deadline: float | None = None
) -> tuple[Served, ...]:
    """Every frame the share `target` names served, newest first, read by the
    clock reading `deadline` when one is given. A long history is read page by
    page.

    Raises:
        InvalidRequestError: `target` is malformed (`invalid_argument`), and no
            request is sent.
        NotFoundError: No share has that id, or it was taken down (`not_found`).
        ContractError: A page repeats a cursor, or is empty and names a next
            page (`contract_violation`).
    """
    if transport.component_base_url is not None:
        try:
            return await history_v2(transport, target, deadline=deadline)
        except LegacyShareNotMappedError:
            pass
    share_id_of(target, transport.caller)
    if transport.component_base_url is None:
        warn_v1("history", "component")
    return tuple(
        [
            served
            async for page in _history_pages(transport, target, deadline)
            for served in page
        ]
    )


async def _history_pages(
    transport: AsyncTransport, target: object, deadline: float | None
) -> AsyncIterator[tuple[Served, ...]]:
    """The pages of the share's history, newest first, read one request at a
    time, so a caller that has what it needs stops asking."""
    path = f"{SHARES_PATH}/{share_id_of(target, transport.caller)}/history"
    read: set[str] = set()
    cursor: str | None = None
    while True:
        params = None if cursor is None else {"before": cursor}
        response = await transport.request(
            "GET", path, params=params, deadline=deadline
        )
        reply = response_json(response)
        with describing(trace_id_of(response, reply)):
            page, cursor = read_history(reply, route=f"GET {path}")
            if cursor is not None:
                check_cursor(cursor, read, route=f"GET {path}")
        yield page
        if cursor is None:
            return


async def shown_frame(
    transport: AsyncTransport,
    target: object,
    *,
    slot: object = None,
    as_of: object = None,
    deadline: float | None = None,
) -> ShownFrame:
    """The frame slot `slot` of the share `target` names shows now, or showed at
    `as_of`, with every read done by the clock reading `deadline`.

    Raises:
        InvalidRequestError: `target`, `slot` or `as_of` is malformed, or slot
            is 0 (`invalid_argument`), and no request is sent; `slot` is None
            for a share of several slots, or past its last; `as_of` is before
            the slot first served data; or the slot shows a card that draws no
            data, such as a note.
        NotFoundError: No share has that id, or the slot is empty, or with
            `as_of` it showed no card at that moment (`not_found`).
    """
    if transport.component_base_url is not None:
        try:
            return await shown_frame_v2(
                transport, target, slot=slot, as_of=as_of, deadline=deadline
            )
        except LegacyShareNotMappedError:
            pass
    share_id = share_id_of(target, transport.caller)
    check_slot(slot)
    asked = None if as_of is None else as_of_moment(as_of)
    path = f"{SHARES_PATH}/{share_id}"
    if transport.component_base_url is None:
        warn_v1("shown_frame", "component")
    response = await transport.request("GET", path, deadline=deadline)
    reply = response_json(response)
    with describing(trace_id_of(response, reply)):
        count, live = read_slot_count(reply, route=f"GET {path}")
    number = chosen_slot(slot if isinstance(slot, int) else None, count, share_id)
    if asked is None:
        path = f"{SHARES_PATH}/{share_id}/slots/{number}"
        response = await transport.request("GET", path, deadline=deadline)
        reply = response_json(response)
        with describing(trace_id_of(response, reply)):
            frame, title = read_shown_card(reply, route=f"GET {path}")
        if frame is None:
            raise client_error(
                INVALID_ARGUMENT,
                f"Slot {number} of share {share_id} shows a card that draws no "
                "data, such as a note, so it has no rows to fetch",
            )
        today = datetime.now(UTC).date()
        return ShownFrame(share_id, number, title, *frame, today)
    moment, day = asked
    # The latest entry at or before the moment wins, compared to the
    # millisecond as the TypeScript client compares them. Of entries served in
    # one millisecond the first the history lists wins, since DFO lists a slot's
    # entries of one moment newest first. Pages are newest first too, so the
    # first page with an entry at or before the moment holds the winner.
    entry = None
    async for page in _history_pages(transport, target, deadline):
        entry = max(
            (
                served
                for served in page
                if served.slot == number
                and to_millisecond(served.first_served) <= moment
            ),
            key=lambda served: to_millisecond(served.first_served),
            default=None,
        )
        if entry is not None:
            break
    if entry is None:
        raise client_error(
            INVALID_ARGUMENT,
            f"Slot {number} of share {share_id} served no data on or before "
            f"{day.isoformat()}; {transport.caller}.history(share) lists what "
            "each slot showed and when",
        )
    if (
        entry.card_id is None
        or entry.card_revision is None
        or entry.spec_id is None
        or entry.content_version is None
    ):
        raise NotFoundError(
            f"Slot {number} of share {share_id} showed no card on "
            f"{day.isoformat()}; {transport.caller}.history(share) lists what "
            "each slot showed and when",
            code="not_found",
        )
    title = await _card_title(
        transport, entry.card_id, entry.card_revision, deadline=deadline
    )
    return ShownFrame(
        share_id, number, title, entry.spec_id, entry.content_version, day, live
    )


async def _card_title(
    transport: AsyncTransport, card_id: str, revision: int, *, deadline: float | None
) -> str | None:
    """The title a card revision shows, from its read."""
    path = f"/presentation/components/{card_id}"
    response = await transport.request(
        "GET", path, params={"revision": revision}, deadline=deadline
    )
    return card_title(response_json(response))


def _shown_cards(cards: object, caller: str) -> list[dict[str, object]]:
    """The cards a share shows, slot 1 first, as the request names them."""
    if isinstance(cards, Card):
        cards = [cards]
    if (
        isinstance(cards, str)
        or not isinstance(cards, Sequence)
        or not cards
        or not all(isinstance(card, Card) for card in cards)
    ):
        raise client_error(
            INVALID_ARGUMENT,
            "A share shows a Card or a list of Cards, such as "
            f"{caller}.cards.line(data), not {type(cards).__name__}",
        )
    return [
        {"component_id": card.id, "revision": card.revision}
        for card in cards
        if isinstance(card, Card)
    ]


async def _change(
    transport: AsyncTransport,
    method: str,
    path: str,
    share_id: str,
    token: str | None,
    *,
    json: object = None,
) -> httpx2.Response:
    """Send a change of a share with its write token.

    Raises:
        InvalidRequestError: No token was given (`write_token_required`); the
            message names the argument that takes it.
    """
    headers = None if token is None else {WRITE_TOKEN_HEADER: token}
    try:
        return await transport.request(method, path, json=json, headers=headers)
    except DfoError as error:
        if error.code != "write_token_required":
            raise
        caller = transport.caller
        raise recast(
            error,
            type(error),
            message=(
                f"Changing share {share_id} needs its write token: pass "
                f"write_token='shw_…', the token on the Share {caller}.share "
                "returned, which DFO gives only when the share is made"
            ),
        ) from error


def _share(response: httpx2.Response, route: str, token: str | None) -> Share:
    reply = response_json(response)
    with describing(trace_id_of(response, reply)):
        return read_share(reply, route=route, write_token=token)
