"""Tests for the `/v2` data path: the version request, the job, the rows URL, and
the Dataset made from a version's facts and canonical Parquet.

The bodies follow contract/v2/openapi.yaml in dfo-apis, with ids from its
fixtures. `scripts/gen_sync.py` derives `tests/_sync/datasets/test_v2.py` from
this file, so the sync client passes the same tests.
"""

import io
import json
import pickle
import warnings
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import httpx2
import jsonschema
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    DataWarning,
    DfoError,
    DfoTimeoutError,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    VersionUnavailableError,
)
from dfo._core.refs import (
    DatasetRef,
    DerivedRefMember,
    VersionRefMember,
    member_version,
)
from dfo._core.refusals import error_class as error_class_for
from dfo._core.types import (
    Citation,
    CitationSource,
    FormatError,
    Rendering,
    Spec,
)
from dfo._datasets.build import sha256_digest
from dfo._datasets.bundle import load
from dfo._datasets.dataset import (
    Dataset,
    PartyTotalsLeftOut,
    Provenance,
    _merge_citations,
)
from dfo._datasets.progress import BuildProgress
from dfo._datasets.stored_versions import StoredVersions
from dfo._datasets.v2 import fetch_version
from dfo._datasets.version_facts import facts_manifest
from dfo._http.transport import AsyncTransport, Session
from tests._data import CONTRACT
from tests._datasets import v1_ref
from tests._fetch_support import (
    BASE,
    ORIGIN,
    SIGNED,
    Server,
    json_response,
    parquet,
    redirect,
)
from tests._replies import STRICT_CONTRACT
from tests._v2_bodies import NEVER_RETRIED, problem_body
from tests._versions import (
    DATASET,
    FILE,
    SENTENCE,
    VERSION,
    VersionServer,
    dataset_body,
    facts,
)

pytestmark = pytest.mark.anyio
V2 = f"{ORIGIN}/v2"
OLD_ID = "spec_774d6c001a6250aa67ca676ab067895e"
JOB = "job_01JF8Z6Q3R4S5T6V7W8X9Y0ZAB"
REQUEST_VERSION = f"POST /v2/datasets/{DATASET}/versions"
MALFORMED = pytest.mark.off_contract(
    "facts the client refuses as malformed", paths=(REQUEST_VERSION,)
)
VERSIONS = f"{V2}/datasets/{DATASET}/versions"
VERSION_URL = f"{VERSIONS}/{VERSION}"
ROWS = f"{VERSION_URL}/data"
KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe"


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
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


def make(
    handler: Callable[[httpx2.Request], httpx2.Response],
    timeline: Timeline | None = None,
    **options: Any,
) -> AsyncTransport:
    timeline = timeline or Timeline()
    options.setdefault("api_key", KEY)
    options.setdefault("base_url", BASE)
    return AsyncTransport(
        http_transport=httpx2.MockTransport(handler),
        sleep=timeline.sleep,
        clock=timeline.clock,
        **options,
    )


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
    # These facts are of a version built before `cite_text` and `ref` were recorded.
    (source,) = data.citation.sources
    assert (data.citation.text, source.ref) == ("", "")
    assert (source.publisher, source.attribution) == (None, None)
    assert [(w.code, w.severity, w.spec_id) for w in data.warnings] == [
        ("coverage_below_scope", "info", DATASET)
    ]
    assert data.complete
    assert not data.stale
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


async def test_a_download_that_breaks_is_tried_again_through_a_new_signed_url() -> None:
    timeline = Timeline()
    fresh = SIGNED + "&again=1"
    server = Server(
        json_response(200, facts()),
        redirect(),
        httpx2.Response(503),
        redirect(fresh),
        parquet(FILE),
    )
    async with make(server, timeline) as transport:
        got = await fetch_version(transport, DATASET)
    assert calls(server)[1:] == [
        f"GET {ROWS}?format=parquet",
        f"GET {SIGNED}",
        f"GET {ROWS}?format=parquet",
        f"GET {fresh}",
    ]
    assert len(timeline.sleeps) == 1
    assert_version(got)


async def test_a_download_is_tried_as_often_as_the_retries_allow() -> None:
    replies = [reply for _ in range(2) for reply in (redirect(), httpx2.Response(503))]
    server = Server(json_response(200, facts()), *replies)
    async with make(server, max_retries=1) as transport:
        with pytest.raises(ServerError) as caught:
            await fetch_version(transport, DATASET)
    assert caught.value.code == "download_failed"
    assert calls(server).count(f"GET {SIGNED}") == 2


