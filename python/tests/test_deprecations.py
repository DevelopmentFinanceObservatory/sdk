"""The SDK warns only when a call uses a deprecated component or Graph route."""

import json
import warnings
from collections.abc import Callable, Coroutine
from typing import Any

import httpx2
import pytest

from dfo._client.client import AsyncClient, Session
from dfo._core.deprecations import NO_V2_FORM, warn_v1
from dfo._core.errors import (
    ContractError,
    DfoDeprecationWarning,
    DfoError,
    InvalidRequestError,
    NotFoundError,
)
from dfo._http.transport import AsyncTransport
from tests._async.datasets.test_publication import SHARE_URL, TOKEN, card, dataset
from tests._data import CONTRACT
from tests._fetch_support import BASE
from tests._v2_bodies import problem

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("name", "option", "invoke"),
    [
        (
            "lookup.resolve",
            "graph_api",
            lambda client, _: client.lookup.resolve("Kenya"),
        ),
        (
            "lookup.node",
            "graph_api",
            lambda client, _: client.lookup.node("country/KEN"),
        ),
        ("lookup.stat_vars", "graph_api", lambda client, _: client.lookup.stat_vars()),
        ("cards.line", "component_api", lambda client, _: client.cards.line(dataset())),
        ("cards.bar", "component_api", lambda client, _: client.cards.bar(dataset())),
        (
            "cards.table",
            "component_api",
            lambda client, _: client.cards.table(dataset()),
        ),
        (
            "cards.stat",
            "component_api",
            lambda client, _: client.cards.stat(dataset(), year=2020),
        ),
        (
            "cards.source",
            "component_api",
            lambda client, _: client.cards.source(dataset()),
        ),
        ("share", "component_api", lambda client, _: client.share(card(), latest=True)),
        (
            "share(replace=)",
            "component_api",
            lambda client, token: client.share(
                card(), latest=True, replace=SHARE_URL, write_token=token
            ),
        ),
        (
            "snapshot",
            "component_api",
            lambda client, token: client.snapshot(SHARE_URL, write_token=token),
        ),
        (
            "unshare",
            "component_api",
            lambda client, token: client.unshare(SHARE_URL, write_token=token),
        ),
        ("history", "component_api", lambda client, _: client.history(SHARE_URL)),
        ("shown_frame", "component_api", lambda client, _: client.fetch(SHARE_URL)),
    ],
)
async def test_v1_method_warns_at_its_caller_and_keeps_its_request(
    name: str,
    option: str,
    invoke: Callable[[AsyncClient, str | None], Coroutine[Any, Any, object]],
):
    seen: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.startswith("/v2/"):
            if request.url.path.startswith("/v2/components/"):
                return problem("unauthenticated")
            return problem("not_found")
        return httpx2.Response(404, json={"status": 404, "code": "not_found"})

    transport = AsyncTransport(
        base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(reply)
    )
    async with AsyncClient._over(Session(transport, None)) as client:
        with (
            pytest.warns(
                DfoDeprecationWarning,
                match="no v2 form" if name in NO_V2_FORM else f'{option}="v2"',
            ) as emitted,
            pytest.raises(NotFoundError),
        ):
            await invoke(client, TOKEN)
        assert emitted[0].message.code == "name_deprecated"
        assert name in str(emitted[0].message)
        assert emitted[0].filename == __file__
        with warnings.catch_warnings(record=True) as ignored:
            warnings.simplefilter("ignore", DfoDeprecationWarning)
            with pytest.raises(NotFoundError):
                await invoke(client, TOKEN)
        assert not ignored
    assert len(seen) == 2 and all(
        request.url.path.startswith("/api/v1/") for request in seen
    )

    seen.clear()
    v2 = AsyncTransport(
        base_url=BASE,
        api_key=False,
        http_transport=httpx2.MockTransport(reply),
        component_api="v2" if option == "component_api" else "v1",
        graph_api="v2" if option == "graph_api" else "v1",
    )
    async with AsyncClient._over(Session(v2, None)) as client:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DfoDeprecationWarning)
            with pytest.raises(DfoError):
                await invoke(client, None)
    if name in {"lookup.resolve", "lookup.node"}:
        # The v2 graph routes serve no typed lookups, so the call refuses unsent.
        assert seen == []
        return
    family = "components" if option == "component_api" else "graph"
    assert len(seen) == 1 and seen[0].url.path.startswith(f"/v2/{family}")


@pytest.mark.parametrize(
    ("method", "api", "text"),
    [
        (
            "lookup.resolve",
            "graph",
            "lookup.resolve uses a deprecated v1 route. "
            "The SDK has no v2 form of this method yet.",
        ),
        (
            "lookup.node",
            "graph",
            "lookup.node uses a deprecated v1 route. "
            "The SDK has no v2 form of this method yet.",
        ),
        (
            "lookup.stat_vars",
            "graph",
            'lookup.stat_vars uses a deprecated v1 route. Use graph_api="v2" '
            "when available.",
        ),
        (
            "snapshot",
            "component",
            'snapshot uses a deprecated v1 route. Use component_api="v2" when available.',
        ),
    ],
)
def test_the_v1_notice_gives_the_advice_the_method_has(
    method: str, api: str, text: str
) -> None:
    with pytest.warns(DfoDeprecationWarning) as emitted:
        warn_v1(method, api)  # type: ignore[arg-type]  # a literal in real calls
    assert str(emitted[0].message).startswith(text)


@pytest.mark.parametrize("name", sorted(NO_V2_FORM))
async def test_every_method_without_a_v2_form_refuses_a_v2_client_and_says_so(
    name: str,
) -> None:
    transport = AsyncTransport(
        base_url=BASE,
        api_key=False,
        http_transport=httpx2.MockTransport(lambda request: httpx2.Response(500)),
        graph_api="v2",
    )
    call = {
        "lookup.resolve": lambda client: client.lookup.resolve("Kenya"),
        "lookup.node": lambda client: client.lookup.node("country/KEN"),
    }
    assert set(call) == NO_V2_FORM
    async with AsyncClient._over(Session(transport, None)) as client:
        with pytest.raises(InvalidRequestError):
            await call[name](client)
    with pytest.warns(DfoDeprecationWarning, match="no v2 form"):
        warn_v1(name, "graph")


def _tombstone(path: str) -> dict[str, Any]:
    rows = json.loads((CONTRACT / "route-tombstones.json").read_text())["routes"]
    return next(row for row in rows if row["path"] == path)


@pytest.mark.parametrize(
    ("path", "invoke"),
    [
        ("/api/graph/resolve", lambda client: client.lookup.resolve("Kenya")),
        ("/api/graph/node/{ref+}", lambda client: client.lookup.node("country/KEN")),
    ],
)
async def test_a_retired_graph_route_gives_its_detail_and_next(
    path: str, invoke: Callable[[AsyncClient], Coroutine[Any, Any, object]]
) -> None:
    row = _tombstone(path)
    body = {
        "status": 410,
        "code": "route_removed",
        "detail": row["detail"],
        "next": row["next"],
    }
    transport = AsyncTransport(
        base_url=BASE,
        api_key=False,
        http_transport=httpx2.MockTransport(
            lambda request: httpx2.Response(
                410, json=body, headers={"content-type": "application/problem+json"}
            )
        ),
    )
    async with AsyncClient._over(Session(transport, None)) as client:
        with (
            warnings.catch_warnings(),
            pytest.raises(ContractError) as raised,
        ):
            warnings.simplefilter("ignore")
            await invoke(client)
    assert row["detail"] in str(raised.value)
    assert (raised.value.problem or {}).get("next") == row["next"]
