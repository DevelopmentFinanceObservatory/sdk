"""Fetching a dataset's latest version through the `/v2` data path.

A client built with `data_api="v2"` fetches a dataset id this way. The version
request (`POST /v2/datasets/{id}/versions`) sends the body `{}`, the format the
caller wants and `Prefer: wait=N`, waiting at most 60 seconds, or less when the
call's deadline is nearer. It answers in one of four ways:

- 303 names the rows URL of the stored or just-built version;
- 200 or 201 carries the version's facts, whose `files` name the rows URL;
- 202 carries a job, which the fetch reads at `GET /v2/jobs/{id}` with
  `Prefer: wait=N` until it succeeds or fails. A succeeded job's `result.href`
  names the exact version, whose facts the fetch reads there, and the version
  request is never sent again. A failed job raises its problem;
- a problem raises.

The rows URL (`GET .../versions/{cv}/data?format=`) answers 302 to a signed
URL, which `AsyncTransport.download` fetches with no client header when it is
on the storage host. A 308 from any of these routes is followed with the same
method and body, at most `_MOVES_MAX` times.

A problem maps by its `action`: `retry` is retryable and keeps the class of its
status, `fix` raises `InvalidRequestError` and `stop` `PermissionDeniedError`,
except that a 401 raises `AuthenticationError`, a 404 `NotFoundError` and a 410
`VersionUnavailableError` under either. The error keeps the problem's `code`. A
retryable refusal, such as `503 service_unavailable` with cause
`file_pending`, is sent again after its `Retry-After`, as many times as the
client's `max_retries` allows.
"""

import hashlib
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx2

from dfo._core.codes import (
    CONTRACT_VIOLATION,
    DIGEST_MISMATCH,
    INVALID_ARGUMENT,
    UNEXPECTED_RESPONSE,
)
from dfo._core.errors import (
    AuthenticationError,
    DfoError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    VersionUnavailableError,
    client_error,
    recast,
    status_class,
)
from dfo._core.refs import OPS_ID
from dfo._core.refusals import problem_error, trace_id_of
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import CONTENT_VERSION, SPEC_ID, VersionFile, VersionFormat
from dfo._datasets.build import response_json
from dfo._http.transport import AsyncTransport

FORMATS: tuple[VersionFormat, ...] = ("parquet", "csv", "xlsx", "bundle")

# The longest `Prefer: wait` the contract takes, in seconds.
WAIT_MAX_S = 60

# The most 308 moves one request follows.
_MOVES_MAX = 5

_ACTIONS = frozenset({"retry", "fix", "stop"})

# The classes a `fix` or `stop` problem takes on these statuses.
_STATUS_OVERRIDES: dict[int, type[DfoError]] = {
    401: AuthenticationError,
    404: NotFoundError,
    410: VersionUnavailableError,
}

_ROWS_PATH = re.compile(
    rf"/datasets/({SPEC_ID.pattern})/versions/({CONTENT_VERSION.pattern})/data"
)


def _problem_class(action: str, status: int) -> type[DfoError]:
    if action == "retry":
        return status_class(status)
    fallback = InvalidRequestError if action == "fix" else PermissionDeniedError
    return _STATUS_OVERRIDES.get(status, fallback)


def v2_error(error: DfoError) -> DfoError:
    """`error` as the class its problem's `action` maps to, retryable only for
    `retry`. An error whose problem carries no action stays as it is."""
    problem = error.problem
    action = problem.get("action") if isinstance(problem, Mapping) else None
    if action not in _ACTIONS or error.status is None:
        return error
    assert isinstance(problem, Mapping)
    retry_after = error.retry_after
    if retry_after is None and isinstance(seconds := problem.get("retry_after"), int):
        retry_after = float(seconds)
    return recast(
        error,
        _problem_class(action, error.status),
        retryable=action == "retry",
        retry_after=retry_after,
    )


def _wait(transport: AsyncTransport, deadline: float | None) -> int:
    """The `Prefer: wait` seconds a request sends: `WAIT_MAX_S`, or the whole
    seconds left before `deadline` when fewer."""
    if deadline is None:
        return WAIT_MAX_S
    return max(0, min(WAIT_MAX_S, int(deadline - transport.now())))


def _location(response: httpx2.Response) -> str:
    """The `Location` of a redirect, resolved against the request's URL.

    Raises:
        ContractError: The redirect has no `Location` (`contract_violation`).
    """
    location = response.headers.get("location")
    if not location:
        raise client_error(
            CONTRACT_VIOLATION,
            f"{response.request.method} {response.request.url.path} answered "
            f"HTTP {response.status_code} with no Location",
            status=response.status_code,
            trace_id=trace_id_of(response),
        )
    return urljoin(str(response.request.url), location)


