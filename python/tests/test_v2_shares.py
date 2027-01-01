"""What a share leaves behind on a server that keeps its pages, answers a repeated
`Idempotency-Key` with the component it made, and drops or refuses a request on cue."""

import asyncio
import dataclasses
import json
import pickle
import re
from collections.abc import Callable
from contextvars import ContextVar
from datetime import date
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    DfoError,
    DfoTimeoutError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    QuotaExceededError,
    VersionUnavailableError,
)
from dfo._core.types import Spec
from dfo._datasets.dataset import build_dataset
from dfo._datasets.publication import Card, Share
from tests._datasets import card as stored_card
from tests._datasets import dataset, other_member, recorded_member, saved_v1
from tests._v2_bodies import (
    NEVER_RETRIED,
    component_reply,
    etag,
    problem,
    problem_etag,
    version_facts,
)
from tests.test_v2_publication import LATEST, OLD, client

pytestmark = pytest.mark.anyio

SITE = "https://developmentfinance.org"
SINCE = "2026-03-01T00:00:00Z"


REFUSALS = {
    "busy": (503, "service_unavailable"),
    "spent": (429, "allowance_exhausted"),
    "inactive": (410, "subject_inactive"),
    "forbidden": (403, "forbidden"),
    "bad_key": (401, "invalid_api_key"),
    "missing": (404, "not_found"),
    "broken": (500, "internal_error"),
    "limited": (429, "rate_limited"),
}
STORED = {
    "full": (503, "capacity_exhausted"),
    "undrawn": (410, "version_withdrawn"),
}
UNSENT = {"unsent": httpx2.ConnectError, "untunnelled": httpx2.ProxyError}

UNREADABLE = pytest.mark.off_contract(
    "a write answered with a body the client cannot read",
    paths=("POST /v2/components", "PATCH /v2/components/*"),
)
UNKNOWN = "under an id the client does not know"
CHANGED = "DFO may have changed the page"
FIXED = "DFO fixed the page"
OWNERSHIP = "that takes the account's key. One made without either has no owner and cannot be withdrawn."


# What the server keeps of a page and no read shows.
_UNSHOWN = {"fixed"}


