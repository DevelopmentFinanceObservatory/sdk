"""Tests for the client: search to dataset, options, raw requests and lookups.

`scripts/gen_sync.py` derives `tests/_sync/client/test_client.py` from this file,
so the sync client passes the same tests.
"""

import warnings

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    DfoDeprecationWarning,
    DfoError,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    RateLimitError,
    ServerError,
)
from dfo._core.lookup_results import Code
from dfo._core.refs import DatasetRef, RefMember
from dfo._core.types import Rendering, Spec
from dfo._http.transport import AsyncTransport, Session
from tests._fetch_support import (
    BASE,
    ORIGIN,
    Server,
    json_response,
)
from tests._v2_bodies import problem

pytestmark = pytest.mark.anyio

QUESTION = "ODA disbursements from Germany to Nigeria for basic health care"


def client_over(handler) -> AsyncClient:
    transport = AsyncTransport(
        base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(handler)
    )
    return AsyncClient._over(Session(transport))


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


@pytest.mark.parametrize(
    ("argument", "named"),
    [(None, True), (BASE, False)],
    ids=["environment", "argument"],
)
async def test_the_repr_names_dfo_base_url_when_the_base_url_came_from_it(
    monkeypatch: pytest.MonkeyPatch, argument: str | None, named: bool
) -> None:
    monkeypatch.setenv("DFO_BASE_URL", "https://env.example.org/v2")
    async with AsyncClient(base_url=argument, api_key=False) as client:
        assert client.base_url in repr(client)
        assert ("(from DFO_BASE_URL)" in repr(client)) is named


async def test_a_clients_hints_name_client_and_so_do_its_copies() -> None:
    spec = Spec("spec_x", {})
    async with AsyncClient(base_url=BASE, api_key=False) as client:
        for each in (client, client.with_options(timeout=5)):
            with pytest.raises(InvalidRequestError) as caught:
                await each.fetch(spec, slot=1)
            assert "client.fetch(share, slot=1)" in str(caught.value)


async def test_offline_search_raises_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DFO_OFFLINE", "1")
    server = Server()
    async with client_over(server) as client:
        with pytest.raises(NetworkError) as caught:
            await client.search(QUESTION)
    assert caught.value.code == "offline"
    assert server.requests == []


@pytest.mark.off_contract("a body of its own", paths=("GET /v2/capabilities",))
async def test_with_options_shares_the_connections_and_only_the_owner_closes() -> None:
    server = Server(json_response(200, {"ok": True}), json_response(200, {"ok": 1}))
    client = client_over(server)
    quick = client.with_options(attempt_timeout=5.0, max_retries=0)
    assert quick.base_url == BASE
    assert quick._current().transport.attempt_timeout == 5.0
    await quick.aclose()
    assert (await client.request("GET", "/capabilities")).json() == {"ok": True}
    await client.aclose()
    await client.aclose()
    calls = [
        lambda: quick.request("GET", "/capabilities"),
        lambda: client.search(QUESTION),
        client.lookup.stat_vars,
    ]
    for call in calls:
        with pytest.raises(InvalidRequestError, match="closed") as caught:
            await call()
        assert caught.value.code == "invalid_argument"
    assert len(server.requests) == 1


@pytest.mark.off_contract("a body of its own", paths=("GET /v2/datasets/*",))
async def test_request_returns_the_raw_response_and_raises_a_refusal() -> None:
    server = Server(
        json_response(200, {"versions": []}, {"x-dfo-trace-id": "t1"}),
        problem("not_found"),
    )
    async with client_over(server) as client:
        raw = await client.request(
            "GET", "/datasets/spec_x/versions", params={"limit": 1}
        )
        with pytest.raises(NotFoundError) as caught:
            await client.request("POST", "/datasets", json={"derive": {}})
    assert (raw.status_code, raw.headers["x-dfo-trace-id"], raw.json()) == (
        200,
        "t1",
        {"versions": []},
    )
    assert caught.value.code == "not_found"
    assert server.calls() == [
        f"GET {BASE}/datasets/spec_x/versions",
        f"POST {BASE}/datasets",
    ]
    assert server.requests[0].url.params["limit"] == "1"
    assert server.body(1) == {"derive": {}}


@pytest.mark.off_contract("a method no route serves", paths="*")
async def test_a_refused_method_is_the_callers_on_a_raw_request_only() -> None:
    refused = problem("method_not_allowed", status=405, action="fix")
    server = Server(refused, refused)
    async with client_over(server) as client:
        with pytest.raises(InvalidRequestError) as raw:
            await client.request("DELETE", "/graph/node")
        with pytest.raises(ContractError) as wrapped:
            await client.lookup.stat_vars()
    assert (raw.value.code, raw.value.status) == ("method_not_allowed", 405)
    assert raw.value.trace_id == "trace-1"
    assert isinstance(raw.value.__cause__, ContractError)
    assert wrapped.value.code == "method_not_allowed"