async def _send(
    transport: AsyncTransport,
    method: str,
    url: str,
    *,
    deadline: float | None,
    json: Any = None,
    params: Mapping[str, str] | None = None,
    wait: bool = False,
) -> httpx2.Response:
    """Send one `/v2` request, following a 308 and retrying a retryable refusal.

    Raises:
        DfoError: The refusal, mapped by `v2_error`, once retries are spent.
        ContractError: A 308 has no `Location`, names a URL off the API's
            origin, or moves past `_MOVES_MAX` (`contract_violation`).
    """
    attempt = moves = 0
    while True:
        seconds = _wait(transport, deadline) if wait else None
        try:
            response = await transport.request(
                method,
                url,
                params=params,
                json=json,
                headers=None if seconds is None else {"Prefer": f"wait={seconds}"},
                timeout=None
                if seconds is None
                else seconds + transport.attempt_timeout,
                deadline=deadline,
                max_retries=0,
            )
        except DfoError as failure:
            error = v2_error(failure)
        else:
            if response.status_code != 308:
                return response
            moves += 1
            if moves > _MOVES_MAX:
                raise client_error(
                    CONTRACT_VIOLATION,
                    f"{method} {urlsplit(url).path} moved more than {_MOVES_MAX} times",
                    status=308,
                    trace_id=trace_id_of(response),
                )
            url = transport.origin_url(_location(response))
            continue
        pause = None
        if error.retryable and attempt < transport.max_retries:
            pause = transport.refusal_wait(error, attempt, deadline)
        if pause is None:
            raise error
        await transport.sleep(pause)
        attempt += 1


def _unexpected(response: httpx2.Response) -> DfoError:
    return client_error(
        UNEXPECTED_RESPONSE,
        f"{response.request.method} {response.request.url.path} answered "
        f"HTTP {response.status_code}, which the /v2 contract does not give it",
        status=response.status_code,
        trace_id=trace_id_of(response),
    )


def _object(response: httpx2.Response) -> Mapping[str, Any]:
    body = response_json(response)
    if not isinstance(body, Mapping):
        raise client_error(
            CONTRACT_VIOLATION,
            f"{response.request.url.path} answered a body that is not a JSON object",
            status=response.status_code,
            trace_id=trace_id_of(response),
        )
    return body


def _file_href(
    facts: Mapping[str, Any], format: VersionFormat, response: httpx2.Response
) -> str:
    files = facts.get("files")
    entry = files.get(format) if isinstance(files, Mapping) else None
    href = entry.get("href") if isinstance(entry, Mapping) else None
    if not isinstance(href, str):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The version's facts list no {format} file at /files/{format}/href",
            trace_id=trace_id_of(response),
        )
    return href


def _job_problem(
    job: Mapping[str, Any], response: httpx2.Response, origin: str
) -> DfoError:
    """The error a failed job's problem raises."""
    problem = job.get("problem")
    status = problem.get("status") if isinstance(problem, Mapping) else None
    if not isinstance(status, int) or isinstance(status, bool):
        action = problem.get("action") if isinstance(problem, Mapping) else None
        status = 503 if action == "retry" else 422
    error = problem_error(
        status,
        problem,
        reason="The job failed",
        origin=origin,
        trace_id=trace_id_of(response),
    )
    return v2_error(error)


async def _finished_job(
    transport: AsyncTransport,
    job: Mapping[str, Any],
    response: httpx2.Response,
    deadline: float | None,
) -> str:
    """Read a job until it ends, and return the href of the version it built.

    Raises:
        DfoError: The job failed, with its problem mapped by `v2_error`.
        ContractError: A job read answered no job id, an unknown status, or a
            succeeded job with no `result.href` (`contract_violation`).
    """
    base = transport.v2_base_url
    reads = 0
    while True:
        status = job.get("status")
        if status == "succeeded":
            result = job.get("result")
            href = result.get("href") if isinstance(result, Mapping) else None
            if not isinstance(href, str):
                raise client_error(
                    CONTRACT_VIOLATION,
                    "A succeeded job names no version at /result/href",
                    trace_id=trace_id_of(response),
                )
            return href
        if status == "failed":
            raise _job_problem(job, response, transport.origin)
        job_id = job.get("id")
        if status not in ("queued", "running") or not isinstance(job_id, str):
            raise client_error(
                CONTRACT_VIOLATION,
                f"A job read answered status {status!r} for job {job_id!r}",
                trace_id=trace_id_of(response),
            )
        # A read the server did not hold returns at once, so the next waits.
        if reads and "preference-applied" not in response.headers:
            await transport.sleep(transport.backoff(reads - 1))
        response = await _send(
            transport, "GET", f"{base}/jobs/{job_id}", deadline=deadline, wait=True
        )
        if response.status_code != 200:
            raise _unexpected(response)
        job = _object(response)
        reads += 1


