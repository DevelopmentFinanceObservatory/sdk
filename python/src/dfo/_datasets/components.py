"""The component routes that store cards, pages and citations.

Each operation takes one `deadline`, the clock reading the client's `timeout` sets
for the whole call, and passes it to every request, whose retry waits it bounds.

Each create sends its own random `Idempotency-Key`, which every retry of that
create repeats. The server keeps a key for 24 hours, or until its create settles
when that is later, and answers the same caller's repeat with the component the
first request made, so a reply lost in transit leaves one component. A later call
sends new keys and makes new components."""

import re
import secrets
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx2

from dfo._core.base_error import mark_landed, may_have_landed
from dfo._core.codes import CONTRACT_VIOLATION, INVALID_ARGUMENT, SHARE_NOT_REPLACEABLE
from dfo._core.errors import (
    DfoError,
    InvalidRequestError,
    client_error,
    with_hint,
)
from dfo._core.parse import require_members
from dfo._core.refs import DatasetRef, member_version
from dfo._datasets.build import response_json
from dfo._datasets.publication import (
    SHARE_ID,
    Card,
    CardKind,
    ComponentCitation,
    Served,
    Share,
    ShownFrame,
    as_of_instant,
    check_slot,
    chosen_slot,
    share_id_of,
)
from dfo._datasets.version_facts import facts_citation
from dfo._http.transport import AsyncTransport

_ID = re.compile(r"comp_[0-9A-HJKMNP-TV-Z]{26}")
_VERSION = re.compile(r"cv_[0-9a-f]{32}")
_SAVED_VERSION = re.compile(r"(?:cv|ocv)_[a-z0-9]{1,128}")
_ETAG = re.compile(r'"[^"\r\n]+"')
_DRAW_KIND = {"stat": "key_number"}
_PRECISE = {"Accept-Encoding": "identity"}
_TITLE_LIMIT = 120  # the most characters a create takes in a title


def _target_id(transport: AsyncTransport, target: object) -> str:
    if isinstance(target, str) and _ID.fullmatch(target):
        return target
    return share_id_of(target, transport.caller)


def _body(response: httpx2.Response) -> Mapping[str, Any]:
    result = require_members(
        response_json(response),
        "Component",
        (("id", "string"), ("revision", "integer"), ("kind", "string")),
    )
    if not _ID.fullmatch(result["id"]) or result["revision"] < 1:
        raise client_error(
            CONTRACT_VIOLATION, "The component reply names an invalid id or revision"
        )
    return result


def _written(response: httpx2.Response) -> Mapping[str, Any]:
    """The component a write answered. DFO did the work even when it cannot be read."""
    try:
        return _body(response)
    except DfoError as error:
        mark_landed(error)
        raise


async def _get(
    transport: AsyncTransport,
    component_id: str,
    *,
    deadline: float | None,
    expand: bool = False,
    revision: int | None = None,
) -> tuple[Mapping[str, Any], httpx2.Response]:
    prefix = f"{transport.base_url}/components/"
    params = ({"expand": "items"} if expand else {}) | (
        {"revision": revision} if revision else {}
    )
    response = await transport.request(
        "GET",
        prefix + component_id,
        params=params,
        headers=_PRECISE,
        deadline=deadline,
    )
    if response.status_code == 308:
        location = response.headers.get("location")
        if not location:
            raise client_error(
                CONTRACT_VIOLATION, "An old component redirect has no Location"
            )
        moved = transport.origin_url(location)
        target = urlsplit(moved).path
        if not moved.startswith(prefix) or not _ID.fullmatch(target.rsplit("/", 1)[-1]):
            raise client_error(
                CONTRACT_VIOLATION,
                "An old component redirects outside the component route",
            )
        response = await transport.request(
            "GET", moved, headers=_PRECISE, deadline=deadline
        )
    return _body(response), response


async def create_component(
    transport: AsyncTransport, state: Mapping[str, Any], *, deadline: float | None
) -> Mapping[str, Any]:
    """Create one component. The transport's retries all repeat the one key made here."""
    route = f"{transport.base_url}/components"
    try:
        response = await transport.request(
            "POST",
            route,
            headers={"Idempotency-Key": secrets.token_urlsafe(16)},
            json=dict(state),
            deadline=deadline,
        )
    except DfoError as error:
        if "current" in (error.problem or {}):  # DFO stored it, then could not draw it
            mark_landed(error)
        if error.code != "subject_inactive":
            raise
        raise with_hint(
            error,
            "This guest's components are moving to an account, or the account was "
            f"deleted. With the account's token, read {route}?owner=me, and create "
            "the component again only once the move has finished and the component "
            "is not there.",
        ) from error
    return _written(response)


