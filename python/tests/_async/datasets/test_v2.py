"""Tests for the `/v2` data path: the version request, the job, the rows URL.

The bodies follow contract/v2/openapi.yaml in dfo-apis, with ids from its
fixtures. `scripts/gen_sync.py` derives `tests/_sync/datasets/test_v2.py` from
this file, so the sync client passes the same tests.
"""

import hashlib
import json
from typing import Any

import httpx2
import pytest

import dfo._datasets.fetch as fetch_module
import dfo._datasets.resolve as resolve_module
from dfo._client.client import AsyncClient
from dfo._core.errors import (
    DfoError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    VersionUnavailableError,
)
from dfo._core.parse import parse_spec
from dfo._core.types import Spec
from dfo._datasets.cache import Cache
from dfo._datasets.fetch import Session
from dfo._datasets.v2 import fetch_version
from dfo._http.transport import AsyncTransport
from tests._fetch_support import (
    BASE,
    ORIGIN,
    POSTED_ID,
    SIGNED,
    Server,
    fake_build_dataset,
    json_response,
    manifest,
    parquet,
    posted_spec,
    redirect,
)

pytestmark = pytest.mark.anyio

V2 = f"{ORIGIN}/v2"
DATASET = "spec_0c41acf54a7c0d2e74ef665e261f5cfa"
OLD_ID = POSTED_ID
VERSION = "cv_e41f0eed4c2657bedc73118f49f188cd"
JOB = "job_01JF8Z6Q3R4S5T6V7W8X9Y0ZAB"
FILE = b"PAR1 v2 rows PAR1"
VERSIONS = f"{V2}/datasets/{DATASET}/versions"
VERSION_URL = f"{VERSIONS}/{VERSION}"
ROWS = f"{VERSION_URL}/data"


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


@pytest.fixture(autouse=True)
def plain_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DFO_DATA_API", "DFO_V2_BASE_URL", "DFO_OFFLINE"):
        monkeypatch.delenv(name, raising=False)


def make(
    handler: Server, timeline: Timeline | None = None, **options: Any
) -> AsyncTransport:
    timeline = timeline or Timeline()
    options.setdefault("api_key", "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe")
    options.setdefault("base_url", BASE)
    options.setdefault("data_api", "v2")
    return AsyncTransport(
        http_transport=httpx2.MockTransport(handler),
        sleep=timeline.sleep,
        clock=timeline.clock,
        **options,
    )


def facts(fmt: str = "parquet", data: bytes = FILE) -> dict[str, Any]:
    """Route 8's facts for `VERSION`, trimmed to the members the client reads."""
    return {
        "id": VERSION,
        "dataset": DATASET,
        "built_at": "2026-12-12T11:30:00Z",
        "rows_sha256": "0" * 64,
        "coverage": {"places": 1, "from": 2020, "to": 2023, "series": 1, "rows": 4},
        "series": [],
        "series_total": 1,
        "files": {
            fmt: {
                "href": f"/v2/datasets/{DATASET}/versions/{VERSION}/data?format={fmt}",
                "sha256": hashlib.sha256(data).hexdigest(),
                "state": "stored",
            }
        },
        "kept": False,
        "permanent": False,
        "expires_at": "2027-01-11T11:30:00Z",
    }


def job(status: str, **members: Any) -> dict[str, Any]:
    return {"id": JOB, "kind": "build", "dataset": DATASET, "status": status, **members}


def problem_response(
    status: int, code: str, action: str, headers: dict[str, str] | None = None, **extra
) -> httpx2.Response:
    body = {"code": code, "action": action, "status": status, **extra}
    return httpx2.Response(
        status,
        content=json.dumps(body).encode(),
        headers={"content-type": "application/problem+json", **(headers or {})},
    )


def moved(location: str, status: int) -> httpx2.Response:
    return httpx2.Response(status, headers={"location": location})


def calls(server: Server) -> list[str]:
    return [f"{r.method} {r.url}" for r in server.requests]


@pytest.mark.parametrize("status", [200, 201])
async def test_stored_or_built_facts_lead_to_the_file(status: int) -> None:
    server = Server(json_response(status, facts()), redirect(), parquet(FILE))
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET)
    assert calls(server) == [
        f"POST {VERSIONS}?format=parquet",
        f"GET {ROWS}?format=parquet",
        f"GET {SIGNED}",
    ]
    post = server.requests[0]
    assert post.content == b"{}"
    assert post.headers["content-type"] == "application/json"
    assert post.headers["prefer"] == "wait=60"
    signed = server.requests[2]
    assert "authorization" not in signed.headers
    assert "x-dfo-client" not in signed.headers
    assert (got.dataset, got.version, got.format, got.data) == (
        DATASET,
        VERSION,
        "parquet",
        FILE,
    )
    assert got.facts is not None
    assert got.facts["id"] == VERSION