class PageServer:
    """The `/v2` component routes over components held in memory, and the facts of
    the dataset versions in `versions`, by path, or the redirect or problem there.

    `faults` maps a request's `METHOD kind` (`POST page`, `POST card`,
    `GET page`, `GET expand`, `GET card`, `PATCH page`, `FIX page`, `DELETE page`,
    `DELETE card`) to what happens to the next ones: `lost` does the work and
    drops the reply, `garbled` and `shapeless` do it and answer what the client
    cannot read, a refusal in `STORED` does it and then refuses, one in `UNSENT`
    finds no connection, and a refusal in `REFUSALS`, or a code in `NEVER_RETRIED`,
    does no work. A page create that saves a card in `foreign`, another owner's, puts
    a copy of it at `copy_revision` on the page, of `copy_dataset` when set, and the
    same copy at every place with `one_copy`. A plain read of a
    component in `undrawable` answers a problem whose `current` a withdrawal takes,
    and an expanded page shows one in `oversized` as its id alone.
    Each request takes `delay` seconds. With `coded`, each page states a `share_code`,
    whose component route redirects to the page.
    """

    def __init__(self) -> None:
        self.bodies: dict[str, dict[str, Any]] = {}
        self.withdrawn: set[str] = set()
        self.foreign: set[str] = set()
        self.copy_revision = 1
        self.copy_dataset: str | None = None
        self.one_copy = False
        self.coded = False
        self.undrawable: set[str] = set()
        self.oversized: set[str] = set()
        self.versions: dict[str, httpx2.Response] = {}
        self.created: dict[str, tuple[dict[str, Any], str]] = {}
        self.keys: list[tuple[str, str]] = []
        self.faults: dict[str, list[str]] = {}
        self.calls: list[str] = []
        self.starts: list[float] = []
        self.now = 0.0
        self.delay = 0.0

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds

    def client(self, **options: Any) -> AsyncClient:
        return client(
            self.reply,
            **{
                "max_retries": 2,
                "clock": self.clock,
                "sleep": self.sleep,
                **options,
            },
        )

    @property
    def pages(self) -> list[str]:
        return [
            key
            for key, body in self.bodies.items()
            if body["kind"] == "page" and key not in self.withdrawn
        ]

    @property
    def live_cards(self) -> list[str]:
        """The published cards that follow new data."""
        return [
            key
            for key, body in self.bodies.items()
            if "version" not in body.get("source", {"version": None})
            and key not in self.withdrawn
        ]

    @property
    def writes(self) -> list[str]:
        return [call for call in self.calls if not call.startswith("GET")]

    def reply(self, request: httpx2.Request) -> httpx2.Response:
        self.starts.append(self.now)
        self.now += self.delay
        if request.url.path.startswith("/v2/datasets/"):
            self.calls.append(f"{request.method} version")
            return self.versions[request.url.path]
        name = request.url.path.removeprefix("/v2/components").lstrip("/")
        name, _, action = name.partition("/")
        if request.method == "GET" and name.startswith("Page"):
            page = f"/v2/components/comp_{name.removeprefix('Page'):0>26}"
            query = f"?{request.url.query.decode()}" if request.url.query else ""
            return httpx2.Response(308, headers={"Location": page + query})
        method = "FIX" if action == "fix" else request.method
        sent = json.loads(request.read() or b"null")
        kind = (sent if method == "POST" else self.bodies[name])["kind"]
        call = f"{method} {'page' if kind == 'page' else 'card'}"
        if method == "POST":
            self.keys.append((call, request.headers.get("idempotency-key", "")))
        if request.url.params.get("expand"):
            call = "GET expand"
        self.calls.append(call)
        fault = self.faults[call].pop(0) if self.faults.get(call) else None
        if fault in REFUSALS or fault in NEVER_RETRIED:
            return problem(REFUSALS[fault][1] if fault in REFUSALS else fault)
        if fault in UNSENT:
            raise UNSENT[fault]("the connection was refused", request=request)
        answer = self._answer(request, method, name, sent)
        if fault in STORED:
            current = {"current": etag("withdraw-it")} if fault == "undrawn" else {}
            return problem(STORED[fault][1], **current)
        if fault == "lost":
            raise httpx2.ReadError("the connection closed", request=request)
        if fault in {"garbled", "shapeless"}:
            # The write's own status, with a body the client cannot read.
            text = "<p>" if fault == "garbled" else "{}"
            return httpx2.Response(answer.status_code, text=text)
        return answer

    def _create(self, key: str, sent: dict[str, Any]) -> httpx2.Response:
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key):
            return problem("request_invalid")
        body, held = self.created.get(key, (None, ""))
        if body is not None and held not in self.withdrawn:
            if body != sent:
                return problem("idempotency_key_reused")
            replay = component_reply(self._stored(held))
            replay.headers["location"] = f"/v2/components/{held}"
            return replay
        items = sent.get("items", [])
        placed = [self._placed(item) for item in items]
        if self.one_copy:
            placed = [placed[0]] * len(placed)
        name = f"comp_{len(self.bodies) + 1:026d}"
        self.created[key] = (sent, name)
        self.bodies[name] = {
            **sent,
            "id": name,
            "revision": 1,
            "created_at": SINCE,
            "fixed": any(isinstance(item, dict) for item in items),
        }
        if "items" in sent:
            self.bodies[name]["items"] = placed
        return component_reply(self._stored(name), 201)

    def _placed(self, item: str | dict[str, Any]) -> str:
        """The id a new page holds for `item`."""
        if isinstance(item, str):
            return item
        card = item["from"]
        if card not in self.foreign:
            return card
        name = f"comp_{len(self.bodies) + 1:026d}"
        original = self.bodies[card]
        self.bodies[name] = {
            **original,
            "id": name,
            "revision": self.copy_revision,
            "source": {**original["source"], "version": LATEST},
        }
        if self.copy_dataset is not None:
            self.bodies[name]["source"]["dataset"] = self.copy_dataset
        return name

    def _answer(
        self, request: httpx2.Request, method: str, name: str, sent: dict[str, Any]
    ) -> httpx2.Response:
        if method == "POST":
            return self._create(request.headers.get("idempotency-key", ""), sent)
        if name in self.withdrawn:
            return problem("component_withdrawn")
        tag = etag(name, self.bodies[name]["revision"])
        if name in self.undrawable:
            tag = problem_etag("withdraw", name)
        if request.method == "GET":
            if name in self.undrawable:
                return problem("version_withdrawn", current=tag, headers={"ETag": tag})
            shown = self._plain(name)
            if request.url.params.get("expand"):
                shown["items"] = [
                    self._drawn(item, fixed=self.bodies[name]["fixed"])
                    for item in shown["items"]
                ]
            return component_reply(shown, tag=tag)
        if request.headers["if-match"] != tag:
            return problem("edit_conflict", current=tag, headers={"ETag": tag})
        return self._change(method, name, sent)

    def _change(self, method: str, name: str, sent: dict[str, Any]) -> httpx2.Response:
        if method == "DELETE":
            self.withdrawn.add(name)
            return component_reply({**self._stored(name), "withdrawn": True})
        body = self.bodies[name]
        body["revision"] += 1
        body["fixed"] = body["fixed"] or method == "FIX"
        body["items"] = sent.get("items", body["items"])
        return component_reply(self._stored(name))

    def _stored(self, name: str) -> dict[str, Any]:
        """The component as a write answers it, without the members a read adds."""
        shown = self._plain(name)
        shown.pop("links", None)
        return shown

    def _plain(self, name: str) -> dict[str, Any]:
        body = self.bodies[name]
        shown = {key: value for key, value in body.items() if key not in _UNSHOWN}
        if isinstance(source := shown.get("source"), dict):
            # A response names the dataset as a reference, a request by its id.
            ref = {"id": source["dataset"], "href": f"/v2/datasets/{source['dataset']}"}
            shown["source"] = {**source, "dataset": ref}
        if body["kind"] == "page":
            shown["live"] = bool(body["items"]) and not body["fixed"]
            if self.coded:
                shown["share_code"] = f"Page{name[-4:]}"
        else:
            shown["drawn_on"] = {"version": LATEST}
            source = body["source"]
            version = source.get("version", LATEST)
            shown["links"] = {
                "version": f"/v2/datasets/{source['dataset']}/versions/{version}"
            }
        return shown

    def _drawn(self, name: str, *, fixed: bool) -> object:
        """A card as an expanded page shows it: an unpublished one is its id alone."""
        if name in self.oversized | self.withdrawn:
            return name
        if self.bodies[name].get("published") is False:
            return name
        drawn = {"version": LATEST} if fixed else {"version": LATEST, "since": SINCE}
        return {**self._plain(name), "drawn_on": drawn}


async def test_a_lost_reply_leaves_one_page_and_a_second_share_makes_another() -> None:
    server = PageServer()
    server.faults["POST page"] = ["lost", "busy"]
    async with server.client() as api:
        card = await api.cards.line(dataset())
        first = await api.share(card, latest=True)
        assert server.pages == [first.id]
        second = await api.share(card, latest=True)
    assert server.pages == [first.id, second.id]


async def test_a_page_with_a_code_is_addressed_and_taken_by_it() -> None:
    server = PageServer()
    server.coded = True
    async with server.client() as api:
        card = await api.cards.line(dataset())
        live = await api.share(card, latest=True)
        page = f"{SITE}/s/Page{live.id[-4:]}"
        assert live.id == server.pages[0]
        assert (live.url, live.embed_url) == (page, page.replace("/s/", "/embed/"))
        assert live.data_urls == (f"{page}/data.csv?slot=1",)
        replaced = await api.share(card, latest=True, replace=page)
        assert (replaced.id, replaced.url, replaced.revision) == (live.id, page, 2)
        fixed = await api.snapshot(page)
        assert (fixed.id, fixed.url) == (live.id, page)
        assert fixed.data_urls[0].startswith(f"{page}/data.csv?page_revision=3&")
        await api.unshare(page)
    assert live.id in server.withdrawn