def stored_version(ref: DatasetRef) -> tuple[str, str]:
    """The dataset and version the one member of `ref` names.

    Raises:
        InvalidRequestError: The member is data DFO computed, which a v2
            component cannot name (`invalid_argument`).
    """
    (member,) = ref.members
    dataset, version = member_version(member)
    if version.startswith("ocv_"):
        raise client_error(
            INVALID_ARGUMENT,
            f"A card or citation names a dataset version, and {dataset} at "
            f"{version} is data an earlier release computed. data.save(path) "
            "keeps its rows",
        )
    return dataset, version


async def create_card_v2(
    transport: AsyncTransport,
    kind: CardKind,
    ref: DatasetRef,
    intent: Mapping[str, Any],
    *,
    deadline: float | None,
    published: bool = True,
) -> Card:
    """Create a card on the exact version, with the drawing controls v2 defines.

    Raises:
        InvalidRequestError: `ref` names data DFO computed, or the title is longer
            than 120 characters (`invalid_argument`), and no request is sent.
    """
    dataset, version = stored_version(ref)
    editor = dict(intent)
    title = editor.pop("title", None)
    if title is not None and len(title) > _TITLE_LIMIT:
        raise client_error(
            INVALID_ARGUMENT,
            f"title is at most {_TITLE_LIMIT} characters, and this one has "
            f"{len(title)}",
        )
    state: dict[str, Any] = {
        "kind": _DRAW_KIND.get(kind, kind),
        "source": {"dataset": dataset, "version": version},
        "published": published,
    }
    if title is not None:
        state["title"] = title
    if kind != "source":
        state["select"] = {"intent": editor}
    try:
        body = await create_component(transport, state, deadline=deadline)
    except DfoError as error:
        if "current" in (error.problem or {}):  # DFO stored it, then could not draw it
            raise with_hint(
                error,
                "DFO stored the card but could not draw it, under an id this client "
                f"does not know. Read {transport.base_url}/components?owner=me before "
                "you create it again, since another call makes a second card.",
            ) from error
        raise
    title = body.get("title")
    return Card(
        body["id"],
        body["revision"],
        kind,
        ref,
        title if isinstance(title, str) else None,
    )


def _site(transport: AsyncTransport) -> str:
    base = urlsplit(transport.base_url)
    return f"{base.scheme}://{base.netloc}"


def _address(page: Mapping[str, Any]) -> str:
    """What the website's addresses name `page` by: its `share_code`, or its id
    from an API that gives pages no code."""
    code = page.get("share_code")
    return code if isinstance(code, str) and SHARE_ID.fullmatch(code) else page["id"]


def _page_url(transport: AsyncTransport, page: Mapping[str, Any]) -> str:
    return f"{_site(transport)}/s/{_address(page)}"


def _page(body: Mapping[str, Any]) -> list[Any]:
    if body.get("kind") != "page" or not isinstance(items := body.get("items"), list):
        raise client_error(INVALID_ARGUMENT, "This component is not a share page")
    return items


def _item_ids(body: Mapping[str, Any]) -> list[object]:
    return [
        item.get("id") if isinstance(item, Mapping) else item for item in _page(body)
    ]


def _check_page(body: Mapping[str, Any], items: Sequence[str]) -> None:
    if _item_ids(body) != list(items):
        raise client_error(
            CONTRACT_VIOLATION, "The page no longer matches the requested share"
        )


def _live(page: Mapping[str, Any]) -> bool:
    """Whether an item recorded in this page revision has no fixed revision.

    Notes, withdrawn and unpublished items, and the items of an inner page at a
    fixed revision all count. False for a snapshot and an empty page.
    """
    live = page.get("live")
    if not isinstance(live, bool):
        raise client_error(
            CONTRACT_VIOLATION, "The page reply does not say whether it is live"
        )
    return live


def _drawn_version(item: Mapping[str, Any]) -> object:
    drawn = item.get("drawn_on")
    if isinstance(drawn, Mapping) and drawn.get("version") is not None:
        return drawn["version"]
    source = item.get("source")
    return source.get("version") if isinstance(source, Mapping) else None


def _copies_of(target: object) -> list[str]:
    """The ids of the copies made for the page of `target`, which only a
    `Share` knows."""
    return target._copies if isinstance(target, Share) else []


