"""The v2 component and page operations over the existing publication values."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx2

from dfo._core.codes import CONTRACT_VIOLATION, INVALID_ARGUMENT
from dfo._core.errors import DfoError, client_error
from dfo._core.parse import require_members
from dfo._core.refs import DatasetRef, member_version
from dfo._datasets.build import response_json
from dfo._datasets.publication import (
    Card,
    CardKind,
    ComponentCitation,
    Served,
    Share,
    ShownFrame,
    as_of_moment,
    card_title,
    check_slot,
    chosen_slot,
    share_id_of,
)
from dfo._http.transport import AsyncTransport

_ID = re.compile(r"comp_[0-9A-HJKMNP-TV-Z]{26}")
_VERSION = re.compile(r"cv_[0-9a-f]{32}")
_SAVED_VERSION = re.compile(r"(?:cv|ocv)_[a-z0-9]{1,128}")
_ETAG = re.compile(r'"[^"\r\n]+"')
_DRAW_KIND = {"stat": "key_number"}
_PRECISE = {"Accept-Encoding": "identity"}


class LegacyShareNotMappedError(Exception):
    """The v2 alias lookup has no mapping for this old share."""


def _base(transport: AsyncTransport) -> str:
    if transport.component_base_url is None:
        raise client_error(
            INVALID_ARGUMENT, 'Use component_api="v2" for this operation'
        )
    return transport.component_base_url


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


async def _get(
    transport: AsyncTransport,
    component_id: str,
    *,
    expand: bool = False,
    legacy_read: bool = False,
    revision: int | None = None,
    deadline: float | None = None,
) -> tuple[Mapping[str, Any], httpx2.Response]:
    prefix = f"{_base(transport)}/components/"
    params = ({"expand": "items"} if expand else {}) | (
        {"revision": revision} if revision else {}
    )
    try:
        response = await transport.request(
            "GET",
            prefix + component_id,
            params=params,
            headers=_PRECISE,
            deadline=deadline,
        )
    except DfoError as error:
        if (
            legacy_read
            and re.fullmatch(r"[A-Za-z0-9]{8}", component_id)
            and error.status == 404
            and error.code == "not_found"
        ):
            raise LegacyShareNotMappedError from error
        raise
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
    transport: AsyncTransport, state: Mapping[str, Any]
) -> Mapping[str, Any]:
    """Create a durable component, using its canonical body as the server's deduplication key."""
    return _body(
        await transport.request(
            "POST", f"{_base(transport)}/components", json=dict(state)
        )
    )


async def create_card_v2(
    transport: AsyncTransport,
    kind: CardKind,
    ref: DatasetRef,
    intent: Mapping[str, Any],
    *,
    published: bool = True,
) -> Card:
    """Create a card on the exact version, with the drawing controls v2 defines."""
    (member,) = ref.members
    dataset, version = member_version(member)
    editor = dict(intent)
    title = editor.pop("title", None)
    state: dict[str, Any] = {
        "kind": _DRAW_KIND.get(kind, kind),
        "source": {"dataset": dataset, "version": version},
        "published": published,
    }
    if title is not None:
        state["title"] = title
    if kind != "source":
        state["select"] = {"intent": editor}
    body = await create_component(transport, state)
    payload = body.get("payload") or {}
    chart = payload.get("chart") or {} if isinstance(payload, Mapping) else {}
    chart = chart if isinstance(chart, Mapping) else {}
    summary = chart.get("fact_summary") or {}
    if not isinstance(summary, Mapping):
        summary = {}
    series = summary.get("series")
    cut = summary.get("series_cut", 0)
    count = len(series) if isinstance(series, list) else 0
    series_cut = cut if type(cut) is int and cut >= 0 else 0
    title = body.get("title") or card_title(chart)
    return Card(
        body["id"],
        body["revision"],
        kind,
        ref,
        title if isinstance(title, str) else None,
        "",
        series=count + series_cut,
        series_cut=series_cut,
    )


def _site(transport: AsyncTransport) -> str:
    base = urlsplit(transport.base_url)
    return f"{base.scheme}://{base.netloc}"


