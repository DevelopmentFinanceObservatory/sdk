"""The SDK warns only when a call uses a deprecated component or Graph route."""

import warnings
from collections.abc import Callable, Coroutine
from typing import Any

import httpx2
import pytest

from dfo._client.client import AsyncClient, Session
from dfo._core.errors import DfoDeprecationWarning, DfoError, NotFoundError
from dfo._http.transport import AsyncTransport
from tests._async.datasets.test_publication import SHARE_URL, TOKEN, card, dataset
from tests._fetch_support import BASE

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
        if request.url.path.startswith("/v2/components/"):
            return httpx2.Response(403, json={"status": 403, "code": "forbidden"})
        return httpx2.Response(404, json={"status": 404, "code": "not_found"})

    transport = AsyncTransport(
        base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(reply)
    )
    async with AsyncClient._over(Session(transport, None)) as client:
        with (
            pytest.warns(DfoDeprecationWarning, match=f'{option}="v2"') as emitted,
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