async def _rows(transport: AsyncTransport, url: str, deadline: float | None) -> bytes:
    """Download a file through its rows URL, which answers 302 to a signed URL."""
    response = await _send(transport, "GET", url, deadline=deadline)
    if response.status_code != 302:
        raise _unexpected(response)
    return await transport.download(_location(response), deadline=deadline)


def _ids(url: str, response: httpx2.Response) -> tuple[str, str]:
    """The dataset and version ids a rows URL names."""
    found = _ROWS_PATH.search(urlsplit(url).path)
    if found is None:
        raise client_error(
            CONTRACT_VIOLATION,
            f"The version request redirected to {urlsplit(url).path}, which is not "
            "the rows URL of a version",
            trace_id=trace_id_of(response),
        )
    return found.group(1), found.group(2)


def _check_digest(
    facts: Mapping[str, Any] | None, format: VersionFormat, data: bytes
) -> None:
    files = facts.get("files") if facts is not None else None
    entry = files.get(format) if isinstance(files, Mapping) else None
    expected = entry.get("sha256") if isinstance(entry, Mapping) else None
    if isinstance(expected, str) and hashlib.sha256(data).hexdigest() != expected:
        raise client_error(
            DIGEST_MISMATCH,
            f"The {format} file does not match the sha256 its version's facts give",
        )


async def fetch_version(
    transport: AsyncTransport,
    dataset_id: str,
    *,
    format: VersionFormat = "parquet",
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> VersionFile:
    """Fetch the latest version of a dataset through the `/v2` data path.

    Args:
        transport: A transport whose `v2_base_url` is set.
        dataset_id: A `spec_` id of either identity version, or an `ops_` id.
            The server moves an old id to its identity version 2 dataset with a
            308.
        format: The file to download: `parquet`, `csv`, `xlsx` or `bundle`.
        timeout: The longest the fetch takes, in seconds, waits on the build
            and the download included; None waits as long as the build takes.

    Raises:
        InvalidRequestError: `dataset_id` is not a `spec_` or `ops_` id,
            `format` is not one of `FORMATS`, or the transport has no v2 base
            URL (`invalid_argument`); no request is sent. A problem whose
            action is `fix`.
        DfoError: A problem, mapped by its `action` and status.
        ServerError: The file does not match the sha256 the facts give
            (`digest_mismatch`).
        ContractError: A response the contract does not give.
    """
    if not isinstance(dataset_id, str) or not (
        SPEC_ID.fullmatch(dataset_id) or OPS_ID.fullmatch(dataset_id)
    ):
        raise client_error(
            INVALID_ARGUMENT,
            f"A /v2 fetch takes a spec_ or ops_ id, not {dataset_id!r}",
        )
    if format not in FORMATS:
        raise client_error(
            INVALID_ARGUMENT,
            f"format is one of {', '.join(FORMATS)}, not {format!r}",
        )
    base = transport.v2_base_url
    if base is None:
        raise client_error(
            INVALID_ARGUMENT,
            'A /v2 fetch needs a client built with data_api="v2"',
        )
    deadline = transport.deadline(transport.call_timeout(timeout))
    response = await _send(
        transport,
        "POST",
        f"{base}/datasets/{dataset_id}/versions",
        deadline=deadline,
        json={},
        params={"format": format},
        wait=True,
    )
    facts: Mapping[str, Any] | None = None
    match response.status_code:
        case 303:
            rows_url = _location(response)
        case 200 | 201:
            facts = _object(response)
            rows_url = _file_href(facts, format, response)
        case 202:
            href = await _finished_job(transport, _object(response), response, deadline)
            response = await _send(
                transport, "GET", transport.origin_url(href), deadline=deadline
            )
            if response.status_code != 200:
                raise _unexpected(response)
            facts = _object(response)
            rows_url = _file_href(facts, format, response)
        case _:
            raise _unexpected(response)
    rows_url = transport.origin_url(rows_url)
    dataset, version = _ids(rows_url, response)
    data = await _rows(transport, rows_url, deadline)
    _check_digest(facts, format, data)
    return VersionFile(
        dataset=dataset, version=version, format=format, data=data, facts=facts
    )