async def test_a_job_is_followed_to_its_version_without_a_second_request() -> None:
    server = Server(
        json_response(202, job("running"), {"location": f"/v2/jobs/{JOB}"}),
        json_response(200, job("running"), {"preference-applied": "wait=60"}),
        json_response(
            200,
            job("succeeded", result={"version": VERSION, "href": VERSION_URL}),
            {"preference-applied": "wait=60"},
        ),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET)
    assert calls(server) == [
        f"POST {VERSIONS}?format=parquet",
        f"GET {V2}/jobs/{JOB}",
        f"GET {V2}/jobs/{JOB}",
        f"GET {VERSION_URL}",
        f"GET {ROWS}?format=parquet",
        f"GET {SIGNED}",
    ]
    assert [r.headers.get("prefer") for r in server.requests[1:3]] == ["wait=60"] * 2
    assert got.version == VERSION


async def test_a_failed_job_raises_its_problem_and_asks_nothing_more() -> None:
    failure = {"code": "population_empty", "action": "stop", "status": 422}
    server = Server(
        json_response(202, job("running")),
        json_response(200, job("failed", problem=failure)),
    )
    async with make(server) as transport:
        with pytest.raises(PermissionDeniedError) as caught:
            await fetch_version(transport, DATASET)
    assert (caught.value.code, caught.value.status, caught.value.retryable) == (
        "population_empty",
        422,
        False,
    )
    assert len(server.requests) == 2


@pytest.mark.parametrize(
    ("status", "code", "action", "error_class"),
    [
        (422, "too_many_rows", "fix", InvalidRequestError),
        (404, "dataset_unknown", "fix", NotFoundError),
        (403, "forbidden", "stop", PermissionDeniedError),
        (410, "version_withdrawn", "stop", VersionUnavailableError),
    ],
)
async def test_a_problem_maps_by_its_action_and_is_not_retried(
    status: int, code: str, action: str, error_class: type[DfoError]
) -> None:
    server = Server(problem_response(status, code, action))
    async with make(server) as transport:
        with pytest.raises(error_class) as caught:
            await fetch_version(transport, DATASET)
    assert (caught.value.code, caught.value.status, caught.value.retryable) == (
        code,
        status,
        False,
    )
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("status", "code", "error_class"),
    [(503, "capacity_exhausted", ServerError), (429, "rate_limited", RateLimitError)],
)
async def test_a_retry_problem_waits_its_retry_after_then_raises(
    status: int, code: str, error_class: type[DfoError]
) -> None:
    timeline = Timeline()
    server = Server(
        *[problem_response(status, code, "retry", {"retry-after": "4"})] * 3
    )
    async with make(server, timeline, max_retries=2) as transport:
        with pytest.raises(error_class) as caught:
            await fetch_version(transport, DATASET)
    assert (caught.value.code, caught.value.retryable) == (code, True)
    assert timeline.sleeps == [4.0, 4.0]
    assert len(server.requests) == 3


async def test_a_see_other_with_format_goes_straight_to_the_rows_url() -> None:
    rows = f"/v2/datasets/{DATASET}/versions/{VERSION}/data?format=xlsx"
    server = Server(moved(rows, 303), redirect(), parquet(FILE))
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET, format="xlsx")
    assert calls(server) == [
        f"POST {VERSIONS}?format=xlsx",
        f"GET {ROWS}?format=xlsx",
        f"GET {SIGNED}",
    ]
    assert (got.dataset, got.version, got.format, got.facts) == (
        DATASET,
        VERSION,
        "xlsx",
        None,
    )


async def test_a_pending_file_is_asked_for_again_after_its_retry_after() -> None:
    timeline = Timeline()
    rows = f"/v2/datasets/{DATASET}/versions/{VERSION}/data?format=bundle"
    server = Server(
        moved(rows, 303),
        problem_response(
            503,
            "service_unavailable",
            "retry",
            {"retry-after": "20"},
            cause="file_pending",
            retry_after=20,
        ),
        redirect(),
        parquet(FILE),
    )
    async with make(server, timeline) as transport:
        got = await fetch_version(transport, DATASET, format="bundle")
    assert calls(server)[1:3] == [f"GET {ROWS}?format=bundle"] * 2
    assert timeline.sleeps == [20.0]
    assert got.data == FILE