async def test_each_component_keeps_its_own_key_across_retries() -> None:
    server = PageServer()
    async with server.client() as api:
        line = await api.cards.line(dataset())
        bar = await api.cards.bar(dataset())
        server.keys.clear()
        server.faults["POST card"] = ["lost", "busy"]
        server.faults["POST page"] = ["busy", "lost"]
        await api.share([line, bar, bar], latest=True)
    assert [call for call, _ in server.keys] == ["POST card"] * 5 + ["POST page"] * 3
    first, *others = [key for _, key in server.keys]
    assert others[:2] == [first] * 2
    assert others[4:] == [others[4]] * 3
    assert len(set(others)) == 4


@pytest.mark.parametrize("change", ["replaced", "fixed"])
async def test_a_share_of_the_cards_of_a_page_since_changed_makes_a_new_page(
    change: str,
) -> None:
    server = PageServer()
    async with server.client() as api:
        card = await api.cards.line(dataset())
        other = await api.cards.bar(dataset())
        first = await api.share(card, latest=True)
        if change == "replaced":
            await api.share(other, latest=True, replace=first)
        else:
            await api.snapshot(first)
        second = await api.share(card, latest=True)
    assert server.pages == [first.id, second.id] and second.revision == 1


@pytest.mark.parametrize(
    ("headers", "refusal"),
    [({}, (400, "request_invalid")), (None, (422, "idempotency_key_reused"))],
    ids=["missing", "reused"],
)
async def test_the_page_server_refuses_a_missing_or_reused_key(
    headers: dict[str, str] | None, refusal: tuple[int, str]
) -> None:
    server = PageServer()
    async with server.client() as api:
        await api.cards.line(dataset())
    ((_, key),) = server.keys
    answer = server.reply(
        httpx2.Request(
            "POST",
            "https://developmentfinance.org/v2/components",
            headers={"Idempotency-Key": key} if headers is None else headers,
            json={"kind": "page", "items": []},
        )
    )
    assert (answer.status_code, answer.json()["code"]) == refusal
    assert server.pages == []


@pytest.mark.parametrize("made", ["share", "snapshot"])
@pytest.mark.parametrize("given", ["value", "url"])
async def test_replacing_a_snapshot_is_refused_before_any_write(
    made: str, given: str
) -> None:
    server = PageServer()
    async with server.client() as api:
        card = await api.cards.line(dataset())
        saved = await api.share(card, latest=made == "snapshot")
        if made == "snapshot":
            saved = await api.snapshot(saved)
        server.calls.clear()
        with pytest.raises(InvalidRequestError) as refused:
            await api.share(
                card, latest=True, replace=saved if given == "value" else saved.url
            )
    assert refused.value.code == "share_not_replaceable"
    assert server.writes == []


@pytest.mark.parametrize("given", ["value", "url", "id"])
async def test_a_live_page_that_draws_nothing_is_replaced(given: str) -> None:
    server = PageServer()
    async with server.client() as api:
        card = await api.cards.line(dataset())
        live = await api.share(card, latest=True)
        (drawn,) = server.bodies[live.id]["items"]
        server.bodies[drawn]["published"] = False
        target = {"value": live, "url": live.url, "id": live.id}[given]
        changed = await api.share(card, latest=True, replace=target)
    assert (changed.id, changed.revision) == (live.id, 2)


@pytest.mark.off_contract(
    "a page read without live, which the client refuses",
    paths=("GET /v2/components/*",),
)
async def test_a_page_reply_without_live_is_refused_before_the_edit() -> None:
    server = PageServer()
    plain = server._plain
    async with server.client() as api:
        card = await api.cards.line(dataset())
        page = await api.share(card, latest=True)
        server._plain = lambda name: {  # type: ignore[method-assign]
            key: value for key, value in plain(name).items() if key != "live"
        }
        server.calls.clear()
        with pytest.raises(DfoError) as refused:
            await api.share(card, latest=True, replace=page.url)
    assert refused.value.code == "contract_violation" and server.writes == []


async def test_a_live_page_is_replaced_by_its_url() -> None:
    server = PageServer()
    async with server.client() as api:
        live = await api.share(await api.cards.line(dataset()), latest=True)
        other = await api.cards.bar(dataset())
        changed = await api.share(other, latest=True, replace=live.url)
    assert (changed.id, changed.revision) == (live.id, 2)
    assert changed.data_urls == live.data_urls


async def test_a_page_fixed_after_the_check_keeps_its_cards() -> None:
    server = PageServer()
    async with server.client() as api:
        card = await api.cards.line(dataset())
        live = await api.share(card, latest=True)
        reply = server._answer

        def fixed_first(
            request: httpx2.Request, method: str, name: str, sent: Any
        ) -> Any:
            if method == "PATCH":
                server.bodies[name].update(revision=2, fixed=True)
            return reply(request, method, name, sent)

        server._answer = fixed_first  # type: ignore[method-assign]
        with pytest.raises(InvalidRequestError) as refused:
            await api.share(card, latest=True, replace=live.url)
    assert refused.value.code == "edit_conflict"


async def test_an_unpublished_card_is_refused_before_the_page_is_made() -> None:
    server = PageServer()
    async with server.client() as api:
        public = await api.cards.line(dataset())
        kept = await api.keep(dataset())
        server.calls.clear()
        with pytest.raises(InvalidRequestError) as refused:
            await api.share([public, kept], latest=False)
        assert refused.value.code == "invalid_argument" and kept.id in str(
            refused.value
        )
        assert server.writes == []
        live = await api.share(kept, latest=True)
    assert server.pages == [live.id]


async def test_a_snapshot_links_a_card_too_large_to_expand() -> None:
    server = PageServer()
    async with server.client() as api:
        cards = [await api.cards.line(dataset()), await api.cards.bar(dataset())]
        whole = await api.share(cards, latest=False)
        server.oversized.add(cards[0].id)
        saved = await api.share(cards, latest=False)
    assert [url.replace(saved.id, whole.id) for url in saved.data_urls] == list(
        whole.data_urls
    )