@pytest.mark.parametrize(
    "path",
    [
        "//files.example.net/x",
        f"{ORIGIN}/api/datasets",
        "datasets/schema",
        "/../../etc/passwd",
    ],
    ids=["scheme-relative", "absolute-on-origin", "no-slash", "dot-segments"],
)
async def test_request_refuses_what_is_not_a_path_under_the_base_url(
    path: str,
) -> None:
    server = Server()
    async with client_over(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.request("GET", path)
    assert caught.value.code == "invalid_argument"
    assert server.calls() == []


_FOREIGN_MEMBER = RefMember(
    parts=(),
    sentence="A reading.",
    spec=Spec("../../search/resolve", {}),
    content_version="cv_" + "0" * 32,
    digest="sha256:" + "0" * 64,
    rendering=Rendering("parquet", bundle=False),
)


@pytest.mark.parametrize(
    "call",
    [
        lambda client: client.fetch(DatasetRef((_FOREIGN_MEMBER,))),
        lambda client: client.lookup.error_code("../datasets"),
        lambda client: client.lookup.error_code("Spec_Not_Found"),
        lambda client: client.lookup.error_code("spec not found"),
        lambda client: client.lookup.error_code("_spec"),
        lambda client: client.lookup.error_code(""),
    ],
    ids=[
        "ref-spec-id",
        "code-dots",
        "code-upper",
        "code-space",
        "code-leading-underscore",
        "code-empty",
    ],
)
async def test_an_id_that_would_leave_its_route_is_refused_unsent(call) -> None:
    server = Server()
    async with client_over(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await call(client)
    assert caught.value.code == "invalid_argument"
    assert server.calls() == []


_SPEC = Spec("spec_" + "0" * 32, {})


@pytest.mark.parametrize(
    "call",
    [
        lambda client: client.search(""),
        lambda client: client.search(" \t\n"),
        lambda client: client.search(b"GDP of Kenya"),
        lambda client: client.search("GDP \ud800 Kenya"),
        lambda client: client.fetch(_SPEC, layout=""),
        lambda client: client.fetch(_SPEC, window=(2020, 2010)),
        lambda client: client.fetch(_SPEC, window=(10**30, 10**31)),
        lambda client: client.fetch(_SPEC, entities={"origin": 5}),
        lambda client: client.fetch(_SPEC, entities=["origin"]),
        lambda client: client.fetch(_SPEC, facets="unit"),
    ],
    ids=[
        "question-empty",
        "question-whitespace",
        "question-bytes",
        "question-lone-surrogate",
        "layout-empty",
        "window-reversed",
        "window-past-json-integers",
        "role-bound-to-a-number",
        "entities-a-list",
        "facets-a-string",
    ],
)
async def test_an_argument_the_client_checks_is_refused_unsent(call) -> None:
    server = Server()
    async with client_over(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await call(client)
    assert caught.value.code == "invalid_argument"
    assert server.calls() == []


@pytest.mark.parametrize(
    ("code", "error", "raised"),
    [
        ("service_unavailable", ServerError, "service_unavailable"),
        ("request_invalid", InvalidRequestError, "request_invalid"),
        ("rate_limited", RateLimitError, "rate_limited"),
        ("a_code_from_the_future", ContractError, "contract_violation"),
    ],
)
async def test_a_lookup_answering_a_problem_document_raises_its_error(
    code: str, error: type[DfoError], raised: str
) -> None:
    server = Server(json_response(200, {"code": code, "trace_id": "t-1"}))
    async with client_over(server) as client:
        with pytest.raises(error) as caught:
            await client.lookup.error_code("dataset_unknown")
    assert (caught.value.code, caught.value.trace_id) == (raised, "t-1")


@pytest.mark.parametrize(("body", "pointer"), [(None, ""), ({"mappings": []}, "/code")])
async def test_a_lookup_refuses_a_body_its_schema_does_not_fit(
    body: object, pointer: str
) -> None:
    server = Server(json_response(200, body, headers={"x-dfo-trace-id": "t-1"}))
    async with client_over(server) as client:
        with pytest.raises(ContractError) as caught:
            await client.lookup.error_code("dataset_unknown")
    assert (caught.value.code, caught.value.pointer, caught.value.trace_id) == (
        "contract_violation",
        pointer,
        "t-1",
    )


ENTRY = {"code": "dataset_unknown", "definition": "No such dataset.", "mappings": []}


async def test_the_deprecated_code_lookup_warns_and_reads_as_error_code() -> None:
    server = Server(json_response(200, ENTRY), json_response(200, ENTRY))
    async with client_over(server) as client:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            current = await client.lookup.error_code("dataset_unknown")
        with pytest.warns(DfoDeprecationWarning, match="removed in 0.4.0") as caught:
            old = await client.lookup.code("dataset_unknown")  # ty: ignore[deprecated]
    assert old == current == Code("dataset_unknown", "No such dataset.", ENTRY)
    assert current.raw == ENTRY
    assert server.calls() == [f"GET {ORIGIN}/codes/dataset_unknown"] * 2
    (warning,) = caught
    assert (warning.filename, getattr(warning.message, "code", None)) == (
        __file__,
        "name_deprecated",
    )
