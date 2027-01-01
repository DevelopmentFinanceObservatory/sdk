"""Fetching a dataset version through the `/v2` data path.

A dataset id and a ref of version members are fetched this way. An exact
version's facts come from `GET /v2/datasets/{id}/versions/{cv}`, which answers
200. The latest version's come from the version request
(`POST /v2/datasets/{id}/versions`), which sends the body `{}` and
`Prefer: wait=N`, waiting at most 60 seconds, or less when the call's deadline
is nearer. It names no `format`, so a stored or just-built version answers with
its facts. It answers in one of three ways:

- 200 or 201 carries the version's facts, whose `files.parquet` has the rows with
  the names of their codes, and an `href` that names the rows URL;
- 202 carries a job, which the fetch reads at `GET /v2/jobs/{id}` with
  `Prefer: wait=N` until it succeeds or fails. A succeeded job's `result.href`
  names the exact version, whose facts the fetch reads there, and the version
  request is never sent again. A failed job raises its problem;
- a problem raises.

The rows URL (`GET .../versions/{cv}/data?format=`) answers 302 to a
signed URL, which `AsyncTransport.download` fetches with no client header when
it is on the storage host. The file must hash to that entry's `sha256`.
`build_dataset` makes the `Dataset` from the facts and the file.
`fetch_versions` fetches several versions, one after another under one deadline,
into one Dataset of a member each. A 308 from any of these routes is followed
with the same method and body, at most `_MOVES_MAX` times. `served_identity` reads the
version the facts must name from the URL the facts came from, so an exact version the
server moved to its kept version is the kept version's member, which records the
requested ids as `moved_from`. Requests the server moved to one version make one member.

An exact version that answers `410 version_expired` is rebuilt once: the
problem's `next` names the version request whose body carries `rebuild`, the
expired `cv_`, which the fetch sends as given. A rebuild that returns
the same `cv_` gives its member; one that returns another raises
`VersionUnavailableError`, downloading nothing.

A problem whose code has a row in the contract's `actions.json` raises the class
of that row, and is retryable when its `action` is `retry`, unless the row is
`wait_for_reset`. Any other maps by its `action`: `retry` is retryable and keeps
the class of its status, `fix` raises `InvalidRequestError` and `stop`
`PermissionDeniedError`, except that a 401 raises `AuthenticationError`, a 404
`NotFoundError` and a 410 `VersionUnavailableError` under either. The error keeps
the problem's `code`. A retryable refusal, such as `503 service_unavailable` with cause
`file_pending`, is sent again after its `Retry-After`, as many times as the
client's `max_retries` allows.

A client with a cache (`dfo._http.cache`) keeps each version it fetches. Online, a fetch
still reads an exact version's facts from the server, one small request, and takes the
file from disk. So a version DFO withdrew or replaced raises, and its copy is removed.
The copy of the facts serves when the server says nothing against the version: the
client is offline, the request failed in a way that can clear, or the version only
expired. A version with a whole copy gets one attempt of at most `_COPY_ATTEMPT_S`,
and once one gets no answer, the rest of the call reads its copies. The latest version is never read from a kept copy of its facts.
"""

import dataclasses
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx2

from dfo._core.codes import (
    CONTRACT_VIOLATION,
    DIGEST_MISMATCH,
    INVALID_ARGUMENT,
    OFFLINE,
    UNEXPECTED_RESPONSE,
    VERSION_UNAVAILABLE,
)
from dfo._core.errors import (
    AuthenticationError,
    DataWarning,
    DfoError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    VersionUnavailableError,
    client_error,
    recast,
    status_class,
    warn,
    with_hint,
)
from dfo._core.parse import parse_notices
from dfo._core.refs import DERIVED_VERSION, OPS_ID, VersionRefMember
from dfo._core.refusals import (
    error_class,
    problem_error,
    trace_id_of,
)
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import CONTENT_VERSION, SPEC_ID, FormatError, Rendering
from dfo._datasets.build import check_strict, response_json, sha256_digest
from dfo._datasets.dataset import Dataset, FetchedMember, build_dataset, fetch_time
from dfo._datasets.progress import BuildProgress, ProgressHandler
from dfo._datasets.version_facts import (
    dataset_id_of,
    facts_manifest,
    member_from_facts,
)
from dfo._generated.error_map import ACTIONS
from dfo._http.cache import KeptFile
from dfo._http.hooks import async_each, async_notify, async_offload
from dfo._http.transport import AsyncTransport

# The longest `Prefer: wait` the contract takes, in seconds.
WAIT_MAX_S = 60

# The longest a request waits on a build whose progress the caller follows, since a
# held request reports nothing until it answers.
_PROGRESS_WAIT_S = 5


# The longest the one attempt to read a version's facts waits, in seconds, when a copy
# on disk can serve it.
_COPY_ATTEMPT_S = 5.0

# The most datasets a stored-versions check reads at once.
_CHECKS_AT_ONCE = 8

