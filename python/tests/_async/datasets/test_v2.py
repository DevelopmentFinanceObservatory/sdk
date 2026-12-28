"""Tests for the `/v2` data path: the version request, the job, the rows URL, and
the Dataset made from a version's facts and canonical Parquet.

The bodies follow contract/v2/openapi.yaml in dfo-apis, with ids from its
fixtures. `scripts/gen_sync.py` derives `tests/_sync/datasets/test_v2.py` from
this file, so the sync client passes the same tests.
"""

import hashlib
import io
import json
import re
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

import httpx2
import jsonschema
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import dfo._datasets.fetch as fetch_module
import dfo._datasets.resolve as resolve_module
from dfo._client.client import AsyncClient
from dfo._core.errors import (
    DataWarning,
    DfoError,
    DfoTimeoutError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    VersionUnavailableError,
)
from dfo._core.parse import parse_spec
from dfo._core.refs import DatasetRef, VersionRefMember
from dfo._core.refusals import error_class as error_class_for
from dfo._core.types import FormatError, Rendering, Spec
from dfo._datasets.bundle import load
from dfo._datasets.cache import Cache, sha256_digest
from dfo._datasets.cards import AsyncCards
from dfo._datasets.dataset import Dataset, Provenance
from dfo._datasets.fetch import Session
from dfo._datasets.resolve import fetch
from dfo._datasets.stored_versions import StoredVersions
from dfo._datasets.v2 import fetch_version
from dfo._datasets.version_facts import facts_manifest
from dfo._http.transport import AsyncTransport
from tests._data import CONTRACT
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
from tests._replies import STRICT_CONTRACT
from tests._v2_bodies import NEVER_RETRIED, problem_body

pytestmark = pytest.mark.anyio
V2 = f"{ORIGIN}/v2"
DATASET = "spec_0c41acf54a7c0d2e74ef665e261f5cfa"
OLD_ID = POSTED_ID
VERSION = "cv_e41f0eed4c2657bedc73118f49f188cd"
JOB = "job_01JF8Z6Q3R4S5T6V7W8X9Y0ZAB"
REQUEST_VERSION = f"POST /v2/datasets/{DATASET}/versions"
MALFORMED = pytest.mark.off_contract(
    "facts the client refuses as malformed", paths=(REQUEST_VERSION,)
)
VERSIONS = f"{V2}/datasets/{DATASET}/versions"
VERSION_URL = f"{VERSIONS}/{VERSION}"
ROWS = f"{VERSION_URL}/data"
SENTENCE = (
    "Germany's gross ODA disbursements to Nigeria for basic health care, 2020 to "
    "2023. Current US dollars · OECD Creditor Reporting System (CRS)."
)


def canonical_parquet() -> bytes:
    """A canonical frame of four rows: one column per axis, node ids, no label."""
    table = pa.table(
        {
            "time_period": ["2020", "2021", "2022", "2023"],
            "financingProvider": ["country/DEU"] * 4,
            "financingRecipient": ["country/NGA"] * 4,
            "value": [12.5, 14.0, 9.25, 11.0],
            "unit": ["USDollar"] * 4,
            "provenance": ["provenance/OECDCreditorReportingSystem"] * 4,
            "stat_var": ["dcid:Amount_FinancialFlow_Gross_Disbursement"] * 4,
        }
    )
    sink = io.BytesIO()
    pq.write_table(table, sink)
    return sink.getvalue()


FILE = canonical_parquet()


def named_parquet() -> bytes:
    """The rows of `canonical_parquet` as the `parquet` file states them: names
    beside the codes, and `stat_var` without its `dcid:` prefix."""
    table = pq.read_table(io.BytesIO(FILE)).drop_columns("stat_var")
    for column, cell in {
        "stat_var": "Amount_FinancialFlow_Gross_Disbursement",
        "financingProvider_label": "Germany",
        "financingRecipient_label": "Nigeria",
        "unit_label": "US dollars",
    }.items():
        table = table.append_column(column, pa.array([cell] * table.num_rows))
    sink = io.BytesIO()
    pq.write_table(table, sink)
    return sink.getvalue()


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
    handler: Callable[[httpx2.Request], httpx2.Response],
    timeline: Timeline | None = None,
    **options: Any,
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


def facts(
    data: bytes = FILE,
    *,
    dataset: str = DATASET,
    severity: str = "info",
) -> dict[str, Any]:
    """The facts of `VERSION`, as a build and a stored read answer them. Their
    warning is at `severity`, and only one above `info` is issued."""
    parquet_file: dict[str, Any] = {
        "href": f"/v2/datasets/{dataset}/versions/{VERSION}/data?format=parquet",
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "state": "stored",
    }
    body: dict[str, Any] = {
        "id": VERSION,
        "dataset": {"id": dataset, "href": f"/v2/datasets/{dataset}"},
        "built_at": "2026-12-12T11:30:00Z",
        "release": "a" * 64,
        "sentence": SENTENCE,
        "rows_sha256": "0" * 64,
        "coverage": {"places": 1, "from": 2020, "to": 2023, "series": 1, "rows": 4},
        "series": [],
        "series_total": 1,
        "citation": [
            {
                "source": "OECD Creditor Reporting System (CRS)",
                "level": "processed",
                "licence": "OECD Terms and Conditions",
                "url": "https://data-explorer.oecd.org/",
            }
        ],
        "warnings": [
            {
                "code": "coverage_below_scope",
                "severity": severity,
                "detail": "The served coverage falls short of the requested scope.",
                "dataset": {"id": dataset, "href": f"/v2/datasets/{dataset}"},
            }
        ],
        "files": {"parquet": parquet_file},
        "cite_as": f"https://developmentfinance.org/v/{VERSION}",
        "retention": "temporary",
        "expires_at": "2027-01-11T11:30:00Z",
    }
    return body


def job(status: str, **members: Any) -> dict[str, Any]:
    done = status in ("succeeded", "failed")
    return {
        "id": JOB,
        "kind": "build",
        "dataset": {"id": DATASET, "href": f"/v2/datasets/{DATASET}"},
        "status": status,
        "done": done,
        "progress": {"rows_written": 0, "rows_estimated": None},
        "created_at": "2026-12-12T11:29:00Z",
        **members,
    }


def problem_response(
    code: str, headers: dict[str, str] | None = None, **extra: Any
) -> httpx2.Response:
    """The problem for `code` at its registered status and action."""
    body = problem_body(code, **extra)
    return httpx2.Response(
        body["status"],
        content=json.dumps(body).encode(),
        headers={"content-type": "application/problem+json", **(headers or {})},
    )


def job_result(version: str = VERSION) -> dict[str, Any]:
    """A finished build's result: the version, its facts and its files."""
    href = f"{VERSIONS}/{version}"
    return {
        "kind": "version",
        "version": version,
        "href": href,
        "files": {
            "parquet": {"href": f"{href}/data?format=parquet", "state": "pending"}
        },
    }


def moved(location: str, status: int) -> httpx2.Response:
    return httpx2.Response(status, headers={"location": location})


def calls(server: Server) -> list[str]:
    return [f"{r.method} {r.url}" for r in server.requests]