def _page(body: Mapping[str, Any]) -> list[Any]:
    if body.get("kind") != "page" or not isinstance(items := body.get("items"), list):
        raise client_error(INVALID_ARGUMENT, "This component is not a share page")
    return items


def _check_page(body: Mapping[str, Any], items: Sequence[str]) -> None:
    found = [
        item.get("id") if isinstance(item, Mapping) else item for item in _page(body)
    ]
    if found != list(items):
        raise client_error(
            CONTRACT_VIOLATION, "The page no longer matches the requested share"
        )


def _drawn_version(item: Mapping[str, Any]) -> object:
    drawn = item.get("drawn_on")
    if isinstance(drawn, Mapping) and drawn.get("version") is not None:
        return drawn["version"]
    source = item.get("source")
    return source.get("version") if isinstance(source, Mapping) else None


def _share(transport: AsyncTransport, body: Mapping[str, Any], latest: bool) -> Share:
    component_id = body["id"]
    site = _site(transport)
    data_urls = []
    for slot, item in enumerate(_page(body), 1):
        if not latest and isinstance(item, Mapping):
            drawn = item.get("drawn_on")
            if isinstance(drawn, Mapping) and "since" in drawn:
                raise client_error(
                    CONTRACT_VIOLATION, "The snapshot contains an unfrozen slot"
                )
        if isinstance(item, Mapping) and item.get("kind") == "note":
            continue
        if latest:
            item_id = item.get("id") if isinstance(item, Mapping) else item
            if isinstance(item_id, str) and _ID.fullmatch(item_id):
                data_urls.append(f"{site}/s/{component_id}/data.csv?slot={slot}")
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
        data_urls.append(f"{site}/s/{component_id}/data.csv?{query}")
    return Share(
        component_id,
        f"{site}/s/{component_id}",
        f"{site}/embed/{component_id}",
        tuple(data_urls),
        body["revision"],
        latest,
    )


async def _change(
    transport: AsyncTransport,
    target: object,
    *,
    patch: Mapping[str, Any] | None = None,
) -> Mapping[str, Any] | None:
    body, result = await _get(transport, _target_id(transport, target))
    _page(body)
    tag = result.headers.get("etag", "")
    if not _ETAG.fullmatch(tag):
        raise client_error(
            CONTRACT_VIOLATION, "The editable component read has no strong ETag"
        )
    url = f"{_base(transport)}/components/{body['id']}"
    if patch is None:
        await transport.request("DELETE", url, headers={"If-Match": tag})
        return None
    response = await transport.request(
        "PATCH",
        url,
        headers={
            "If-Match": tag,
            "Content-Type": "application/merge-patch+json",
            **_PRECISE,
        },
        json=dict(patch),
    )
    return _body(response)


async def share_v2(
    transport: AsyncTransport,
    cards: object,
    *,
    latest: object,
    replace: object,
) -> Share:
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
    items: list[str] = []
    drawings: list[dict[str, int | str]] = []
    for card in cards:
        assert isinstance(card, Card)
        item, _ = await _get(
            transport,
            card.id,
            revision=card.revision if not _ID.fullmatch(card.id) else None,
        )
        head = item
        if not _ID.fullmatch(card.id):
            head, _ = await _get(transport, item["id"])
        if head["revision"] != item["revision"] or item["revision"] != card.revision:
            raise client_error(
                INVALID_ARGUMENT, "Use the current card revision to add a page item"
            )
        if latest:
            source = require_members(
                item.get("source"), "ComponentSource", (("dataset", "string"),)
            )
            if "version" in source:
                item = await create_component(
                    transport,
                    {
                        "kind": item["kind"],
                        "source": {"dataset": source["dataset"]},
                        **{
                            key: item[key] for key in ("title", "select") if key in item
                        },
                    },
                )
        else:
            version = _drawn_version(head)
            if not isinstance(version, str) or not _VERSION.fullmatch(version):
                raise client_error(
                    CONTRACT_VIOLATION, "The card names no exact v2 version to freeze"
                )
            drawings.append({"revision": head["revision"], "version": version})
        items.append(item["id"])
    if replace is not None:
        body = await _change(transport, replace, patch={"items": items})
        assert body is not None
        return _share(transport, body, latest)
    state: dict[str, Any] = {"kind": "page", "items": items}
    if not latest:
        state["snapshot"] = drawings
    body = await create_component(transport, state)
    _check_page(body, items)
    if latest:
        return _share(transport, body, True)
    expanded = await _read_snapshot(transport, body)
    _check_page(expanded, items)
    for item, expected in zip(_page(expanded), drawings, strict=True):
        saved = require_members(item, "SavedComponent", (("revision", "integer"),))
        if (
            saved["revision"] != expected["revision"]
            or _drawn_version(saved) != expected["version"]
        ):
            raise client_error(
                CONTRACT_VIOLATION, "The snapshot drew another card revision or version"
            )
    return _share(transport, expanded, False)