async def test_a_title_past_the_limit_is_refused_before_any_write() -> None:
    server = PageServer()
    async with server.client() as api:
        longest = await api.cards.line(
            dataset(), title="\N{EARTH GLOBE AMERICAS}" * 120
        )
        mapped = await api.cards.line(dataset(), title="Aid")
        server.bodies[mapped.id]["title"] = (
            "a" * 121
        )  # as a card moved from v1 can have
        server.calls.clear()
        with pytest.raises(InvalidRequestError) as long:
            await api.cards.line(dataset(), title="a" * 121)
        assert (long.value.code, server.calls) == ("invalid_argument", [])
        with pytest.raises(InvalidRequestError) as copied:
            await api.share([longest, mapped], latest=True)
        assert copied.value.code == "invalid_argument"
        assert mapped.id in str(copied.value) and server.writes == []
        saved = await api.share([longest, mapped], latest=False)
        live = await api.share(longest, latest=True)
    assert server.pages == [saved.id, live.id]


async def test_an_error_after_the_page_is_made_names_the_page() -> None:
    server = PageServer()
    server.faults["GET expand"] = ["busy"] * 3
    async with server.client() as api:
        card = await api.cards.line(dataset())
        with pytest.raises(DfoError) as failed:
            await api.share(card, latest=False)
    (page,) = server.pages
    assert failed.value.code == "service_unavailable"
    assert f"{SITE}/s/{page}" in str(failed.value)


async def test_a_create_whose_replies_are_all_lost_says_a_page_may_exist() -> None:
    server = PageServer()
    server.faults["POST page"] = ["lost"] * 3
    async with server.client() as api:
        card = await api.cards.line(dataset())
        with pytest.raises(DfoError, match="may have published the page"):
            await api.share(card, latest=True)
        (lost,) = server.pages
        again = await api.share(card, latest=True)
    assert server.pages == [lost, again.id]


@pytest.mark.parametrize("kind", ["card", "page"])
async def test_a_create_by_a_moved_guest_says_where_to_look(kind: str) -> None:
    server = PageServer()
    async with server.client() as api:
        card = await api.cards.line(dataset())
        server.calls.clear()
        server.faults[f"POST {kind}"] = ["lost", "inactive"]
        with pytest.raises(DfoError) as refused:
            await (
                api.cards.line(dataset())
                if kind == "card"
                else api.share(card, latest=True)
            )
    assert refused.value.code == "subject_inactive"
    assert isinstance(refused.value, PermissionDeniedError)
    assert f"{SITE}/v2/components?owner=me" in str(refused.value)
    assert server.writes.count(f"POST {kind}") == 2


@pytest.mark.parametrize("lost", [False, True])
async def test_a_repeated_unshare_succeeds(lost: bool) -> None:
    server = PageServer()
    server.faults["DELETE page"] = ["lost"] if lost else []
    async with server.client() as api:
        live = await api.share(await api.cards.line(dataset()), latest=True)
        await api.unshare(live)
        await api.unshare(live.url)
    assert server.pages == []


@pytest.mark.parametrize("held", ["first", "last", "snapshot", "pickled"])
async def test_unshare_withdraws_the_live_copies_made_for_the_page(held: str) -> None:
    server = PageServer()
    async with server.client() as api:
        line = await api.cards.line(dataset())
        bar = await api.cards.bar(dataset())
        other = await api.share(line, latest=True)
        kept = server.live_cards
        share = await api.share([line, bar], latest=True)
        last = await api.share(bar, latest=True, replace=share)
        assert len(server.live_cards) == 4
        fixed = await api.snapshot(last)
        server.faults["DELETE card"] = ["busy"] * 3
        target = {
            "first": share,
            "last": last,
            "snapshot": fixed,
            "pickled": pickle.loads(pickle.dumps(last)),
        }[held]
        with pytest.raises(DfoError, match="unshare again") as failed:
            await api.unshare(target)
        (left,) = set(server.live_cards) - set(kept)
        assert left in str(failed.value)
        assert not any(gone in str(failed.value) for gone in server.withdrawn)
        server.calls.clear()
        await api.unshare(target)
        assert server.writes == ["DELETE card"]
        server.calls.clear()
        await api.unshare(target)
        assert server.calls == ["GET page"]
    assert server.pages == [other.id] and server.live_cards == kept
    assert server.withdrawn.isdisjoint({line.id, bar.id})


async def test_unshare_withdraws_a_copy_dfo_cannot_draw() -> None:
    server = PageServer()
    async with server.client() as api:
        line = await api.cards.line(dataset())
        share = await api.share([line, await api.cards.bar(dataset())], latest=True)
        server.undrawable.add(server.live_cards[0])
        await api.unshare(share)
    assert server.pages == [] and server.live_cards == []


@pytest.mark.parametrize("fault", ["inactive", "forbidden", "bad_key", "missing"])
async def test_unshare_asks_for_no_repeat_that_cannot_succeed(fault: str) -> None:
    server = PageServer()
    async with server.client() as api:
        line = await api.cards.line(dataset())
        share = await api.share([line, line, line], latest=True)
        first, second, third = server.live_cards
        # Three tries of the first copy, then one each of the others.
        server.faults["DELETE card"] = ["busy"] * 3 + [fault]
        with pytest.raises(DfoError) as failed:
            await api.unshare(share)
    message = str(failed.value)
    assert failed.value.code == REFUSALS[fault][1]
    assert server.live_cards == [first, second]
    assert first in message and second in message and third not in message
    assert "unshare again" not in message and "on a client" in message