def assert_version(data: Dataset, *, pinned: bool | None = False) -> None:
    """`data` is `VERSION` of `DATASET`, read from `FILE` and the facts."""
    assert isinstance(data, Dataset)
    assert data.to_arrow().equals(pq.read_table(io.BytesIO(FILE)))
    (member,) = data.members
    assert (member.spec.spec_id, member.content_version) == (DATASET, VERSION)
    assert member.digest == sha256_digest(FILE)
    assert member.rendering == Rendering("parquet", False, "frame")
    assert member.pinned is pinned
    assert member.held_until == (date(2027, 1, 11) if pinned is False else None)
    assert data.sentence == member.sentence == SENTENCE
    assert data.layout_version == "frame"
    assert [s.label for s in data.citation.sources] == [
        "OECD Creditor Reporting System (CRS)"
    ]
    assert [(w.code, w.severity, w.spec_id) for w in data.warnings] == [
        ("coverage_below_scope", "info", DATASET)
    ]
    assert data.complete
    assert not data.stale
    assert not data.from_cache
    assert data.fetched_at is not None


@pytest.mark.parametrize("status", [200, 201])
async def test_stored_or_built_facts_lead_to_the_file(status: int) -> None:
    server = Server(json_response(status, facts()), redirect(), parquet(FILE))
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET)
    assert calls(server) == [
        f"POST {VERSIONS}",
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
    assert_version(got)


async def test_a_job_is_followed_to_its_version_without_a_second_request() -> None:
    server = Server(
        json_response(202, job("running"), {"location": f"/v2/jobs/{JOB}"}),
        json_response(200, job("running"), {"preference-applied": "wait=60"}),
        json_response(
            200,
            job("succeeded", result=job_result()),
            {"preference-applied": "wait=60"},
        ),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET)
    assert calls(server) == [
        f"POST {VERSIONS}",
        f"GET {V2}/jobs/{JOB}",
        f"GET {V2}/jobs/{JOB}",
        f"GET {VERSION_URL}",
        f"GET {ROWS}?format=parquet",
        f"GET {SIGNED}",
    ]
    assert [r.headers.get("prefer") for r in server.requests[1:3]] == ["wait=60"] * 2
    assert_version(got)


@pytest.mark.parametrize(
    ("retention", "expires_at", "pinned", "held_until"),
    [
        ("temporary", "2027-01-11T11:30:00Z", False, date(2027, 1, 11)),
        ("kept", None, False, None),
        ("permanent", None, True, None),
        pytest.param(
            "held_for_review",
            "2027-01-11T11:30:00Z",
            False,
            None,
            marks=pytest.mark.off_contract(
                "a retention value the client does not know", paths=(REQUEST_VERSION,)
            ),
        ),
    ],
    ids=["temporary", "kept", "permanent", "unknown"],
)
async def test_retention_is_pinned_for_permanent_only_and_held_until_for_temporary(
    retention: str, expires_at: str | None, pinned: bool, held_until: date | None
) -> None:
    body = facts() | {"retention": retention}
    body.pop("expires_at")
    if expires_at:
        body["expires_at"] = expires_at
    server = Server(json_response(200, body), redirect(), parquet(FILE))
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET)
    (member,) = got.members
    assert (member.retention, member.pinned, member.held_until) == (
        retention,
        pinned,
        held_until,
    )


@pytest.mark.parametrize(
    ("members", "outcome"),
    [
        ({"status": "cancelling", "done": False}, "polls"),
        (
            {
                "status": "cancelled",
                "done": True,
                "problem": problem_body("build_cancelled", status=503, action="retry"),
            },
            "raises",
        ),
        ({"status": "cancelled", "done": True}, "contract_violation"),
        pytest.param(
            {"status": "cancelled", "done": None},
            "contract_violation",
            marks=pytest.mark.off_contract(
                "a job whose done is null", paths=(f"GET /v2/jobs/{JOB}",)
            ),
        ),
    ],
    ids=["not-done", "done-with-problem", "done-without-problem", "no-done"],
)
async def test_a_job_in_an_unknown_status_is_read_by_done(
    members: dict[str, Any], outcome: str
) -> None:
    finished = job("succeeded", result=job_result())
    server = Server(
        json_response(202, job("running")),
        json_response(200, job(**members)),
        json_response(200, finished),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    async with make(server) as transport:
        if outcome == "polls":
            await fetch_version(transport, DATASET)
            assert len(server.requests) == 6
            return
        with pytest.raises(DfoError) as caught:
            await fetch_version(transport, DATASET)
    assert caught.value.code == (
        "build_cancelled" if outcome == "raises" else "contract_violation"
    )
    assert len(server.requests) == 2


async def test_a_final_job_in_an_unknown_status_with_a_result_names_its_version() -> (
    None
):
    server = Server(
        json_response(202, job("running")),
        json_response(
            200,
            job("cancelled", done=True, result=job_result()),
        ),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    async with make(server) as transport:
        await fetch_version(transport, DATASET)
    assert len(server.requests) == 5


async def test_a_poll_delay_is_capped_at_the_time_the_call_has_left() -> None:
    timeline = Timeline()
    server = Server(
        json_response(202, job("running")),
        json_response(200, job("running")),
        json_response(200, job("running")),
    )
    async with make(server, timeline) as transport:
        with pytest.raises(DfoError) as caught:
            await fetch_version(transport, DATASET, timeout=0.3)
    assert caught.value.code == "deadline_exceeded"
    assert timeline.sleeps == [pytest.approx(0.3)]


async def test_a_failed_job_raises_its_problem_and_asks_nothing_more() -> None:
    failure = problem_body("job_stopped", status=422, action="stop")
    server = Server(
        json_response(202, job("running")),
        json_response(200, job("failed", problem=failure)),
    )
    async with make(server) as transport:
        with pytest.raises(PermissionDeniedError) as caught:
            await fetch_version(transport, DATASET)
    assert (caught.value.code, caught.value.status, caught.value.retryable) == (
        "job_stopped",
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
        (410, "dataset_not_carried_over", "stop", NotFoundError),
        (422, "population_empty", "stop", InvalidRequestError),
    ],
)
async def test_a_problem_maps_by_its_action_and_is_not_retried(
    status: int, code: str, action: str, error_class: type[DfoError]
) -> None:
    server = Server(problem_response(code))
    async with make(server) as transport:
        with pytest.raises(error_class) as caught:
            await fetch_version(transport, DATASET)
    assert (caught.value.code, caught.value.status, caught.value.retryable) == (
        code,
        status,
        False,
    )
    assert len(server.requests) == 1


@pytest.mark.off_contract(
    "a job read refused with a code the operation does not list",
    paths=(f"GET /v2/jobs/{JOB}",),
)
@pytest.mark.parametrize("code", NEVER_RETRIED)
@pytest.mark.parametrize("failed", [False, True], ids=["refused-read", "failed-job"])
async def test_a_job_whose_code_forbids_a_retry_is_raised_at_once(
    failed: bool, code: str
) -> None:
    answer = (
        json_response(200, job("failed", problem=problem_body(code)))
        if failed
        else problem_response(code, {"retry-after": "1"})
    )
    server = Server(
        json_response(202, job("running"), {"location": f"/v2/jobs/{JOB}"}),
        *[answer] * 3,
    )
    timeline = Timeline()
    async with make(server, timeline, max_retries=2) as transport:
        with pytest.raises(DfoError) as caught:
            await fetch_version(transport, DATASET)
    assert (caught.value.code, caught.value.retryable) == (code, False)
    assert calls(server) == [f"POST {VERSIONS}", f"GET {V2}/jobs/{JOB}"]


def test_some_code_is_never_retried() -> None:
    assert "allowance_exhausted" in NEVER_RETRIED


@pytest.mark.parametrize("code", NEVER_RETRIED)
async def test_a_retry_problem_whose_code_forbids_a_retry_is_raised_at_once(
    code: str,
) -> None:
    server = Server(*[problem_response(code, {"retry-after": "1"})] * 3)
    async with make(server, Timeline(), max_retries=2) as transport:
        with pytest.raises(DfoError) as caught:
            await fetch_version(transport, DATASET)
    assert caught.value.problem["action"] == "retry"
    assert type(caught.value) is error_class_for(code, caught.value.status)
    assert (caught.value.code, caught.value.retryable) == (code, False)
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("status", "code", "error_class"),
    [
        (503, "capacity_exhausted", ServerError),
        (429, "rate_limited", RateLimitError),
        (504, "deadline_exceeded", DfoTimeoutError),
    ],
)
async def test_a_retry_problem_waits_its_retry_after_then_raises(
    status: int, code: str, error_class: type[DfoError]
) -> None:
    timeline = Timeline()
    server = Server(*[problem_response(code, {"retry-after": "4"}, retry_after=4)] * 3)
    async with make(server, timeline, max_retries=2) as transport:
        with pytest.raises(error_class) as caught:
            await fetch_version(transport, DATASET)
    assert (caught.value.code, caught.value.retryable) == (code, True)
    assert timeline.sleeps == [4.0, 4.0]
    assert len(server.requests) == 3


