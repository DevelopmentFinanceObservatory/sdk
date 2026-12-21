"""The opt-in SDK uses v2 graph and exact component routes through a gateway."""

import json
import warnings
from datetime import date
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from dfo._client.client import AsyncClient, Session
from dfo._core.errors import ContractError, DfoDeprecationWarning, DfoError
from dfo._core.periods import latest_year
from dfo._http.transport import AsyncTransport
from tests._async.datasets.test_publication import dataset
from tests._v2_bodies import etag, problem, version_facts

pytestmark = pytest.mark.anyio

BASE = "https://developmentfinance.org/api/v1"
PAGE = "comp_" + "0" * 25 + "1"
CARD = "comp_" + "0" * 25 + "2"
OLD = "https://developmentfinance.org/s/lBm1RKBw"
DATASET = "spec_" + "1" * 32
EARLIER = "cv_" + "2" * 32
LATEST = "cv_" + "3" * 32
TAG = etag("editable-revision")
NOT_STRONG = pytest.mark.off_contract(
    "an ETag other than the strong validator, which the client refuses",
    paths=(f"GET /v2/components/{PAGE}",),
)


def client(handler, **options) -> AsyncClient:
    transport = AsyncTransport(
        base_url=BASE,
        **{
            "api_key": "fixture-key",
            "http_transport": httpx2.MockTransport(handler),
            "max_retries": 0,
            **options,
        },
    )
    return AsyncClient._over(Session(transport, None))


def page(revision: int = 1, items=(), live: bool = True) -> dict:
    return {
        "id": PAGE,
        "kind": "page",
        "revision": revision,
        "created_at": "2026-01-01T00:00:00Z",
        "items": list(items),
        "live": live,
    }


def card(revision: int = 1, **fields) -> dict:
    return {"id": CARD, "kind": "line", "revision": revision, **fields}


def created(sent: dict) -> dict:
    """A create's body as the component's read shows it: the source's dataset as a
    reference where the request named it by id."""
    source = sent.get("source")
    if not isinstance(source, dict) or not isinstance(source.get("dataset"), str):
        return sent
    ref = {"id": source["dataset"], "href": f"/v2/datasets/{source['dataset']}"}
    return {**sent, "source": {**source, "dataset": ref}}