def _share(
    transport: AsyncTransport,
    body: Mapping[str, Any],
    latest: bool,
    copies: list[str],
) -> Share:
    if not latest and _live(body):
        raise client_error(
            CONTRACT_VIOLATION, "The page DFO saved as a snapshot is still live"
        )
    site = _site(transport)
    url = _page_url(transport, body)
    data_urls = []
    for slot, item in enumerate(_page(body), 1):
        if isinstance(item, Mapping) and item.get("kind") == "note":
            continue
        if latest:
            item_id = item.get("id") if isinstance(item, Mapping) else item
            if isinstance(item_id, str) and _ID.fullmatch(item_id):
                data_urls.append(f"{url}/data.csv?slot={slot}")
            continue
        if isinstance(item, str) and _ID.fullmatch(item):
            # An unavailable saved drawing is represented by its component ID.
            continue
        saved = require_members(
            item, "SavedComponent", (("id", "string"), ("revision", "integer"))
        )
        version = _drawn_version(saved)
        if (
            not _ID.fullmatch(saved["id"])
            or saved["revision"] < 1
            or not isinstance(version, str)
            or not _SAVED_VERSION.fullmatch(version)
        ):
            raise client_error(
                CONTRACT_VIOLATION, "The snapshot slot names no saved drawing"
            )
        query = urlencode(
            {
                "page_revision": body["revision"],
                "component_id": saved["id"],
                "revision": saved["revision"],
                "content_version": version,
                "slot": slot,
            }
        )
        data_urls.append(f"{url}/data.csv?{query}")
    share = Share(
        body["id"],
        url,
        f"{site}/embed/{_address(body)}",
        tuple(data_urls),
        body["revision"],
        latest,
    )
    object.__setattr__(share, "_copies", copies)
    return share


async def _editable(
    transport: AsyncTransport, target: object, *, deadline: float | None
) -> tuple[Mapping[str, Any], str]:
    """The current page `target` names and the strong ETag an edit of it sends."""
    body, tag = await _validated(
        transport, _target_id(transport, target), deadline=deadline
    )
    _page(body)
    return body, tag


async def _validated(
    transport: AsyncTransport, component_id: str, *, deadline: float | None
) -> tuple[Mapping[str, Any], str]:
    """The current component and its strong ETag."""
    body, result = await _get(transport, component_id, deadline=deadline)
    tag = result.headers.get("etag", "")
    if not _ETAG.fullmatch(tag):
        raise client_error(
            CONTRACT_VIOLATION, "The editable component read has no strong ETag"
        )
    return body, tag


async def _change(
    transport: AsyncTransport,
    page: Mapping[str, Any],
    tag: str,
    payload: Mapping[str, Any],
    left: list[str],
    *,
    deadline: float | None,
    fix: bool = False,
) -> Mapping[str, Any]:
    """Change `page` and return it, and add to `left` that DFO may have changed
    it when the request raises and may have landed. `payload` is a merge patch of
    the page, or with `fix` the body of its fix.
    """
    component_id = page["id"]
    url = _page_url(transport, page)
    told = (
        f"DFO may have changed the page {component_id} at {url}. Read it before you "
        "withdraw a copy or try again."
    )
    route = f"{transport.base_url}/components/{component_id}"
    method, path, media = (
        ("POST", f"{route}/fix", "application/json")
        if fix
        else ("PATCH", route, "application/merge-patch+json")
    )
    with _noting(left, told):
        response = await transport.request(
            method,
            path,
            headers={"If-Match": tag, "Content-Type": media, **_PRECISE},
            json=dict(payload),
            deadline=deadline,
        )
        return _written(response)


async def _replaceable(
    transport: AsyncTransport, target: object, *, deadline: float | None
) -> tuple[Mapping[str, Any], str]:
    """The live page `target` names, with its ETag. The edit sends the ETag
    of the revision checked here, so the server refuses it when the page was
    fixed in between.

    Raises:
        InvalidRequestError: The page is not live (`share_not_replaceable`).
    """
    if isinstance(target, Share) and not target.latest:
        raise _not_replaceable(target.id)
    body, tag = await _editable(transport, target, deadline=deadline)
    if not _live(body):
        raise _not_replaceable(body["id"])
    return body, tag


def _not_replaceable(share_id: str) -> InvalidRequestError:
    return client_error(
        SHARE_NOT_REPLACEABLE,
        f"Share {share_id} is not live, so it keeps its cards; share the cards "
        "without replace for a new page",
    )