async def test_a_pending_file_is_asked_for_again_after_its_retry_after() -> None:
    timeline = Timeline()
    server = Server(
        json_response(200, facts()),
        problem_response(
            "service_unavailable",
            {"retry-after": "20"},
            cause="file_pending",
            retry_after=20,
        ),
        redirect(),
        parquet(FILE),
    )
    async with make(server, timeline) as transport:
        got = await fetch_version(transport, DATASET)
    assert calls(server)[1:3] == [f"GET {ROWS}?format=parquet"] * 2
    assert timeline.sleeps == [20.0]
    assert_version(got)


async def test_a_permanent_redirect_keeps_the_method_and_the_body() -> None:
    server = Server(
        moved(f"/v2/datasets/{DATASET}/versions", 308),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    async with make(server) as transport:
        got = await fetch_version(transport, OLD_ID)
    assert calls(server)[:2] == [
        f"POST {V2}/datasets/{OLD_ID}/versions",
        f"POST {VERSIONS}",
    ]
    assert [r.content for r in server.requests[:2]] == [b"{}", b"{}"]
    assert [r.headers["prefer"] for r in server.requests[:2]] == ["wait=60"] * 2
    assert got.members[0].spec.spec_id == DATASET


@pytest.mark.parametrize(
    "location",
    [
        "https://elsewhere.example/object",
        "/api/v1/files/legacy",
        "/%61pi/v1/files/legacy",
    ],
)
async def test_rows_redirect_to_an_unallowed_route_requests_nothing(
    location: str,
) -> None:
    server = Server(
        json_response(200, facts()),
        moved(location, 302),
        parquet(FILE),
    )
    async with make(server) as transport:
        with pytest.raises(DfoError) as caught:
            await fetch_version(transport, DATASET)
    assert caught.value.code == "contract_violation"
    assert calls(server) == [f"POST {VERSIONS}", f"GET {ROWS}?format=parquet"]


_LISTS_FRAME = pytest.mark.off_contract(
    "the pinned contract lists no `frame` file",
    paths=(f"POST /v2/datasets/{DATASET}/versions",),
)


def _with_frame(body: dict[str, Any]) -> dict[str, Any]:
    """`body` listing a stored `frame` file beside its `parquet` file."""
    frame = facts()["files"]["parquet"]
    frame["href"] = frame["href"].replace("format=parquet", "format=frame")
    return {**body, "files": {**body["files"], "frame": frame}}


@_LISTS_FRAME
async def test_a_fetch_reads_the_names_the_parquet_file_states() -> None:
    named = named_parquet()
    server = Server(
        json_response(200, _with_frame(facts(named))), redirect(), parquet(named)
    )
    async with make(server) as transport:
        data = await fetch_version(transport, DATASET)
    assert calls(server)[:2] == [f"POST {VERSIONS}", f"GET {ROWS}?format=parquet"]
    table = data.to_arrow()
    assert table.schema.names[:5] == [
        "time_period",
        "financingProvider_label",
        "financingRecipient_label",
        "value",
        "unit_label",
    ]
    assert table["financingProvider_label"].to_pylist() == ["Germany"] * 4


@_LISTS_FRAME
async def test_a_version_with_no_parquet_written_reads_its_frame() -> None:
    body = _with_frame(facts())
    href = body["files"]["parquet"]["href"]
    body["files"]["parquet"] = {"href": href, "state": "pending"}
    server = Server(json_response(200, body), redirect(), parquet(FILE))
    async with make(server) as transport:
        data = await fetch_version(transport, DATASET)
    assert calls(server)[1] == f"GET {ROWS}?format=frame"
    assert_version(data)


async def test_a_v1_card_of_a_v2_dataset_names_variables_as_its_frame_does() -> None:
    named = named_parquet()
    server = Server(
        json_response(200, facts(named)),
        redirect(),
        parquet(named),
        json_response(400, {"code": "intent_invalid", "detail": "No."}),
    )
    async with make(server, component_api="v1") as transport:
        data = await fetch_version(transport, DATASET)
        with pytest.raises(DfoError):
            await AsyncCards(transport).line(data)
    assert json.loads(server.requests[-1].content)["intent"]["select"] == {
        "stat_var": "dcid:Amount_FinancialFlow_Gross_Disbursement"
    }


async def test_a_v2_mount_under_api_serves_v2_calls() -> None:
    body = json.loads(json.dumps(facts()).replace("/v2/", "/api/v2/"))
    server = Server(json_response(200, body), redirect(), parquet(FILE))
    async with make(server, base_url=f"{ORIGIN}/api/v2", data_api=None) as transport:
        data = await fetch_version(transport, DATASET)
    assert calls(server)[:2] == [
        url.replace("/v2/", "/api/v2/")
        for url in (f"POST {VERSIONS}", f"GET {ROWS}?format=parquet")
    ]
    assert_version(data)


async def test_a_file_that_misses_its_digest_raises() -> None:
    server = Server(json_response(200, facts()), redirect(), parquet(b"other"))
    async with make(server) as transport:
        with pytest.raises(ServerError) as caught:
            await fetch_version(transport, DATASET)
    assert caught.value.code == "digest_mismatch"


@pytest.mark.parametrize(
    "broken",
    [
        {"files": {}},
        pytest.param({"id": "version-1"}, marks=MALFORMED),
        pytest.param({"dataset": "dataset-1"}, marks=MALFORMED),
    ],
)
async def test_facts_without_a_parquet_or_ids_are_refused(
    broken: dict[str, Any],
) -> None:
    body = facts() | broken
    server = Server(json_response(200, body), redirect(), parquet(FILE))
    async with make(server) as transport:
        with pytest.raises(DfoError) as caught:
            await fetch_version(transport, DATASET)
    assert caught.value.code == "contract_violation"


REBUILD = f"POST {VERSIONS}"
VERSIONS_PATH = f"/v2/datasets/{DATASET}/versions"


def expired(
    href: str = VERSIONS_PATH,
    method: str = "POST",
    body: dict[str, str] | None = None,
) -> httpx2.Response:
    rebuild: dict[str, Any] = {
        "method": method,
        "href": href,
        "body": {"rebuild": VERSION} if body is None else body,
    }
    return problem_response(
        "version_expired",
        next=[{"method": "GET", "href": f"/v2/datasets/{DATASET}"}, rebuild],
    )


async def test_an_expired_exact_version_rebuilds_through_next() -> None:
    server = Server(expired(), json_response(201, facts()), redirect(), parquet(FILE))
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET, version=VERSION)
    assert calls(server) == [
        f"GET {VERSION_URL}",
        REBUILD,
        f"GET {ROWS}?format=parquet",
        f"GET {SIGNED}",
    ]
    assert json.loads(server.requests[1].content) == {"rebuild": VERSION}
    assert server.requests[1].headers["prefer"] == "wait=60"
    assert_version(got)


