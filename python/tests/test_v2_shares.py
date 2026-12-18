"""What a share leaves behind on a server that keeps its pages, answers an
identical create with the page it made, and drops or refuses a request on cue."""

import json
import warnings
from collections.abc import Callable
from datetime import date
from typing import Any

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    DfoDeprecationWarning,
    DfoError,
    DfoTimeoutError,
    InvalidRequestError,
)
from tests._async.datasets.test_publication import dataset, derived
from tests.test_v2_publication import LATEST, OLD, client

pytestmark = pytest.mark.anyio

SITE = "https://developmentfinance.org"
SINCE = "2026-03-01T00:00:00Z"


class PageServer:
    """The `/v2` component routes over components held in memory.

    `faults` maps a request's `METHOD kind` (`POST page`, `POST card`,
    `GET page`, `GET expand`, `GET card`, `PATCH page`, `DELETE page`) to what
    happens to the next ones: `lost` does the work and drops the reply, and
    `busy` answers 503 and does no work. Each request takes `delay` seconds.
    """

    def __init__(self) -> None:
        self.bodies: dict[str, dict[str, Any]] = {}
        self.withdrawn: set[str] = set()
        self.created: dict[str, str] = {}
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
                "component_api": "v2",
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
    def writes(self) -> list[str]:
        return [call for call in self.calls if not call.startswith("GET")]

    def reply(self, request: httpx2.Request) -> httpx2.Response:
        self.starts.append(self.now)
        self.now += self.delay
        name = request.url.path.removeprefix("/v2/components").lstrip("/")
        sent = json.loads(request.read() or b"null")
        kind = (sent if request.method == "POST" else self.bodies[name])["kind"]
        call = f"{request.method} {'page' if kind == 'page' else 'card'}"
        if request.url.params.get("expand"):
            call = "GET expand"
        self.calls.append(call)
        fault = self.faults[call].pop(0) if self.faults.get(call) else None
        if fault == "busy":
            return httpx2.Response(
                503, json={"status": 503, "code": "service_unavailable"}
            )
        answer = self._answer(request, name, sent)
        if fault == "lost":
            raise httpx2.ReadError("the connection closed", request=request)
        return answer

    def _create(self, sent: dict[str, Any]) -> httpx2.Response:
        key = json.dumps(sent, sort_keys=True)
        held = self.created.get(key)
        if held is not None and held not in self.withdrawn:
            return httpx2.Response(200, json=self._plain(held))
        name = f"comp_{len(self.bodies) + 1:026d}"
        self.created[key] = name
        self.bodies[name] = {
            **sent,
            "id": name,
            "revision": 1,
            "created_at": SINCE,
            "fixed": "snapshot" in sent,
        }
        return httpx2.Response(201, json=self._plain(name))

    def _answer(
        self, request: httpx2.Request, name: str, sent: dict[str, Any]
    ) -> httpx2.Response:
        if request.method == "POST":
            return self._create(sent)
        if name in self.withdrawn:
            return httpx2.Response(
                410, json={"status": 410, "code": "component_withdrawn"}
            )
        tag = f'"{name}-{self.bodies[name]["revision"]}"'
        if request.method == "GET":
            shown = self._plain(name)
            if request.url.params.get("expand"):
                shown["items"] = [
                    self._drawn(item, fixed=self.bodies[name]["fixed"])
                    for item in shown["items"]
                ]
            return httpx2.Response(200, json=shown, headers={"ETag": tag})
        if request.headers["if-match"] != tag:
            return httpx2.Response(412, json={"status": 412, "code": "edit_conflict"})
        if request.method == "DELETE":
            self.withdrawn.add(name)
            return httpx2.Response(204)
        body = self.bodies[name]
        body["revision"] += 1
        body["fixed"] = body["fixed"] or bool(sent.get("fix"))
        body["items"] = sent.get("items", body["items"])
        return httpx2.Response(200, json=self._plain(name))

    def _plain(self, name: str) -> dict[str, Any]:
        body = self.bodies[name]
        shown = {key: value for key, value in body.items() if key != "fixed"}
        if body["kind"] != "page":
            shown["drawn_on"] = {"version": LATEST}
            shown["links"] = {"version": f"/v/{LATEST}"}
        return shown

    def _drawn(self, name: str, *, fixed: bool) -> object:
        """A card as an expanded page shows it: an unpublished one is its id alone."""
        if self.bodies[name].get("published") is False:
            return name
        drawn = {"version": LATEST} if fixed else {"version": LATEST, "since": SINCE}
        return {**self._plain(name), "drawn_on": drawn}


