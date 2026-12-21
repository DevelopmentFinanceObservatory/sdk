"""The reply check (`tests/_replies.py`) and the hook on the client's transport
that applies it to every reply the client receives from a double."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator

import httpx2
import pytest

from dfo._core.errors import DfoError
from dfo._http.transport import JSON_BODY_MAX_BYTES, AsyncTransport
from dfo._sync._http.transport import Transport
from tests import _replies
from tests._v2_bodies import etag, problem, problem_body, version_facts

COMPONENT = "comp_" + "0" * 25 + "1"
DATASET = "spec_" + "1" * 32
VERSION = "cv_" + "3" * 32
JSON = {"content-type": "application/json"}


# The hook on the client's transport, which checks every reply it receives.
def _served(method: str, path: str, response: httpx2.Response) -> list[str]:
    """The kinds of violation `response` to `method path` gives, through the
    client's transport, as a test's double would serve it."""
    collector = _replies.COLLECTOR
    saved = list(collector.violations), set(collector.exempt)
    collector.reset()
    try:
        _send_sync(response, 10**7, method=method, path=path)
        return [violation.kind for violation in collector.violations]
    finally:
        collector.reset(saved[1])
        collector.violations.extend(saved[0])


def _component(**members: object) -> dict[str, object]:
    return {"id": COMPONENT, "kind": "line", "revision": 1, **members}


def _nodes(**members: object) -> dict[str, object]:
    node = {"id": "country/KEN", "kind": "place", "label": "Kenya", "origin": "base"}
    return {"mode": "batch", "items": [{**node, **members}]}


_READ = f"/v2/components/{COMPONENT}"


@pytest.mark.parametrize(
    ("method", "path", "response", "kinds"),
    [
        (
            "GET",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(200, json=_component(), headers={"ETag": etag(1)}),
            [],
        ),
        (
            "GET",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(200, json=_component(), headers={"ETag": '"rev-1"'}),
            ["header_value"],
        ),
        (
            "POST",
            "/v2/components",
            httpx2.Response(201, json=_component(source={"dataset": DATASET})),
            ["body_schema"],
        ),
        (
            "GET",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(410, json={"status": 410, "code": "component_withdrawn"}),
            ["content_type"],
        ),
        (
            "GET",
            f"/v2/components/{COMPONENT}",
            problem("component_withdrawn", status=404),
            ["problem_registry"],
        ),
        (
            "PATCH",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(201, json={}),
            ["undeclared_status"],
        ),
        (
            "PUT",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(200, json={}),
            ["undeclared_method"],
        ),
        ("GET", "/v2/nowhere/x", httpx2.Response(200, json={}), ["undeclared_path"]),
        ("GET", "/v2/nowhere/x", httpx2.Response(404), []),
        (
            "GET",
            f"/w/T01-run/v2/datasets/{DATASET}/versions/{VERSION}",
            httpx2.Response(200, json={"id": VERSION}),
            ["body_schema"] * 5,
        ),
        (
            "GET",
            f"/v2/datasets/{DATASET}/versions/{VERSION}",
            httpx2.Response(200, json=version_facts(DATASET, VERSION)),
            [],
        ),
        ("GET", "/api/v1/datasets", httpx2.Response(200, text="anything"), []),
        ("GET", "/api/v1/datasets/s/v/files/d", httpx2.Response(200, text="x"), []),
        (
            "GET",
            _READ,
            httpx2.Response(200, json=_component(cite={}), headers={"ETag": etag(1)}),
            ["body_schema"],
        ),
        (
            "GET",
            _READ,
            httpx2.Response(
                200,
                json=_component(payload={"rows": [], "chart": {}}),
                headers={"ETag": etag(1)},
            ),
            ["body_schema"],
        ),
        ("GET", "/v2/graph/node", httpx2.Response(200, json=_nodes()), []),
        (
            "GET",
            "/v2/graph/node",
            httpx2.Response(200, json=_nodes(detail={})),
            ["body_schema"],
        ),
        ("GET", _READ, problem("not_found", status=418), ["default_status"]),
        ("GET", _READ, problem("dataset_unknown"), ["problem_code"]),
        (
            "GET",
            _READ,
            httpx2.Response(
                404,
                headers={"content-type": "application/problem+json"},
                json=problem_body("not_found", status=500),
            ),
            ["problem_status", "problem_registry"],
        ),
        ("GET", _READ, problem("rate_limited"), []),
        (
            "GET",
            _READ,
            httpx2.Response(
                429,
                headers={"content-type": "application/problem+json"},
                json=problem_body("rate_limited"),
            ),
            ["missing_header"],
        ),
        (
            "GET",
            _READ,
            httpx2.Response(200, headers={"ETag": etag(1)}),
            ["content_type"],
        ),
        ("GET", _READ, httpx2.Response(404), ["content_type"]),
        ("GET", _READ, httpx2.Response(308), ["missing_header"]),
        (
            "GET",
            _READ,
            httpx2.Response(308, headers={"Location": f"/v2/components/{COMPONENT}"}),
            [],
        ),
    ],
    ids=[
        "on-contract",
        "weak-etag",
        "dataset-by-id",
        "problem-as-json",
        "registry-status",
        "status",
        "method",
        "path",
        "unknown-path-404",
        "prefixed-base",
        "facts",
        "v1",
        "v1-files-route",
        "removed-cite",
        "removed-chart",
        "node",
        "removed-node-detail",
        "status-only-default",
        "code-not-the-operations",
        "body-status-not-http",
        "common-code",
        "retry-without-retry-after",
        "empty-200",
        "empty-404",
        "redirect-without-location",
        "redirect",
    ],
)
def test_a_served_reply_is_checked_against_its_operation(
    method: str, path: str, response: httpx2.Response, kinds: list[str]
) -> None:
    assert _served(method, path, response) == kinds


def _object_level(
    document: dict[str, object], schema: dict[str, object], parts: tuple[str, ...]
) -> dict[str, object]:
    for part in parts:
        member = schema.get("properties", {})[part]  # type: ignore[union-attr]
        schema = _replies.Contract(document).resolve(member)  # type: ignore[arg-type]
    return schema


@pytest.mark.parametrize(
    ("name", "member"),
    [
        (name, member)
        for name, (members, _) in _replies.INTERIM_REMOVED.items()
        for member in members
    ],
)
def test_the_interim_list_holds_only_what_the_document_lets_through(
    name: str, member: tuple[str, ...]
) -> None:
    """Fails once the pinned document refuses the member itself: delete its entry."""
    document = json.loads(_replies.STRICT_CONTRACT.read_text(encoding="utf-8"))
    level = _object_level(
        document, document["components"]["schemas"][name], member[:-1]
    )
    assert member[-1] not in level.get("properties", {})
    assert level.get("additionalProperties") is not False
    assert level.get("unevaluatedProperties") is not False


def test_the_interim_list_leaves_the_extending_schemas_open() -> None:
    document = json.loads(_replies.STRICT_CONTRACT.read_text(encoding="utf-8"))
    closed = _replies.with_interim_removals(document)["components"]["schemas"]
    for name, (_, extenders) in _replies.INTERIM_REMOVED.items():
        for extender in extenders:
            assert f'"#/components/schemas/{name}"' not in json.dumps(closed[extender])
            assert f'"#/components/schemas/{name}_Interim_Open"' in json.dumps(
                closed[extender]
            )


class _Handwritten(httpx2.BaseTransport):
    """A double built without `MockTransport`, as any test may write one."""

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        body = json.dumps(_component(source={"dataset": DATASET})).encode()
        return httpx2.Response(201, headers=JSON, stream=httpx2.ByteStream(body))


class _AsyncHandwritten(httpx2.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return _Handwritten().handle_request(request)


def _seen(run: Callable[[], None]) -> list[str]:
    collector = _replies.COLLECTOR
    saved = list(collector.violations), set(collector.exempt)
    collector.reset()
    try:
        run()
        return [violation.kind for violation in collector.violations]
    finally:
        collector.reset(saved[1])
        collector.violations.extend(saved[0])


def test_the_client_checks_a_reply_however_the_double_was_made() -> None:
    request = httpx2.Request("POST", "https://dfo.test/v2/components")

    def run_sync() -> None:
        with Transport(
            base_url="https://dfo.test", api_key=False, http_transport=_Handwritten()
        ) as transport:
            transport._send(request, None, "a test", 10**7)

    async def send_async() -> None:
        async with AsyncTransport(
            base_url="https://dfo.test",
            api_key=False,
            http_transport=_AsyncHandwritten(),
        ) as transport:
            await transport._send(request, None, "a test", 10**7)

    assert _seen(run_sync) == ["body_schema"]
    assert _seen(lambda: asyncio.run(send_async())) == ["body_schema"]


class _Pieces(httpx2.SyncByteStream):
    """A body read from the connection, which the response does not hold whole."""

    def __init__(self, stream: httpx2.ByteStream) -> None:
        self._stream = stream

    def __iter__(self) -> Iterator[bytes]:
        yield from self._stream


class _Breaking(httpx2.SyncByteStream, httpx2.AsyncByteStream):
    """A body that sends one piece and then loses its connection."""

    def __iter__(self) -> Iterator[bytes]:
        yield b"{"
        raise httpx2.ReadError("the connection closed")

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self:
            yield piece


def _off_schema() -> httpx2.Response:
    return httpx2.Response(201, json=_component(source={"dataset": DATASET}))


# Each reply makes `_send` raise the code given, before it returns the reply.
@pytest.mark.parametrize(
    ("reply", "limit", "code", "kinds"),
    [
        (_off_schema, 10, "response_too_large", ["body_schema"]),
        (
            lambda: httpx2.Response(302, headers={"location": "javascript:void(0)"}),
            10**7,
            "unexpected_response",
            ["undeclared_status"],
        ),
        (
            lambda: httpx2.Response(
                201,
                headers={"content-type": "text/plain", "content-encoding": "gzip"},
                stream=httpx2.ByteStream(b"not gzip"),
            ),
            10**7,
            "unexpected_response",
            ["content_type"],
        ),
        (
            lambda: httpx2.Response(202, headers=JSON, stream=_Breaking()),
            10**7,
            "network_error",
            ["undeclared_status"],
        ),
    ],
    ids=["oversized", "bad-location", "undecodable", "broken-off"],
)
def test_a_reply_the_client_refuses_to_read_is_checked(
    reply: Callable[[], httpx2.Response], limit: int, code: str, kinds: list[str]
) -> None:
    def refused(response: httpx2.Response) -> None:
        with pytest.raises(DfoError) as caught:
            _send_sync(response, limit)
        assert caught.value.code == code

    async def refused_async() -> None:
        with pytest.raises(DfoError) as caught:
            await _send_async(reply(), limit)
        assert caught.value.code == code

    assert _seen(lambda: refused(reply())) == kinds
    assert _seen(lambda: asyncio.run(refused_async())) == kinds


@pytest.mark.parametrize("streamed", [False, True])
def test_a_refusal_past_the_size_limit_reports_its_size(streamed: bool) -> None:
    whole = problem("component_withdrawn", detail="x" * JSON_BODY_MAX_BYTES)
    size = len(whole.content)
    stream = httpx2.ByteStream(whole.content)
    reply = (
        httpx2.Response(
            whole.status_code, headers=whole.headers, stream=_Pieces(stream)
        )
        if streamed
        else whole
    )
    collector = _replies.COLLECTOR
    details: list[str] = []

    def run() -> None:
        _send_sync(reply, 10**7, method="GET", path=_READ)
        details.extend(violation.detail for violation in collector.violations)

    assert _seen(run) == ["body_too_large"]
    assert str(size) in details[0]


def _send_sync(
    response: httpx2.Response,
    limit: int,
    *,
    method: str = "POST",
    path: str = "/v2/components",
) -> None:
    with Transport(
        base_url="https://dfo.test",
        api_key=False,
        http_transport=httpx2.MockTransport(lambda request: response),
    ) as transport:
        request = httpx2.Request(method, f"https://dfo.test{path}")
        transport._send(request, None, "a test", limit)


async def _send_async(response: httpx2.Response, limit: int) -> None:
    async with AsyncTransport(
        base_url="https://dfo.test",
        api_key=False,
        http_transport=httpx2.MockTransport(lambda request: response),
    ) as transport:
        request = httpx2.Request("POST", "https://dfo.test/v2/components")
        await transport._send(request, None, "a test", limit)


@pytest.mark.parametrize(
    ("reason", "paths"),
    [
        ("a reason", ()),
        ("a reason", "GET /v2/jobs/x"),
        ("a reason", ("*",)),
        ("a reason", ("/v2/jobs/x",)),
        ("a reason", ("* /*",)),
        ("a reason", ("GET /*",)),
        ("a reason", ("GET /v2/jobs/x", "[A-Z]* /v2/*")),
        (" ", "*"),
    ],
    ids=[
        "no-paths",
        "bare-string",
        "star-in-a-list",
        "no-method",
        "every-method-and-path",
        "every-path",
        "every-method",
        "no-reason",
    ],
)
def test_a_marker_names_its_reason_and_the_requests_it_exempts(
    reason: str, paths: str | tuple[str, ...]
) -> None:
    with pytest.raises(ValueError, match="needs"):
        _replies.exemptions(reason, paths=paths)


def test_a_marker_exempts_the_requests_it_names_alone() -> None:
    collector = _replies.Collector()
    collector.reset(_replies.exemptions("a", paths=("PATCH /v2/components/*",)))
    collector.record("PATCH", _READ, httpx2.Response(200), b"")
    collector.record("GET", _READ, httpx2.Response(200), b"")
    assert collector.exempted == 1
    assert {violation.method for violation in collector.violations} == {"GET"}
    collector.reset(_replies.exemptions("a", paths="*"))
    collector.record("GET", _READ, httpx2.Response(200), b"")
    assert (collector.exempted, collector.violations) == (1, [])


@pytest.mark.off_contract("the closest marker", paths=("GET /v2/components/*",))
@pytest.mark.off_contract("a further marker", paths=("PATCH /v2/components/*",))
def test_the_markers_of_one_test_add_up() -> None:
    assert _replies.COLLECTOR.exempt == {
        "GET /v2/components/*",
        "PATCH /v2/components/*",
    }


def test_a_live_test_is_left_unchecked() -> None:
    collector = _replies.COLLECTOR
    saved = set(collector.exempt)
    collector.reset(live=True)
    try:
        response = httpx2.Response(200)
        collector.record("GET", f"/v2/components/{COMPONENT}", response, b"")
        assert (collector.checked, collector.violations) == (0, [])
    finally:
        collector.reset(saved)


def test_a_problem_takes_its_status_action_and_retry_after_from_the_registry() -> None:
    body = problem_body("rate_limited")
    assert (body["status"], body["action"], body["retry_after"]) == (429, "retry", 1)
    assert problem("rate_limited").headers["retry-after"] == "1"
    with pytest.raises(KeyError):
        problem_body("not_a_registered_code")


@pytest.mark.parametrize("value", [None, "report", "enforce", "off"])
def test_the_mode_defaults_to_enforce(value: str | None) -> None:
    environ = {} if value is None else {"DFO_REPLY_CHECK": value}
    assert _replies.mode(environ) == (value or "enforce")


def test_an_unknown_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="DFO_REPLY_CHECK"):
        _replies.mode({"DFO_REPLY_CHECK": "warn"})