async def test_an_expired_file_after_the_facts_rebuilds_and_reads_the_new_file() -> (
    None
):
    server = Server(
        json_response(200, facts()),
        expired(),
        json_response(201, facts()),
        redirect(),
        parquet(FILE),
    )
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET, version=VERSION)
    assert calls(server) == [
        f"GET {VERSION_URL}",
        f"GET {ROWS}?format=parquet",
        REBUILD,
        f"GET {ROWS}?format=parquet",
        f"GET {SIGNED}",
    ]
    assert_version(got)


async def test_a_rebuild_version_replaced_raises_and_asks_once() -> None:
    server = Server(expired(), problem_response("version_replaced"))
    async with make(server) as transport:
        with pytest.raises(VersionUnavailableError) as caught:
            await fetch_version(transport, DATASET, version=VERSION)
    assert caught.value.code == "version_replaced"
    assert calls(server) == [f"GET {VERSION_URL}", REBUILD]


async def test_a_rebuild_of_another_version_raises_and_downloads_nothing() -> None:
    other = "cv_" + "5" * 32
    server = Server(expired(), json_response(201, facts() | {"id": other}))
    async with make(server) as transport:
        with pytest.raises(VersionUnavailableError) as caught:
            await fetch_version(transport, DATASET, version=VERSION)
    assert caught.value.code == "version_expired"
    assert caught.value.newest_version == other
    assert calls(server) == [f"GET {VERSION_URL}", REBUILD]


@pytest.mark.parametrize(
    ("href", "method", "body"),
    [
        (f"https://elsewhere.example{VERSIONS_PATH}", "POST", None),
        (VERSIONS_PATH, "POST", {"rebuild": f"cv_{'6' * 32}"}),
        (VERSIONS_PATH, "POST", {}),
        (f"{VERSIONS_PATH}?rebuild={VERSION}", "POST", None),
        (f"{VERSIONS_PATH}/{VERSION}/data", "POST", None),
        pytest.param(
            VERSIONS_PATH,
            "GET",
            None,
            marks=pytest.mark.off_contract(
                "a GET in next with the rebuild body, which only its method rules out",
                paths=(f"GET /v2/datasets/{DATASET}/versions/{VERSION}",),
            ),
        ),
    ],
    ids=[
        "another-origin",
        "another-cv",
        "no-rebuild",
        "rebuild-in-query",
        "rows-path",
        "get",
    ],
)
async def test_an_expired_version_without_its_rebuild_in_next_raises(
    href: str, method: str, body: dict[str, str] | None
) -> None:
    server = Server(expired(href, method, body))
    async with make(server) as transport:
        with pytest.raises(VersionUnavailableError) as caught:
            await fetch_version(transport, DATASET, version=VERSION)
    assert caught.value.code == "version_expired"
    assert len(server.requests) == 1


async def test_a_v2_base_url_moves_every_v2_path_under_it() -> None:
    base = f"{ORIGIN}/w/T01-run/v2"
    body = facts()
    body["files"]["parquet"]["href"] = (
        f"/w/T01-run/v2/datasets/{DATASET}/versions/{VERSION}/data?format=parquet"
    )
    server = Server(json_response(200, body), redirect(), parquet(FILE))
    async with make(server, v2_base_url=base) as transport:
        await fetch_version(transport, DATASET)
    assert calls(server)[:2] == [
        f"POST {base}/datasets/{DATASET}/versions",
        f"GET {base}/datasets/{DATASET}/versions/{VERSION}/data?format=parquet",
    ]


def test_a_facts_warning_names_only_the_dataset_it_is_about() -> None:
    body = facts()
    (named,) = body["warnings"]
    unnamed = {name: value for name, value in named.items() if name != "dataset"}
    unread = {**named, "dataset": {**named["dataset"], "id": 7}}
    body["warnings"] = [named, unnamed, unread]
    warnings = facts_manifest(body)["warnings"]
    assert [each["spec_id"] for each in warnings] == [DATASET, None, None]


async def test_one_version_through_v1_and_v2_gives_the_same_dataset() -> None:
    """The same rows through `/api/v1` with `layout="frame"` and through `/v2`.

    The members differ where the facts carry less than a v1 manifest: the
    citation has no text, and its sources no node ref and no licence page. A
    v2 member's spec has no definition; specs compare by id. `fetched_at` is
    each download's own time.
    """
    v1_manifest = manifest(
        POSTED_ID,
        VERSION,
        FILE,
        layout="frame",
        party_totals=True,
        retention={"pinned": False, "held_until": "2027-01-11"},
        warnings=[
            {
                "code": "coverage_below_scope",
                "severity": "warn",
                "message": "The served coverage falls short of the requested scope.",
                "spec_id": POSTED_ID,
            }
        ],
    )
    v1_manifest["citation"]["sources"][0]["url"] = "https://data-explorer.oecd.org/"
    v1_server = Server(json_response(200, v1_manifest), redirect(), parquet(FILE))
    async with make(v1_server, data_api=None) as transport:
        with pytest.warns(DataWarning, match="coverage falls short"):
            one = await fetch(
                transport,
                Spec(POSTED_ID, posted_spec()["definition"], SENTENCE),
                layout="frame",
                party_totals=True,
            )
    v2_server = Server(
        json_response(200, facts(dataset=POSTED_ID, severity="warn")),
        redirect(),
        parquet(FILE),
    )
    async with make(v2_server) as transport:
        with pytest.warns(DataWarning, match="coverage falls short"):
            two = await fetch_version(transport, POSTED_ID)

    assert two.to_arrow().equals(one.to_arrow())
    (v1_member,) = one.members
    (v2_member,) = two.members
    for name in (
        "parts",
        "spec",
        "content_version",
        "sentence",
        "digest",
        "rendering",
        "pinned",
        "held_until",
    ):
        assert getattr(v2_member, name) == getattr(v1_member, name), name
    for name in (
        "sentence",
        "warnings",
        "departures",
        "requested_operations",
        "assumptions",
        "complete",
        "missing",
        "held_until",
        "pinned",
        "stale",
        "from_cache",
        "question",
        "freshness",
        "layout_version",
        "left_out",
        "stat_vars_summed",
        "party_totals_left_out",
    ):
        assert getattr(two, name) == getattr(one, name), name
    (v1_source,) = one.citation.sources
    (v2_source,) = two.citation.sources
    assert (v2_source.label, v2_source.licence, v2_source.url) == (
        v1_source.label,
        v1_source.licence,
        v1_source.url,
    )
    assert (one.citation.text != "", two.citation.text) == (True, "")
    assert (v2_source.ref, v2_source.licence_url) == ("", None)
    assert two.members[0].spec.definition == {}