async def _read_snapshot(
    transport: AsyncTransport, body: Mapping[str, Any]
) -> Mapping[str, Any]:
    expanded, _ = await _get(
        transport, body["id"], expand=True, revision=body["revision"]
    )
    if expanded["id"] != body["id"] or expanded["revision"] != body["revision"]:
        raise client_error(
            CONTRACT_VIOLATION, "The snapshot read named another page revision"
        )
    return expanded


async def snapshot_v2(transport: AsyncTransport, target: object) -> Share:
    body = await _change(
        transport, target, patch={"fix": True, "require_snapshot": True}
    )
    assert body is not None
    expanded = await _read_snapshot(transport, body)
    _check_page(expanded, _page(body))
    return _share(transport, expanded, False)


async def withdraw_v2(transport: AsyncTransport, target: object) -> None:
    await _change(transport, target)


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
            source.get("dataset"), str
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
                source["dataset"],
                entry["version"],
                _stamp(entry["since"]),
                False,
                None,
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
            source = require_members(
                revision.get("source"), "ComponentSource", (("dataset", "string"),)
            )
            datasets[key] = source["dataset"]
        frames.append(replace(row, spec_id=datasets[key]))
    return frames


async def history_v2(
    transport: AsyncTransport, target: object, *, deadline: float | None = None
) -> tuple[Served, ...]:
    page, _ = await _get(
        transport,
        _target_id(transport, target),
        expand=True,
        legacy_read=True,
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
                draws.append(
                    Served(slot, None, None, None, None, start, False, None, False)
                )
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
    asked = as_of_moment(as_of) if as_of is not None else None
    page, _ = await _get(
        transport,
        _target_id(transport, target),
        expand=True,
        legacy_read=True,
        deadline=deadline,
    )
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
    selected = next(
        (
            row
            for row in _item_frames(page)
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
        source = require_members(
            saved.get("source"), "ComponentSource", (("dataset", "string"),)
        )
        dataset = source["dataset"]
    return ShownFrame(
        page["id"],
        number,
        title,
        dataset,
        selected.content_version,
        asked[1] if asked else datetime.now(UTC).date(),
        bool(asked and item.get("history")),
    )


async def cite_version(
    transport: AsyncTransport, dataset: str, version: str
) -> ComponentCitation:
    """Keep the exact version permanently and read its citation facts."""
    component = await create_component(
        transport,
        {
            "kind": "source",
            "source": {"dataset": dataset, "version": version},
            "published": True,
            "cite": True,
        },
    )
    links = require_members(
        component.get("links"), "ComponentCitation links", (("version", "string"),)
    )
    url = transport.origin_url(links["version"])
    facts = require_members(
        response_json(await transport.request("GET", url)),
        "VersionFacts",
        (("id", "string"),),
    )
    cited_source = require_members(
        component.get("source"), "ComponentCitation source", (("version", "string"),)
    )
    if facts["id"] != cited_source["version"]:
        raise client_error(
            CONTRACT_VIOLATION, "The citation link named another version"
        )
    name = facts.get("title") or facts.get("label") or dataset
    sources = "; ".join(
        source["source"]
        for source in facts.get("citation", [])
        if isinstance(source, Mapping) and isinstance(source.get("source"), str)
    )
    return ComponentCitation(
        f"{name} ({facts['id']}). Development Finance Observatory. {sources + '. ' if sources else ''}{url}",
        url,
    )