async def share_v2(
    transport: AsyncTransport,
    cards: object,
    *,
    latest: object,
    replace: object,
    deadline: float | None,
) -> Share:
    """Publish `cards` on a new page, or on the live page `replace` names.

    Every read and check comes before the first write.

    Raises:
        InvalidRequestError: An argument is malformed, or a card is unpublished,
            has a newer revision, or has a title its live copy cannot take
            (`invalid_argument`); or `replace` names a page that is not live
            (`share_not_replaceable`).
        DfoError: Whatever a write raised. The message names the copies of
            cards this call published before it, and says when DFO may hold a
            component whose id the client never saw or may have changed the page.
            Any other exception, such as a cancellation, carries the same text as a
            note.
    """
    if isinstance(cards, Card):
        cards = [cards]
    if (
        not isinstance(cards, Sequence)
        or not 1 <= len(cards) <= 24
        or not all(isinstance(card, Card) for card in cards)
    ):
        raise client_error(INVALID_ARGUMENT, "Supply one to 24 cards for the page")
    if not isinstance(latest, bool) or (replace is not None and not latest):
        raise client_error(
            INVALID_ARGUMENT,
            "Replace a page with latest=True, or create a snapshot with latest=False",
        )
    edited = (
        None
        if replace is None
        else await _replaceable(transport, replace, deadline=deadline)
    )
    chosen: list[Mapping[str, Any]] = []
    drawings: list[dict[str, int | str]] = []
    for card in cards:
        assert isinstance(card, Card)
        item = await _current_card(transport, card, deadline=deadline)
        # A live page shows a published copy of a card that names its version.
        copied = latest and "version" in _source(item)
        if item.get("published") is False and not copied:
            raise client_error(
                INVALID_ARGUMENT,
                f"Card {card.id} is unpublished, so a page cannot show it. Make a "
                f"published card of the data with {transport.caller}.cards, such as "
                f"{transport.caller}.cards.source(data)",
            )
        title = item.get("title")
        if copied and isinstance(title, str) and not 1 <= len(title) <= _TITLE_LIMIT:
            raise client_error(
                INVALID_ARGUMENT,
                f"The title of card {card.id} has {len(title)} characters, and the "
                f"live copy a live page shows takes 1 to {_TITLE_LIMIT}. Share the "
                "card with latest=False, or make one with a title in that range",
            )
        if not latest:
            version = _drawn_version(item)
            if not isinstance(version, str) or not _VERSION.fullmatch(version):
                raise client_error(
                    CONTRACT_VIOLATION, "The card names no exact v2 version to freeze"
                )
            drawings.append(
                {
                    "revision": item["revision"],
                    "version": version,
                    "dataset": _dataset_id(_source(item)),
                }
            )
        chosen.append(item)
    copies = _copies_of(replace)
    made: list[str] = []
    left: list[str] = []
    with _telling(transport, made, left):
        return await _publish(
            transport,
            chosen,
            drawings,
            copies=copies,
            made=made,
            left=left,
            edited=edited,
            latest=latest,
            deadline=deadline,
        )


async def _publish(
    transport: AsyncTransport,
    chosen: Sequence[Mapping[str, Any]],
    drawings: Sequence[Mapping[str, int | str]],
    *,
    copies: list[str],
    made: list[str],
    left: list[str],
    edited: tuple[Mapping[str, Any], str] | None,
    latest: bool,
    deadline: float | None,
) -> Share:
    """Put `chosen` on the page that `edited` gives with its ETag, or on a new page.
    The id of each copy made for it goes into `copies` and `made` at once, and
    what else an error would leave behind goes into `left`."""
    items: list[str] = []
    for item in chosen:
        shown = item
        if latest and "version" in _source(item):
            state = {
                "kind": item["kind"],
                "source": {"dataset": _dataset_id(_source(item))},
                **{key: item[key] for key in ("title", "select") if key in item},
            }
            shown = await _create_seen(
                transport, state, "a live copy of a card", left, deadline=deadline
            )
            copies.append(shown["id"])
            made.append(shown["id"])
        items.append(shown["id"])
    if edited is not None:
        page, tag = edited
        body = await _change(
            transport, page, tag, {"items": items}, left, deadline=deadline
        )
        return _share(transport, body, True, copies)
    # A snapshot saves each card at its revision and at the version it draws now.
    placed: list[Any] = (
        items
        if latest
        else [
            {"from": item, "revision": drawing["revision"], "saved": True}
            for item, drawing in zip(items, drawings, strict=True)
        ]
    )
    page = {"kind": "page", "items": placed}
    what = "the page" if latest else "the page, and copies of cards you do not own,"
    body = await _create_seen(transport, page, what, left, deadline=deadline)
    url = _page_url(transport, body)
    left.append(
        f"DFO published the page {body['id']} at {url} before this error. Its "
        f"owner can take it down with {transport.caller}.unshare({url!r})."
    )
    if not latest:
        saved_copies = _server_copies(body, items)
        copies.extend(saved_copies)
        made.extend(saved_copies)
    return await _created_share(
        transport, body, items, drawings, copies, latest=latest, deadline=deadline
    )