@pytest.mark.parametrize(
    "tag",
    [
        TAG,
        pytest.param("", marks=NOT_STRONG),
        pytest.param('W/"weak"', marks=NOT_STRONG),
    ],
)
async def test_an_edit_reads_the_strong_validator_through_an_old_alias(tag):
    methods = []
    note = "comp_" + "0" * 25 + "3"

    def reply(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        if request.url.path.endswith("/lBm1RKBw"):
            return httpx2.Response(308, headers={"Location": f"/v2/components/{PAGE}"})
        assert request.url.path == f"/v2/components/{PAGE}"
        if request.method == "PATCH":
            assert request.headers["if-match"] == TAG
            assert request.headers["content-type"] == "application/merge-patch+json"
            assert request.read() == b'{"fix":true,"require_snapshot":true}'
            return httpx2.Response(200, json=page(2, [note, CARD]))
        assert request.headers["accept-encoding"] == "identity"
        expanded = [
            {"id": note, "kind": "note", "revision": 1},
            card(
                1,
                source={"dataset": {"id": DATASET}, "version": EARLIER},
                drawn_on={"version": LATEST},
            ),
        ]
        return httpx2.Response(
            200,
            json=page(2, expanded, live=False)
            if request.url.params
            else page(1, [note, CARD]),
            headers={"ETag": tag},
        )

    async with client(reply, component_api="v2") as api:
        if tag == TAG:
            saved = await api.snapshot(OLD)
            assert saved.id == PAGE and saved.revision == 2 and not saved.latest
            (csv,) = saved.data_urls
            link = urlsplit(csv)
            assert (
                link.netloc == "developmentfinance.org"
                and link.path == f"/s/{PAGE}/data.csv"
            )
            assert parse_qs(link.query) == {
                "page_revision": ["2"],
                "component_id": [CARD],
                "revision": ["1"],
                "content_version": [LATEST],
                "slot": ["2"],
            }
            assert methods == ["GET", "GET", "PATCH", "GET"]
        else:
            with pytest.raises(ContractError, match="strong ETag"):
                await api.snapshot(OLD)
            assert methods == ["GET", "GET"]


async def test_live_csv_url_stays_with_the_page_slot_after_a_card_replacement():
    replacement = "comp_" + "0" * 25 + "3"
    drafted = iter((CARD, replacement))

    def reply(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if request.method == "POST":
            body = json.loads(request.read())
            if body["kind"] == "page":
                assert body["items"] == [CARD]
                return httpx2.Response(201, json=page(items=[CARD]))
            return httpx2.Response(201, json={**card(), "id": next(drafted)})
        if request.method == "PATCH":
            assert request.headers["if-match"] == TAG
            assert json.loads(request.read()) == {"items": [replacement]}
            return httpx2.Response(200, json=page(2, [replacement]))
        if path.endswith(PAGE):
            return httpx2.Response(200, json=page(items=[CARD]), headers={"ETag": TAG})
        return httpx2.Response(
            200,
            json={
                **card(),
                "id": path.rsplit("/", 1)[-1],
                "source": {"dataset": {"id": DATASET}},
            },
        )

    async with client(reply, component_api="v2") as api:
        first = await api.cards.line(dataset())
        second = await api.cards.line(dataset())
        live = await api.share(first, latest=True)
        changed = await api.share(second, latest=True, replace=live)

    assert (
        live.data_urls
        == changed.data_urls
        == (f"https://developmentfinance.org/s/{PAGE}/data.csv?slot=1",)
    )
    assert changed.revision == 2


@pytest.mark.parametrize(
    "phase",
    [
        "missing_version",
        "reordered",
        "page_revision",
        "item_revision",
        "version",
        "unfrozen",
        "unchanged",
    ],
)
async def test_atomic_snapshot_sends_ordered_drawings_and_checks_the_readback(phase):
    second_id = "comp_" + "0" * 25 + "3"
    drafted = iter((CARD, second_id))
    page_calls = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if request.method == "POST":
            body = json.loads(request.read())
            if body["kind"] != "page":
                return httpx2.Response(201, json={**card(), "id": next(drafted)})
            page_calls.append("POST")
            assert body == {
                "kind": "page",
                "items": [CARD, second_id],
                "snapshot": [
                    {"revision": 1, "version": LATEST},
                    {"revision": 1, "version": EARLIER},
                ],
            }
            return httpx2.Response(
                201,
                json=page(
                    items=[second_id, CARD]
                    if phase == "reordered"
                    else [CARD, second_id]
                ),
            )
        assert request.method == "GET"
        if not path.endswith(PAGE):
            if path.endswith(second_id):
                return httpx2.Response(
                    200,
                    json={
                        **card(source={"dataset": {"id": DATASET}, "version": EARLIER}),
                        "id": second_id,
                    },
                )
            if phase == "missing_version":
                return httpx2.Response(
                    200, json=card(source={"dataset": {"id": DATASET}})
                )
            return httpx2.Response(
                200,
                json=card(
                    source={"dataset": {"id": DATASET}, "version": EARLIER},
                    drawn_on={"version": LATEST},
                ),
            )
        page_calls.append("GET")
        assert request.url.params.get("expand") == "items"
        assert request.url.params.get("revision") == "1"
        return httpx2.Response(
            200,
            json=page(
                2 if phase == "page_revision" else 1,
                [
                    card(
                        2 if phase == "item_revision" else 1,
                        drawn_on={
                            "version": EARLIER if phase == "version" else LATEST,
                            **(
                                {"since": "2026-01-03T00:00:00Z"}
                                if phase == "unfrozen"
                                else {}
                            ),
                        },
                    ),
                    {
                        **card(source={"dataset": {"id": DATASET}, "version": EARLIER}),
                        "id": second_id,
                    },
                ],
                live=phase == "unfrozen",
            ),
        )

    async with client(reply, component_api="v2") as api:
        first = await api.cards.line(dataset())
        second = await api.cards.line(dataset())
        if phase == "unchanged":
            saved = await api.share([first, second], latest=False)
            assert saved.revision == 1 and not saved.latest
            assert parse_qs(urlsplit(saved.data_urls[0]).query)["content_version"] == [
                LATEST
            ]
        else:
            with pytest.raises(DfoError) as error:
                await api.share([first, second], latest=False)
            assert error.value.code == ("contract_violation")
            if page_calls:
                assert f"/s/{PAGE}" in str(error.value)
    assert page_calls == (
        []
        if phase == "missing_version"
        else ["POST"]
        if phase == "reordered"
        else ["POST", "GET"]
    )


@pytest.mark.parametrize(
    "projection",
    [
        "placeholder",
        "wrong_id",
        pytest.param(
            "malformed",
            marks=pytest.mark.off_contract(
                "a page item that is not a component id",
                paths=(f"GET /v2/components/{PAGE}", f"PATCH /v2/components/{PAGE}"),
            ),
        ),
        "live",
    ],
)
async def test_explicit_snapshot_checks_and_preserves_saved_slots(projection):
    methods = []
    missing = (
        "not-a-component" if projection == "malformed" else "comp_" + "0" * 25 + "3"
    )
    other = "comp_" + "0" * 25 + "4"
    slots = [missing, CARD]

    def reply(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        if request.method == "PATCH":
            assert request.headers["if-match"] == TAG
            assert json.loads(request.read()) == {"fix": True, "require_snapshot": True}
            return httpx2.Response(200, json=page(2, slots))
        if request.url.params.get("expand") == "items":
            assert request.url.params.get("revision") == "2"
            drawn_on = {"version": LATEST}
            if projection == "live":
                drawn_on["since"] = "2026-01-03T00:00:00Z"
            return httpx2.Response(
                200,
                json=page(
                    2,
                    [
                        other if projection == "wrong_id" else missing,
                        card(drawn_on=drawn_on),
                    ],
                    live=projection == "live",
                ),
            )
        return httpx2.Response(200, json=page(1, slots), headers={"ETag": TAG})

    async with client(reply, component_api="v2") as api:
        target = f"https://developmentfinance.org/s/{PAGE}"
        if projection == "placeholder":
            saved = await api.snapshot(target)
            assert saved.revision == 2 and not saved.latest
            (csv,) = saved.data_urls
            assert parse_qs(urlsplit(csv).query) == {
                "page_revision": ["2"],
                "component_id": [CARD],
                "revision": ["1"],
                "content_version": [LATEST],
                "slot": ["2"],
            }
        else:
            with pytest.raises(ContractError):
                await api.snapshot(target)
    assert methods == ["GET", "PATCH", "GET"]


# The pinned contract declares no 204 on PATCH /v2/components/{id}; the next pin
# does. Remove the marker at that pin move.
PATCH_204 = pytest.mark.off_contract(
    "a PATCH that stores its change and answers 204 with an ETag and no body",
    paths=(f"PATCH /v2/components/{PAGE}",),
)


def stored(new_tag: str) -> httpx2.Response:
    return httpx2.Response(204, headers={"ETag": new_tag})


@PATCH_204
async def test_a_snapshot_answered_204_reads_the_page_it_stored():
    methods = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        if request.method == "PATCH":
            return stored(etag("fixed"))
        if request.url.params.get("expand") == "items":
            assert request.url.params.get("revision") == "2"
            return httpx2.Response(
                200, json=page(2, [card(drawn_on={"version": LATEST})], live=False)
            )
        if methods.count("GET") == 1:
            return httpx2.Response(200, json=page(1, [CARD]), headers={"ETag": TAG})
        return httpx2.Response(
            200, json=page(2, [CARD], live=False), headers={"ETag": etag("fixed")}
        )

    async with client(reply, component_api="v2") as api:
        saved = await api.snapshot(f"https://developmentfinance.org/s/{PAGE}")
    assert (saved.revision, saved.latest) == (2, False)
    assert methods == ["GET", "PATCH", "GET", "GET"]


@PATCH_204
async def test_a_failed_read_after_a_204_says_the_change_is_stored():
    methods = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        if request.method == "PATCH":
            return stored(etag("fixed"))
        if len(methods) == 1:
            return httpx2.Response(200, json=page(1, [CARD]), headers={"ETag": TAG})
        return problem("service_unavailable")

    async with client(reply, component_api="v2") as api:
        with pytest.raises(DfoError) as exc:
            await api.snapshot(f"https://developmentfinance.org/s/{PAGE}")
    assert exc.value.code == "service_unavailable"
    assert f"DFO stored the change to the page {PAGE}" in str(exc.value)
    assert methods == ["GET", "PATCH", "GET"]


@PATCH_204
async def test_a_replace_answered_204_reads_the_page_it_stored():
    replacement = "comp_" + "0" * 25 + "3"
    drafted = iter((CARD, replacement))
    patched = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if request.method == "POST":
            body = json.loads(request.read())
            if body["kind"] == "page":
                return httpx2.Response(201, json=page(items=[CARD]))
            return httpx2.Response(201, json={**card(), "id": next(drafted)})
        if request.method == "PATCH":
            patched.append(json.loads(request.read()))
            return stored(etag("replaced"))
        if path.endswith(PAGE):
            current = page(2, [replacement]) if patched else page(items=[CARD])
            return httpx2.Response(200, json=current, headers={"ETag": TAG})
        return httpx2.Response(
            200,
            json={
                **card(),
                "id": path.rsplit("/", 1)[-1],
                "source": {"dataset": {"id": DATASET}},
            },
        )

    async with client(reply, component_api="v2") as api:
        first = await api.cards.line(dataset())
        second = await api.cards.line(dataset())
        live = await api.share(first, latest=True)
        changed = await api.share(second, latest=True, replace=live)
    assert patched == [{"items": [replacement]}]
    assert changed.revision == 2


async def test_explicit_snapshot_surfaces_a_rejected_fix_without_readback():
    methods = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        if request.method == "GET":
            assert not request.url.params
            return httpx2.Response(200, json=page(1, [CARD]), headers={"ETag": TAG})
        assert request.method == "PATCH" and request.headers["if-match"] == TAG
        assert json.loads(request.read()) == {"fix": True, "require_snapshot": True}
        return problem("request_invalid")

    async with client(reply, component_api="v2") as api:
        with pytest.raises(DfoError) as exc:
            await api.snapshot(f"https://developmentfinance.org/s/{PAGE}")
        assert (exc.value.status, exc.value.code) == (400, "request_invalid")
    assert methods == ["GET", "PATCH"]


async def test_a_stale_delete_surfaces_the_conflict_without_retrying():
    calls = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.method)
        if request.method == "GET":
            return httpx2.Response(200, json=page(), headers={"ETag": TAG})
        assert request.method == "DELETE" and request.headers["if-match"] == TAG
        return problem("edit_conflict")

    async with client(reply, component_api="v2") as api:
        with pytest.raises(DfoError) as exc:
            await api.unshare(f"https://developmentfinance.org/s/{PAGE}")
        assert exc.value.code == "edit_conflict"
    assert calls == ["GET", "DELETE"]


async def test_unmapped_old_share_reads_fall_back_without_retrying_mutations():
    paths = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        if request.url.path.startswith("/v2/"):
            return problem("not_found")
        if request.url.path.endswith("/history"):
            return httpx2.Response(200, json={"served": []})
        if request.url.path.endswith("/slots/1"):
            return httpx2.Response(
                200,
                json={
                    "resolved_payload": {
                        "provenance": {
                            "inputs": [
                                {"spec_id": DATASET, "content_version": EARLIER},
                            ]
                        }
                    }
                },
            )
        return httpx2.Response(200, json={"mode": "snapshot", "slots": [{}]})

    async with client(reply, component_api="v2") as api:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DfoDeprecationWarning)
            assert await api.history(OLD) == ()
            assert (await api.shown_frame(OLD)).content_version == EARLIER
        with pytest.raises(DfoError) as error:
            await api.unshare(OLD)
        assert error.value.code == "not_found"
    alias = "/v2/components/lBm1RKBw"
    legacy = "/api/v1/presentation/shares/lBm1RKBw"
    assert paths == [
        alias,
        f"{legacy}/history",
        alias,
        legacy,
        f"{legacy}/slots/1",
        alias,
    ]


@pytest.mark.parametrize("redirected", [False, True])
async def test_share_reads_preserve_withdrawal_and_missing_canonical_targets(
    redirected,
):
    paths = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        if redirected and request.url.path.endswith("/lBm1RKBw"):
            return httpx2.Response(308, headers={"Location": f"/v2/components/{PAGE}"})
        return problem("not_found" if redirected else "component_withdrawn")

    async with client(reply, component_api="v2") as api:
        with pytest.raises(DfoError) as error:
            await api.history(OLD)
    assert error.value.code == ("not_found" if redirected else "component_withdrawn")
    assert paths == [
        "/v2/components/lBm1RKBw",
        *([f"/v2/components/{PAGE}"] if redirected else []),
    ]


@pytest.mark.parametrize(
    ("asked", "version"),
    [("2026-03-01T10:00:00.123400Z", EARLIER), ("2026-03-01T10:00:00.123500Z", LATEST)],
)
async def test_as_of_compares_microseconds(asked, version):
    history = [
        {"version": LATEST, "since": "2026-03-01T10:00:00.123456Z", "revision": 1},
        {"version": EARLIER, "since": "2026-01-01T00:00:00Z", "revision": 1},
    ]

    def reply(request: httpx2.Request) -> httpx2.Response:
        item = card(source={"dataset": {"id": DATASET}}, history=history)
        revisions = [{"revision": 1, "created_at": "2026-01-01T00:00:00Z"}]
        return httpx2.Response(200, json={**page(items=[item]), "revisions": revisions})

    async with client(reply, component_api="v2") as api:
        shown = await api.shown_frame(
            f"https://developmentfinance.org/s/{PAGE}", as_of=asked
        )
    assert shown.content_version == version


async def test_shown_frame_as_of_uses_the_draw_history():
    def reply(request: httpx2.Request) -> httpx2.Response:
        assert request.url.params.get("expand") == "items"
        item = card(
            1,
            source={"dataset": {"id": DATASET}},
            title="A drawing",
            drawn_on={"version": LATEST, "since": "2026-03-01T00:00:00Z"},
            history=[
                {"version": LATEST, "since": "2026-03-01T00:00:00Z", "revision": 1},
                {"version": EARLIER, "since": "2026-01-01T00:00:00Z", "revision": 1},
            ],
        )
        return httpx2.Response(
            200,
            json={
                **page(items=[item]),
                "revisions": [{"revision": 1, "created_at": "2026-01-01T00:00:00Z"}],
            },
        )

    async with client(reply, component_api="v2") as api:
        drawing = await api.shown_frame(
            f"https://developmentfinance.org/s/{PAGE}", as_of=date(2026, 2, 1)
        )
        assert (
            drawing.content_version == EARLIER
            and drawing.title == "A drawing"
            and drawing.newer_now
        )


async def test_history_resolves_the_source_of_an_edited_card_once_per_revision():
    old_dataset = "spec_" + "7" * 32
    oldest = "cv_" + "8" * 32
    archived_reads = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith(CARD):
            archived_reads.append(request.url.params.get("revision"))
            return httpx2.Response(
                200, json=card(1, source={"dataset": {"id": old_dataset}})
            )
        assert request.url.params.get("expand") == "items"
        item = card(
            2,
            source={"dataset": {"id": DATASET}},
            history=[
                {"version": LATEST, "since": "2026-03-01T00:00:00Z", "revision": 2},
                {"version": EARLIER, "since": "2026-02-01T00:00:00Z", "revision": 1},
                {"version": oldest, "since": "2026-01-01T00:00:00Z", "revision": 1},
            ],
        )
        return httpx2.Response(200, json=page(items=[item]))

    async with client(reply, component_api="v2") as api:
        history = await api.history(f"https://developmentfinance.org/s/{PAGE}")
    assert [(draw.spec_id, draw.content_version) for draw in history] == [
        (DATASET, LATEST),
        (old_dataset, EARLIER),
        (old_dataset, oldest),
    ]
    assert archived_reads == ["1"]


async def test_history_limits_a_live_card_to_its_time_in_the_page_slot():
    switches = [
        {"version": LATEST, "since": "2026-05-01T00:00:00Z", "revision": 1},
        {"version": EARLIER, "since": "2026-02-01T00:00:00Z", "revision": 1},
        {"version": "cv_" + "8" * 32, "since": "2026-01-01T00:00:00Z", "revision": 1},
    ]
    revisions = [
        {"revision": 1, "created_at": "2026-01-10T00:00:00Z"},
        {"revision": 2, "created_at": "2026-01-15T00:00:00Z"},
        {"revision": 3, "created_at": "2026-03-01T00:00:00Z"},
        {"revision": 4, "created_at": "2026-04-01T00:00:00Z"},
    ]
    live = card(source={"dataset": {"id": DATASET}}, history=switches)

    def reply(request: httpx2.Request) -> httpx2.Response:
        revision = int(request.url.params.get("revision", "4"))
        return httpx2.Response(
            200,
            json={
                **page(revision, [live] if revision in {2, 3} else []),
                "revisions": revisions,
            },
        )

    async with client(reply, component_api="v2") as api:
        history = await api.history(f"https://developmentfinance.org/s/{PAGE}")

    assert [
        (draw.content_version, draw.first_served.date().isoformat()) for draw in history
    ] == [
        (None, "2026-04-01"),
        (EARLIER, "2026-02-01"),
        (switches[2]["version"], "2026-01-15"),
    ]
    assert history[0].card_id is None and not history[0].fetchable


async def test_keep_and_cite_use_distinct_publication_and_retention_intents():
    bodies = []
    data = dataset()
    (version,) = data.members
    path = f"/v2/datasets/{version.spec.spec_id}/versions/{version.content_version}"

    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            assert request.url.path == path
            return httpx2.Response(
                200,
                json=version_facts(
                    version.spec.spec_id,
                    version.content_version,
                    sentence="Population of Kenya, 2018 to 2023, from WDI.",
                    citation=[{"source": "World Bank"}],
                ),
            )
        assert request.url.path == "/v2/components"
        sent = json.loads(request.read())
        bodies.append(sent)
        return httpx2.Response(
            201, json={**card(), **created(sent), "links": {"version": path}}
        )

    async with client(reply, component_api="v2") as api:
        private = await api.keep(data)
        citation = await api.cite(data)
    assert private.id == CARD
    assert citation.url == f"https://developmentfinance.org{path}"
    assert citation.text == (
        f"Population of Kenya, 2018 to 2023, from WDI ({version.content_version}). "
        f"Development Finance Observatory. World Bank. {citation.url}"
    )
    assert [body.get("published") for body in bodies] == [False, None]
    assert [body["kind"] for body in bodies] == ["source", "citation"]
    assert "cite" not in bodies[1]


async def test_chart_controls_use_the_baked_intent_and_leave_the_series_count_unknown():
    seen = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        sent = json.loads(request.read())
        seen.append(sent)
        return httpx2.Response(
            201,
            json={
                **card(),
                **created(sent),
                "payload": {"rows": []},
            },
        )

    data = dataset()
    async with client(reply, component_api="v2") as api:
        line = await api.cards.line(
            data,
            window=(latest_year(-9), latest_year()),
            select={"recipient": ["country/KEN"]},
        )
        await api.cards.stat(data, year=2020, compare_to=2010, change="percent")
    assert (line.title, line.series, line.series_cut) == (None, None, None)
    assert "series" not in repr(line)
    assert seen[0]["select"]["intent"] == {
        "window": {
            "start": {"anchor": "latest", "offset": -9},
            "end": {"anchor": "latest", "offset": 0},
        },
        "select": {"recipient": ["country/KEN"]},
    }
    assert seen[1]["kind"] == "key_number"
    assert seen[1]["select"]["intent"] == {
        "window": {"start": "2010", "end": "2020"},
        "change": {"basis": ["2010", "2020"], "derivation": "percent_change"},
    }


async def test_a_card_create_refused_with_current_says_dfo_stored_it():
    def reply(request: httpx2.Request) -> httpx2.Response:
        return problem("version_withdrawn", current=etag("abc"))

    async with client(reply, component_api="v2") as api:
        with pytest.raises(DfoError) as caught:
            await api.cards.line(dataset())
    assert "DFO stored the card" in str(caught.value)
    assert "/components?owner=me" in str(caught.value)