async def test_a_download_and_its_link_request_share_the_retries() -> None:
    busy = problem_response("service_unavailable", {"retry-after": "1"}, retry_after=1)
    server = Server(
        json_response(200, facts()), busy, redirect(), httpx2.Response(503), busy
    )
    async with make(server, max_retries=2) as transport:
        with pytest.raises(ServerError):
            await fetch_version(transport, DATASET)
    assert calls(server).count(f"GET {ROWS}?format=parquet") == 3


async def test_a_coroutine_a_progress_handler_returns_is_awaited() -> None:
    progress = {"rows_written": 5, "rows_estimated": None}
    replies = (
        json_response(
            202, job("queued", progress=progress), {"location": f"/v2/jobs/{JOB}"}
        ),
        json_response(200, job("succeeded", result=job_result())),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    seen: list[int] = []

    async def show(progress: BuildProgress) -> None:
        seen.append(progress.rows_written)

    async with v2_client(Server(*replies)) as client:
        await client.fetch(DATASET, on_progress=show)
    assert seen == [5, 0]


async def test_a_fetch_reports_the_progress_of_its_build() -> None:
    def at(written: int, estimated: int | None) -> dict[str, Any]:
        return {"rows_written": written, "rows_estimated": estimated}

    server = Server(
        json_response(
            202, job("queued", progress=at(0, None)), {"location": f"/v2/jobs/{JOB}"}
        ),
        json_response(
            200,
            job("running", progress=at(500, 900)),
            {"preference-applied": "wait=5"},
        ),
        json_response(
            200,
            job("succeeded", progress=at(900, 900), result=job_result()),
            {"preference-applied": "wait=5"},
        ),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    seen: list[BuildProgress] = []
    async with v2_client(server) as client:
        await client.fetch(DATASET, on_progress=seen.append)
    assert seen == [
        BuildProgress(DATASET, 0, None),
        BuildProgress(DATASET, 500, 900),
        BuildProgress(DATASET, 900, 900),
    ]
    # A request held for a minute would report nothing for that minute.
    assert {r.headers.get("prefer") for r in server.requests[:3]} == {"wait=5"}


async def test_the_stored_latest_is_read_without_a_build_and_says_if_it_is_stale() -> (
    None
):
    body = dataset_body(DATASET, VERSION)
    body["latest_version"]["stale"] = True
    server = Server(
        json_response(200, body), json_response(200, facts()), redirect(), parquet(FILE)
    )
    async with v2_client(server) as client:
        data = await client.fetch(DATASET, latest="stored")
    assert calls(server)[:2] == [f"GET {V2}/datasets/{DATASET}", f"GET {VERSION_URL}"]
    assert data.stale
    assert "  Stale: " in repr(data)
    assert load(data.to_bytes()).stale


async def test_a_dataset_with_no_stored_version_is_built() -> None:
    server = Server(
        json_response(200, dataset_body(DATASET, None)),
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
    )
    async with v2_client(server) as client:
        data = await client.fetch(DATASET, latest="stored")
    assert calls(server)[1] == f"POST {VERSIONS}"
    assert_version(data)


async def test_the_facts_of_a_computed_version_are_kept_through_save_and_load() -> None:
    inputs = {"in0": "cv_" + "1" * 32}
    resolved = {
        "period": "2022",
        "rule": "half1",
        "left_out": [{"input": "in0", "label": "Ghana"}],
        "from": {"step0": "2015"},
    }
    totals = [{"id": "World", "label": "World (total)"}]
    server = Server(
        json_response(
            200,
            facts()
            | {
                "inputs": inputs,
                "resolved_periods": resolved,
                "party_totals_left_out": totals,
            },
        ),
        redirect(),
        parquet(FILE),
    )
    async with v2_client(server) as client:
        data = await client.fetch(DATASET)
    for each in (data, load(data.to_bytes()), pickle.loads(pickle.dumps(data))):
        (member,) = each.members
        assert each.cite_as == member.cite_as == facts()["cite_as"]
        assert (member.inputs, member.resolved_periods) == (inputs, resolved)
        assert each.party_totals_left_out == (
            PartyTotalsLeftOut(
                spec_id=DATASET,
                role=None,
                every_provenance=True,
                entities=("World",),
                labels={"World": "World (total)"},
            ),
        )
        assert "  Party totals left out: 1" in repr(each)
    (recorded,) = json.loads(data.provenance.to_json())["members"]
    assert (recorded["cite_as"], recorded["inputs"], recorded["resolved_periods"]) == (
        facts()["cite_as"],
        inputs,
        resolved,
    )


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


async def test_rows_redirect_to_another_host_requests_nothing() -> None:
    server = Server(
        json_response(200, facts()),
        moved("https://elsewhere.example/object", 302),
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


@pytest.mark.off_contract(
    "a redirect status the rows URL does not declare",
    paths=(f"GET /v2/datasets/{DATASET}/versions/{VERSION}/data",),
)
async def test_a_rows_url_that_moves_with_another_status_is_unexpected() -> None:
    server = Server(json_response(200, facts()), moved(SIGNED, 303))
    async with make(server) as transport:
        with pytest.raises(ContractError) as caught:
            await fetch_version(transport, DATASET)
    assert (caught.value.code, caught.value.status) == ("unexpected_response", 303)
    assert len(server.requests) == 2


@pytest.mark.off_contract(
    "a file on the API origin, as a local stack serves it",
    paths=(f"GET /v2/datasets/{DATASET}/versions/{VERSION}/blob",),
)
async def test_a_relative_rows_location_resolves_against_the_rows_url() -> None:
    server = Server(json_response(200, facts()), redirect("blob?sig=1"), parquet(FILE))
    async with make(server) as transport:
        got = await fetch_version(transport, DATASET)
    assert calls(server)[2] == f"GET {VERSION_URL}/blob?sig=1"
    # The file is on the API's origin, so the fetch carries the key.
    assert "authorization" in server.requests[2].headers
    assert_version(got)


async def test_a_file_that_is_no_parquet_raises() -> None:
    server = Server(json_response(200, facts(b"PAR1")), redirect(), parquet(b"PAR1"))
    async with make(server) as transport:
        with pytest.raises(ContractError) as caught:
            await fetch_version(transport, DATASET)
    assert caught.value.code == "unexpected_response"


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


async def test_a_base_url_moves_every_path_under_it() -> None:
    base = f"{ORIGIN}/w/T01-run/v2"
    body = facts()
    body["files"]["parquet"]["href"] = (
        f"/w/T01-run/v2/datasets/{DATASET}/versions/{VERSION}/data?format=parquet"
    )
    server = Server(json_response(200, body), redirect(), parquet(FILE))
    async with make(server, base_url=base) as transport:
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


async def test_strict_raises_the_facts_first_warning_before_the_download() -> None:
    server = Server(json_response(200, facts(severity="warn")))
    async with make(server) as transport:
        with pytest.raises(DataWarning) as caught:
            await fetch_version(transport, DATASET, strict=True)
    assert caught.value.code == "coverage_below_scope"
    assert len(server.requests) == 1


async def test_a_warning_has_the_clients_key_redacted() -> None:
    """The body is redacted where it is read, before a warning quotes it."""
    body = facts(severity="warn")
    body["warnings"][0]["detail"] = f"echo {KEY[:12]}\u200b{KEY[12:]}"
    async with make(Server(json_response(200, body))) as transport:
        with pytest.raises(DataWarning) as caught:
            await fetch_version(transport, DATASET, strict=True)
    assert str(caught.value) == "echo [redacted] [coverage_below_scope]"


async def test_an_info_warning_stays_quiet() -> None:
    server = Server(json_response(200, facts()), redirect(), parquet(FILE))
    async with make(server) as transport:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            data = await fetch_version(transport, DATASET, strict=True)
    assert [each.severity for each in data.warnings] == ["info"]


@pytest.mark.parametrize(
    "target",
    [{"spec_id": DATASET, "definition": {}}, None, "Aid to Kenya", "CJmD6XzG"],
    ids=["spec-dict", "none", "question", "bare-share-id"],
)
async def test_a_target_that_names_no_data_sends_nothing(
    target: Any,
) -> None:
    server = Server()
    async with v2_client(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.fetch(target)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


SHARE_URL = "https://developmentfinance.org/s/k3Qx8vTa"


@pytest.mark.parametrize(
    "options",
    [
        {"slot": 0},
        {"slot": True},
        {"slot": "2"},
        {"as_of": "last week"},
        {"as_of": 20261028},
        {"window": "latest"},
        {"entities": {"recipient": ["country/ETH"]}},
        {"facets": {"unit": None}},
        {"party_totals": False},
        {"layout": "long"},
        {"latest": True},
        {"strict": "yes"},
        {"currency": "EUR", "price_basis": "constant", "base_year": 2022},
    ],
    ids=str,
)
async def test_an_option_a_share_does_not_take_is_refused_unsent(
    options: dict[str, Any],
) -> None:
    server = Server()
    async with v2_client(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.fetch(SHARE_URL, **options)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


@pytest.mark.parametrize("target", ["dataset", "ref", "share", "download"])
async def test_offline_refuses_every_request_before_it_is_sent(
    target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DFO_OFFLINE", "1")
    server = Server()
    async with v2_client(server) as client:
        with pytest.raises(NetworkError) as caught:
            if target == "download":
                await client._session.transport.download(SIGNED)
            else:
                version = VersionRefMember(dataset=DATASET, version=VERSION)
                targets = {"dataset": DATASET, "ref": DatasetRef((version,))}
                await client.fetch(targets.get(target, SHARE_URL))
    assert caught.value.code == "offline"
    assert "Signature" not in str(caught.value)
    assert server.requests == []


@pytest.mark.parametrize("as_spec", [False, True])
async def test_a_client_fetches_a_dataset_by_its_id_or_its_spec(as_spec: bool) -> None:
    server = Server(
        json_response(200, facts()),
        redirect(),
        parquet(FILE),
        json_response(200, facts()),
    )
    target = Spec(DATASET, {}, "A sentence.") if as_spec else DATASET
    async with v2_client(server, base_url=ORIGIN) as client:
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
    [
        {"layout": "long"},
        {"latest": True},
        {"latest": "yes"},
        {"strict": "yes"},
        {"slot": 1},
        {"as_of": "2026-10-28"},
    ],
    ids=str,
)
async def test_a_fetch_of_a_dataset_id_refuses_what_it_does_not_take(
    options: dict[str, Any],
) -> None:
    server = Server()
    async with v2_client(server) as client:
        with pytest.raises(InvalidRequestError) as caught:
            await client.fetch(DATASET, **options)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


def v2_client(
    server: Callable[[httpx2.Request], httpx2.Response], **options: Any
) -> AsyncClient:
    return AsyncClient._over(Session(make(server, **options)))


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


CITE_TEXT = "OECD CRS (2026), via the Development Finance Observatory"
CITED = {
    "source": "OECD Creditor Reporting System (CRS)",
    "ref": "dc/OECDCRS",
    "level": "processed",
    "publisher": "OECD",
    "attribution": "OECD (2026), Creditor Reporting System.",
    "licence": "OECD Terms and Conditions",
    "licence_url": "https://www.oecd.org/termsandconditions/",
    "url": "https://data-explorer.oecd.org/",
}


async def _cited() -> Dataset:
    """A version whose facts state its citation in full."""
    stated = facts() | {"cite_text": CITE_TEXT, "citation": [CITED]}
    server = Server(json_response(200, stated), redirect(), parquet(FILE))
    async with make(server) as transport:
        return await fetch_version(transport, DATASET)


async def test_a_version_keeps_and_shows_the_citation_its_facts_state(
    tmp_path: Path,
) -> None:
    data = await _cited()
    source = CitationSource(
        ref="dc/OECDCRS",
        label="OECD Creditor Reporting System (CRS)",
        licence="OECD Terms and Conditions",
        licence_url="https://www.oecd.org/termsandconditions/",
        url="https://data-explorer.oecd.org/",
        publisher="OECD",
        attribution="OECD (2026), Creditor Reporting System.",
    )
    assert data.citation == data.members[0].citation == Citation(CITE_TEXT, (source,))
    assert f"  Cite: {CITE_TEXT}\n" in repr(data)
    attrs = data._attrs()
    assert attrs["citation"] == CITE_TEXT
    assert attrs["attributions"] == [source.attribution]

    path = tmp_path / "data.parquet"
    data.save(path)
    again = load(path)
    assert again.citation == data.citation
    assert again.members == data.members
    assert Provenance.from_json(data.provenance.to_json()) == data.provenance
    # The closed sources keep the keys an earlier release reads. TypeScript's
    # `test/v2.test.ts` holds the same key.
    metadata = data.to_arrow().schema.metadata
    (stored,) = json.loads(metadata[b"dfo.citation"])["sources"]
    assert set(stored) == {"ref", "label", "licence", "licence_url", "url"}
    stated = [{"publisher": source.publisher, "attribution": source.attribution}]
    assert json.loads(metadata[b"dfo.attributions"]) == {
        "citation": stated,
        "member_citations": [stated],
    }


_BARE = CitationSource("", "CRS", url="u")
_NEW = CitationSource("dc/CRS", "CRS", url="u", attribution="OECD (2026).")


# TypeScript's `test/v2.test.ts` holds the same table.
@pytest.mark.parametrize(
    ("first", "second", "merged"),
    [
        (
            Citation("", (replace(_BARE, licence="L"), CitationSource("", "WDI"))),
            Citation("CRS (2026)", (_NEW,)),
            Citation(
                "CRS; WDI; CRS (2026)",
                (replace(_NEW, licence="L"), CitationSource("", "WDI")),
            ),
        ),
        (
            Citation("", (_BARE,)),
            Citation("", (_BARE,)),
            Citation("", (_BARE,)),
        ),
        (
            Citation("A", (_NEW,)),
            Citation("B", (replace(_NEW, attribution="OECD (2025)."),)),
            Citation("A; B", (_NEW, replace(_NEW, attribution="OECD (2025)."))),
        ),
        (
            Citation("", (replace(_BARE, licence="Old"),)),
            Citation("A", (replace(_NEW, licence="New"),)),
            Citation(
                "CRS; A",
                (replace(_BARE, licence="Old"), replace(_NEW, licence="New")),
            ),
        ),
        (
            Citation("A", (replace(_NEW, attribution=None, licence="L"),)),
            Citation("A", (_NEW,)),
            Citation("A", (replace(_NEW, licence="L"),)),
        ),
        (
            Citation("A", (_NEW,)),
            Citation("B", (replace(_NEW, ref="dc/CRS2"),)),
            Citation("A; B", (_NEW, replace(_NEW, ref="dc/CRS2"))),
        ),
    ],
    ids=[
        "old-and-new",
        "two-old",
        "attributions-differ",
        "licences-differ",
        "licence-filled",
        "refs-differ",
    ],
)
async def test_a_joined_citation_keeps_what_every_version_states(
    first: Citation, second: Citation, merged: Citation
) -> None:
    assert _merge_citations([first, second]) == merged
    data = replace(await _v2_dataset(), citation=merged)
    labels = "; ".join(dict.fromkeys(source.label for source in merged.sources))
    assert f"  Source: {labels}\n" in repr(data)


async def test_a_version_without_attributions_saves_no_key_for_them() -> None:
    metadata = (await _v2_dataset()).to_arrow().schema.metadata
    assert b"dfo.attributions" not in metadata


@pytest.mark.parametrize(
    ("stated", "pointer"),
    [
        ({"citation": [], "member_citations": [[{}]]}, "/citation"),
        ({"citation": [{}], "member_citations": []}, "/member_citations"),
        (
            {"citation": [{"publisher": 5}], "member_citations": [[{}]]},
            "/citation/0/publisher",
        ),
    ],
    ids=["source-count", "member-count", "not-text"],
)
async def test_damaged_attributions_raise_format_error(
    tmp_path: Path, stated: dict[str, Any], pointer: str
) -> None:
    table = (await _cited()).to_arrow()
    metadata = {**table.schema.metadata, b"dfo.attributions": json.dumps(stated)}
    path = tmp_path / "damaged.parquet"
    pq.write_table(table.replace_schema_metadata(metadata), path)
    with pytest.raises(FormatError) as caught:
        load(path)
    assert caught.value.pointer == f"/dfo.attributions{pointer}"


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


@pytest.mark.parametrize(
    "options",
    [
        {"layout": "long"},
        {"latest": "newest"},
        {"strict": 1},
        {"slot": 1},
        {"as_of": "2026-10-28"},
        {"window": "latest"},
        {"window": "latest", "latest": True},
        {"entities": {"recipient": None}},
        {"facets": {"unit": "USD"}},
        {"currency": "GBP"},
        {"party_totals": False},
    ],
    ids=str,
)
async def test_a_ref_refuses_what_it_does_not_take(options: dict[str, Any]) -> None:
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
    """A ref of `/v2` versions reads them, and one of `/api/v1` the versions DFO kept
    for them, which it does for no computed one."""
    ref = DatasetRef.from_json(json.dumps(json.loads(path.read_text())["ref"]))
    named = [member_version(member) for member in ref.members]
    old = [
        member_version(member)
        for member in ref.members
        if not isinstance(member, VersionRefMember)
    ]
    moves = {
        pair: (f"spec_{index:032x}", f"cv_{index:032x}")
        for index, pair in enumerate(old)
    }
    server = VersionServer(moved=moves)
    async with v2_client(server) as client:
        if any(isinstance(member, DerivedRefMember) for member in ref.members):
            with pytest.raises(VersionUnavailableError):
                await client.fetch(ref)
            return
        data = await client.fetch(ref)
    assert [member_version(member) for member in data.ref.members] == [
        moves.get(pair, pair) for pair in named
    ]
    assert data.ref.same_data(ref)
    assert ref.same_data(data.ref)
    assert load(data.to_bytes()).ref == data.ref


async def test_the_latest_of_a_v1_ref_is_the_latest_of_each_dataset() -> None:
    ref = v1_ref("ref-one-member")
    ((dataset, _),) = [member_version(member) for member in ref.members]
    server = VersionServer(latest=OTHER_VERSION)
    async with v2_client(server) as client:
        data = await client.fetch(ref, latest=True)
    assert calls(server)[0] == f"POST {V2}/datasets/{dataset}/versions"
    assert data.members[0].content_version == OTHER_VERSION


async def test_the_latest_of_a_v1_ref_saved_without_totals_leaves_them_out() -> None:
    ref = v1_ref("ref-without-party-totals")
    ref = DatasetRef.from_json(ref.to_json().replace(SECOND, DATASET))
    roles = {"provider": ["country/DEU"], "recipient": ["country/NGA"]}
    server = EditServer({"roles": roles}, takes=("provider", "recipient"))
    async with v2_client(server) as client:
        data = await client.fetch(ref, latest=True)
    assert server.edits == [{"base": DATASET, "set": {"party_totals": "left_out"}}]
    assert data.members[0].spec.spec_id == FIRST_EDIT


async def test_a_computed_version_of_v1_names_the_dataset_it_moved_to() -> None:
    old = ("ops_" + "5" * 32, "ocv_" + "6" * 32)
    server = VersionServer(moved={old: (DATASET, VERSION)})
    async with make(server) as transport:
        with pytest.raises(VersionUnavailableError) as caught:
            await fetch_version(transport, old[0], version=old[1])
    assert caught.value.code == "version_unavailable"
    for named in (old[1], DATASET, "latest=True"):
        assert named in str(caught.value)
    assert not any("/data?" in call for call in calls(server))


async def test_a_version_dfo_did_not_keep_says_how_to_read_the_latest() -> None:
    server = Server(problem_response("version_unknown", {}))
    async with make(server) as transport:
        with pytest.raises(NotFoundError) as caught:
            await fetch_version(transport, DATASET, version=VERSION)
    assert caught.value.code == "version_unknown"
    assert "latest=True" in str(caught.value)


class Datasets:
    """Serves dataset reads by path, whatever their order."""

    def __init__(self, **replies: httpx2.Response) -> None:
        self.replies = replies
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.replies[request.url.path.rsplit("/", 1)[-1]]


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
    async with v2_client(server, base_url=ORIGIN) as client:
        found = await client.stored_versions([Spec(name, {}) for name in ids])
    assert found.heads == {DATASET: newer, same: VERSION, empty: None, OLD_ID: newer}
    built = StoredVersions(
        {DATASET: VERSION, same: VERSION, empty: None, OLD_ID: newer}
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
        # A set or a map's view posts in an order that changes between runs.
        {"entities": {"origin": {"country/FRA", "country/DEU"}}},
        {"entities": {"origin": {"country/FRA": "France"}}},
        {"entities": {"origin": {"country/FRA": "France"}.values()}},
        {"price_basis": "constant"},
        {"base_year": 2022},
        {"currency": "eur"},
        {"currency": 978},
        {"currency": "EUR", "price_basis": "real"},
        {"currency": "EUR", "price_basis": "constant"},
        {"currency": "EUR", "base_year": 2022},
        {"currency": "EUR", "price_basis": "constant", "base_year": True},
        {"currency": "EUR", "facets": {"unit": "USD"}},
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


async def test_an_edit_needs_a_dataset_id() -> None:
    server = EditServer()
    async with v2_client(server) as client:
        with pytest.raises(InvalidRequestError, match="spec_ or ops_ id"):
            await client.edit("Aid to Kenya", window="latest")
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
