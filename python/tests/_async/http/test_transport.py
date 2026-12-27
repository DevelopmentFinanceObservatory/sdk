"""Tests for the transport: URLs, headers, retries, deadlines, keys and downloads.

`scripts/gen_sync.py` derives `tests/_sync/http/test_transport.py` from this file, so
the sync transport passes the same tests.
"""

import contextlib
import gzip
import json
import math
import socket
import ssl
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpcore2
import httpx2
import pytest

import dfo._http.transport as transport_module
from dfo._core import errors as _errors
from dfo._core.errors import (
    AuthenticationError,
    ContractError,
    DfoDeprecationWarning,
    DfoError,
    DfoTimeoutError,
    DfoWarning,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    QuotaExceededError,
    RateLimitError,
    ServerError,
)
from dfo._core.json_text import JSON_MAX_DEPTH
from dfo._core.refusals import trace_id_of
from dfo._core.timeouts import CLIENT_TIMEOUT, ClientSeconds
from dfo._http.transport import (
    CLIENT_IDENTITY,
    DEFAULT_BASE_URL,
    JSON_BODY_MAX_BYTES,
    USER_AGENT,
    AsyncTransport,
    BaseUrl,
    _DeadlineBackend,
    attempt_deadline,
    resolve_base_url,
)
from tests._fetch_support import (
    Body,
    silent_server,
    stalling_server,
    trickling_server,
)
from tests._v2_bodies import NEVER_RETRIED
from tests.rule_vectors import ids, vectors

pytestmark = pytest.mark.anyio

BASE = "https://api.example.org/api/v1"
KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe"
OTHER_KEY = "dfo_k_Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2Rr1Qq0Pp448bfc"
SIGNED = "https://storage.googleapis.com/bucket/object?X-Goog-Signature=redacted"
AUTH = "X-Serverless-Authorization"
FRAMES = "frames the message or the connection"

type Handler = Callable[[httpx2.Request], httpx2.Response]