def _server_copies(body: Mapping[str, Any], sent: Sequence[str]) -> list[str]:
    """The ids of the copies DFO made for a page of saved items: it saves a card
    another owner holds as a copy the caller owns, under a new id."""
    return list(
        dict.fromkeys(
            item
            for item, asked in zip(_page(body), sent, strict=False)
            if item != asked
            and item not in sent
            and isinstance(item, str)
            and _ID.fullmatch(item)
        )
    )


def _saved_ids(body: Mapping[str, Any], sent: Sequence[str]) -> list[str]:
    """The ids of the page saved from the cards `sent`, in order: each card's own,
    or that of the copy DFO made for that item alone."""
    ids = _page(body)
    copied = _server_copies(body, sent)
    if len(ids) != len(sent) or any(
        item != asked and (item not in copied or ids.count(item) > 1)
        for item, asked in zip(ids, sent, strict=True)
    ):
        raise client_error(
            CONTRACT_VIOLATION, "The page no longer matches the requested share"
        )
    return ids


async def _current_card(
    transport: AsyncTransport, card: Card, *, deadline: float | None
) -> Mapping[str, Any]:
    """The current revision of `card`, which must be the one the caller holds."""
    revision = None if _ID.fullmatch(card.id) else card.revision
    item, _ = await _get(transport, card.id, revision=revision, deadline=deadline)
    head = item
    if revision is not None:
        head, _ = await _get(transport, item["id"], deadline=deadline)
    if head["revision"] != item["revision"] or item["revision"] != card.revision:
        raise client_error(
            INVALID_ARGUMENT, "Use the current card revision to add a page item"
        )
    return head


def _source(item: Mapping[str, Any]) -> Mapping[str, Any]:
    return require_members(
        item.get("source"), "ComponentSource", (("dataset", "object"),)
    )


def _object_id(value: object) -> object:
    """The `id` of a `{id, href}` reference, or None when `value` is no object."""
    return value.get("id") if isinstance(value, Mapping) else None


def _dataset_id(source: Mapping[str, Any]) -> str:
    """The dataset id a response's component `source` names, at `dataset.id`."""
    dataset = require_members(
        source.get("dataset"), "DatasetRef", (("id", "string"),), "/source/dataset"
    )
    return dataset["id"]


async def _create_seen(
    transport: AsyncTransport,
    state: Mapping[str, Any],
    what: str,
    left: list[str],
    *,
    deadline: float | None,
) -> Mapping[str, Any]:
    """Create one component, and add to `left` that DFO may hold `what` when the
    create raises and may have landed."""
    told = (
        f"DFO may have published {what} under an id the client does not know. "
        "Another share call makes a new one."
    )
    with _noting(left, told):
        return await create_component(transport, state, deadline=deadline)


@contextmanager
def _noting(left: list[str], told: str) -> Generator[None]:
    """Add `told` to `left` when the block raises and its request may have landed."""
    try:
        yield
    except BaseException as error:
        if may_have_landed(error):
            left.append(told)
        raise


@contextmanager
def _telling(
    transport: AsyncTransport, copies: Sequence[str], left: Sequence[str]
) -> Generator[None]:
    """Say what an error the block raises leaves behind: in a `DfoError`'s message,
    and on any other exception, such as a cancellation, in a note on the exception
    itself, which goes on unchanged."""
    try:
        yield
    except BaseException as error:
        if not (hint := _left_behind(transport, copies, left)):
            raise
        if isinstance(error, DfoError):
            raise with_hint(error, hint) from error
        error.add_note(hint)
        raise


async def _created_share(
    transport: AsyncTransport,
    body: Mapping[str, Any],
    items: Sequence[str],
    drawings: Sequence[Mapping[str, int | str]],
    copies: list[str],
    *,
    latest: bool,
    deadline: float | None,
) -> Share:
    """The share a create answered, once the page holds what was asked for.

    A snapshot holds a copy, at revision 1, in place of a card another owner holds.
    The read leaves a card whose drawing is too large to expand as its id. Its
    slot links to the drawing the create asked for.
    """
    if latest:
        _check_page(body, items)
        return _share(transport, body, True, copies)
    placed = _saved_ids(body, items)
    expanded = await _read_revision(transport, body, deadline=deadline)
    _check_page(expanded, placed)
    shown: list[Any] = []
    for item, asked, expected in zip(_page(expanded), items, drawings, strict=True):
        copied = (item if isinstance(item, str) else item.get("id")) != asked
        revision = 1 if copied else expected["revision"]
        if isinstance(item, str):
            drawn_on = {"version": expected["version"]}
            shown.append({"id": item, "revision": revision, "drawn_on": drawn_on})
            continue
        shown.append(item)
        saved = require_members(item, "SavedComponent", (("revision", "integer"),))
        if (
            saved["revision"] != revision
            or _drawn_version(saved) != expected["version"]
            or (copied and _dataset_id(_source(saved)) != expected["dataset"])
        ):
            raise client_error(
                CONTRACT_VIOLATION, "The snapshot drew another card revision or version"
            )
    return _share(transport, {**expanded, "items": shown}, False, copies)