# The most 308 moves one request follows.
_MOVES_MAX = 5

_ACTIONS = frozenset({"retry", "fix", "stop"})

# The classes a `fix` or `stop` problem takes on these statuses.
_STATUS_OVERRIDES: dict[int, type[DfoError]] = {
    401: AuthenticationError,
    404: NotFoundError,
    410: VersionUnavailableError,
}


def _problem_class(action: str, status: int, code: str | None) -> type[DfoError]:
    """The class a problem maps to. A code with a row in the contract's actions
    takes its class from the row, whatever the status; a code without one takes it
    from its `action` and status."""
    if code in ACTIONS:
        return error_class(code, status)
    if action == "retry":
        return status_class(status)
    fallback = InvalidRequestError if action == "fix" else PermissionDeniedError
    return _STATUS_OVERRIDES.get(status, fallback)


def v2_error(error: DfoError) -> DfoError:
    """`error` as the class `_problem_class` gives its problem, retryable when the
    problem's `action` is `retry`. `DfoError` still refuses a retry to a code that
    forbids one. An error whose problem carries no action stays as it is."""
    problem = error.problem
    action = problem.get("action") if isinstance(problem, Mapping) else None
    if action not in _ACTIONS or error.status is None:
        return error
    assert isinstance(problem, Mapping)
    retry_after = error.retry_after
    if retry_after is None and isinstance(seconds := problem.get("retry_after"), int):
        retry_after = float(seconds)
    cls = _problem_class(action, error.status, error.code)
    return recast(error, cls, retryable=action == "retry", retry_after=retry_after)


