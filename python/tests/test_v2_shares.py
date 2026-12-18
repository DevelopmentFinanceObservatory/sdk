"""What a share leaves behind on a server that keeps its pages, answers a repeated
`Idempotency-Key` with the component it made, and drops or refuses a request on cue."""

import json
import re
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
    happens to the next ones: `lost` does the work and drops the reply, `busy`
    answers 503 and `inactive` 410, and both do no work. Each request takes `delay` seconds.
    """

    def __init__(self) -> None:
        self.bodies: dict[str, dict[str, Any]] = {}
        self.withdrawn: set[str] = set()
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
        if request.method == "POST":
            self.keys.append((call, request.headers.get("idempotency-key", "")))
        if request.url.params.get("expand"):
            call = "GET expand"
        self.calls.append(call)
        fault = self.faults[call].pop(0) if self.faults.get(call) else None
        if fault == "busy":
            return httpx2.Response(
                503, json={"status": 503, "code": "service_unavailable"}
            )
        if fault == "inactive":
            return httpx2.Response(
                410, json={"status": 410, "code": "subject_inactive"}
            )
        answer = self._answer(request, name, sent)
        if fault == "lost":
            raise httpx2.ReadError("the connection closed", request=request)
        return answer

    def _create(self, key: str, sent: dict[str, Any]) -> httpx2.Response:
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key):
            return httpx2.Response(400, json={"status": 400, "code": "request_invalid"})
        body, held = self.created.get(key, (None, ""))
        if body is not None and held not in self.withdrawn:
            if body != sent:
                return httpx2.Response(
                    422, json={"status": 422, "code": "idempotency_key_reused"}
                )
            return httpx2.Response(200, json=self._plain(held))
        name = f"comp_{len(self.bodies) + 1:026d}"
        self.created[key] = (sent, name)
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
            return self._create(request.headers.get("idempotency-key", ""), sent)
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
        if body["kind"] == "page":
            shown["live"] = bool(body["items"]) and not body["fixed"]
        else:
            shown["drawn_on"] = {"version": LATEST}
            shown["links"] = {"version": f"/v/{LATEST}"}
        return shown

    def _drawn(self, name: str, *, fixed: bool) -> object:
        """A card as an expanded page shows it: an unpublished one is its id alone."""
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