async def test_strict_raises_the_facts_first_warning_before_the_download() -> None:
    server = Server(json_response(200, facts(severity="warn")))
    async with make(server) as transport:
        with pytest.raises(DataWarning) as caught:
            await fetch_version(transport, DATASET, strict=True)
    assert caught.value.code == "coverage_below_scope"
    assert len(server.requests) == 1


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


@pytest.mark.parametrize("data_api", [None, "v1"])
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
            await client.fetch(DATASET)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


@pytest.mark.parametrize("as_spec", [False, True])
async def test_a_client_fetches_a_dataset_through_v2_by_default(as_spec: bool) -> None:
    server = Server(
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
        json_response(200, facts()),
    )
    transport = make(server, base_url=ORIGIN, data_api=None)
    target = (
        Spec(DATASET, posted_spec()["definition"], "A sentence.")
        if as_spec
        else DATASET
    )
    client = AsyncClient._over(Session(transport, Cache(None, enabled=False)))
    async with client:
        got = await client.fetch(target)
        assert await client.file_url(got.members[0]) == f"{ROWS}?format=parquet"
    assert calls(server) == [
        f"POST {VERSIONS}",
        f"GET {ROWS}?format=parquet",
        f"GET {SIGNED}",
        f"GET {VERSION_URL}",
    ]
    assert_version(got)


@pytest.mark.parametrize(
    "options",
    [{"layout": "long"}, {"latest": True}, {"progress": False}],
)
async def test_a_v2_fetch_of_a_dataset_id_refuses_other_options(
    options: dict[str, Any],
) -> None:
    server = Server()
    transport = make(server)
    client = AsyncClient._over(Session(transport, Cache(None, enabled=False)))
    async with client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.fetch(DATASET, **options)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


def v2_client(
    server: Callable[[httpx2.Request], httpx2.Response], **options: Any
) -> AsyncClient:
    return AsyncClient._over(
        Session(make(server, **options), Cache(None, enabled=False))
    )


async def _v2_dataset() -> Dataset:
    server = Server(json_response(200, facts()), redirect(), parquet(FILE))
    async with make(server) as transport:
        return await fetch_version(transport, DATASET)


async def test_a_v2_dataset_writes_a_ref_of_its_ids() -> None:
    data = await _v2_dataset()
    assert json.loads(data.ref.to_json()) == {
        "format_version": 3,
        "members": [{"dataset": DATASET, "version": VERSION}],
    }
    assert data.ref.members == (VersionRefMember(dataset=DATASET, version=VERSION),)


async def test_a_v2_ref_read_from_json_fetches_the_same_version() -> None:
    data = await _v2_dataset()
    ref = DatasetRef.from_json(data.ref.to_json())
    assert ref == data.ref
    server = Server(json_response(200, facts()), redirect(), parquet(FILE))
    async with v2_client(server) as client:
        again = await client.fetch(ref)
    assert calls(server) == [
        f"GET {VERSION_URL}",
        f"GET {ROWS}?format=parquet",
        f"GET {SIGNED}",
    ]
    assert again.ref == data.ref
    assert again.to_arrow().equals(data.to_arrow())
    assert again.sentence == data.sentence
    assert again.members[0].digest == data.members[0].digest
    assert again.citation == data.citation


async def test_latest_fetches_the_dataset_through_the_version_request() -> None:
    data = await _v2_dataset()
    server = Server(json_response(200, facts()), redirect(), parquet(FILE))
    async with v2_client(server) as client:
        newest = await client.fetch(data.ref, latest=True)
    assert calls(server)[0] == f"POST {VERSIONS}"
    assert newest.ref == data.ref


async def test_facts_of_another_version_than_the_ref_names_are_refused() -> None:
    ref = DatasetRef((VersionRefMember(dataset=DATASET, version="cv_" + "1" * 32),))
    server = Server(json_response(200, facts()))
    async with v2_client(server) as client:
        with pytest.raises(DfoError) as caught:
            await client.fetch(ref)
    assert caught.value.code == "contract_violation"