async def _read_revision(
    transport: AsyncTransport, body: Mapping[str, Any], *, deadline: float | None
) -> Mapping[str, Any]:
    """The page revision `body` names, with its items expanded."""
    expanded, _ = await _get(
        transport,
        body["id"],
        expand=True,
        revision=body["revision"],
        deadline=deadline,
    )
    if expanded["id"] != body["id"] or expanded["revision"] != body["revision"]:
        raise client_error(
            CONTRACT_VIOLATION, "The snapshot read named another page revision"
        )
    return expanded


async def snapshot_v2(
    transport: AsyncTransport, target: object, *, deadline: float | None
) -> Share:
    page, tag = await _editable(transport, target, deadline=deadline)
    copies = _copies_of(target)
    left: list[str] = []
    with _telling(transport, copies, left):
        body = await _change(
            transport,
            page,
            tag,
            {"require_snapshot": True},
            left,
            deadline=deadline,
            fix=True,
        )
        # The page is fixed for good, so an error from the read-back says so.
        left.append(
            f"DFO fixed the page {page['id']} at {_page_url(transport, page)} "
            "as a snapshot before this error."
        )
        expanded = await _read_revision(transport, body, deadline=deadline)
        _check_page(expanded, _page(body))
        return _share(transport, expanded, False, copies)


async def withdraw_v2(
    transport: AsyncTransport, target: object, *, deadline: float | None
) -> None:
    """Withdraw the page, then the copies `target` says were made for it.
    A component already withdrawn counts as done."""
    with _withdrawn_is_done():
        page, tag = await _editable(transport, target, deadline=deadline)
        await _delete(transport, page["id"], tag, deadline=deadline)
    await _withdraw_copies(transport, _copies_of(target), deadline=deadline)


async def _withdraw_copies(
    transport: AsyncTransport, copies: list[str], *, deadline: float | None
) -> None:
    """Withdraw each of `copies`, and take each withdrawn id off the list.

    Raises:
        DfoError: A withdrawal failed, once every copy has been tried. It is the
            first failure a repeat cannot clear, else the first, and names every
            id left. A copy a concurrent call withdrew meanwhile is not a failure.
    """
    failures: dict[str, DfoError] = {}
    for copy in tuple(copies):
        try:
            with _withdrawn_is_done():
                try:
                    _, tag = await _validated(transport, copy, deadline=deadline)
                except DfoError as error:
                    # The owner's read of a copy DFO cannot draw answers a problem
                    # that carries the validator its withdrawal takes.
                    tag = (error.problem or {}).get("current")
                    if not isinstance(tag, str) or not _ETAG.fullmatch(tag):
                        raise
                await _delete(transport, copy, tag, deadline=deadline)
        except DfoError as error:
            failures[copy] = error
        else:
            with suppress(ValueError):  # a concurrent unshare took it off
                copies.remove(copy)
    left = [copy for copy in failures if copy in copies]
    if left:
        error = min((failures[copy] for copy in left), key=_repeatable)
        raise with_hint(
            error,
            "The page is withdrawn.",
            _left_behind(transport, left, []),
            *_next_unshare(error),
        ) from error


def _left_behind(
    transport: AsyncTransport, copies: Sequence[str], left: Sequence[str]
) -> str:
    """The sentences of `left`, the ids of `copies`, and who can withdraw what they
    name. Empty when a failed call left nothing."""
    told = [*left]
    if copies:
        ids = ", ".join(copies)
        told.append(f"Copies of the page's cards may still be published: {ids}.")
    if not told:
        return ""
    route = f"{transport.base_url}/components"
    return " ".join(
        [
            *told,
            f"GET {route}?owner=me lists a component made with a key or guest token, "
            "and the same credential withdraws it, once no page shows it, with "
            f"DELETE {route}/<id> and its ETag in If-Match. Once a guest's components "
            "have moved to an account, that takes the account's key. One made without "
            "either has no owner and cannot be withdrawn.",
        ]
    )


def _repeatable(error: DfoError) -> bool:
    """Whether the same withdrawal can succeed when sent again."""
    return error.retryable or error.code == "edit_conflict"