async def test_unshare_returns_when_a_concurrent_call_withdrew_the_rest() -> None:
    server = PageServer()
    async with server.client() as api:
        share = await api.share(await api.cards.line(dataset()), latest=True)
        server.faults["DELETE card"] = ["forbidden"]

        async def reply(request: httpx2.Request) -> httpx2.Response:
            answer = server.reply(request)
            if answer.status_code == 403:
                await api.unshare(share)
            return answer

        async with server.client(http_transport=httpx2.MockTransport(reply)) as late:
            await late.unshare(share)
    assert server.live_cards == [] and server.calls.count("DELETE card") == 2


@pytest.mark.parametrize(
    ("call", "request_name", "faults", "made", "warned"),
    [
        ("share", "POST card", ["lost"] * 3, 0, True),
        ("share", "POST card", ["none", "lost", "spent"], 1, True),
        ("replace", "POST card", ["none", "lost", "spent"], 1, True),
        ("share", "POST card", ["lost", "forbidden"], 0, True),
        ("share", "POST card", ["broken"] * 3, 0, True),
        pytest.param("share", "POST card", ["garbled"], 0, True, marks=UNREADABLE),
        pytest.param("share", "POST card", ["shapeless"], 0, True, marks=UNREADABLE),
        ("share", "POST page", ["lost", "spent"], 3, True),
        ("share", "POST card", ["lost", "none", "spent"], 1, False),
        ("share", "POST card", ["spent"], 0, False),
        ("share", "POST card", ["lost", "inactive"], 0, True),
        ("share", "POST card", ["full"] * 3, 0, True),
        ("share", "POST card", ["undrawn"], 0, True),
        ("share", "POST card", ["limited"] * 3, 0, False),
        ("share", "POST card", ["unsent", "untunnelled", "unsent"], 0, False),
    ],
)
async def test_a_create_that_may_have_landed_is_told_of(
    call: str, request_name: str, faults: list[str], made: int, warned: bool
) -> None:
    server = PageServer()
    async with server.client() as api:
        line = await api.cards.line(dataset())
        live = await api.share(line, latest=True)
        before = server.live_cards
        server.faults[request_name] = [*faults]
        replace = live if call == "replace" else None
        with pytest.raises(DfoError) as failed:
            await api.share([line] * 3, latest=True, replace=replace)
    message = str(failed.value)
    copies = [card for card in server.live_cards if card not in before]
    assert all(card in message for card in copies[:made])
    assert not any(card in message for card in copies[made:])
    assert (UNKNOWN in message) is warned
    assert message.count(OWNERSHIP) == (1 if warned or made else 0)


async def test_a_create_the_deadline_stopped_is_not_called_lost() -> None:
    server = PageServer()
    async with server.client(timeout=10.0) as api:
        line = await api.cards.line(dataset())
        server.calls.clear()
        server.delay = 11.0
        with pytest.raises(DfoTimeoutError) as late:
            await api.share(line, latest=True)
    assert "POST card" not in server.calls
    assert UNKNOWN not in str(late.value)


async def test_a_reused_exception_keeps_no_earlier_mark() -> None:
    server = PageServer()
    spent = InvalidRequestError("no token")
    after = ""

    async def provider() -> dict[str, str]:
        if server.calls and server.calls[-1] == after:
            raise spent
        return {}

    async def share() -> str:
        server.calls.clear()
        with pytest.raises(InvalidRequestError) as failed:
            await api.share(line, latest=True)
        return str(failed.value)

    async with server.client(header_provider=provider) as api:
        line = await api.cards.line(dataset())
        server.faults["POST card"] = ["lost"]
        after = "POST card"
        assert UNKNOWN in await share()
        after = "GET card"
        assert UNKNOWN not in await share()
    assert server.calls == ["GET card"]