async def test_a_lost_reply_and_an_identical_share_leave_one_page() -> None:
    server = PageServer()
    server.faults["POST page"] = ["lost", "busy"]
    async with server.client() as api:
        card = await api.cards.line(dataset())
        first = await api.share(card, latest=True)
        second = await api.share(card, latest=True)
    assert first.id == second.id and server.pages == [first.id]


async def test_a_share_after_unshare_makes_a_new_page() -> None:
    server = PageServer()
    async with server.client() as api:
        card = await api.cards.line(dataset())
        first = await api.share(card, latest=True)
        await api.unshare(first)
        second = await api.share(card, latest=True)
    assert second.id != first.id and server.pages == [second.id]


@pytest.mark.parametrize("change", ["replaced", "fixed"])
async def test_a_share_answered_with_a_page_since_changed_names_that_page(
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
        with pytest.raises(InvalidRequestError) as refused:
            await api.share(card, latest=True)
    assert refused.value.code == "edit_conflict"
    assert first.id in str(refused.value) and first.url in str(refused.value)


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


async def test_a_page_that_draws_nothing_is_replaced_only_by_its_share() -> None:
    server = PageServer()
    async with server.client() as api:
        card = await api.cards.line(dataset())
        live = await api.share(card, latest=True)
        (drawn,) = server.bodies[live.id]["items"]
        server.bodies[drawn]["published"] = False
        with pytest.raises(InvalidRequestError) as refused:
            await api.share(card, latest=True, replace=live.url)
        assert refused.value.code == "share_not_replaceable"
        changed = await api.share(card, latest=True, replace=live)
    assert (changed.id, changed.revision) == (live.id, 2)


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

        def fixed_first(request: httpx2.Request, name: str, sent: Any) -> Any:
            if request.method == "PATCH":
                server.bodies[name].update(revision=2, fixed=True)
            return reply(request, name, sent)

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
        again = await api.share(card, latest=True)
    assert server.pages == [again.id]


@pytest.mark.parametrize("lost", [False, True])
async def test_a_repeated_unshare_succeeds(lost: bool) -> None:
    server = PageServer()
    server.faults["DELETE page"] = ["lost"] if lost else []
    async with server.client() as api:
        live = await api.share(await api.cards.line(dataset()), latest=True)
        await api.unshare(live)
        await api.unshare(live.url)
    assert server.pages == []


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
    "call",
    [
        lambda api: api.cite(dataset()),
        lambda api: api.file_url(dataset().members[0]),
    ],
    ids=["cite", "file_url"],
)
async def test_one_timeout_bounds_both_requests_of_a_citation(
    call: Callable[..., Any],
) -> None:
    server = PageServer()
    server.delay = 11.0
    async with server.client(timeout=10.0) as api:
        with pytest.raises(DfoTimeoutError) as late:
            await call(api)
    assert late.value.code == "deadline_exceeded" and server.calls == ["POST card"]


@pytest.mark.parametrize(
    "call",
    [
        lambda api: api.cards.line(derived()),
        lambda api: api.keep(derived()),
        lambda api: api.cite(derived()),
    ],
    ids=["line", "keep", "cite"],
)
async def test_computed_data_is_refused_before_any_request(
    call: Callable[..., Any],
) -> None:
    server = PageServer()
    async with server.client() as api:
        with pytest.raises(InvalidRequestError) as refused:
            await call(api)
    assert refused.value.code == "invalid_argument" and server.calls == []


async def test_a_write_token_is_refused_before_any_request() -> None:
    server = PageServer()
    token = "shw_iGYq8-qYahz4BaNQ1NC1Dg"
    async with server.client() as api:
        card = await api.cards.line(dataset())
        server.calls.clear()
        for call in (
            lambda: api.share(card, latest=True, write_token=token),
            lambda: api.snapshot(OLD, write_token=token),
            lambda: api.unshare(OLD, write_token=token),
        ):
            with pytest.raises(InvalidRequestError) as refused:
                await call()
            assert refused.value.code == "invalid_argument"
    assert server.calls == []


async def test_a_default_client_refuses_a_v2_page_before_any_request() -> None:
    server = PageServer()
    url = f"{SITE}/s/comp_{1:026d}"
    async with server.client(component_api="v1") as api:
        for call in (api.history, api.shown_frame, api.fetch, api.unshare):
            with (
                warnings.catch_warnings(),
                pytest.raises(InvalidRequestError, match="component_api") as refused,
            ):
                warnings.simplefilter("error", DfoDeprecationWarning)
                await call(url)
            assert refused.value.code == "invalid_argument"
    assert server.calls == []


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