def _next_unshare(error: DfoError) -> tuple[str, ...]:
    """What the caller does before `unshare` can withdraw the rest, if anything."""
    if _repeatable(error):
        return ("Call unshare again with the same Share to withdraw the rest.",)
    if error.code == "subject_inactive":
        return (
            "This guest's components are moving to an account, or the account was "
            "deleted. Once the move has finished, pass the same Share to unshare on "
            "a client that holds the account's key.",
        )
    if error.status in (401, 403, 404):
        return (
            "Pass the same Share to unshare on a client with a valid key or guest "
            "token of their owner. A copy DFO does not find may be gone already.",
        )
    return ()


async def _delete(
    transport: AsyncTransport, component_id: str, tag: str, *, deadline: float | None
) -> None:
    await transport.request(
        "DELETE",
        f"{transport.base_url}/components/{component_id}",
        headers={"If-Match": tag},
        deadline=deadline,
    )


@contextmanager
def _withdrawn_is_done() -> Generator[None]:
    try:
        yield
    except DfoError as error:
        if error.code != "component_withdrawn":
            raise


def _stamp(value: str) -> datetime:
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp
    except (ValueError, TypeError):
        pass
    raise client_error(
        CONTRACT_VIOLATION, "The component history has an invalid timestamp"
    )


def _item_frames(body: Mapping[str, Any]) -> tuple[Served, ...]:
    drawn: list[Served] = []
    for slot, raw in enumerate(_page(body), 1):
        if not isinstance(raw, Mapping):
            continue
        source = raw.get("source")
        if not isinstance(source, Mapping) or not isinstance(
            _object_id(source.get("dataset")), str
        ):
            continue
        history = raw.get("history") or []
        revision = next(
            (
                entry
                for entry in raw.get("revisions", [])
                if entry.get("revision") == raw["revision"]
            ),
            {},
        )
        if not history:
            current = raw.get("drawn_on") or {}
            version = (
                current.get("version")
                or source.get("version")
                or revision.get("version")
            )
            if version is not None:
                history = [
                    {
                        "version": version,
                        "revision": raw["revision"],
                        "since": current.get("since")
                        or revision.get("created_at")
                        or raw["created_at"],
                    }
                ]
        drawn.extend(
            Served(
                slot,
                raw["id"],
                entry["revision"],
                _dataset_id(source),
                entry["version"],
                _stamp(entry["since"]),
                True,
            )
            for entry in history
        )
    return tuple(sorted(drawn, key=lambda row: row.first_served, reverse=True))


def _interval_frames(
    page: Mapping[str, Any], start: datetime, end: datetime | None
) -> list[Served]:
    """Keep draws in this page revision and the frame active at its start."""
    frames: list[Served] = []
    initial_slots: set[int] = set()
    for row in _item_frames(page):
        if end is not None and row.first_served >= end:
            continue
        if row.first_served <= start:
            if row.slot in initial_slots:
                continue
            initial_slots.add(row.slot)
            frames.append(replace(row, first_served=start))
        else:
            frames.append(row)
    frames.reverse()
    return frames


async def _history_frames(
    transport: AsyncTransport,
    page: Mapping[str, Any],
    datasets: dict[tuple[str, int], str],
    rows: list[Served],
    *,
    deadline: float | None,
) -> list[Served]:
    frames: list[Served] = []
    items = _page(page)
    for row in rows:
        item = items[row.slot - 1]
        if (
            row.card_id is None
            or row.card_revision is None
            or row.card_revision == item["revision"]
        ):
            frames.append(row)
            continue
        key = (row.card_id, row.card_revision)
        if key not in datasets:
            revision, _ = await _get(
                transport, row.card_id, revision=row.card_revision, deadline=deadline
            )
            datasets[key] = _dataset_id(_source(revision))
        frames.append(replace(row, spec_id=datasets[key]))
    return frames


async def history_v2(
    transport: AsyncTransport, target: object, *, deadline: float | None
) -> tuple[Served, ...]:
    page, _ = await _get(
        transport,
        _target_id(transport, target),
        expand=True,
        deadline=deadline,
    )
    revisions = {
        entry["revision"]: _stamp(entry["created_at"])
        for entry in page.get("revisions", [])
    }
    if page["revision"] not in revisions:
        revisions[page["revision"]] = _stamp(page["created_at"])
    timeline = sorted(revisions.items())
    datasets: dict[tuple[str, int], str] = {}
    active: dict[int, Served] = {}
    draws: list[Served] = []
    for index, (revision, start) in enumerate(timeline):
        end = timeline[index + 1][1] if index + 1 < len(timeline) else None
        if end is not None and start >= end:
            continue
        saved = page
        if revision != page["revision"]:
            saved, _ = await _get(
                transport, page["id"], expand=True, revision=revision, deadline=deadline
            )
        rows = await _history_frames(
            transport,
            saved,
            datasets,
            _interval_frames(saved, start, end),
            deadline=deadline,
        )
        items = _page(saved)
        for slot, previous in list(active.items()):
            if slot > len(items):
                draws.append(Served(slot, None, None, None, None, start, False))
                del active[slot]
            else:
                item = items[slot - 1]
                if not isinstance(item, Mapping) or item.get("id") != previous.card_id:
                    del active[slot]
        for row in rows:
            previous = active.get(row.slot)
            if (
                previous is None
                or replace(previous, first_served=row.first_served) != row
            ):
                draws.append(row)
            active[row.slot] = row
    return tuple(
        sorted(draws, key=lambda row: (row.first_served, -row.slot), reverse=True)
    )