async def test_fetch_old_cv_follows_move() -> None:
    old_version = "cv_" + "3" * 32
    old = DatasetRef((VersionRefMember(dataset=OLD_ID, version=old_version),))
    server = Server(
        moved(f"/v2/datasets/{DATASET}/versions/{VERSION}", 308),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    async with v2_client(server) as client:
        data = await client.fetch(old)
    assert calls(server)[:2] == [
        f"GET {V2}/datasets/{OLD_ID}/versions/{old_version}",
        f"GET {VERSION_URL}",
    ]
    assert [(m.spec.spec_id, m.content_version) for m in data.members] == [
        (DATASET, VERSION)
    ]
    (member,) = data.ref.members
    assert isinstance(member, VersionRefMember)
    assert member.moved_from == old.members
    assert json.loads(data.ref.to_json())["members"] == [
        {"dataset": DATASET, "version": VERSION}
    ]
    assert data.ref.same_data(old)
    assert old.same_data(data.ref)
    assert data.ref != old


async def test_two_refs_that_move_to_one_dataset_save_and_load() -> None:
    olds = (
        VersionRefMember(dataset=OLD_ID, version="cv_" + "3" * 32),
        VersionRefMember(
            dataset="spec_5d1c0e3f2b4a69788796a5b4c3d2e1f0", version="cv_" + "4" * 32
        ),
    )
    server = Server(
        moved(f"/v2/datasets/{DATASET}/versions/{VERSION}", 308),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
        moved(f"/v2/datasets/{DATASET}/versions/{VERSION}", 308),
        json_response(200, facts()),
    )
    async with v2_client(server) as client:
        data = await client.fetch(DatasetRef(olds))
    assert calls(server).count(f"GET {SIGNED}") == 1
    assert len(data.members) == 1
    (member,) = data.ref.members
    assert isinstance(member, VersionRefMember)
    assert member.moved_from == olds
    reopened = DatasetRef.from_json(data.ref.to_json())
    assert reopened.members == (VersionRefMember(dataset=DATASET, version=VERSION),)
    assert load(data.to_bytes()).ref == reopened


async def test_two_refs_that_move_to_one_dataset_at_two_versions_are_refused() -> None:
    olds = (
        VersionRefMember(dataset=OLD_ID, version="cv_" + "3" * 32),
        VersionRefMember(
            dataset="spec_5d1c0e3f2b4a69788796a5b4c3d2e1f0", version="cv_" + "4" * 32
        ),
    )
    server = Server(
        moved(f"/v2/datasets/{DATASET}/versions/{VERSION}", 308),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
        moved(f"/v2/datasets/{DATASET}/versions/{OTHER_VERSION}", 308),
        json_response(200, facts() | {"id": OTHER_VERSION}),
    )
    async with v2_client(server) as client:
        with pytest.raises(FormatError) as caught:
            await client.fetch(DatasetRef(olds))
    assert caught.value.code == "repeated_spec_id"
    assert caught.value.pointer == "/members/1/dataset"
    named = (*(name for old in olds for name in (old.dataset, old.version)), DATASET)
    for name in (*named, VERSION, OTHER_VERSION):
        assert name in str(caught.value)
    assert len(server.requests) == 6


async def test_a_v1_client_refuses_a_v2_ref_naming_data_api() -> None:
    data = await _v2_dataset()
    server = Server()
    async with v2_client(server, data_api=None) as client:
        with pytest.raises(InvalidRequestError, match='data_api="v2"') as caught:
            await client.fetch(data.ref)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


@pytest.mark.parametrize(
    "options", [{"layout": "long"}, {"latest": "stored"}, {"progress": False}]
)
async def test_a_v2_ref_refuses_other_options(options: dict[str, Any]) -> None:
    data = await _v2_dataset()
    server = Server()
    async with v2_client(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.fetch(data.ref, **options)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


async def test_a_saved_v2_dataset_loads_with_its_ref_and_provenance() -> None:
    data = await _v2_dataset()
    loaded = load(data.to_bytes())
    assert loaded.ref == data.ref
    assert loaded.members == data.members
    assert loaded.to_arrow().equals(data.to_arrow())
    assert Provenance.from_json(data.provenance.to_json()) == data.provenance


def member_parquet(dataset: str) -> bytes:
    """A canonical frame of two rows whose `stat_var` names `dataset`, so each
    version's rows differ."""
    table = pa.table(
        {
            "time_period": ["2022", "2023"],
            "value": [1.5, 2.5],
            "stat_var": [f"dcid:{dataset}"] * 2,
        }
    )
    sink = io.BytesIO()
    pq.write_table(table, sink)
    return sink.getvalue()


_VERSION_PATH = re.compile(r"/v2/datasets/(spec_\w+)/versions(?:/(cv_\w+))?(/data)?")


class VersionServer:
    """Serves the facts and canonical Parquet of any version a request names, at
    its exact id or through the version request, which answers `latest`. Any
    other request gets a 404 problem."""

    def __init__(self, latest: str = VERSION) -> None:
        self.latest = latest
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        url = request.url
        if url.host == "storage.googleapis.com":
            dataset = url.path.rsplit("/", 2)[-2]
            return parquet(member_parquet(dataset))
        found = _VERSION_PATH.fullmatch(url.path)
        if found is None:
            return problem_response("not_found")
        dataset, version, rows = found.groups()
        if rows:
            return redirect(
                f"https://storage.googleapis.com/bucket/{dataset}/{version}"
            )
        body = facts(member_parquet(dataset), dataset=dataset)
        body["id"] = version or self.latest
        body["sentence"] = f"The rows of {dataset}."
        body["citation"][0]["source"] = f"The source of {dataset}"
        body["files"]["parquet"]["href"] = (
            f"/v2/datasets/{dataset}/versions/{body['id']}/data?format=parquet"
        )
        return json_response(200, body)


SECOND = "spec_cb5baa4161de718f18583060674dbca6"
OTHER_VERSION = "cv_fedcba9876543210fedcba9876543210"
TWO = DatasetRef(
    (
        VersionRefMember(dataset=DATASET, version=VERSION),
        VersionRefMember(dataset=SECOND, version=OTHER_VERSION),
    )
)


async def test_a_ref_of_two_versions_fetches_each_into_one_dataset() -> None:
    server = VersionServer()
    async with v2_client(server) as client:
        data = await client.fetch(TWO)
    assert [f"{r.method} {r.url.copy_with(query=None)}" for r in server.requests] == [
        f"GET {VERSION_URL}",
        f"GET {ROWS}",
        f"GET https://storage.googleapis.com/bucket/{DATASET}/{VERSION}",
        f"GET {V2}/datasets/{SECOND}/versions/{OTHER_VERSION}",
        f"GET {V2}/datasets/{SECOND}/versions/{OTHER_VERSION}/data",
        f"GET https://storage.googleapis.com/bucket/{SECOND}/{OTHER_VERSION}",
    ]
    assert [(m.spec.spec_id, m.content_version) for m in data.members] == [
        (DATASET, VERSION),
        (SECOND, OTHER_VERSION),
    ]
    assert data.ref == TWO
    table = data.to_arrow()
    assert table.column_names[0] == "part"
    assert (
        table.column("part").to_pylist()
        == [f"The rows of {DATASET}."] * 2 + [f"The rows of {SECOND}."] * 2
    )
    assert (
        table.column("stat_var").to_pylist()
        == [f"dcid:{DATASET}"] * 2 + [f"dcid:{SECOND}"] * 2
    )
    loaded = load(data.to_bytes())
    assert loaded.ref == TWO
    assert loaded.members == data.members
    assert loaded.to_arrow().equals(table)


async def test_latest_fetches_each_dataset_of_a_ref_in_its_order() -> None:
    server = VersionServer(latest="cv_" + "2" * 32)
    async with v2_client(server) as client:
        data = await client.fetch(TWO, latest=True)
    posts = [r for r in server.requests if r.method == "POST"]
    assert [p.url.path for p in posts] == [
        f"/v2/datasets/{DATASET}/versions",
        f"/v2/datasets/{SECOND}/versions",
    ]
    assert [(m.spec.spec_id, m.content_version) for m in data.members] == [
        (DATASET, "cv_" + "2" * 32),
        (SECOND, "cv_" + "2" * 32),
    ]


REF_VECTORS = sorted(
    path
    for path in (CONTRACT / "refs").glob("*.json")
    if json.loads(path.read_text()).get("expect") == "accept"
)


@pytest.mark.parametrize("path", REF_VECTORS, ids=lambda path: path.stem)
async def test_every_accepted_ref_vector_is_fetched(path: Path) -> None:
    """Native refs read exact versions. Legacy refs require the legacy adapter."""
    ref = DatasetRef.from_json(json.dumps(json.loads(path.read_text())["ref"]))
    server = VersionServer()
    async with v2_client(server) as client:
        if all(isinstance(m, VersionRefMember) for m in ref.members):
            data = await client.fetch(ref)
        else:
            with pytest.raises(InvalidRequestError) as caught:
                await client.fetch(ref)
            assert caught.value.code == "invalid_argument"
            assert server.requests == []
            transport = make(server, data_api="v1")
            async with AsyncClient._over(Session(transport, None)) as legacy:
                with pytest.raises(DfoError) as refused:
                    await legacy.fetch(ref)
            assert server.requests, refused.value
            return
    assert data.ref == ref
    assert load(data.to_bytes()).ref == ref


class Datasets:
    """Serves dataset reads by path, whatever their order."""

    def __init__(self, **replies: httpx2.Response) -> None:
        self.replies = replies
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.replies[request.url.path.rsplit("/", 1)[-1]]


def dataset_body(dataset: str, version: str | None) -> dict[str, Any]:
    """The dataset `GET /v2/datasets/{id}` answers, at its latest `version`."""
    href = f"/v2/datasets/{dataset}/versions"
    latest = version and {
        "id": version,
        "built_at": "2026-12-12T11:30:00Z",
        "retention": "permanent",
        "href": f"{href}/{version}",
    }
    return {
        "id": dataset,
        "kind": "base",
        "latest_version": latest,
        "links": {"versions": href},
    }


async def test_a_check_reads_each_latest_version_on_v2() -> None:
    same, empty = "spec_" + "a" * 32, "spec_" + "b" * 32
    newer = "cv_" + "2" * 32
    server = Datasets(
        **{
            DATASET: json_response(200, dataset_body(DATASET, newer)),
            same: json_response(200, dataset_body(same, VERSION)),
            empty: json_response(200, dataset_body(empty, None)),
            OLD_ID: moved(f"/v2/datasets/{DATASET}", 308),
        }
    )
    ids = [DATASET, same, empty, OLD_ID]
    async with v2_client(server, base_url=ORIGIN, data_api=None) as client:
        found = await client.stored_versions([Spec(name, {}) for name in ids])
    assert found.data_api == "v2"
    assert found.heads == {DATASET: newer, same: VERSION, empty: None, OLD_ID: newer}
    built = StoredVersions(
        {DATASET: VERSION, same: VERSION, empty: None, OLD_ID: newer}, "v2"
    )
    assert found.changed_since(built) == [DATASET]
    assert sorted(f"{r.method} {r.url}" for r in server.requests) == sorted(
        f"GET {V2}/datasets/{name}" for name in [*ids, DATASET]
    )


async def test_a_check_raises_for_a_dataset_v2_does_not_know() -> None:
    known = "spec_" + "a" * 32
    entry = {
        "method": "POST",
        "href": "/v2/search/resolve",
        "body": {"question": "Aid to Kenya"},
    }
    refusal = problem_body("dataset_unknown", next=[entry])
    server = Datasets(
        **{
            known: json_response(200, dataset_body(known, VERSION)),
            DATASET: json_response(
                404, refusal, {"content-type": "application/problem+json"}
            ),
        }
    )
    async with v2_client(server) as client:
        with pytest.raises(NotFoundError) as caught:
            await client.stored_versions([Spec(known, {}), Spec(DATASET, {})])
    assert caught.value.code == "dataset_unknown"
    assert DATASET in str(caught.value)
    assert caught.value.problem is not None
    assert caught.value.problem["next"] == [entry]


@pytest.mark.off_contract(
    "a dataset the client refuses as malformed", paths=(f"GET /v2/datasets/{DATASET}",)
)
@pytest.mark.parametrize(
    "changes",
    [{"id": OLD_ID}, {"latest_version": {}}, {"latest_version": "none"}],
)
async def test_a_check_refuses_a_dataset_it_cannot_read(
    changes: dict[str, Any],
) -> None:
    body = {**dataset_body(DATASET, VERSION), **changes}
    async with v2_client(Server(json_response(200, body))) as client:
        with pytest.raises(DfoError) as caught:
            await client.stored_versions([Spec(DATASET, {})])
    assert caught.value.code == "contract_violation"


async def test_every_read_of_a_check_shares_one_timeout() -> None:
    timeline = Timeline()

    def slow(request: httpx2.Request) -> httpx2.Response:
        timeline.now += 2
        name = request.url.path.rsplit("/", 1)[-1]
        return json_response(200, dataset_body(name, VERSION))

    targets = [Spec(f"spec_{index:032x}", {}) for index in range(12)]
    async with v2_client(slow, timeline=timeline) as client:
        with pytest.raises(DfoTimeoutError):
            await client.stored_versions(targets, timeout=5)


async def test_a_v1_check_sends_one_heads_request() -> None:
    server = Server(
        json_response(200, {"heads": [{"spec_id": OLD_ID, "content_version": VERSION}]})
    )
    async with v2_client(server, data_api="v1") as client:
        found = await client.stored_versions([Spec(OLD_ID, {})])
    assert calls(server) == [f"GET {BASE}/datasets/heads?spec_id={OLD_ID}"]
    assert (found.data_api, found.heads) == ("v1", {OLD_ID: VERSION})


FIRST_EDIT = "spec_8e410000000000000000000000000001"
FLOW = {"measure": "amount", "population_type": "FinancialFlow"}


def edit_errors(body: object) -> list[str]:
    contract = json.loads(STRICT_CONTRACT.read_text())
    validator = jsonschema.Draft202012Validator(
        {"$ref": "#/components/schemas/Edit", "components": contract["components"]}
    )
    return [error.message for error in validator.iter_errors(body)]


class EditServer(VersionServer):
    """A `VersionServer` that stores edits, each under the next of a run of ids,
    and answers a dataset's own read with `definition`. The dataset states each
    party of `takes` as a column. A dataset of one variable has no options."""

    def __init__(
        self,
        definition: Mapping[str, Any] | None = None,
        *,
        takes: tuple[str, ...] = (),
    ) -> None:
        super().__init__()
        self.takes = takes
        self.definition = {"identity_version": 2, "shape": FLOW, **(definition or {})}
        self.edits: list[dict[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        route = f"{request.method} {request.url.path}"
        if route == "POST /v2/datasets":
            self.requests.append(request)
            body = json.loads(request.content)
            assert edit_errors(body) == []
            self.edits.append(body)
            return json_response(
                201,
                self.dataset(f"{FIRST_EDIT[:-1]}{len(self.edits)}"),
                {"Location": "/v2/datasets"},
            )
        if route == f"GET /v2/datasets/{DATASET}":
            self.requests.append(request)
            stated = {
                "columns": [{"name": role, "state": "unstated"} for role in self.takes],
                "kind": "points",
                "spans": False,
                "one_period": False,
                "depth": 0,
            }
            body = {"definition": self.definition, "as_input": stated}
            return json_response(200, {**self.dataset(DATASET), **body})
        if route == f"GET /v2/datasets/{DATASET}/options":
            self.requests.append(request)
            one_variable = "variable" in self.definition["shape"]
            if one_variable or request.url.params["axis"] not in self.takes:
                return problem_response("request_invalid")
            return json_response(200, {"items": [], "partial": False})
        return super().__call__(request)

    def dataset(self, dataset: str) -> dict[str, Any]:
        return {
            "id": dataset,
            "kind": "base",
            "latest_version": None,
            "links": {"versions": f"/v2/datasets/{dataset}/versions"},
        }


@pytest.mark.parametrize(
    ("options", "edit"),
    [
        ({"window": "latest"}, {"set": {"window": {"kind": "latest"}}}),
        (
            {"window": (2015, 2020)},
            {"set": {"window": {"kind": "range", "from": 2015, "to": 2020}}},
        ),
        (
            {"entities": {"destination": ["country/NGA"], "place": ["country/KEN"]}},
            {
                "set": {
                    "roles": {"recipient": ["country/NGA"], "place": ["country/KEN"]}
                },
                "clear": ["open_roles.recipient"],
            },
        ),
        ({"entities": {"place": None}}, {"clear": ["roles.place"]}),
        (
            {"facets": {"measurementMethod": None, "provenance": "dataset/Aid"}},
            {
                "set": {
                    "facets": {"measurement_method": None, "provenance": "dataset/Aid"}
                }
            },
        ),
        (
            {"currency": "EUR"},
            {"set": {"unit": {"currency": "EUR", "prices": "current"}}},
        ),
        (
            {"currency": "EUR", "price_basis": "constant", "base_year": 2022},
            {
                "set": {
                    "unit": {"currency": "EUR", "prices": "constant", "base_year": 2022}
                }
            },
        ),
        ({"party_totals": True}, {"set": {"party_totals": "kept"}}),
    ],
    ids=[
        "latest",
        "years",
        "bound roles",
        "dropped place",
        "facets",
        "currency",
        "constant prices",
        "totals kept",
    ],
)
async def test_an_edit_sends_the_v2_form_of_a_narrowing(
    options: dict[str, Any], edit: dict[str, Any]
) -> None:
    server = EditServer()
    async with v2_client(server) as client:
        assert await client.edit(DATASET, **options) == FIRST_EDIT
    assert server.edits == [{"base": DATASET, **edit}]
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("definition", "entities", "edit"),
    [
        (
            {"open_roles": ["provider"]},
            {"destination": None},
            {
                "set": {"open_roles": ["provider", "recipient"]},
                "clear": ["roles.recipient"],
            },
        ),
        (
            {"open_roles": ["provider"]},
            {"provider": ["country/FRA"], "recipient": None},
            {
                "set": {
                    "roles": {"provider": ["country/FRA"]},
                    "open_roles": ["recipient"],
                },
                "clear": ["roles.recipient"],
            },
        ),
        (
            {"shape": {"variable": "Aid_Total"}},
            {"recipient": None},
            {"clear": ["roles.recipient"]},
        ),
    ],
    ids=["the other party stays open", "the other party bound", "one variable"],
)
async def test_a_dropped_party_is_left_open(
    definition: dict[str, Any], entities: dict[str, Any], edit: dict[str, Any]
) -> None:
    """A party a definition says nothing of keeps its group totals, which a sum
    would count twice, so a dropped one is opened where the shape allows it."""
    server = EditServer(definition)
    async with v2_client(server) as client:
        await client.edit(DATASET, entities=entities)
    assert server.edits == [{"base": DATASET, **edit}]


@pytest.mark.parametrize(
    ("definition", "takes", "options", "edit"),
    [
        (
            {"roles": {"recipient": ["country/ETH"]}},
            ("provider", "recipient"),
            {},
            {"set": {"party_totals": "left_out", "open_roles": ["provider"]}},
        ),
        (
            {"roles": {"provider": ["country/DEU"]}},
            ("provider",),
            {},
            {"set": {"party_totals": "left_out"}},
        ),
        (
            {"roles": {"recipient": ["country/ETH"]}, "open_roles": ["provider"]},
            ("provider", "recipient"),
            {},
            {"set": {"party_totals": "left_out"}},
        ),
        (
            {"roles": {"recipient": ["country/ETH"]}},
            ("provider", "recipient"),
            {"entities": {"recipient": None}},
            {
                "set": {
                    "party_totals": "left_out",
                    "open_roles": ["provider", "recipient"],
                },
                "clear": ["roles.recipient"],
            },
        ),
        (
            {"shape": {"variable": "Gdp"}, "roles": {"place": ["country/KEN"]}},
            ("place",),
            {},
            {"set": {"party_totals": "left_out"}},
        ),
    ],
    ids=[
        "an unstated party",
        "a party it does not take",
        "an open party",
        "a dropped one",
        "one variable of a place",
    ],
)
async def test_leaving_totals_out_opens_each_party_a_dataset_says_nothing_of(
    definition: dict[str, Any],
    takes: tuple[str, ...],
    options: dict[str, Any],
    edit: dict[str, Any],
) -> None:
    server = EditServer(definition, takes=takes)
    async with v2_client(server) as client:
        await client.edit(DATASET, party_totals=False, **options)
    assert server.edits == [{"base": DATASET, **edit}]


async def test_a_dataset_of_one_variable_cannot_leave_totals_out() -> None:
    server = EditServer(
        {"shape": {"variable": "Aid"}, "roles": {"recipient": ["country/ETH"]}},
        takes=("provider", "recipient"),
    )
    async with v2_client(server) as client:
        with pytest.raises(InvalidRequestError, match="provider") as caught:
            await client.fetch(DATASET, party_totals=False)
    assert caught.value.code == "invalid_argument"
    assert server.edits == []


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"entities": {}, "facets": {}},
        {"window": (2020, 2015)},
        {"entities": {"origin": ["country/FRA"], "provider": ["country/DEU"]}},
        {"entities": {"origin": ["country/FRA"], "provider": None}},
        {"entities": {"origin": "country/FRA"}},
        {"price_basis": "constant"},
        {"party_totals": "kept"},
    ],
    ids=str,
)
async def test_a_malformed_edit_sends_nothing(options: dict[str, Any]) -> None:
    server = EditServer()
    async with v2_client(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.edit(DATASET, **options)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


async def test_an_edit_needs_a_dataset_id_and_the_v2_data_api() -> None:
    server = EditServer()
    async with v2_client(server) as client:
        with pytest.raises(InvalidRequestError, match="spec_ or ops_ id"):
            await client.edit("Aid to Kenya", window="latest")
    async with v2_client(server, data_api="v1") as legacy:
        with pytest.raises(InvalidRequestError, match='data_api="v2"'):
            await legacy.edit(DATASET, window="latest")
    assert server.requests == []


async def test_a_narrowed_fetch_reads_the_edited_dataset() -> None:
    server = EditServer()
    async with v2_client(server) as client:
        data = await client.fetch(
            Spec(DATASET, {}, ""), window="latest", currency="EUR"
        )
    assert server.edits == [
        {
            "base": DATASET,
            "set": {
                "window": {"kind": "latest"},
                "unit": {"currency": "EUR", "prices": "current"},
            },
        }
    ]
    assert [request.url.path for request in server.requests[:2]] == [
        "/v2/datasets",
        VERSIONS.removeprefix(V2.removesuffix("/v2")).replace(DATASET, FIRST_EDIT),
    ]
    (member,) = data.members
    assert (member.spec.spec_id, member.content_version) == (FIRST_EDIT, VERSION)


async def test_a_refused_edit_names_its_dataset_and_builds_nothing() -> None:
    requests: list[httpx2.Request] = []

    def refuse(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return problem_response("rate_coverage_gap")

    async with v2_client(refuse) as client:
        with pytest.raises(InvalidRequestError, match=DATASET) as caught:
            await client.fetch(Spec(DATASET, {}, ""), currency="EUR")
    assert caught.value.code == "rate_coverage_gap"
    assert len(requests) == 1