async def test_each_concurrent_share_tells_of_its_own_create() -> None:
    server = PageServer()
    caller: ContextVar[str] = ContextVar("caller", default="")
    refused = asyncio.Event()
    tries = {"guest": 0, "": 0}

    async def credential() -> dict[str, str]:
        name = caller.get()
        return {"Authorization": f"Bearer {name}"} if name else {}

    async def reply(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST" or not armed:
            return server.reply(request)
        name = request.headers.get("authorization", "").removeprefix("Bearer ")
        tries[name] += 1
        if name and tries[name] == 1:
            # The guest's create is lost while the anonymous one is refused.
            await refused.wait()
            raise httpx2.ReadError("the connection closed", request=request)
        refused.set()
        return problem(REFUSALS["spent" if name else "forbidden"][1])

    async def share(name: str) -> str:
        caller.set(name)
        with pytest.raises(DfoError) as failed:
            await api.share(line, latest=True)
        return str(failed.value)

    armed = False
    async with server.client(
        http_transport=httpx2.MockTransport(reply),
        api_key=False,
        header_provider=credential,
    ) as api:
        line = await api.cards.line(dataset())
        armed = True
        guest, nobody = await asyncio.gather(share("guest"), share(""))
    assert tries == {"guest": 2, "": 1}
    assert UNKNOWN in guest and OWNERSHIP in guest
    assert UNKNOWN not in nobody


@pytest.mark.parametrize("sent", [True, False])
async def test_a_cancelled_share_names_its_copies_in_a_note(sent: bool) -> None:
    server = PageServer()
    reached = asyncio.Event()

    async def stop(_: float = 0) -> None:
        reached.set()
        await asyncio.Event().wait()

    async def reply(request: httpx2.Request) -> httpx2.Response:
        answer = server.reply(request)
        if sent and server.calls.count("POST card") == 3:
            await stop()
        return answer

    transport = httpx2.MockTransport(reply)
    async with server.client(http_transport=transport, sleep=stop) as api:
        line = await api.cards.line(dataset())
        # A create DFO refused is cancelled in the wait before its retry.
        server.faults["POST card"] = ["none", "none" if sent else "limited"]
        task = asyncio.create_task(api.share([line] * 2, latest=True))
        await reached.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as stopped:
            await task
    assert task.cancelled()
    known, *lost = server.live_cards
    (note,) = stopped.value.__notes__
    assert known in note and not any(card in note for card in lost)
    assert (UNKNOWN in note) is sent and len(lost) == sent
    assert note.count(OWNERSHIP) == 1


@pytest.mark.parametrize(
    ("call", "faults", "left"),
    [
        ("share", {"POST card": ["none", "none", "spent"]}, 2),
        ("share", {"POST page": ["lost"] * 3}, 3),
        ("replace", {"PATCH page": ["lost"] * 3}, 3),
        pytest.param("replace", {"PATCH page": ["shapeless"]}, 3, marks=UNREADABLE),
        ("replace", {"PATCH page": ["forbidden"]}, 3),
        ("snapshot", {"FIX page": ["lost"] * 3}, 1),
        ("snapshot", {"GET expand": ["busy"] * 3}, 1),
        ("unshare", {"DELETE card": ["busy"] * 3}, 1),
    ],
)
async def test_a_failed_call_names_the_copies_it_left(
    call: str, faults: dict[str, list[str]], left: int
) -> None:
    server = PageServer()
    async with server.client() as api:
        line = await api.cards.line(dataset())
        live = await api.share(line, latest=True)
        before = [] if call in {"snapshot", "unshare"} else server.live_cards
        server.calls.clear()
        server.faults.update({key: [*row] for key, row in faults.items()})
        with pytest.raises(DfoError) as failed:
            if call == "snapshot":
                await api.snapshot(live)
            elif call == "unshare":
                await api.unshare(live)
            else:
                replace = live.url if call == "replace" else None
                await api.share([line] * 3, latest=True, replace=replace)
    message = str(failed.value)
    copies = [card for card in server.live_cards if card not in before]
    assert len(copies) == left and all(card in message for card in copies)
    assert not any(card in message for card in before)
    assert message.count(OWNERSHIP) == 1
    assert ("unshare again" in message) is (call == "unshare")
    write = faults.get("PATCH page") or faults.get("FIX page") or ["forbidden"]
    changed = write != ["forbidden"]
    assert (f"{CHANGED} {live.id} at {live.url}" in message) is changed
    fixed = call == "snapshot" and "GET expand" in faults
    assert (f"{FIXED} {live.id} at {live.url} as a snapshot" in message) is fixed
    deleted = any(write.startswith("DELETE") for write in server.writes)
    assert deleted is (call == "unshare")


@pytest.mark.parametrize("code", NEVER_RETRIED)
@pytest.mark.parametrize(
    ("call", "refused"),
    [
        ("share", "POST card"),
        ("share", "POST page"),
        ("replace", "PATCH page"),
        ("snapshot", "FIX page"),
        ("snapshot", "GET expand"),
    ],
)
async def test_a_share_step_whose_code_forbids_a_retry_is_sent_once(
    call: str, refused: str, code: str
) -> None:
    server = PageServer()
    async with server.client() as api:
        line = await api.cards.line(dataset())
        live = await api.share(line, latest=True)
        server.calls.clear()
        server.faults[refused] = [code] * 3
        with pytest.raises(DfoError) as failed:
            if call == "snapshot":
                await api.snapshot(live)
            else:
                replace = live.url if call == "replace" else None
                await api.share(line, latest=True, replace=replace)
    assert (failed.value.code, failed.value.retryable) == (code, False)
    assert server.calls.count(refused) == 1


async def test_a_share_that_fails_after_its_page_names_the_page() -> None:
    server = PageServer()
    async with server.client() as api:
        card = await api.cards.line(dataset())
        server.faults["GET expand"] = ["busy"] * 3
        with pytest.raises(DfoError) as failed:
            await api.share(card, latest=False)
    (page,) = server.pages
    message = str(failed.value)
    assert page in message and ".unshare(" in message
    assert message.count(OWNERSHIP) == 1


async def _theirs(server: PageServer, api: AsyncClient) -> Card:
    """A card another owner holds, at its second revision."""
    card = await api.cards.line(dataset())
    server.foreign.add(card.id)
    server.bodies[card.id]["revision"] = 2
    return dataclasses.replace(card, revision=2)


async def test_a_snapshot_of_anothers_card_saves_a_copy_that_unshare_withdraws() -> (
    None
):
    server = PageServer()
    async with server.client() as api:
        theirs = await _theirs(server, api)
        mine = await api.cards.bar(dataset())
        saved = await api.share([theirs, mine, theirs], latest=False)
        (page,) = server.pages
        first, kept, second = server.bodies[page]["items"]
        assert kept == mine.id and len({first, second, theirs.id}) == 3
        links = [parse_qs(urlsplit(url).query) for url in saved.data_urls]
        assert [(link["component_id"], link["revision"]) for link in links] == [
            ([first], ["1"]),
            ([mine.id], ["1"]),
            ([second], ["1"]),
        ]
        await api.unshare(saved)
    assert server.withdrawn == {page, first, second}


@pytest.mark.parametrize("failing", ["read", "check"])
async def test_a_failed_snapshot_names_the_copy_it_left(failing: str) -> None:
    server = PageServer()
    async with server.client() as api:
        theirs = await _theirs(server, api)
        if failing == "read":
            server.faults["GET expand"] = ["busy"] * 3
        else:
            server.copy_revision = 2
        with pytest.raises(DfoError) as failed:
            await api.share(theirs, latest=False)
    (page,) = server.pages
    (copy,) = server.bodies[page]["items"]
    message = str(failed.value)
    assert f"may still be published: {copy}." in message
    assert theirs.id not in message


@pytest.mark.parametrize("wrong", ["another dataset", "one copy at two places"])
async def test_a_snapshot_refuses_a_copy_that_is_not_the_card(wrong: str) -> None:
    server = PageServer()
    async with server.client() as api:
        theirs = await _theirs(server, api)
        if wrong == "another dataset":
            server.copy_dataset = "spec_" + "9" * 32
        else:
            server.one_copy = True
        with pytest.raises(ContractError) as failed:
            await api.share([theirs, theirs], latest=False)
    assert failed.value.code == "contract_violation"


async def test_a_lost_snapshot_says_copies_may_be_published() -> None:
    server = PageServer()
    async with server.client() as api:
        theirs = await _theirs(server, api)
        server.faults["POST page"] = ["lost"] * 3
        with pytest.raises(DfoError, match="copies of cards you do not own"):
            await api.share(theirs, latest=False)


async def test_the_copies_stay_out_of_a_shares_fields() -> None:
    server = PageServer()
    async with server.client() as api:
        share = await api.share(await api.cards.line(dataset()), latest=True)
    (made,) = server.live_cards
    names = ["id", "url", "embed_url", "data_urls", "revision", "latest"]
    assert [one.name for one in dataclasses.fields(share)] == names
    assert list(dataclasses.asdict(share)) == names
    assert made not in repr(share)
    assert share == Share(**dataclasses.asdict(share))


def test_a_share_pickled_without_copies_loads() -> None:
    values = ["7NHGA70g", "u", "e", ("d",), 1, True]
    share = Share.__new__(Share)
    share.__setstate__(values)
    assert share == Share(*values)
    assert pickle.loads(pickle.dumps(share)) == share


async def test_unshare_by_url_withdraws_the_page_alone() -> None:
    server = PageServer()
    async with server.client() as api:
        share = await api.share(await api.cards.line(dataset()), latest=True)
        await api.unshare(share.url)
    assert server.pages == [] and server.writes.count("DELETE card") == 0


def facts(dataset_id: str, version: str, *more: str) -> httpx2.Response:
    files = {
        name: {"href": name, "state": "pending"} for name in ("csv", "parquet", *more)
    }
    return httpx2.Response(200, json=version_facts(dataset_id, version, files=files))


_FRAME_LISTED = pytest.mark.off_contract(
    "the pinned contract lists no `frame` file", paths=("GET /v2/datasets/*",)
)


@pytest.mark.parametrize(
    ("file_format", "layout", "listed", "linked"),
    [
        ("parquet", "frame", (), "parquet"),
        ("csv", "frame", (), "csv"),
        pytest.param("parquet", "frame", ("frame",), "frame", marks=_FRAME_LISTED),
        pytest.param("parquet", None, ("frame",), "parquet", marks=_FRAME_LISTED),
        pytest.param("csv", "frame", ("frame",), "csv", marks=_FRAME_LISTED),
    ],
)
@pytest.mark.parametrize("moved", [False, True])
async def test_file_url_links_the_version_and_writes_nothing(
    file_format: str,
    layout: str | None,
    listed: tuple[str, ...],
    linked: str,
    moved: bool,
) -> None:
    (member,) = dataset().members
    rendering = dataclasses.replace(member.rendering, format=file_format, layout=layout)
    member = dataclasses.replace(member, rendering=rendering)
    asked = f"/v2/datasets/{member.spec.spec_id}/versions/{member.content_version}"
    kept = f"spec_{'9' * 32}"
    path = f"/v2/datasets/{kept}/versions/{LATEST}" if moved else asked
    server = PageServer()
    server.versions[asked] = httpx2.Response(308, headers={"Location": path})
    server.versions[path] = (
        facts(kept, LATEST, *listed)
        if moved
        else facts(member.spec.spec_id, member.content_version, *listed)
    )
    async with server.client() as api:
        url = await api.file_url(member)
    assert url == f"{SITE}{path}/data?format={linked}"
    assert server.writes == [] and server.bodies == {}


async def test_a_default_share_fetch_reads_the_exact_drawn_v2_version() -> None:
    server = PageServer()
    async with server.client(base_url=SITE) as api:
        page = await api.share(await api.cards.line(dataset()), latest=False)
        drawn = await api.shown_frame(page)
        path = f"/v2/datasets/{drawn.spec_id}/versions/{drawn.content_version}"
        server.versions[path] = problem("version_withdrawn")
        server.calls.clear()
        with pytest.raises(DfoError) as refused:
            await api.fetch(page)
        assert refused.value.code == "version_withdrawn"
        assert server.calls == ["GET expand", "GET version"]


@pytest.mark.parametrize("latest", [False, True])
async def test_a_fetch_of_a_page_whose_card_was_withdrawn_says_so(latest: bool) -> None:
    server = PageServer()
    async with server.client() as api:
        page = await api.share(await api.cards.line(dataset()), latest=latest)
        server.withdrawn.update(server.bodies[page.id]["items"])
        server.calls.clear()
        with pytest.raises(NotFoundError) as refused:
            await api.fetch(page)
    assert refused.value.code == "component_withdrawn"
    assert server.calls == ["GET expand", "GET card"]


@pytest.mark.parametrize("latest", [False, True])
async def test_a_card_too_large_for_its_page_is_read_by_itself(latest: bool) -> None:
    server = PageServer()
    async with server.client() as api:
        page = await api.share(await api.cards.line(dataset()), latest=latest)
        whole = await api.shown_frame(page)
        server.oversized.update(server.bodies[page.id]["items"])
        assert await api.shown_frame(page) == whole


async def test_file_url_links_the_file_a_refs_member_names() -> None:
    data = dataset()
    (member,), (named,) = data.members, data.ref.members
    path = f"/v2/datasets/{member.spec.spec_id}/versions/{member.content_version}"
    server = PageServer()
    server.versions[path] = facts(member.spec.spec_id, member.content_version)
    async with server.client() as api:
        assert await api.file_url(named) == await api.file_url(member)


async def test_file_url_refuses_a_format_the_version_does_not_hold() -> None:
    (member,) = dataset().members
    rendering = dataclasses.replace(member.rendering, bundle=True)
    ids = (member.spec.spec_id, member.content_version)
    server = PageServer()
    server.versions["/v2/datasets/{}/versions/{}".format(*ids)] = facts(*ids)
    async with server.client() as api:
        with pytest.raises(NotFoundError, match="csv, parquet") as refused:
            await api.file_url(dataclasses.replace(member, rendering=rendering))
    assert refused.value.code == "not_found" and server.calls == ["GET version"]


async def test_file_url_of_an_expired_version_raises_and_rebuilds_nothing() -> None:
    (member,) = dataset().members
    path = f"/v2/datasets/{member.spec.spec_id}/versions"
    rebuild = {
        "method": "POST",
        "href": path,
        "body": {"rebuild": member.content_version},
    }
    server = PageServer()
    server.versions[f"{path}/{member.content_version}"] = problem(
        "version_expired", next=[rebuild]
    )
    async with server.client() as api:
        with pytest.raises(VersionUnavailableError):
            await api.file_url(member)
    assert server.calls == ["GET version"]


async def test_a_pin_that_fails_part_way_names_the_versions_it_cited() -> None:
    member = recorded_member()
    data = build_dataset([member, other_member()])
    server = PageServer()
    ids = (member.spec.spec_id, member.content_version)
    server.versions["/v2/datasets/{}/versions/{}".format(*ids)] = facts(*ids)
    server.faults["POST card"] = ["none", "spent"]
    async with server.client() as api:
        with pytest.raises(QuotaExceededError) as spent:
            await api.pin(data)
    assert spent.value.pinned == (member.content_version,)
    assert [body["kind"] for body in server.bodies.values()] == ["citation"]


@pytest.mark.parametrize(
    ("call", "delay", "sent"),
    [
        (lambda api, card, live: api.share(card, latest=False), 6.0, 2),
        (lambda api, card, live: api.share(card, latest=True, replace=live), 6.0, 2),
        (lambda api, card, live: api.snapshot(live), 6.0, 2),
        (lambda api, card, live: api.unshare(live), 11.0, 1),
    ],
    ids=["share", "replace", "snapshot", "unshare"],
)
async def test_one_timeout_bounds_every_request_of_a_share_call(
    call: Callable[..., Any], delay: float, sent: int
) -> None:
    server = PageServer()
    async with server.client(timeout=10.0) as api:
        card = await api.cards.line(dataset())
        live = await api.share(card, latest=True)
        server.starts.clear()
        server.delay = delay
        with pytest.raises(DfoTimeoutError) as late:
            await call(api, card, live)
    assert late.value.code == "deadline_exceeded"
    assert len(server.starts) == sent


@pytest.mark.parametrize(
    ("call", "sent"),
    [
        (lambda api: api.cite(dataset()), "POST card"),
        (lambda api: api.file_url(dataset().members[0]), "GET version"),
    ],
    ids=["cite", "file_url"],
)
async def test_one_timeout_bounds_every_request_of_a_version_call(
    call: Callable[..., Any], sent: str
) -> None:
    (member,) = dataset().members
    path = f"/v2/datasets/{member.spec.spec_id}/versions/{member.content_version}"
    server = PageServer()
    server.versions[path] = httpx2.Response(308, headers={"Location": path})
    server.delay = 11.0
    async with server.client(timeout=10.0) as api:
        with pytest.raises(DfoTimeoutError) as late:
            await call(api)
    assert late.value.code == "deadline_exceeded" and server.calls == [sent]


@pytest.mark.parametrize(
    "call",
    [
        lambda api: api.cards.line(saved_v1("rank")),
        lambda api: api.keep(saved_v1("rank")),
        lambda api: api.cite(saved_v1("rank")),
        lambda api: api.pin(saved_v1("rank")),
        lambda api: api.file_url(saved_v1("rank").members[0]),
        lambda api: api.file_url(saved_v1("rank").ref.members[0]),
        lambda api: api.file_url(dataset()),
        lambda api: api.cards.line(Spec("spec_" + "a" * 32, {})),
        lambda api: api.cards.line("spec_" + "a" * 32),
        lambda api: api.cards.line(
            build_dataset([recorded_member(), other_member()]).ref
        ),
    ],
    ids=[
        "computed-line",
        "computed-keep",
        "computed-cite",
        "computed-pin",
        "computed-file-url",
        "computed-ref-file-url",
        "dataset-file-url",
        "spec-line",
        "text-line",
        "several-versions-line",
    ],
)
async def test_anything_but_one_version_is_refused_before_any_request(
    call: Callable[..., Any],
) -> None:
    server = PageServer()
    async with server.client() as api:
        with pytest.raises(InvalidRequestError) as refused:
            await call(api)
    assert refused.value.code == "invalid_argument" and server.calls == []


@pytest.mark.parametrize(
    ("cards", "options"),
    [
        ([], {"latest": True}),
        ("comp_x", {"latest": True}),
        ([stored_card(), "comp_x"], {"latest": True}),
        (stored_card(), {"latest": "yes"}),
        (stored_card(), {"latest": False, "replace": OLD}),
        (stored_card(), {"latest": True, "replace": "k3Qx8vTa"}),
    ],
    ids=[
        "no-cards",
        "card-id",
        "mixed-cards",
        "latest-not-bool",
        "replace-a-snapshot",
        "bare-id",
    ],
)
async def test_a_malformed_share_is_refused_unsent(
    cards: Any, options: dict[str, Any]
) -> None:
    server = PageServer()
    async with server.client() as api:
        with pytest.raises(InvalidRequestError) as caught:
            await api.share(cards, **options)
    assert caught.value.code == "invalid_argument" and server.calls == []


async def test_a_card_of_a_ref_draws_its_version_with_every_series() -> None:
    server = PageServer()
    ref = dataset().ref
    async with server.client() as api:
        made = await api.cards.source(ref)
    assert made.ref == ref and server.calls == ["POST card"]
    ((sent, _),) = server.created.values()
    (member,) = ref.members
    assert sent == {
        "kind": "source",
        "source": {"dataset": member.dataset, "version": member.version},
        "published": True,
    }


@pytest.mark.parametrize("fixed", [False, True])
async def test_a_dated_read_says_whether_the_page_can_draw_another_frame(
    fixed: bool,
) -> None:
    server = PageServer()
    async with server.client() as api:
        page = await api.share(await api.cards.line(dataset()), latest=not fixed)
        server.bodies[page.id]["revisions"] = [{"revision": 1, "created_at": SINCE}]
        shown = await api.shown_frame(page, as_of=date(2026, 4, 1))
        assert shown.newer_now is not fixed
        assert (await api.shown_frame(page)).newer_now is False