async def test_a_permanent_redirect_keeps_the_method_and_the_body() -> None:
    server = Server(
        moved(f"/v2/datasets/{DATASET}/versions?format=parquet", 308),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    async with make(server) as transport:
        got = await fetch_version(transport, OLD_ID)
    assert calls(server)[:2] == [
        f"POST {V2}/datasets/{OLD_ID}/versions?format=parquet",
        f"POST {VERSIONS}?format=parquet",
    ]
    assert [r.content for r in server.requests[:2]] == [b"{}", b"{}"]
    assert [r.headers["prefer"] for r in server.requests[:2]] == ["wait=60"] * 2
    assert got.dataset == DATASET


async def test_a_file_that_misses_its_digest_raises() -> None:
    server = Server(json_response(200, facts()), redirect(), parquet(b"other"))
    async with make(server) as transport:
        with pytest.raises(ServerError) as caught:
            await fetch_version(transport, DATASET)
    assert caught.value.code == "digest_mismatch"


async def test_a_v2_base_url_moves_every_v2_path_under_it() -> None:
    base = f"{ORIGIN}/w/T01-run/v2"
    server = Server(
        moved(
            f"/w/T01-run/v2/datasets/{DATASET}/versions/{VERSION}/data?format=csv", 303
        ),
        redirect(),
        parquet(FILE),
    )
    async with make(server, v2_base_url=base) as transport:
        await fetch_version(transport, DATASET, format="csv")
    assert calls(server)[0] == f"POST {base}/datasets/{DATASET}/versions?format=csv"


@pytest.mark.parametrize(
    ("options", "env", "expected"),
    [
        ({}, {}, None),
        ({"data_api": "v1"}, {"DFO_DATA_API": "v2"}, None),
        ({}, {"DFO_DATA_API": "v2"}, V2),
        (
            {"data_api": "v2"},
            {"DFO_V2_BASE_URL": f"{ORIGIN}/w/x/v2/"},
            f"{ORIGIN}/w/x/v2",
        ),
    ],
)
def test_the_data_path_is_v1_unless_chosen(
    options: dict[str, str],
    env: dict[str, str],
    expected: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    transport = AsyncTransport(api_key=False, base_url=BASE, **options)  # type: ignore[arg-type]
    assert transport.v2_base_url == expected


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({"data_api": "v3"}, "invalid_argument"),
        (
            {"data_api": "v2", "v2_base_url": "https://elsewhere.example/v2"},
            "base_url_invalid",
        ),
    ],
)
def test_a_bad_data_path_option_is_refused(options: dict[str, str], code: str) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        AsyncTransport(api_key=False, base_url=BASE, **options)  # type: ignore[arg-type]
    assert caught.value.code == code


def _spec() -> Spec:
    return Spec(
        parse_spec(posted_spec()).spec_id, posted_spec()["definition"], "A sentence."
    )


@pytest.mark.parametrize("data_api", [None, "v2"])
async def test_a_spec_fetch_still_builds_on_api_v1(
    data_api: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fetch_module, "build_dataset", fake_build_dataset)
    monkeypatch.setattr(resolve_module, "build_dataset", fake_build_dataset)
    server = Server(json_response(200, manifest(POSTED_ID)), redirect(), parquet())
    transport = make(server, data_api=data_api)
    client = AsyncClient._over(Session(transport, Cache(None, enabled=False)))
    async with client:
        await client.fetch(_spec())
    assert calls(server)[0] == f"POST {BASE}/datasets"


async def test_a_v1_client_refuses_a_dataset_id_without_a_request() -> None:
    server = Server()
    transport = make(server, data_api=None)
    client = AsyncClient._over(Session(transport, Cache(None, enabled=False)))
    async with client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.fetch(DATASET, format="parquet")
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


async def test_a_v2_client_fetches_a_dataset_id_through_v2() -> None:
    server = Server(json_response(200, facts()), redirect(), parquet(FILE))
    transport = make(server)
    client = AsyncClient._over(Session(transport, Cache(None, enabled=False)))
    async with client:
        got = await client.fetch(DATASET, format="parquet")
    assert calls(server)[0] == f"POST {VERSIONS}?format=parquet"
    assert got.version == VERSION