async def shown_frame_v2(
    transport: AsyncTransport,
    target: object,
    *,
    slot: object,
    as_of: object,
    deadline: float | None,
) -> ShownFrame:
    check_slot(slot)
    asked = as_of_instant(as_of) if as_of is not None else None
    page, _ = await _get(
        transport,
        _target_id(transport, target),
        expand=True,
        deadline=deadline,
    )
    # A live page can draw another frame later, whichever revision `as_of` reads.
    live = asked is not None and _live(page)
    if asked is not None:
        candidates = [
            rev
            for rev in page.get("revisions", [])
            if _stamp(rev["created_at"]) <= asked[0]
        ]
        if not candidates:
            raise client_error(
                INVALID_ARGUMENT, "The page has no revision as of that date"
            )
        revision = max(candidates, key=lambda rev: rev["revision"])["revision"]
        if revision != page["revision"]:
            page, _ = await _get(
                transport, page["id"], expand=True, revision=revision, deadline=deadline
            )
    items = _page(page)
    number = chosen_slot(
        slot if isinstance(slot, int) else None, len(items), page["id"]
    )
    if isinstance(hidden := items[number - 1], str):
        # The page shows an item that it cannot draw, or that is too large for it, as its id.
        item, _ = await _get(transport, hidden, deadline=deadline)
        items = [*items[: number - 1], item, *items[number:]]
    selected = next(
        (
            row
            for row in _item_frames({**page, "items": items})
            if row.slot == number and (asked is None or row.first_served <= asked[0])
        ),
        None,
    )
    if selected is None or selected.spec_id is None or selected.content_version is None:
        raise client_error(
            INVALID_ARGUMENT, "The selected slot has no drawn version at that date"
        )
    item = items[number - 1]
    title = item.get("title") if isinstance(item, Mapping) else None
    dataset = selected.spec_id
    if (
        asked is not None
        and isinstance(item, Mapping)
        and item["revision"] != selected.card_revision
    ):
        saved, _ = await _get(
            transport, item["id"], revision=selected.card_revision, deadline=deadline
        )
        title = saved.get("title")
        dataset = _dataset_id(_source(saved))
    return ShownFrame(
        page["id"],
        number,
        title,
        dataset,
        selected.content_version,
        asked[1] if asked else datetime.now(UTC).date(),
        live,
    )


async def cite_version(
    transport: AsyncTransport, dataset: str, version: str, *, deadline: float | None
) -> ComponentCitation:
    """Keep the exact version permanently and read its citation facts."""
    component = await create_component(
        transport,
        {
            "kind": "citation",
            "source": {"dataset": dataset, "version": version},
        },
        deadline=deadline,
    )
    source = require_members(
        component.get("source"),
        "ComponentSource",
        (("dataset", "object"), ("version", "string")),
        "/source",
    )
    path = (
        f"/datasets/{quote(_dataset_id(source), safe='')}"
        f"/versions/{quote(source['version'], safe='')}"
    )
    address = transport.origin_url(transport.base_url + path)
    facts = require_members(
        response_json(await transport.request("GET", address, deadline=deadline)),
        "VersionFacts",
        (("id", "string"), ("cite_as", "string")),
    )
    if facts["id"] != source["version"]:
        raise client_error(
            CONTRACT_VIOLATION, "The citation's facts named another version"
        )
    cite_as = facts.get("cite_as")
    url = cite_as if isinstance(cite_as, str) else address
    citation = facts_citation(facts)
    if citation.text:
        return ComponentCitation(citation.text, url, citation.sources)
    # A version built before datasets had a title states its sentence alone.
    stated = facts.get("title") or facts.get("sentence")
    name = stated.removesuffix(".") if isinstance(stated, str) else dataset
    sources = "; ".join(source.label for source in citation.sources if source.label)
    return ComponentCitation(
        f"{name} ({facts['id']}). Development Finance Observatory. {sources + '. ' if sources else ''}{url}",
        url,
        citation.sources,
    )