def _wait(transport: AsyncTransport, deadline: float | None, longest: int) -> int:
    """The `Prefer: wait` seconds a request sends: `longest`, or the whole
    seconds left before `deadline` when fewer."""
    if deadline is None:
        return longest
    return max(0, min(longest, int(deadline - transport.now())))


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
    params: Mapping[str, str | Sequence[str]] | None = None,
    wait: int | None = None,
    attempt_timeout: float | None = None,
    max_retries: int | None = None,
    moved: list[str] | None = None,
) -> httpx2.Response:
    """Send one `/v2` request, following a 308 and retrying a retryable refusal at
    most `max_retries` times, or the transport's when None.

    `wait` is the longest `Prefer: wait` to send, in seconds; None sends none.
    `attempt_timeout` bounds one attempt that sends no `Prefer: wait`; None
    takes the transport's. `moved` receives the URL of each 308 followed.

    Raises:
        DfoError: The refusal, mapped by `v2_error`, once retries are spent.
        ContractError: A 308 has no `Location`, names a URL off the API's
            origin, or moves past `_MOVES_MAX` (`contract_violation`).
    """
    attempt = moves = 0
    if max_retries is None:
        max_retries = transport.max_retries
    while True:
        seconds = None if wait is None else _wait(transport, deadline, wait)
        try:
            response = await transport.request(
                method,
                url,
                params=params,
                json=json,
                headers=None if seconds is None else {"Prefer": f"wait={seconds}"},
                timeout=attempt_timeout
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
            if moved is not None:
                moved.append(url)
            continue
        pause = None
        if error.retryable and attempt < max_retries:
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


def _parquet_format(files: Mapping[str, Any]) -> str:
    """The format of the Parquet file in a version's `files` to read: `parquet`,
    whose columns name the codes, or `frame`, the same rows without names, for a
    version kept from `/api/v1` whose `parquet` is not written yet."""
    if "frame" in files and "sha256" not in _object_at(files.get("parquet")):
        return "frame"
    return "parquet"


def _note_warnings(
    facts: Mapping[str, Any], *, strict: bool, trace_id: str | None
) -> None:
    """Issue a version's warnings above `info`, each with `trace_id`, the trace id of
    the response that carried the facts, or raise the first under `strict`."""
    for notice in parse_notices(facts_manifest(facts).get("warnings")):
        if notice.severity == "info":
            continue
        warning = DataWarning(
            notice.message,
            code=notice.code,
            severity=notice.severity,
            trace_id=trace_id,
        )
        if strict:
            raise warning
        warn(warning)


def _rows_file(facts: Mapping[str, Any], trace_id: str | None) -> tuple[str, str]:
    """The rows URL and SHA-256 hex of the facts' Parquet file (`_parquet_format`).

    Raises:
        ContractError: That entry has no `href` or no `sha256`
            (`contract_violation`).
    """
    files = _object_at(facts.get("files"))
    file_format = _parquet_format(files)
    entry = _object_at(files.get(file_format))
    href = entry.get("href")
    sha256 = entry.get("sha256")
    if not isinstance(href, str) or not isinstance(sha256, str):
        raise client_error(
            CONTRACT_VIOLATION,
            "The version's facts list no Parquet file with an href and a sha256 "
            f"at /files/{file_format}",
            trace_id=trace_id,
        )
    return href, sha256


def _object_at(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


@dataclass(frozen=True, slots=True)
class _Version:
    """A version to read: its facts, its own ids, the trace id of the response that
    carried the facts, and its file when it was read from disk.

    `from_disk` says the facts are the copy's, and `unreachable` that they are because
    the server could not be reached."""

    facts: Mapping[str, Any]
    served: VersionRefMember
    trace_id: str | None = None
    file: KeptFile | None = None
    from_disk: bool = False
    unreachable: bool = False


# The dataset and version ids a facts route's path names:
# `.../datasets/{id}/versions/{cv}`, or `.../datasets/{id}/versions` for the
# version request, which names no version.
_FACTS_PATH = re.compile(r"/datasets/([^/]+)/versions(?:/([^/]+))?")


def served_identity(
    response: httpx2.Response, facts: Mapping[str, Any]
) -> VersionRefMember:
    """The dataset version a facts response served: the facts' `dataset.id` and
    `id`, which must be the ids the path of the URL the response came from
    names, after every 308 the request followed. The version request's path
    names the dataset alone. A request the server never moved ends on the URL
    it named, so its facts must name the version it asked for.

    Raises:
        ContractError: The URL is not a facts route, or the facts name another
            dataset or version than its path (`contract_violation`).
    """
    path = response.request.url.path
    named = _FACTS_PATH.search(path)
    dataset, version = dataset_id_of(facts), facts.get("id")
    if (
        named is None
        or named.end() != len(path)
        or not isinstance(dataset, str)
        or not isinstance(version, str)
        or dataset != named[1]
        or (named[2] is not None and version != named[2])
    ):
        raise client_error(
            CONTRACT_VIOLATION,
            f"{path} answered the facts of {dataset!r} at {version!r}, which its "
            "path does not name",
            trace_id=trace_id_of(response),
        )
    return VersionRefMember(dataset=dataset, version=version)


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
    on_progress: ProgressHandler | None,
) -> str:
    """Read a job until it ends, and return the href of the version it built.
    `on_progress` gets the progress each read reports.

    Raises:
        DfoError: The job failed, with its problem mapped by `v2_error`.
        ContractError: A job read answered no job id, an unknown status that is final
            with no result and no problem, or has no `done`, or a
            succeeded job with no `result.href` (`contract_violation`).
    """
    base = transport.base_url
    reads = 0
    while True:
        status = job.get("status")
        job_id = job.get("id")
        if on_progress is not None and (progress := _progress(job)) is not None:
            await async_notify(on_progress, progress)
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
        if status not in ("queued", "running"):
            # A status outside the four is read by `done`: a final job holds a
            # result or a problem, and an unfinished one is read again.
            done = job.get("done")
            if done is True:
                result = job.get("result")
                href = result.get("href") if isinstance(result, Mapping) else None
                if isinstance(href, str):
                    return href
                if isinstance(job.get("problem"), Mapping):
                    raise _job_problem(job, response, transport.origin)
            if not isinstance(done, bool) or done:
                raise client_error(
                    CONTRACT_VIOLATION,
                    f"A job read answered status {status!r} with done {done!r} and "
                    f"no problem, for job {job_id!r}",
                    trace_id=trace_id_of(response),
                )
        if not isinstance(job_id, str):
            raise client_error(
                CONTRACT_VIOLATION,
                f"A job read answered status {status!r} for job {job_id!r}",
                trace_id=trace_id_of(response),
            )
        # A read the server did not hold returns at once, so the next waits.
        if reads and "preference-applied" not in response.headers:
            wait = transport.backoff(reads - 1)
            if deadline is not None:
                wait = min(wait, max(deadline - transport.now(), 0.0))
            await transport.sleep(wait)
        response = await _send(
            transport,
            "GET",
            f"{base}/jobs/{job_id}",
            deadline=deadline,
            wait=_build_wait(on_progress),
        )
        if response.status_code != 200:
            raise _unexpected(response)
        job = _object(response)
        reads += 1


def _build_wait(on_progress: ProgressHandler | None) -> int:
    return WAIT_MAX_S if on_progress is None else _PROGRESS_WAIT_S


def _progress(job: Mapping[str, Any]) -> BuildProgress | None:
    """The progress a job reports, or None when it reports none."""
    progress = _object_at(job.get("progress"))
    dataset = dataset_id_of(job)
    written, estimated = progress.get("rows_written"), progress.get("rows_estimated")
    if not isinstance(dataset, str) or not isinstance(written, int):
        return None
    return BuildProgress(
        dataset, written, estimated if isinstance(estimated, int) else None
    )


async def _rows(transport: AsyncTransport, url: str, deadline: float | None) -> bytes:
    """Download a file through its rows URL, which answers 302 to a signed URL. A
    failure of either request that can clear is tried again through a new signed URL.
    Both share the `max_retries` of one call."""
    attempt = 0
    while True:
        try:
            response = await _send(
                transport, "GET", url, deadline=deadline, max_retries=0
            )
            if response.status_code != 302:
                raise _unexpected(response)
            return await transport.download(_location(response), deadline=deadline)
        except DfoError as error:
            pause = None
            if error.retryable and attempt < transport.max_retries:
                pause = transport.refusal_wait(error, attempt, deadline)
            if pause is None:
                raise
        await transport.sleep(pause)
        attempt += 1


async def fetch_version(
    transport: AsyncTransport,
    dataset_id: str,
    *,
    version: str | None = None,
    stored: bool = False,
    strict: bool = False,
    on_progress: ProgressHandler | None = None,
    timeout: CallTimeout = CLIENT_TIMEOUT,
    deadline: CallTimeout = CLIENT_TIMEOUT,
) -> Dataset:
    """Fetch a dataset's latest version, or the exact `version`, through the
    `/v2` data path.

    Args:
        transport: The transport requests go through.
        dataset_id: A `spec_` id of either identity version, or an `ops_` id.
            The server moves an old id to its identity version 2 dataset with a
            308.
        version: The `cv_` id of the version to fetch, or None for the latest.
        stored: As for `fetch_versions`.
        on_progress: As for `fetch_versions`.
        strict: Raise the facts' first warning above `info` as a
            `DataWarning` in place of issuing each.
        timeout: The longest the fetch takes, in seconds, waits on the build
            and the download included; None waits as long as the build takes.
        deadline: The deadline of a call that already selected the version.

    Returns:
        The version as a Dataset of one member in the frame layout, made by
        `build_dataset`.

    Raises:
        InvalidRequestError: `dataset_id` is not a `spec_` or `ops_` id, or
            `version` is not a `cv_` id (`invalid_argument`); no request is
            sent. A problem whose action is `fix`.
        DfoError: A problem, mapped by its `action` and status.
        ServerError: The Parquet does not match the sha256 the facts give
            (`digest_mismatch`).
        ContractError: A response the contract does not give, or facts of
            another version than `version`.
        VersionUnavailableError: `version` has expired and its rebuild refused,
            or returned another version, which `newest_version` names
            (`version_expired`).
        DataWarning: Under `strict`, the facts' first warning above `info`.
    """
    return await fetch_versions(
        transport,
        [(dataset_id, version)],
        stored=stored,
        strict=strict,
        on_progress=on_progress,
        timeout=timeout,
        deadline=deadline,
    )


async def fetch_versions(
    transport: AsyncTransport,
    versions: Sequence[tuple[str, str | None]],
    *,
    parts: Sequence[tuple[str, ...]] | None = None,
    stored: bool = False,
    strict: bool = False,
    on_progress: ProgressHandler | None = None,
    timeout: CallTimeout = CLIENT_TIMEOUT,
    deadline: CallTimeout = CLIENT_TIMEOUT,
) -> Dataset:
    """Fetch several dataset versions through the `/v2` data path, one after
    another, into one Dataset of a member each, in the order given.

    Args:
        transport: The transport requests go through.
        versions: One `(dataset_id, version)` pair per member, as
            `fetch_version` takes them; a None version fetches the latest.
        parts: The words of the answer parts each pair answers, one entry per pair,
            for a fetch from an answer. Pairs served as one version share a member,
            which names the parts of each.
        stored: Read the version DFO stores as each dataset's latest, for a pair
            that names none, and build one only where DFO stores none.
        strict: As for `fetch_version`.
        on_progress: Called with a build's progress about every
            `_PROGRESS_WAIT_S` seconds while the fetch waits on it.
        timeout: The longest the whole fetch takes, in seconds, every version
            included; None waits as long as the builds take.
        deadline: The deadline of a call that already selected the versions.

    Returns:
        The versions as one Dataset in the frame layout. Several versions stack
        under a first column `part`, each member's rows holding its parts, or its
        sentence when it has none or another version answers the same words.

    Raises:
        InvalidRequestError: No versions, or a malformed id
            (`invalid_argument`); no request is sent.
        DfoError: As for `fetch_version`, from the first version that fails.
        ContractError: As for `fetch_version`, or two versions hold a column
            whose types cannot widen to one (`contract_violation`).
    """
    check_strict(strict)
    if not versions:
        raise client_error(INVALID_ARGUMENT, "A /v2 fetch names at least one version")
    for dataset_id, version in versions:
        _check_ids(dataset_id, version)
    if deadline is CLIENT_TIMEOUT:
        deadline = transport.deadline(transport.call_timeout(timeout))
    # Members keyed by the version the server served, so requests it moved to
    # one version make one member, which answers each and downloads its file once.
    members: dict[tuple[str, str], tuple[FetchedMember, tuple[str, str | None]]] = {}
    unreachable = False
    for index, (dataset_id, version) in enumerate(versions):
        latest = None
        if stored and version is None:
            latest = await _stored_latest(transport, dataset_id, deadline)
        found = await _version_facts(
            transport,
            dataset_id if latest is None else latest.dataset,
            version if latest is None else latest.version,
            deadline=deadline,
            on_progress=on_progress,
            unreachable=unreachable,
        )
        unreachable = unreachable or found.unreachable
        served = found.served
        moves = _moves((dataset_id, version), served)
        answered = parts[index] if parts is not None else ()
        key = (served.dataset, served.version)
        if (held := members.get(key)) is not None:
            shared = dataclasses.replace(held[0], parts=(*held[0].parts, *answered))
            members[key] = (_with_moves(shared, moves), held[1])
            await _keep_facts(transport, found, moves)
            continue
        for member, requested in members.values():
            if member.spec.spec_id == served.dataset:
                raise FormatError(
                    "repeated_spec_id",
                    f"/members/{index}/dataset",
                    f"{_request_text((dataset_id, version))} was served as "
                    f"{served.dataset} at {served.version}, and "
                    f"{_request_text(requested)} as {served.dataset} at "
                    f"{member.content_version}; a ref holds each dataset once, so "
                    "fetch them in separate refs",
                )
        member = await _member(
            transport,
            found,
            moves,
            strict=strict,
            deadline=deadline,
            on_progress=on_progress,
        )
        stale = latest is not None and latest.stale
        members[key] = (
            dataclasses.replace(member, parts=answered, stale=stale),
            (dataset_id, version),
        )
    return await async_offload(
        build_dataset,
        [member for member, _ in members.values()],
        caller=transport.caller,
    )


def _request_text(requested: tuple[str, str | None]) -> str:
    """A requested version as an error names it: `spec_… at cv_…`, or
    `spec_… (latest)`."""
    dataset_id, version = requested
    return f"{dataset_id} (latest)" if version is None else f"{dataset_id} at {version}"


def _moves(
    requested: tuple[str, str | None], served: VersionRefMember
) -> tuple[VersionRefMember, ...]:
    """The requested exact version, when the server served another in its place."""
    dataset_id, version = requested
    if version is None or (dataset_id, version) == (served.dataset, served.version):
        return ()
    return (VersionRefMember(dataset=dataset_id, version=version),)


def _with_moves(
    member: FetchedMember, moves: Sequence[VersionRefMember]
) -> FetchedMember:
    """`member` with `moves` added to the requested ids it records, each once."""
    moved_from = list(member.moved_from)
    moved_from.extend(move for move in moves if move not in moved_from)
    return dataclasses.replace(member, moved_from=tuple(moved_from))


def _check_ids(dataset_id: object, version: object) -> None:
    """Refuse a dataset id that is not a `spec_` or `ops_` id, or a version that is
    neither None nor a `cv_` id, or under an `ops_` id an `ocv_` id
    (`invalid_argument`)."""
    if not isinstance(dataset_id, str) or not (
        SPEC_ID.fullmatch(dataset_id) or OPS_ID.fullmatch(dataset_id)
    ):
        raise client_error(
            INVALID_ARGUMENT,
            f"A /v2 fetch takes a spec_ or ops_ id, not {dataset_id!r}",
        )
    if version is not None and not (
        isinstance(version, str)
        and (
            CONTENT_VERSION.fullmatch(version)
            or (OPS_ID.fullmatch(dataset_id) and DERIVED_VERSION.fullmatch(version))
        )
    ):
        raise client_error(
            INVALID_ARGUMENT,
            f"A /v2 version is a cv_ id, or an ocv_ id of an ops_ dataset, not {version!r}",
        )


async def _version_facts(
    transport: AsyncTransport,
    dataset_id: str,
    version: str | None,
    *,
    deadline: float | None,
    on_progress: ProgressHandler | None,
    unreachable: bool,
) -> _Version:
    """One requested version, as `served_identity` reads it from the URL its facts
    came from. The facts are read at the exact version or through the version
    request. An exact version that answers `410 version_expired` is rebuilt once
    through the request its problem's `next` names, as `_expired_rebuild` reads it,
    unless a copy on disk serves it. Under `unreachable` a copy is read with no
    request."""
    base = transport.base_url
    if version is None:
        response = await _version_request(
            transport,
            f"{base}/datasets/{dataset_id}/versions",
            {},
            deadline,
            on_progress,
        )
        facts = _object(response)
        return _Version(facts, served_identity(response, facts), trace_id_of(response))
    copy = await _kept_copy(transport, dataset_id, version)
    if copy is not None and unreachable:
        return copy
    moved: list[str] = []
    try:
        facts, response, served = await _stored_facts(
            transport,
            f"{base}/datasets/{dataset_id}/versions/{version}",
            deadline,
            attempt_timeout=None
            if copy is None
            else min(_COPY_ATTEMPT_S, transport.attempt_timeout),
            max_retries=None if copy is None else 0,
            moved=moved,
        )
    except DfoError as failure:
        if failure.code in _TAKEN_DOWN:
            await _forget(transport, (dataset_id, version), moved)
        elif failure.code == OFFLINE.code:
            if copy is not None:
                return copy
            if (cache := transport.cache) is not None:
                raise client_error(
                    OFFLINE,
                    f"DFO_OFFLINE=1 is set, and {cache.directory} holds no copy of "
                    f"{dataset_id} at {version}. Fetch it once with the network",
                ) from failure
        elif copy is not None and (
            failure.retryable or failure.code == "version_expired"
        ):
            return dataclasses.replace(copy, unreachable=failure.status is None)
        rebuild = _expired_rebuild(transport, failure, version)
        if rebuild is None:
            raise
        url, body = rebuild
        response = await _version_request(transport, url, body, deadline, on_progress)
        facts = _object(response)
        served = served_identity(response, facts)
        if served.version != version:
            requested = VersionRefMember(dataset=dataset_id, version=version)
            raise _rebuilt_elsewhere(failure, requested, served.version) from None
    trace_id = trace_id_of(response)
    file = None
    if copy is not None and _rows_file(copy.facts, None) == _rows_file(facts, trace_id):
        file = copy.file
    return _Version(facts, served, trace_id, file)


# The codes of a version DFO took down, whose copy is removed.
_TAKEN_DOWN = frozenset({"version_withdrawn", "version_replaced"})


async def _kept_copy(
    transport: AsyncTransport, dataset_id: str, version: str
) -> _Version | None:
    """The whole copy on disk of a requested version, or None."""
    if (cache := transport.cache) is None:
        return None
    facts = await async_offload(cache.facts, dataset_id, version)
    if facts is None:
        return None
    _, sha256 = _rows_file(facts, None)
    if (file := await async_offload(cache.file, sha256)) is None:
        return None
    served = VersionRefMember(dataset=facts["dataset"]["id"], version=facts["id"])
    return _Version(facts, served, file=file, from_disk=True)


async def _forget(
    transport: AsyncTransport, requested: tuple[str, str], moved: Sequence[str]
) -> None:
    """Remove the copies of a version DFO took down, requested under one id and
    moved through the URLs `moved`."""
    if transport.cache is None:
        return
    ids = {requested}
    for url in moved:
        if (named := _FACTS_PATH.search(urlsplit(url).path)) is not None and named[2]:
            ids.add((named[1], named[2]))
    await async_offload(transport.cache.forget, ids)


async def _keep_facts(
    transport: AsyncTransport, version: _Version, moves: Sequence[VersionRefMember]
) -> None:
    """Keep a version's facts on disk under its own ids and the requested ids DFO
    moved to it, so a ref of either reads them offline."""
    if transport.cache is None or version.from_disk:
        return
    for ids in (version.served, *moves):
        await async_offload(
            transport.cache.keep_facts, ids.dataset, ids.version, version.facts
        )


async def _stored_facts(
    transport: AsyncTransport,
    url: str,
    deadline: float | None,
    *,
    attempt_timeout: float | None = None,
    max_retries: int | None = None,
    moved: list[str] | None = None,
) -> tuple[Mapping[str, Any], httpx2.Response, VersionRefMember]:
    """The facts of the stored version at `url`, the response that carried them,
    and the version `served_identity` reads. It builds nothing. The options are
    `_send`'s.

    Raises:
        VersionUnavailableError: DFO moved the version's dataset and kept no version
            for it (`version_unavailable`).
        NotFoundError: DFO holds no such version (`version_unknown`).
    """
    newest = f"{transport.caller}.fetch(ref, latest=True) reads the newest version"
    try:
        response = await _send(
            transport,
            "GET",
            url,
            deadline=deadline,
            attempt_timeout=attempt_timeout,
            max_retries=max_retries,
            moved=moved,
        )
    except DfoError as error:
        if error.code != "version_unknown":
            raise
        raise with_hint(error, f"DFO kept no such version. {newest}.") from error
    if response.status_code != 200:
        raise _unexpected(response)
    if (dataset := _DATASET_PATH.search(response.request.url.path)) is not None:
        raise client_error(
            VERSION_UNAVAILABLE,
            f"DFO kept no version for {urlsplit(url).path.rsplit('/', 1)[-1]}. Its "
            f"dataset is now {dataset[1]}, and {newest}",
            trace_id=trace_id_of(response),
        )
    facts = _object(response)
    return facts, response, served_identity(response, facts)


async def kept_version(
    transport: AsyncTransport, dataset: str, version: str, deadline: float | None
) -> VersionRefMember:
    """The version DFO keeps for one an earlier client saved, which may move it to a
    dataset and version of other ids. Nothing is built.

    Raises:
        DfoError: DFO keeps no such version.
    """
    url = f"{transport.base_url}/datasets/{dataset}/versions/{version}"
    _, _, served = await _stored_facts(transport, url, deadline)
    return served


# The dataset id a dataset route's path names: `.../datasets/{id}`.
_DATASET_PATH = re.compile(r"/datasets/([^/]+)$")


async def latest_versions(
    transport: AsyncTransport, dataset_ids: Sequence[str], *, deadline: float | None
) -> dict[str, str | None]:
    """The latest version of each dataset, by the id asked, or None for a dataset
    with no version yet. Each is one `GET /v2/datasets/{id}`, at most
    `_CHECKS_AT_ONCE` at a time, under one `deadline`. Nothing is built. An old id
    is followed to its dataset, as a fetch follows it.

    Raises:
        DfoError: A dataset could not be read, such as an id DFO does not know
            (`NotFoundError`). The message names the id, and `problem` holds the
            refusal with its `next`.
        ContractError: An answer names another dataset than its path, or holds no
            readable `latest_version` (`contract_violation`).
    """

    async def read(dataset_id: str) -> str | None:
        try:
            latest = await _stored_latest(transport, dataset_id, deadline)
            return None if latest is None else latest.version
        except DfoError as error:
            raise with_hint(
                error, f"The check was reading the latest version of {dataset_id}."
            ) from error

    versions = await async_each(dataset_ids, read, limit=_CHECKS_AT_ONCE)
    return dict(zip(dataset_ids, versions, strict=True))


async def dataset_object(
    transport: AsyncTransport, dataset_id: str, deadline: float | None
) -> tuple[Mapping[str, Any], httpx2.Response]:
    """What `GET /v2/datasets/{id}` answers about a dataset, and the response.

    Raises:
        DfoError: The server answered a problem.
        ContractError: The answer names another dataset than its path
            (`contract_violation`).
    """
    response = await _send(
        transport,
        "GET",
        f"{transport.base_url}/datasets/{dataset_id}",
        deadline=deadline,
    )
    if response.status_code != 200:
        raise _unexpected(response)
    body = _object(response)
    path = response.request.url.path
    named = _DATASET_PATH.search(path)
    if named is None or body.get("id") != named[1]:
        raise client_error(
            CONTRACT_VIOLATION,
            f"{path} answered the dataset {body.get('id')!r}, which its path does "
            "not name",
            trace_id=trace_id_of(response),
        )
    return body, response


@dataclass(frozen=True, slots=True)
class _StoredLatest:
    """The version DFO stores as a dataset's latest: the dataset's own id, the
    version's, and whether DFO marks it as due a check for newer data."""

    dataset: str
    version: str
    stale: bool


async def _stored_latest(
    transport: AsyncTransport, dataset_id: str, deadline: float | None
) -> _StoredLatest | None:
    body, response = await dataset_object(transport, dataset_id, deadline)
    latest = body.get("latest_version")
    if latest is None and "latest_version" in body:
        return None
    version = _object_at(latest).get("id")
    if not isinstance(version, str) or not CONTENT_VERSION.fullmatch(version):
        raise client_error(
            CONTRACT_VIOLATION,
            f"{response.request.url.path} answered a latest_version that is neither "
            "null nor a version with a cv_ id",
            trace_id=trace_id_of(response),
        )
    return _StoredLatest(body["id"], version, _object_at(latest).get("stale") is True)


async def version_file_url(
    transport: AsyncTransport,
    dataset_id: str,
    version: str,
    rendering: Rendering,
    *,
    deadline: float | None,
) -> str:
    """The URL of a stored version's file in `rendering`: the bundle, or the file
    in its format. A Parquet rendering in the frame layout links the file a fetch
    reads (`_parquet_format`). One read of the version's facts finds the ids the
    server holds it under, and nothing is built or kept.

    Raises:
        NotFoundError: DFO holds no such version, or the version's facts list no
            such file (`not_found`).
        VersionUnavailableError: The version expired or was withdrawn.
    """
    base = transport.base_url
    facts, response, served = await _stored_facts(
        transport, f"{base}/datasets/{dataset_id}/versions/{version}", deadline
    )
    files = _object_at(facts.get("files"))
    file_format = "bundle" if rendering.bundle else rendering.format
    if file_format == "parquet" and rendering.layout == "frame":
        file_format = _parquet_format(files)
    if file_format not in files:
        raise NotFoundError(
            f"{served.dataset} at {served.version} has no {file_format} file to link "
            f"to. Its files: {', '.join(files) or 'none'}",
            code="not_found",
            trace_id=trace_id_of(response),
        )
    return (
        f"{base}/datasets/{served.dataset}/versions/{served.version}"
        f"/data?format={file_format}"
    )


async def _version_request(
    transport: AsyncTransport,
    url: str,
    body: Mapping[str, Any],
    deadline: float | None,
    on_progress: ProgressHandler | None,
) -> httpx2.Response:
    """Send the version request at `url` with `body` and return the response
    that holds the facts: its 200 or 201, or the version a 202's job built,
    read at the job's result."""
    response = await _send(
        transport,
        "POST",
        url,
        deadline=deadline,
        json=body,
        wait=_build_wait(on_progress),
    )
    match response.status_code:
        case 200 | 201:
            return response
        case 202:
            href = await _finished_job(
                transport, _object(response), response, deadline, on_progress
            )
            response = await _send(
                transport, "GET", transport.origin_url(href), deadline=deadline
            )
            if response.status_code != 200:
                raise _unexpected(response)
            return response
        case _:
            raise _unexpected(response)


def _expired_rebuild(
    transport: AsyncTransport, failure: DfoError, version: str
) -> tuple[str, Mapping[str, Any]] | None:
    """The version request a `410 version_expired` for `version` names in its
    problem's `next`, as its URL and body: a POST on the API's origin to a
    dataset's `/versions` under the v2 base URL, whose body's `rebuild` is
    `version`. The body is sent as given. None for any other failure, or when
    `next` names no such request."""
    if failure.status != 410 or failure.code != "version_expired":
        return None
    problem = failure.problem if isinstance(failure.problem, Mapping) else {}
    entries = problem.get("next")
    base_path = urlsplit(transport.base_url).path
    for entry in entries if isinstance(entries, list) else ():
        next_request = _object_at(entry)
        href = next_request.get("href")
        body = _object_at(next_request.get("body"))
        if (
            next_request.get("method") != "POST"
            or not isinstance(href, str)
            or body.get("rebuild") != version
        ):
            continue
        try:
            url = transport.origin_url(href)
        except DfoError:
            continue
        parts = urlsplit(url)
        if (
            parts.path.startswith(f"{base_path}/datasets/")
            and _REBUILD_PATH.fullmatch(parts.path.removeprefix(base_path))
            and not parts.query
        ):
            return url, body
    return None


# The path of a dataset's version request under the v2 base URL.
_REBUILD_PATH = re.compile(r"/datasets/[^/]+/versions")


def _rebuilt_elsewhere(
    expired: DfoError, requested: VersionRefMember, built: object
) -> VersionUnavailableError:
    """The error of an expired version whose rebuild returned another version,
    `built`: the `version_expired` refusal, naming the version the rebuild
    returned as the newest."""
    error = recast(
        expired,
        VersionUnavailableError,
        message=f"{requested.dataset} at {requested.version} can no longer be "
        f"fetched: its rebuild returned {built!r}. Fetch the dataset's latest "
        "version to read newer data.",
        retryable=False,
        retry_after=None,
    )
    error.newest_version = built if isinstance(built, str) else None
    return error


async def _member(
    transport: AsyncTransport,
    version: _Version,
    moved_from: tuple[VersionRefMember, ...],
    *,
    strict: bool,
    deadline: float | None,
    on_progress: ProgressHandler | None,
) -> FetchedMember:
    """The member of a version's facts and the Parquet file they name,
    recording `moved_from`, the requested exact versions the server moved to
    this one, when there are any. A file on disk is read in place of a download, and
    a download is kept. A file read that answers `410 version_expired`
    rebuilds the version once, as `_version_facts` does, and reads the rebuilt
    file.

    Raises:
        ContractError: The facts name no Parquet file (`contract_violation`).
    """
    cache, served = transport.cache, version.served
    href, sha256 = _rows_file(version.facts, version.trace_id)
    _note_warnings(version.facts, strict=strict, trace_id=version.trace_id)
    file = version.file
    if file is None and cache is not None:
        file = await async_offload(cache.file, sha256)
    downloaded = file is None
    if file is None:
        try:
            data = await _rows(transport, transport.origin_url(href), deadline)
        except DfoError as failure:
            rebuild = _expired_rebuild(transport, failure, served.version)
            if rebuild is None:
                raise
            url, body = rebuild
            response = await _version_request(
                transport, url, body, deadline, on_progress
            )
            facts = _object(response)
            rebuilt = served_identity(response, facts)
            if rebuilt.version != served.version:
                raise _rebuilt_elsewhere(failure, served, rebuilt.version) from None
            version = _Version(facts, rebuilt, trace_id_of(response))
            href, sha256 = _rows_file(facts, version.trace_id)
            data = await _rows(transport, transport.origin_url(href), deadline)
        file = KeptFile(data, fetch_time())
        digest = await async_offload(sha256_digest, data)
        if digest != f"sha256:{sha256}":
            raise client_error(
                DIGEST_MISMATCH,
                f"The Parquet file hashes to {digest}, not the sha256 its version's "
                f"facts give, {sha256}",
            )
    member = member_from_facts(
        version.facts,
        file.data,
        digest=f"sha256:{sha256}",
        fetched_at=file.fetched_at,
    )
    if cache is not None and downloaded:
        await async_offload(cache.keep_file, sha256, file.data, file.fetched_at)
    await _keep_facts(transport, version, moved_from)
    return dataclasses.replace(member, moved_from=moved_from) if moved_from else member