class Timeline:
    """A clock and a sleep that advances it at once, recording each wait."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Recorder:
    """Serves queued responses and records the requests that took them."""

    def __init__(self, *responses: httpx2.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def problem(
    status: int, *, headers: dict[str, str | bytes] | None = None, **members: object
) -> httpx2.Response:
    return httpx2.Response(
        status,
        headers={"content-type": "application/problem+json", **(headers or {})},
        content=json.dumps({"status": status, **members}).encode(),
    )


def make(
    handler: Handler, timeline: Timeline | None = None, **options: object
) -> AsyncTransport:
    timeline = timeline or Timeline()
    options.setdefault("api_key", False)
    options.setdefault("base_url", BASE)
    return AsyncTransport(
        http_transport=httpx2.MockTransport(handler),
        sleep=timeline.sleep,
        clock=timeline.clock,
        **options,
    )


@pytest.fixture(autouse=True)
def fresh_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_errors, "_warned", set())


async def test_paths_resolve_under_the_base_url_and_server_urls_under_its_origin() -> (
    None
):
    recorder = Recorder(httpx2.Response(200), httpx2.Response(200))
    async with make(recorder) as transport:
        await transport.request("POST", "/search/resolve", json={"q": 1})
        poll = transport.origin_url("/api/datasets/operations/op_1")
        await transport.request("GET", poll)
    assert [str(request.url) for request in recorder.requests] == [
        "https://api.example.org/api/v1/search/resolve",
        "https://api.example.org/api/datasets/operations/op_1",
    ]
    assert json.loads(recorder.requests[0].content) == {"q": 1}


async def test_api_requests_carry_the_client_key_and_first_party_headers() -> None:
    calls = []

    async def provider() -> dict[str, str]:
        calls.append(1)
        return {"X-Serverless-Authorization": "Bearer id-token"}

    recorder = Recorder(httpx2.Response(200))
    async with make(
        recorder,
        api_key=KEY,
        headers={"x-dfo-caller": "data-mcp"},
        header_provider=provider,
    ) as transport:
        await transport.request("GET", "/datasets/schema")
    headers = recorder.requests[0].headers
    assert headers["user-agent"] == USER_AGENT
    assert USER_AGENT.startswith("dfo-python/")
    assert headers["x-dfo-client"] == CLIENT_IDENTITY
    assert headers["authorization"] == f"Bearer {KEY}"
    assert headers["x-dfo-caller"] == "data-mcp"
    assert headers["x-serverless-authorization"] == "Bearer id-token"
    assert calls == [1]


async def test_an_anonymous_transport_sends_no_authorization() -> None:
    recorder = Recorder(httpx2.Response(200))
    async with make(recorder, api_key=False) as transport:
        await transport.request("GET", "/datasets/schema")
    assert "authorization" not in recorder.requests[0].headers


async def test_a_url_off_the_api_origin_is_refused_before_sending() -> None:
    recorder = Recorder()
    async with make(recorder, api_key=KEY) as transport:
        for target in (SIGNED, "search/resolve"):
            with pytest.raises(InvalidRequestError) as caught:
                await transport.request("GET", target)
            assert caught.value.code == "invalid_argument"
    assert recorder.requests == []


@pytest.mark.parametrize(
    "path",
    ["/datasets/operations/../search/resolve", "/a/%2e%2E/b", "/./x", "/x/.."],
)
async def test_a_path_with_a_dot_segment_is_refused_before_sending(path: str) -> None:
    recorder = Recorder()
    async with make(recorder, api_key=KEY) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("GET", path)
    assert caught.value.code == "invalid_argument"
    assert recorder.requests == []


async def test_a_redirect_returns_unfollowed() -> None:
    recorder = Recorder(httpx2.Response(302, headers={"location": SIGNED}))
    async with make(recorder) as transport:
        response = await transport.request("GET", "/datasets/s/cv/files/sha256:ab")
    assert response.status_code == 302
    assert response.headers["location"] == SIGNED
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    ("url", "bare"),
    [
        (SIGNED, True),
        ("https://api.example.org/__e2e__/blob/bucket/object?sig=1", False),
    ],
    ids=["storage-host", "api-origin"],
)
async def test_download_is_bare_only_on_the_storage_host(url: str, bare: bool) -> None:
    calls = []

    async def provider() -> dict[str, str]:
        calls.append(1)
        return {"X-Serverless-Authorization": "Bearer id-token"}

    recorder = Recorder(httpx2.Response(200, content=b"PAR1"))
    async with make(
        recorder,
        api_key=KEY,
        headers={"x-dfo-principal": "someone"},
        header_provider=provider,
    ) as transport:
        assert await transport.download(url) == b"PAR1"
    headers = recorder.requests[0].headers
    assert str(recorder.requests[0].url) == url
    client_headers = {
        "authorization": headers.get("authorization"),
        "x-serverless-authorization": headers.get("x-serverless-authorization"),
        "x-dfo-principal": headers.get("x-dfo-principal"),
        "user-agent": headers.get("user-agent") == USER_AGENT,
        "x-dfo-client": headers.get("x-dfo-client"),
    }
    if bare:
        assert client_headers == dict.fromkeys(client_headers) | {"user-agent": False}
        assert calls == []
    else:
        assert client_headers == {
            "authorization": f"Bearer {KEY}",
            "x-serverless-authorization": "Bearer id-token",
            "x-dfo-principal": "someone",
            "user-agent": True,
            "x-dfo-client": CLIENT_IDENTITY,
        }
        assert calls == [1]


@pytest.mark.parametrize(
    "url",
    [
        "https://files.example.net/bucket/object",
        "http://storage.googleapis.com/bucket/object",
        "https://api.example.org.evil.net/blob",
    ],
)
async def test_a_download_off_the_api_and_the_storage_host_is_refused(
    url: str,
) -> None:
    recorder = Recorder()
    async with make(recorder, api_key=KEY) as transport:
        with pytest.raises(ContractError) as caught:
            await transport.download(url)
    assert caught.value.code == "contract_violation"
    assert recorder.requests == []


@pytest.mark.parametrize(
    "url",
    ["//api.example.org/api/x", "/api/x\r\nHost: evil"],
    ids=["scheme-relative", "control"],
)
async def test_a_server_url_the_shared_rule_refuses_is_a_contract_violation(
    url: str,
) -> None:
    async with make(Recorder()) as transport:
        assert transport.origin_url("/api/x") == "https://api.example.org/api/x"
        with pytest.raises(ContractError) as caught:
            transport.origin_url(url)
    assert caught.value.code == "contract_violation"


@pytest.mark.parametrize(
    "url",
    [f"https://elsewhere.example/{KEY}/" + "x" * 2000, f"/api/../{KEY}/" + "x" * 2000],
    ids=["off-origin", "dot-segment"],
)
async def test_a_refused_server_url_is_quoted_capped_and_redacted(url: str) -> None:
    async with make(Recorder(), api_key=KEY) as transport:
        with pytest.raises(ContractError) as caught:
            transport.origin_url(url)
    assert KEY not in str(caught.value)
    assert "[redacted]" in str(caught.value)
    assert len(str(caught.value)) < 1200


@pytest.mark.parametrize(
    ("base_url", "url", "resolved"),
    [
        (
            "https://api.example.org:443/api",
            "https://api.example.org/api/x",
            "https://api.example.org/api/x",
        ),
        (
            "https://API.Example.org./api",
            "https://api.example.org/api/x",
            "https://api.example.org/api/x",
        ),
        ("http://localhost:80/api", "http://LOCALHOST/api/x", "http://localhost/api/x"),
        ("http://localhost:8080/api", "/api/x", "http://localhost:8080/api/x"),
    ],
    ids=["base-default-port", "base-dot", "http-80", "base-port"],
)
async def test_a_server_url_resolves_on_the_base_urls_origin(
    base_url: str, url: str, resolved: str
) -> None:
    async with make(Recorder(), base_url=base_url) as transport:
        assert transport.origin_url(url) == resolved


@pytest.mark.parametrize(
    ("seconds", "read"), [(None, 30.0), (1800.0, 30.0), (5.0, 5.0)]
)
async def test_a_download_waits_30_s_at_most_per_phase_or_until_the_deadline(
    seconds: float | None, read: float
) -> None:
    timeline = Timeline()
    recorder = Recorder(httpx2.Response(200, content=b"PAR1"))
    async with make(recorder, timeline, attempt_timeout=30.0) as transport:
        await transport.download(SIGNED, deadline=transport.deadline(seconds))
    timeouts = recorder.requests[0].extensions["timeout"]
    assert timeouts == {"connect": read, "read": read, "write": read, "pool": read}


async def test_a_download_that_stalls_fails_retryably_as_a_network_fault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real sockets, since httpcore2 times each network read; under a second.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(transport_module, "DOWNLOAD_STALL_S", 0.4)
    with stalling_server(first_chunk_after=0.1) as origin:
        async with AsyncTransport(
            api_key=False, base_url=origin, max_retries=0
        ) as transport:
            start = time.monotonic()
            with pytest.raises(NetworkError) as caught:
                await transport.download(f"{origin}/files/a")
            elapsed = time.monotonic() - start
    assert (caught.value.code, caught.value.retryable) == ("network_error", True)
    # The first chunk resets the bound, so the stall ends 0.4 s after it.
    assert 0.45 < elapsed < 0.8


async def test_a_download_whose_tls_handshake_never_answers_fails_at_the_stall_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real sockets: the server takes the TCP connection and never answers the
    # client's hello. It closes after 3 s, so an unbounded handshake fails late.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(transport_module, "DOWNLOAD_STALL_S", 0.4)
    with silent_server(close_after=3.0) as origin:
        async with AsyncTransport(
            api_key=False, base_url=origin, max_retries=0
        ) as transport:
            start = time.monotonic()
            with pytest.raises(NetworkError) as caught:
                await transport.download(f"{origin}/files/a")
            elapsed = time.monotonic() - start
    assert (caught.value.code, caught.value.retryable) == ("network_error", True)
    assert 0.35 < elapsed < 1.0


async def test_a_files_route_body_reads_past_the_attempt_timeout_while_bytes_arrive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real sockets: six chunks 0.1 s apart, 0.6 s in all, past the 0.3 s attempt
    # timeout and never 0.3 s without a byte.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(transport_module, "DOWNLOAD_STALL_S", 0.3)
    with trickling_server(chunks=6, every=0.1) as origin:
        async with AsyncTransport(
            api_key=False,
            base_url=origin,
            data_api="v1",
            attempt_timeout=0.3,
            max_retries=0,
        ) as transport:
            response = await transport.request("GET", "/files/a", file=True)
    assert response.content == bytes(range(6))


async def test_a_files_route_body_that_stalls_fails_retryably_at_the_stall_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real sockets; the attempt timeout of 5 s would end the read far later.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(transport_module, "DOWNLOAD_STALL_S", 0.4)
    with stalling_server(first_chunk_after=0.1) as origin:
        async with AsyncTransport(
            api_key=False,
            base_url=origin,
            data_api="v1",
            attempt_timeout=5.0,
            max_retries=0,
        ) as transport:
            start = time.monotonic()
            with pytest.raises(NetworkError) as caught:
                await transport.request("GET", "/files/a", file=True)
            elapsed = time.monotonic() - start
    assert (caught.value.code, caught.value.retryable) == ("network_error", True)
    assert 0.45 < elapsed < 1.0


@pytest.mark.parametrize("single_attempt", [False, True], ids=["deadline", "single"])
async def test_a_files_route_body_that_keeps_trickling_ends_at_its_bound(
    monkeypatch: pytest.MonkeyPatch, *, single_attempt: bool
) -> None:
    # Real sockets: a byte every 0.05 s for 2 s, never a stall of the 1 s bound.
    # The call's 0.3 s deadline ends it, or, for a `single_attempt` copy with no
    # deadline, as a build read done at its deadline downloads, the attempt timeout.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(transport_module, "DOWNLOAD_STALL_S", 1.0)
    with trickling_server(chunks=40, every=0.05) as origin:
        async with AsyncTransport(
            api_key=False,
            base_url=origin,
            data_api="v1",
            attempt_timeout=0.3 if single_attempt else 5.0,
            max_retries=0,
        ) as transport:
            client = transport.single_attempt() if single_attempt else transport
            deadline = None if single_attempt else transport.now() + 0.3
            start = time.monotonic()
            with pytest.raises(DfoTimeoutError) as caught:
                await client.request("GET", "/files/a", deadline=deadline, file=True)
            elapsed = time.monotonic() - start
    assert caught.value.code == "deadline_exceeded"
    assert 0.25 < elapsed < 1.0


async def test_a_body_that_stalls_after_its_first_chunk_raises_at_the_attempt_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real sockets, since httpcore2 times each network read; under a second.
    monkeypatch.setenv("NO_PROXY", "*")
    with stalling_server(first_chunk_after=0.4) as origin:
        async with AsyncTransport(
            api_key=False,
            base_url=origin,
            data_api="v1",
            attempt_timeout=0.6,
            max_retries=0,
        ) as transport:
            start = time.monotonic()
            with pytest.raises(DfoTimeoutError) as caught:
                await transport.request("GET", "/datasets/schema")
            elapsed = time.monotonic() - start
    assert (caught.value.code, caught.value.retryable) == ("deadline_exceeded", True)
    assert 0.55 < elapsed < 0.85


async def test_a_body_that_stalls_through_an_environment_proxy_raises_at_the_attempt_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The stalling server stands in for the proxy, so the request crosses the
    # proxy pool the environment names.
    for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "REQUEST_METHOD"):
        monkeypatch.delenv(name, raising=False)
    with stalling_server(first_chunk_after=0.4) as proxy:
        monkeypatch.setenv("HTTP_PROXY", proxy)
        monkeypatch.setenv("http_proxy", proxy)
        async with AsyncTransport(
            api_key=False,
            base_url="http://api.example.org/api/v1",
            attempt_timeout=0.6,
            max_retries=0,
        ) as transport:
            start = time.monotonic()
            with pytest.raises(DfoTimeoutError) as caught:
                await transport.request("GET", "/datasets/schema")
            elapsed = time.monotonic() - start
    assert (caught.value.code, caught.value.retryable) == ("deadline_exceeded", True)
    assert 0.55 < elapsed < 0.85


@contextmanager
def keep_alive_server() -> Iterator[tuple[str, list[int]]]:
    """Serve `{}` to every request over HTTP/1.1, keeping each connection open.

    Yields:
        The server's `http://127.0.0.1:<port>`, and a list that gains a 1 for
        each connection it accepts.
    """
    accepted: list[int] = []
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(5)

    def serve(connection: socket.socket) -> None:
        with connection:
            while connection.recv(65536):
                connection.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\n{}")

    def accept() -> None:
        with contextlib.suppress(OSError):
            while True:
                connection, _ = listener.accept()
                accepted.append(1)
                threading.Thread(target=serve, args=(connection,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}", accepted
    finally:
        listener.close()


async def test_a_read_response_returns_its_connection_to_the_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_PROXY", "*")
    with keep_alive_server() as (origin, accepted):
        async with AsyncTransport(
            api_key=False, base_url=origin, data_api="v1"
        ) as transport:
            for _ in range(3):
                await transport.request("GET", "/datasets/schema")
    assert len(accepted) == 1


class Stream(httpcore2.AsyncNetworkStream):
    """A connection that records the timeout each operation is given."""

    def __init__(self, timeouts: list[tuple[str, float | None]]) -> None:
        self.timeouts = timeouts

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        self.timeouts.append(("read", timeout))
        return b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.timeouts.append(("write", timeout))

    async def aclose(self) -> None:
        pass

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        self.timeouts.append(("tls", timeout))
        return self


class Backend(httpcore2.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.timeouts: list[tuple[str, float | None]] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: object = None,
    ) -> httpcore2.AsyncNetworkStream:
        self.timeouts.append(("connect", timeout))
        return Stream(self.timeouts)


async def test_each_network_operation_waits_at_most_the_time_left_on_the_attempt() -> (
    None
):
    timeline = Timeline()
    inner = Backend()
    backend = _DeadlineBackend(inner)
    with attempt_deadline(timeline.clock, 1010.0):
        stream = await backend.connect_tcp("api.example.org", 443, timeout=30.0)
        timeline.advance(2)
        stream = await stream.start_tls(ssl.create_default_context(), timeout=30.0)
        timeline.advance(2)
        await stream.write(b"GET", timeout=None)
        await stream.read(1, timeout=3.0)
        timeline.advance(5)
        await stream.read(1, timeout=30.0)
        timeline.advance(1)
        with pytest.raises(httpcore2.ReadTimeout):
            await stream.read(1, timeout=30.0)
        with pytest.raises(httpcore2.WriteTimeout):
            await stream.write(b"GET", timeout=30.0)
    await stream.read(1, timeout=30.0)
    assert inner.timeouts == [
        ("connect", 10.0),
        ("tls", 8.0),
        ("write", 6.0),
        ("read", 3.0),
        ("read", 1.0),
        ("read", 30.0),
    ]


async def test_a_failed_download_is_not_retried() -> None:
    recorder = Recorder(httpx2.Response(403), httpx2.Response(200))
    async with make(recorder) as transport:
        with pytest.raises(ServerError) as caught:
            await transport.download(SIGNED)
    assert (caught.value.status, caught.value.code) == (403, "download_failed")
    assert len(recorder.requests) == 1


async def test_a_retryable_refusal_backs_off_then_succeeds() -> None:
    timeline = Timeline()
    recorder = Recorder(
        problem(503, code="upstream_unavailable", retryable=True),
        problem(503, code="upstream_unavailable", retryable=True),
        httpx2.Response(200),
    )
    async with make(recorder, timeline) as transport:
        response = await transport.request("GET", "/datasets/schema")
    assert response.status_code == 200
    assert timeline.sleeps == [0.5, 1.0]


@pytest.mark.parametrize("code", ["internal_error", None], ids=["coded", "codeless"])
async def test_retryable_false_outranks_a_retryable_status(code: str | None) -> None:
    timeline = Timeline()
    members = (
        {"retryable": False} if code is None else {"code": code, "retryable": False}
    )
    recorder = Recorder(problem(503, **members))
    async with make(recorder, timeline) as transport:
        with pytest.raises(ServerError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert caught.value.retryable is False
    assert timeline.sleeps == []


async def test_a_problem_document_fills_the_error() -> None:
    body = {
        "type": "/codes/spec_not_found",
        "title": "Spec not found",
        "detail": "No spec spec_1.",
        "code": "spec_not_found",
        "trace_id": "trace-1",
        "retryable": False,
    }
    recorder = Recorder(problem(404, **body))
    async with make(recorder) as transport:
        with pytest.raises(NotFoundError) as caught:
            await transport.request("GET", "/datasets/spec_1")
    error = caught.value
    assert (error.code, error.status, error.detail, error.trace_id) == (
        "spec_not_found",
        404,
        "No spec spec_1.",
        "trace-1",
    )
    assert error.docs_url == "https://api.example.org/codes/spec_not_found"
    assert error.problem == {"status": 404, **body}


@pytest.mark.parametrize(
    ("response", "trace_id"),
    [
        (httpx2.Response(502, text="<html>Bad gateway</html>"), "trace-header"),
        (problem(500, code="internal_error", retryable=False), "trace-header"),
        (
            problem(500, code="internal_error", retryable=False, trace_id="in-body"),
            "in-body",
        ),
        (problem(500, retryable=False, trace_id="in-body"), "in-body"),
        (problem(500, code="internal_error", trace_id=""), "trace-header"),
        (problem(500, code="internal_error", trace_id=7), "trace-header"),
        (problem(500, code="internal_error", trace_id="a b\tc"), "trace-header"),
        (
            problem(500, code="internal_error", headers={"x-dfo-trace-id": "a b"}),
            None,
        ),
    ],
    ids=[
        "no-body-code",
        "problem-without-trace",
        "problem-trace",
        "codeless-problem-trace",
        "empty-trace",
        "trace-not-a-string",
        "trace-not-a-token",
        "header-not-a-token",
    ],
)
async def test_a_refusal_takes_its_trace_id_from_the_header_when_the_body_has_none(
    response: httpx2.Response, trace_id: str | None
) -> None:
    response.headers.setdefault("x-dfo-trace-id", "trace-header")
    async with make(Recorder(response), max_retries=0) as transport:
        with pytest.raises(ServerError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert caught.value.trace_id == trace_id


@pytest.mark.parametrize(
    "headers",
    [
        {"content-type": "application/problem+json"},
        {"content-type": "application/json; charset=utf-8"},
        {"content-type": "Application/Problem+JSON"},
        {"content-type": "application/x-ndjson"},
        {"content-type": "application/vnd.api+json"},
        {"content-type": "text/plain"},
        {},
    ],
    ids=["problem", "json", "upper-case", "ndjson", "vendor", "text", "none"],
)
async def test_a_refusal_body_is_a_problem_document_whatever_its_media_type(
    headers: dict[str, str],
) -> None:
    refused = httpx2.Response(
        404,
        headers=headers,
        content=json.dumps({"code": "spec_not_found", "status": 404}).encode(),
    )
    async with make(Recorder(refused)) as transport:
        with pytest.raises(NotFoundError) as caught:
            await transport.request("GET", "/datasets/spec_1")
    assert caught.value.code == "spec_not_found"


async def test_a_refusal_carries_its_issues_and_alternatives() -> None:
    issue = {"pointer": "/input/parts/0", "code": "role_incompatible", "detail": "No."}
    nigeria = {"ref": "country/NGA", "label": "Nigeria"}
    refusal = problem(
        422,
        code="role_incompatible",
        issues=[issue, "not an object"],
        alternatives=[nigeria, {"ref": "country/GHA"}, 7],
    )
    async with make(
        Recorder(refusal, problem(422, code="request_invalid"))
    ) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("POST", "/datasets", json={})
        with pytest.raises(InvalidRequestError) as bare:
            await transport.request("POST", "/datasets", json={})
    assert (caught.value.issues, caught.value.alternatives) == ((issue,), (nigeria,))
    assert (bare.value.issues, bare.value.alternatives) == ((), ())


async def test_an_unknown_code_maps_on_its_status() -> None:
    recorder = Recorder(problem(422, code="a_code_from_the_future", detail="No."))
    async with make(recorder) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("POST", "/datasets", json={})
    assert caught.value.code == "a_code_from_the_future"


@pytest.mark.parametrize(
    ("body", "raised"),
    [
        ({"code": "rate_limited"}, "rate_limited"),
        ({"code": "a_code_from_the_future"}, "contract_violation"),
        ({"code": "rate_limited", "kind": "answer"}, None),
        ({"code": 7}, None),
        ([{"code": "rate_limited"}], None),
    ],
    ids=["known-code", "unknown-code", "has-kind", "code-not-a-string", "not-object"],
)
async def test_a_success_body_is_a_problem_document_with_a_string_code_and_no_kind(
    body: object, raised: str | None
) -> None:
    response = httpx2.Response(200, json=body)
    response.request = httpx2.Request("POST", f"{BASE}/search/resolve")
    async with make(Recorder()) as transport:
        error = transport.success_problem(response, body)
    assert (None if error is None else error.code) == raised


@pytest.mark.parametrize(
    ("response", "text"),
    [
        (problem(422, code="query\ntoo_long"), "query\ntoo_long"),
        (problem(422, code="Query Too Long"), "Query Too Long"),
        (problem(422, code="a" * 65), "a" * 65),
        (problem(422, code="Query Too Long", detail="No."), "No."),
    ],
    ids=["control", "spaced", "too-long", "detail-first"],
)
async def test_text_in_a_codes_place_that_is_not_snake_case_is_no_code(
    response: httpx2.Response, text: str
) -> None:
    async with make(Recorder(response)) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("POST", "/datasets", json={})
    assert (caught.value.code, caught.value.detail) == (
        "refusal_without_code",
        f"HTTP 422 with no refusal code: {text}",
    )


async def test_a_request_can_turn_retries_off() -> None:
    recorder = Recorder(problem(504, code="internal_error", retryable=True))
    async with make(recorder) as transport:
        with pytest.raises(ServerError):
            await transport.request("POST", "/datasets", json={}, max_retries=0)
    assert len(recorder.requests) == 1


async def test_a_wait_past_the_deadline_raises_at_once() -> None:
    timeline = Timeline()
    limited = httpx2.Response(429, headers={"Retry-After": "30"})
    recorder = Recorder(limited)
    async with make(recorder, timeline) as transport:
        with pytest.raises(RateLimitError):
            await transport.request(
                "GET", "/datasets/schema", deadline=transport.deadline(10)
            )
    assert timeline.sleeps == []


@pytest.mark.parametrize("given", [True, False], ids=["call", "client"])
async def test_each_attempt_is_clamped_to_the_deadline(given: bool) -> None:
    # A request given no deadline takes one from the transport's timeout.
    timeline = Timeline()
    recorder = Recorder(problem(503, retryable=True), httpx2.Response(200))
    client_timeout = None if given else 10.0
    async with make(
        recorder, timeline, timeout=client_timeout, attempt_timeout=30.0
    ) as transport:
        if given:
            await transport.request(
                "GET", "/datasets/schema", deadline=transport.deadline(10)
            )
        else:
            await transport.request("GET", "/datasets/schema")
    timeouts = [request.extensions["timeout"]["read"] for request in recorder.requests]
    assert timeouts == [10.0, 9.5]


# A passed deadline outranks the call's own invalid headers.
@pytest.mark.parametrize(
    "headers", [None, {AUTH: "a\r\nX-Evil: 1"}], ids=["valid", "invalid-headers"]
)
async def test_a_passed_deadline_raises_a_timeout_error(
    headers: dict[str, str] | None,
) -> None:
    timeline = Timeline()
    recorder = Recorder()
    async with make(recorder, timeline) as transport:
        deadline = transport.deadline(5)
        timeline.now += 6
        with pytest.raises(DfoTimeoutError) as caught:
            await transport.request(
                "GET", "/datasets/schema", headers=headers, deadline=deadline
            )
    assert isinstance(caught.value, TimeoutError)
    assert caught.value.code == "deadline_exceeded"
    assert recorder.requests == []


@pytest.mark.parametrize(
    ("refusal", "error", "sleeps"),
    [
        (
            problem(
                429, code="rate_limited", retryable=True, headers={"Retry-After": "7"}
            ),
            RateLimitError,
            [7.0, 7.0],
        ),
        (
            problem(
                429,
                code="caller_over_share",
                retryable=True,
                headers={"Retry-After": "3"},
            ),
            ServerError,
            [3.0, 3.0],
        ),
    ],
    ids=["rate-limited-with-retry-after", "caller-over-share-with-retry-after"],
)
async def test_a_refusal_that_repeats_raises_once_the_retries_run_out(
    refusal: httpx2.Response, error: type[Exception], sleeps: list[float]
) -> None:
    timeline = Timeline()
    recorder = Recorder(refusal, refusal, refusal)
    async with make(recorder, timeline) as transport:
        with pytest.raises(error):
            await transport.request("GET", "/datasets/schema")
    assert timeline.sleeps == sleeps


async def test_connection_failures_retry_then_raise_a_network_error() -> None:
    timeline = Timeline()
    recorder = Recorder(*(httpx2.ConnectError("refused") for _ in range(3)))
    async with make(recorder, timeline) as transport:
        with pytest.raises(NetworkError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert isinstance(caught.value, ConnectionError)
    assert isinstance(caught.value.__cause__, httpx2.ConnectError)
    assert caught.value.code == "network_error"
    assert timeline.sleeps == [0.5, 1.0]


# The message names what ran out: the attempt's own bound, or the deadline that
# cut the attempt short, which the call or the client's `timeout` set.
@pytest.mark.parametrize(
    ("timeout", "deadline", "ran_out"),
    [
        (None, None, "one attempt ran past the client's attempt_timeout of 30 s"),
        (None, 10.0, "the call's timeout passed"),
        (10.0, None, "the client's timeout passed"),
        (10.0, "client", "the client's timeout passed"),
    ],
    ids=["attempt", "call", "client", "client-deadline"],
)
async def test_a_timed_out_attempt_raises_a_timeout_error(
    timeout: float | None, deadline: float | str | None, ran_out: str
) -> None:
    recorder = Recorder(httpx2.ReadTimeout("slow"))
    async with make(recorder, max_retries=0, timeout=timeout) as transport:
        # Pinning, cards and history set their deadline from the client's timeout.
        given = (
            {}
            if deadline is None
            else {
                "deadline": transport.deadline(
                    transport.timeout if deadline == "client" else float(deadline)
                )
            }
        )
        with pytest.raises(DfoTimeoutError) as caught:
            await transport.request("GET", "/datasets/schema", **given)
    assert isinstance(caught.value, TimeoutError)
    assert caught.value.code == "deadline_exceeded"
    assert f"timed out; {ran_out} [" in str(caught.value)


@pytest.mark.parametrize("second", [200, 401], ids=["answered", "refused-again"])
async def test_a_401_with_a_changed_key_is_sent_once_more_at_once(second: int) -> None:
    # No wait and no retry spent: the resend happens even with no retries left.
    keys = [KEY, OTHER_KEY, KEY]
    reply = problem(401, code="key_invalid") if second == 401 else httpx2.Response(200)
    recorder = Recorder(problem(401, code="key_invalid"), reply)
    timeline = Timeline()
    transport = make(recorder, timeline, api_key=lambda: keys.pop(0), max_retries=0)
    async with transport:
        if second == 401:
            with pytest.raises(AuthenticationError):
                await transport.request("GET", "/datasets/schema")
        else:
            await transport.request("GET", "/datasets/schema")
    sent = [request.headers["authorization"] for request in recorder.requests]
    assert sent == [f"Bearer {KEY}", f"Bearer {OTHER_KEY}"]
    assert timeline.sleeps == []


async def test_a_401_whose_key_lookup_fails_raises_the_401() -> None:
    calls = []

    def lookup() -> str:
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("token service down")
        return KEY

    recorder = Recorder(problem(401, code="key_revoked", detail="Revoked."))
    async with make(recorder, api_key=lookup) as transport:
        with pytest.raises(AuthenticationError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert caught.value.code == "key_revoked"
    assert isinstance(caught.value.__cause__, RuntimeError)
    assert (len(calls), len(recorder.requests)) == (2, 1)
    assert transport.key.key is not None


async def test_a_401_with_the_same_key_raises() -> None:
    recorder = Recorder(problem(401, code="key_invalid", detail="Unknown key."))
    async with make(recorder, api_key=KEY) as transport:
        with pytest.raises(AuthenticationError):
            await transport.request("GET", "/datasets/schema")
    assert len(recorder.requests) == 1


async def test_deprecation_and_server_warnings_show_once_per_process() -> None:
    marked = {
        "Deprecation": "@1767225600",
        "Sunset": "Thu, 31 Dec 2026 00:00:00 GMT",
        "x-dfo-warning": "Anonymous builds share a small quota; create a free key.",
    }
    recorder = Recorder(*(httpx2.Response(200, headers=marked) for _ in range(3)))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with make(recorder) as transport:
            await transport.request("GET", "/datasets/schema")
            await transport.request("GET", "/datasets/schema")
        async with make(recorder) as other:
            await other.request("GET", "/datasets/schema")
    categories = sorted(type(warning.message).__name__ for warning in caught)
    assert categories == ["DfoDeprecationWarning", "DfoWarning"]
    texts = [str(warning.message) for warning in caught]
    assert f"{marked['x-dfo-warning']} [server_warning]" in texts
    assert issubclass(DfoDeprecationWarning, DfoWarning)


async def test_server_text_loses_terminal_and_bidi_controls() -> None:
    steer = "\x1b]0;PWNED\x07\x1b[2J"
    detail = f"Bad{steer}\u202e\x9b input."
    refusal = problem(400, code="request_invalid", detail=detail)
    refusal.headers["x-dfo-warning"] = f"Quota{steer} low."
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with make(Recorder(refusal)) as transport:
            with pytest.raises(InvalidRequestError) as refused:
                await transport.request("GET", "/datasets/schema")
    texts = [str(refused.value), refused.value.detail, str(caught[0].message)]
    assert texts == [
        "Bad]0;PWNED[2J input. [request_invalid]",
        "Bad]0;PWNED[2J input.",
        "Quota]0;PWNED[2J low. [server_warning]",
    ]


@pytest.mark.parametrize(
    ("base_url", "type_", "docs_url"),
    [
        (
            BASE,
            "/codes/request_invalid",
            "https://api.example.org/codes/request_invalid",
        ),
        (
            BASE,
            "https://API.example.org:443/codes/x",
            "https://api.example.org/codes/x",
        ),
        (BASE, "//api.example.org/codes/x", None),
        (BASE, "https://docs.example.net/e/x", None),
        (BASE, "javascript:alert(1)", None),
        (BASE, "http://api.example.org/codes/x", None),
        (BASE, "http://[::1", None),
        (BASE, "https://api.example.org/\x1b[2J", None),
        ("http://localhost:8080/api", "/codes/x", "http://localhost:8080/codes/x"),
    ],
    ids=[
        "relative",
        "same-origin",
        "scheme-relative",
        "foreign",
        "javascript",
        "http",
        "unparsable",
        "control",
        "http-api",
    ],
)
async def test_docs_url_is_a_page_on_the_api_origin_or_none(
    base_url: str, type_: str, docs_url: str | None
) -> None:
    refusal = problem(400, code="request_invalid", type=type_)
    async with make(Recorder(refusal), base_url=base_url) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert caught.value.docs_url == docs_url


async def test_with_options_shares_the_pool_and_only_the_owner_closes_it() -> None:
    timeline = Timeline()
    recorder = Recorder(problem(503, retryable=True), httpx2.Response(200))
    transport = make(recorder, timeline)
    quick = transport.with_options(max_retries=0, attempt_timeout=5.0)
    with pytest.raises(ServerError):
        await quick.request("GET", "/datasets/schema")
    await quick.aclose()
    response = await transport.request("GET", "/datasets/schema")
    assert response.status_code == 200
    assert (quick.max_retries, quick.attempt_timeout) == (0, 5.0)
    assert (transport.max_retries, transport.attempt_timeout) == (2, 30.0)
    await transport.aclose()
    for call in (
        lambda: transport.request("GET", "/datasets/schema"),
        lambda: quick.download(SIGNED),
    ):
        with pytest.raises(InvalidRequestError, match="closed") as caught:
            await call()
        assert caught.value.code == "invalid_argument"
    assert len(recorder.requests) == 2


@pytest.mark.parametrize(
    ("retry_after", "wait"),
    [
        ("Wed, 21 Oct 2015 07:28:00 GMT", 0.0),
        (" 3 ", 3.0),
        ("60", 60.0),
        ("soon", 0.5),
        ("", 0.5),
        ("\u00b2", 0.5),
        ("-5", 0.5),
        ("1.5", 0.5),
        ("Wednesday, 21-Oct-15 07:28:00 GMT", 0.5),
        ("Wed, 31 Feb 2015 07:28:00 GMT", 0.5),
    ],
)
async def test_retry_after_as_seconds_a_date_or_unreadable(
    retry_after: str, wait: float
) -> None:
    timeline = Timeline()
    # Latin-1, as a header's bytes reach the client.
    header = [(b"Retry-After", retry_after.encode("latin-1"))]
    busy = httpx2.Response(503, headers=header, text="Busy")
    recorder = Recorder(busy, httpx2.Response(200))
    async with make(recorder, timeline) as transport:
        await transport.request("GET", "/datasets/schema")
    assert timeline.sleeps == [wait]


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx2.Response(404, text="<html>gone</html>"), "refusal_without_code"),
        (
            problem(404, code="not_found", detail="No route exists for the path."),
            "not_found",
        ),
        (problem(404, code="spec_not_found", detail="No spec."), "spec_not_found"),
    ],
    ids=["not-json", "route-answered-not-found", "unknown-id"],
)
async def test_only_a_404_without_a_code_names_the_request_as_unmatched(
    response: httpx2.Response, code: str
) -> None:
    async with make(Recorder(response)) as transport:
        with pytest.raises(NotFoundError) as caught:
            await transport.request("GET", "/datasets/spec_1")
    named = f"GET {BASE}/datasets/spec_1 matched no route; check base_url"
    assert caught.value.code == code
    assert (named in str(caught.value)) == (code == "refusal_without_code")
    assert named not in (caught.value.detail or "")


@pytest.mark.parametrize(
    ("response", "names_v1"),
    [
        (httpx2.Response(404, text="<html>gone</html>"), True),
        (httpx2.Response(404, json={"detail": "Not Found"}), True),
        (problem(404, code="not_found", detail="No route exists for the path."), True),
        (
            problem(404, code="not_found", action="stop", detail="No such dataset."),
            False,
        ),
    ],
    ids=["not-json", "no-code", "v1-problem", "v2-problem"],
)
@pytest.mark.off_contract(
    "a server that does not serve /v2", paths=("GET /v2/datasets/*",)
)
async def test_a_404_from_a_server_without_v2_names_the_v1_setting(
    response: httpx2.Response, names_v1: bool
) -> None:
    async with make(Recorder(response), base_url="https://api.example.org/v2") as sent:
        with pytest.raises(NotFoundError) as caught:
            await sent.request("GET", f"{sent.v2_base_url}/datasets/spec_1")
    assert ('data_api="v1"' in str(caught.value)) == names_v1


@pytest.mark.parametrize(
    "options",
    [
        {"timeout": 0},
        {"timeout": -1},
        {"timeout": math.nan},
        {"timeout": math.inf},
        {"timeout": True},
        {"timeout": "30"},
        {"attempt_timeout": 0},
        {"attempt_timeout": math.inf},
        {"attempt_timeout": None},
        {"attempt_timeout": True},
        {"max_retries": -1},
        {"max_retries": 11},
        {"max_retries": 1.5},
        {"max_retries": math.inf},
        {"max_retries": True},
        {"max_retries": None},
    ],
)
async def test_invalid_options_are_refused(options: dict[str, object]) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        make(Recorder(), **options)
    assert caught.value.code == "invalid_argument"
    if None in options.values():
        return  # with_options keeps a limit passed as None
    with pytest.raises(InvalidRequestError) as copied:
        make(Recorder()).with_options(**options)  # ty: ignore[invalid-argument-type]
    assert copied.value.code == "invalid_argument"


@pytest.mark.parametrize("seconds", [math.nan, math.inf, 0, -1, True])
async def test_a_call_timeout_that_is_not_a_finite_positive_number_is_refused(
    seconds: float,
) -> None:
    async with make(Recorder()) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            transport.deadline(seconds)
    assert caught.value.code == "invalid_argument"


@pytest.mark.parametrize("variable", ["HTTPS_PROXY", "ALL_PROXY"])
async def test_a_proxy_of_another_scheme_is_refused(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "ftp://proxy:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    with pytest.raises(InvalidRequestError) as caught:
        AsyncTransport(api_key=False, base_url=BASE)
    assert caught.value.code == "proxy_invalid"
    assert isinstance(caught.value, ValueError)


async def test_a_call_bound_says_whether_it_is_the_clients() -> None:
    # A timeout message names the client's `timeout` or the call's by this type.
    async with make(Recorder(), timeout=20.0) as transport:
        bounds = [transport.call_timeout(each) for each in (CLIENT_TIMEOUT, 20.0)]
    assert bounds == [20.0, 20.0]
    assert [type(bound) for bound in bounds] == [ClientSeconds, float]


@pytest.mark.parametrize(
    "base_url",
    [
        "",
        "ftp://api.example.org/api",
        "api.example.org/api",
        "https://alice:pw@api.example.org/api",
        "http://alice@127.0.0.1/api",
        "https:// spaces/api",
        "https://api.example.org/api\n",
        "https://api.example.org:99999/api",
        "https://:443/api",
        "https://[::1/api",
        "https://api.example.org/api?x=1",
        "https://api.example.org/api#top",
        "https://api.example.org/api/../other",
        "https://api.example.org/api/%2e%2e/other",
        "http://127.1/api",
        "http://0x7f.1/api",
        "http://2130706433/api",
        "https://127.1/api",
        "https://0x7f.1/api",
        "https://2130706433/api",
        "http://0177.0.0.1/api",
        "http://127.0.0.01/api",
        "https://api.example.0x10/api",
        5,
        b"https://api.example.org/api",
    ],
)
async def test_an_invalid_base_url_is_refused(base_url: object) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        make(Recorder(), base_url=base_url)
    assert caught.value.code == "base_url_invalid"
    assert "pw" not in str(caught.value)


@pytest.mark.parametrize(
    ("argument", "env", "url", "source"),
    [
        (BASE, "https://env.example.org/api", BASE, "argument"),
        (
            None,
            "https://env.example.org/api/",
            "https://env.example.org/api",
            "environment",
        ),
        (None, "", DEFAULT_BASE_URL, "default"),
        (None, None, DEFAULT_BASE_URL, "default"),
    ],
    ids=["argument-wins", "environment", "empty-is-unset", "unset"],
)
async def test_the_base_url_is_the_argument_then_dfo_base_url_then_the_public_api(
    monkeypatch: pytest.MonkeyPatch,
    argument: str | None,
    env: str | None,
    url: str,
    source: str,
) -> None:
    if env is None:
        monkeypatch.delenv("DFO_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("DFO_BASE_URL", env)
    async with make(Recorder(), base_url=argument) as transport:
        assert (transport.base_url, transport.base_url_source) == (url, source)


@pytest.mark.parametrize("vector", vectors("base-url"), ids=ids("base-url"))
def test_the_base_url_vectors(vector: dict[str, Any]) -> None:
    def resolve() -> BaseUrl:
        return resolve_base_url(vector.get("base_url"), env=vector["env"])

    if "error" in vector:
        with pytest.raises(InvalidRequestError) as caught:
            resolve()
        assert caught.value.code == vector["error"]["reason"]
        return
    resolved = resolve()
    assert (resolved.source, resolved.url) == (vector["source"], vector["url"])


@pytest.mark.parametrize(
    ("env", "api_key", "code"),
    [
        ("api.example.org/api", False, "base_url_invalid"),
        ("http://dfo.example.invalid/api", KEY, "insecure_transport"),
    ],
)
async def test_a_refused_dfo_base_url_is_named_in_the_error(
    monkeypatch: pytest.MonkeyPatch, env: str, api_key: object, code: str
) -> None:
    monkeypatch.setenv("DFO_BASE_URL", env)
    with pytest.raises(InvalidRequestError) as caught:
        make(Recorder(), base_url=None, api_key=api_key)
    assert caught.value.code == code
    assert "DFO_BASE_URL" in str(caught.value)


@pytest.mark.parametrize(
    ("base_url", "api_key", "refused"),
    [
        ("http://dfo.example.invalid/api", KEY, True),
        ("http://10.0.0.5/api", KEY, True),
        ("http://dfo.example.invalid/api", False, False),
        ("http://127.0.0.1:8080/api", KEY, False),
        ("http://127.9.8.7/api", KEY, False),
        ("http://[::1]:8080/api", KEY, False),
        ("http://localhost/api", KEY, False),
        ("http://LocalHost./api", KEY, False),
        ("http://dfo.localhost/api", KEY, False),
        ("http://localhost../api", KEY, True),
        ("http://localhost.example.invalid/api", KEY, True),
        ("http://[0:0:0:0:0:0:0:1]/api", KEY, True),
        ("http://[::ffff:127.0.0.1]/api", KEY, True),
        ("https://dfo.example.invalid/api", KEY, False),
    ],
)
async def test_a_key_over_plain_http_off_loopback_is_refused(
    base_url: str, api_key: object, refused: bool
) -> None:
    if not refused:
        make(Recorder(), base_url=base_url, api_key=api_key)
        return
    with pytest.raises(InvalidRequestError) as caught:
        make(Recorder(), base_url=base_url, api_key=api_key)
    assert caught.value.code == "insecure_transport"
    assert KEY[6:20] not in str(caught.value)


async def test_a_key_resolved_later_is_not_sent_over_plain_http() -> None:
    recorder = Recorder()
    transport = make(recorder, base_url="http://dfo.example.invalid/api")
    # As after a 401, when the lookup finds a key the build did not.
    transport._keys._argument = KEY
    transport._keys.refresh()
    async with transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert caught.value.code == "insecure_transport"
    assert recorder.requests == []


@pytest.mark.parametrize(
    ("name", "value", "fault"),
    [
        (AUTH, "Bearer id-token\n", "holds a line break at character 16"),
        (AUTH, "a\r\nX-Evil: 1", "holds a line break at character 2"),
        (AUTH, "tok\x00en", "holds a control character at character 4"),
        (AUTH, "tok\x7f", "holds a control character at character 4"),
        (AUTH, "caf\u00e9", "holds a non-ASCII character at character 4"),
        ("X Bad", "id-token", "has a name HTTP cannot carry"),
        ("X-Bad:", "id-token", "has a name HTTP cannot carry"),
        ("X-Caf\u00e9", "id-token", "has a name HTTP cannot carry"),
        ("", "id-token", "has a name HTTP cannot carry"),
        ("Content-Length", "99", FRAMES),
        ("transfer-encoding", "chunked", FRAMES),
        ("Host", "api.example.org", FRAMES),
        ("Connection", "close", FRAMES),
        ("Keep-Alive", "timeout=5", FRAMES),
        ("TE", "trailers", FRAMES),
        ("Trailer", "X-Sum", FRAMES),
        ("Upgrade", "h2c", FRAMES),
    ],
    ids=[
        "newline",
        "crlf",
        "nul",
        "del",
        "non-ascii",
        "space-in-name",
        "colon-in-name",
        "non-ascii-name",
        "empty-name",
        "content-length",
        "transfer-encoding",
        "host",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
    ],
)
@pytest.mark.parametrize("source", ["headers", "header_provider"])
async def test_a_header_with_a_character_http_cannot_carry_is_refused_unsent(
    name: str, value: str, fault: str, source: str
) -> None:
    async def provider() -> dict[str, str]:
        return {name: value}

    recorder = Recorder()
    timeline = Timeline()
    with pytest.raises(InvalidRequestError) as caught:
        if source == "headers":
            make(recorder, headers={name: value})
        else:
            async with make(recorder, timeline, header_provider=provider) as t:
                await t.request("GET", "/datasets/schema")
    message = str(caught.value)
    assert caught.value.code == "header_invalid"
    assert name in message and f"from {source} {fault}" in message
    assert "id-token" not in message and "Evil" not in message
    assert (recorder.requests, timeline.sleeps) == ([], [])


async def test_a_header_value_may_hold_spaces_and_tabs() -> None:
    recorder = Recorder(httpx2.Response(200))
    async with make(recorder, headers={"x-note": "a b\tc"}) as transport:
        await transport.request("GET", "/datasets/schema")
    assert recorder.requests[0].headers["x-note"] == "a b\tc"


@pytest.mark.parametrize(
    ("failure", "error", "code"),
    [
        # With no deadline, every phase's timeout is the stall bound.
        (httpx2.ReadTimeout("slow"), NetworkError, "network_error"),
        (httpx2.ConnectTimeout("slow"), NetworkError, "network_error"),
        (httpx2.PoolTimeout("slow"), NetworkError, "network_error"),
        (httpx2.WriteTimeout("slow"), NetworkError, "network_error"),
        (httpx2.ConnectError("x"), NetworkError, "network_error"),
    ],
)
async def test_a_download_that_cannot_connect_raises(
    failure: Exception, error: type[DfoError], code: str
) -> None:
    async with make(Recorder(failure)) as transport:
        with pytest.raises(error) as caught:
            await transport.download(SIGNED)
    assert caught.value.code == code


async def test_the_transport_sleeps_and_reads_the_clock_it_was_given() -> None:
    timeline = Timeline()
    async with make(Recorder(), timeline) as transport:
        start = transport.now()
        await transport.sleep(3)
        assert transport.now() == start + 3
        assert transport.deadline(None) is None
    assert timeline.sleeps == [3]


async def test_a_header_value_that_is_not_a_string_is_refused_unsent() -> None:
    with pytest.raises(InvalidRequestError) as caught:
        make(Recorder(), headers={"X-Retries": 3})
    assert caught.value.code == "header_invalid"
    assert "X-Retries header from headers is a int" in str(caught.value)


@pytest.mark.parametrize(
    "retry_after",
    ["61", "86400", "9" * 400, "Fri, 31 Dec 9999 23:59:59 GMT"],
    ids=["61s", "a-day", "overflow", "year-9999"],
)
async def test_a_retry_after_past_the_ceiling_raises_at_once(retry_after: str) -> None:
    timeline = Timeline()
    limited = httpx2.Response(429, headers={"Retry-After": retry_after})
    recorder = Recorder(limited)
    async with make(recorder, timeline) as transport:
        with pytest.raises(RateLimitError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert timeline.sleeps == []
    assert caught.value.retry_after is not None
    assert caught.value.retry_after > 60


# The action `wait_for_reset` outranks the document's `retryable` and the status.
@pytest.mark.parametrize("status", [429, 503], ids=["429", "503"])
@pytest.mark.parametrize("retry_after", ["30", "61"], ids=["30s", "61s"])
@pytest.mark.parametrize("code", NEVER_RETRIED)
async def test_a_refusal_that_waits_for_reset_is_never_retried(
    code: str, status: int, retry_after: str
) -> None:
    timeline = Timeline()
    spent = problem(
        status,
        code=code,
        retryable=True,
        headers={"Retry-After": retry_after},
    )
    recorder = Recorder(spent, httpx2.Response(200))
    async with make(recorder, timeline) as transport:
        with pytest.raises(QuotaExceededError) as caught:
            await transport.request("POST", "/presentation/shares", json={})
    assert caught.value.code == code
    assert caught.value.retry_after == float(retry_after)
    assert caught.value.retryable is False
    assert len(recorder.requests) == 1
    assert timeline.sleeps == []


@pytest.mark.parametrize(
    ("status", "error", "code", "retryable"),
    [
        (200, ServerError, "response_too_large", False),
        (503, ServerError, "refusal_without_code", True),
        (400, InvalidRequestError, "refusal_without_code", False),
    ],
)
async def test_a_body_is_not_read_past_its_limit(
    status: int, error: type[DfoError], code: str, retryable: bool
) -> None:
    # A refusal past the limit still raises its status's class and retry.
    megabyte = b"x" * 2**20
    body = Body(megabyte for _ in range(64))
    headers = {"retry-after": "7", "x-dfo-trace-id": "trace-1"}
    recorder = Recorder(httpx2.Response(status, headers=headers, stream=body))
    async with make(recorder, max_retries=0) as transport:
        with pytest.raises(error) as caught:
            await transport.request("GET", "/datasets/schema")
    assert (caught.value.code, caught.value.retryable) == (code, retryable)
    refused = (caught.value.retry_after, caught.value.trace_id)
    assert refused == ((None, None) if status < 400 else (7.0, "trace-1"))
    assert body.read == JSON_BODY_MAX_BYTES // 2**20 + 1
    assert len(recorder.requests) == 1


async def test_a_compressed_body_counts_its_decoded_bytes() -> None:
    bomb = gzip.compress(b"0" * (JSON_BODY_MAX_BYTES + 1))
    response = httpx2.Response(
        200, headers={"content-encoding": "gzip"}, stream=Body([bomb])
    )
    async with make(Recorder(response)) as transport:
        with pytest.raises(ServerError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert caught.value.code == "response_too_large"


async def test_a_body_at_its_limit_is_read_whole() -> None:
    recorder = Recorder(httpx2.Response(200, stream=Body([b"abc", b"de"])))
    async with make(recorder) as transport:
        response = await transport.request("GET", "/datasets/schema", max_bytes=5)
    assert response.content == b"abcde"


async def test_a_download_stops_at_its_limit() -> None:
    body = Body([b"x" * 8, b"x" * 8, b"x" * 8])
    async with make(Recorder(httpx2.Response(200, stream=body))) as transport:
        with pytest.raises(ServerError) as caught:
            await transport.download(SIGNED, max_bytes=10)
    assert caught.value.code == "response_too_large"
    assert body.read == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(
            200, headers={"content-encoding": "gzip"}, stream=Body([b"not gzip"])
        ),
        httpx2.Response(302, headers={"location": "javascript:alert(1)"}),
        httpx2.Response(302, headers={"location": "https://[::1/x"}),
        httpx2.Response(302, headers={"location": "https://[zz::1]/x"}),
        httpx2.Response(302, headers={"location": "https://api.example.org:abc/x"}),
        httpx2.Response(302, headers={"location": "ftp://api.example.org/x"}),
    ],
    ids=["bad-gzip", "location", "unclosed-ipv6", "bad-ipv6", "bad-port", "ftp"],
)
async def test_a_response_the_client_cannot_read_is_unexpected(
    response: httpx2.Response,
) -> None:
    async with make(Recorder(response)) as transport:
        with pytest.raises(ContractError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert caught.value.code == "unexpected_response"


@pytest.mark.parametrize(
    ("method", "target", "options"),
    [
        ("GET", "/x\r\nX-Evil: 1", {}),
        ("GET", "/datasets/op_1\x00", {}),
        ("CONNECT", "/x", {}),
        ("TRACE", "/x", {}),
        ("", "/x", {}),
        ("G ET", "/x", {}),
        ("GET", "/x", {"json": {"a": 1}}),
        ("HEAD", "/x", {"json": {}}),
        ("POST", "/x", {"json": {"a": math.nan}}),
        ("POST", "/x", {"json": {"a": object()}}),
        ("POST", "/x", {"json": "\ud800"}),
    ],
    ids=[
        "crlf-path",
        "nul-path",
        "connect",
        "trace",
        "empty-method",
        "spaced-method",
        "get-body",
        "head-body",
        "nan",
        "object",
        "surrogate",
    ],
)
async def test_a_malformed_request_is_refused_unsent(
    method: str, target: str, options: dict[str, object]
) -> None:
    timeline = Timeline()
    recorder = Recorder()
    async with make(recorder, timeline) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request(method, target, **options)  # ty: ignore[invalid-argument-type]
    assert (caught.value.code, caught.value.retryable) == ("invalid_argument", False)
    assert (recorder.requests, timeline.sleeps) == ([], [])


async def test_a_method_in_any_case_is_sent_upper_case() -> None:
    recorder = Recorder(httpx2.Response(200))
    async with make(recorder) as transport:
        await transport.request("get", "/datasets/schema")
    assert recorder.requests[0].method == "GET"


async def test_a_cyclic_json_body_is_refused_unsent() -> None:
    cycle: list[object] = []
    cycle.append(cycle)
    recorder = Recorder()
    async with make(recorder) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("POST", "/x", json=cycle)
    assert caught.value.code == "invalid_argument"
    assert recorder.requests == []


async def test_a_refusal_nested_past_the_depth_bound_is_still_typed() -> None:
    deep = b"[" * (JSON_MAX_DEPTH + 1) + b"]" * (JSON_MAX_DEPTH + 1)
    refusal = httpx2.Response(
        400, headers={"content-type": "application/problem+json"}, content=deep
    )
    async with make(Recorder(refusal)) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("GET", "/datasets/schema")
    assert caught.value.code == "refusal_without_code"


@pytest.mark.parametrize(
    ("members", "message"),
    [
        (
            {"detail": "Field required", "pointer": "/input/schema_version"},
            "Field required at /input/schema_version [request_invalid]",
        ),
        (
            {"detail": "Bad value at /input/window.", "pointer": "/input/window"},
            "Bad value at /input/window. [request_invalid]",
        ),
        (
            {"detail": "Field required", "pointer": ""},
            "Field required [request_invalid]",
        ),
        ({"detail": "Field required"}, "Field required [request_invalid]"),
        (
            {"detail": "x" * 1001, "pointer": "/" + "p" * 1001},
            "x" * 1000 + "… at /" + "p" * 999 + "… [request_invalid]",
        ),
    ],
    ids=["named", "already-named", "root", "none", "capped"],
)
async def test_a_refusal_names_the_field_its_pointer_names(
    members: dict[str, str], message: str
) -> None:
    refusal = problem(400, code="request_invalid", **members)
    async with make(Recorder(refusal)) as transport:
        with pytest.raises(InvalidRequestError) as caught:
            await transport.request("POST", "/datasets", json={})
    assert str(caught.value) == message
    assert caught.value.detail == members["detail"]


@pytest.mark.parametrize(
    ("body", "text"),
    [
        ({"detail": "Upstream slow.", "title": "Bad Gateway"}, "Upstream slow."),
        ({"title": "Gateway down"}, "Gateway down"),
        ({"error": "upstream timed out", "retry": True}, "upstream timed out"),
        ({"detail": [{"msg": "x"}], "error": "bad gateway"}, "bad gateway"),
        ({"detail": [{"msg": "x"}]}, None),
    ],
    ids=["detail", "title", "legacy-error", "detail-not-text", "no-text"],
)
async def test_a_codeless_refusal_reads_its_detail_title_or_error(
    body: dict[str, object], text: str | None
) -> None:
    refusal = httpx2.Response(502, json=body)
    async with make(Recorder(refusal), max_retries=0) as transport:
        with pytest.raises(ServerError) as caught:
            await transport.request("GET", "/datasets/schema")
    shown = "HTTP 502 with no refusal code" + (f": {text}" if text else ".")
    assert caught.value.code == "refusal_without_code"
    assert (str(caught.value), caught.value.detail) == (
        f"{shown} [refusal_without_code]",
        shown,
    )


@pytest.mark.parametrize(
    "inside",
    [
        "",
        "\x07",
        "\x1b",
        "\u200e",
        "\u200b",
        "\ufeff",
        "\u2060",
        "\u00ad",
        "\u034f",
        "\ufe0f",
        "\u3164",
    ],
    ids=[
        "plain",
        "bel",
        "esc",
        "rlm",
        "zwsp",
        "bom",
        "word-joiner",
        "soft-hyphen",
        "grapheme-joiner",
        "variation-selector-16",
        "hangul-filler",
    ],
)
async def test_server_text_never_quotes_the_clients_key(inside: str) -> None:
    # A character the shown text drops would otherwise join the key back up.
    echoed_key = KEY[:12] + inside + KEY[12:]
    echoed = f"Bad header Authorization: Bearer {echoed_key}"
    refusal = problem(
        401,
        code="key_invalid",
        detail=echoed,
        issues=[{"detail": [echoed]}],
        headers={"x-dfo-warning": f"Key {echoed_key} is old.".encode()},
        echoed={f"Bearer {echoed_key}": 1},
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with make(Recorder(refusal), api_key=KEY) as transport:
            with pytest.raises(AuthenticationError) as refused:
                await transport.request("GET", "/datasets/schema")
    texts = [str(refused.value), refused.value.detail, str(caught[0].message)]
    assert texts == [
        "Bad header Authorization: Bearer [redacted] [key_invalid]",
        "Bad header Authorization: Bearer [redacted]",
        "Key [redacted] is old. [server_warning]",
    ]
    assert refused.value.problem is not None
    assert refused.value.problem["detail"] == texts[1]
    assert refused.value.problem["issues"] == [{"detail": [texts[1]]}]
    assert refused.value.problem["echoed"] == {"Bearer [redacted]": 1}


@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.parametrize("where", ["body", "header"])
async def test_a_trace_id_holding_the_clients_key_is_dropped(
    where: str, status: int
) -> None:
    trace = {"trace_id": f"t-{KEY}"} if where == "body" else {}
    headers = {"x-dfo-trace-id": f"t-{KEY}" if where == "header" else "trace-header"}
    response = problem(status, code="internal_error", headers=headers, **trace)
    async with make(Recorder(response), api_key=KEY, max_retries=0) as transport:
        if status == 200:
            answered = await transport.request("GET", "/datasets/schema")
            found = trace_id_of(answered)
        else:
            with pytest.raises(ServerError) as caught:
                await transport.request("GET", "/datasets/schema")
            found = caught.value.trace_id
    assert found == (None if where == "header" else "trace-header")
