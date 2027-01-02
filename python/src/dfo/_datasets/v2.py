"""Fetching a dataset version through the `/v2` data path.

A 202 carries a job, which the fetch reads until it ends. The version request is never
sent again.

An exact version the server moved to its kept version is the kept version's member,
which records the requested ids as `moved_from`.

An exact version that answers `410 version_expired` is rebuilt once. A rebuild that
returns another `cv_` raises `VersionUnavailableError`, downloading nothing.

With a cache (`dfo._http.cache`), a fetch online still reads an exact version's facts
from the server, so a version DFO withdrew or replaced raises, and its copy is removed.
The copy of the facts serves when the client is offline, the request failed in a way
that can clear, or the version only expired. Once one read gets no answer, the rest of
the call reads its copies. The latest version is never read from a kept copy of its
facts.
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

WAIT_MAX_S = 60

# The longest a request waits on a build whose progress the caller follows, since a held
# request reports nothing until it answers.
_PROGRESS_WAIT_S = 5


# The longest the one attempt to read a version's facts waits, in seconds, when a copy
# on disk can serve it.
_COPY_ATTEMPT_S = 5.0

_CHECKS_AT_ONCE = 8

_MOVES_MAX = 5

_ACTIONS = frozenset({"retry", "fix", "stop"})

_STATUS_OVERRIDES: dict[int, type[DfoError]] = {
    401: AuthenticationError,
    404: NotFoundError,
    410: VersionUnavailableError,
}


def _problem_class(action: str, status: int, code: str | None) -> type[DfoError]:
    """The class a problem maps to. A code with a row in the contract's actions takes
    its class from the row, whatever the status. Any other takes it from its `action`
    and status."""
    if code in ACTIONS:
        return error_class(code, status)
    if action == "retry":
        return status_class(status)
    fallback = InvalidRequestError if action == "fix" else PermissionDeniedError
    return _STATUS_OVERRIDES.get(status, fallback)


def v2_error(error: DfoError) -> DfoError:
    """`error` as the class `_problem_class` gives its problem, retryable when the
    problem's `action` is `retry`. `DfoError` still refuses a retry to a code that
    forbids one."""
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
    """The `Prefer: wait` seconds a request sends, no more than are left before
    `deadline`."""
    if deadline is None:
        return longest
    return max(0, min(longest, int(deadline - transport.now())))


def _location(response: httpx2.Response) -> str:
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
    """Send one `/v2` request, following a 308 and retrying a retryable refusal.

    `wait` is the longest `Prefer: wait` to send, and `attempt_timeout` bounds one
    attempt that sends none. `moved` receives the URL of each 308 followed.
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
    """The format of the Parquet file in a version's `files` to read: `parquet`, whose
    columns name the codes, or `frame`, the same rows without names, for a version kept
    from `/api/v1` whose `parquet` is not written yet."""
    if "frame" in files and "sha256" not in _object_at(files.get("parquet")):
        return "frame"
    return "parquet"


def _note_warnings(
    facts: Mapping[str, Any], *, strict: bool, trace_id: str | None
) -> None:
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
    """A version to read. `from_disk` says the facts are the copy's, and `unreachable`
    that they are because the server could not be reached."""

    facts: Mapping[str, Any]
    served: VersionRefMember
    trace_id: str | None = None
    file: KeptFile | None = None
    from_disk: bool = False
    unreachable: bool = False


_FACTS_PATH = re.compile(r"/datasets/([^/]+)/versions(?:/([^/]+))?")


def served_identity(
    response: httpx2.Response, facts: Mapping[str, Any]
) -> VersionRefMember:
    """The dataset version a facts response served, which must be the one the path of
    the URL it came from names, after every 308 followed."""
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
    """Read a job until it ends, and return the href of the version it built."""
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
            # A status outside the four is read by `done`: a final job has a result or a
            # problem, and an unfinished one is read again.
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
    progress = _object_at(job.get("progress"))
    dataset = dataset_id_of(job)
    written, estimated = progress.get("rows_written"), progress.get("rows_estimated")
    if not isinstance(dataset, str) or not isinstance(written, int):
        return None
    return BuildProgress(
        dataset, written, estimated if isinstance(estimated, int) else None
    )


async def _rows(transport: AsyncTransport, url: str, deadline: float | None) -> bytes:
    """Download a file through its rows URL, which answers 302 to a signed URL.

    A failure of either request that can clear is tried again through a new signed URL,
    since a signed URL can expire. Both share the `max_retries` of one call.
    """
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
    """Fetch a dataset's latest version, or the exact `version`. The options are those
    of `fetch_versions`."""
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
    """Fetch several dataset versions, one after another, into one Dataset of a member
    each.

    Each version is a `(dataset_id, version)` pair, where a None version fetches the
    latest. `parts` has the words of the answer parts each pair answers, and pairs
    served as one version share a member. `stored` reads the version DFO stores as a
    dataset's latest, and builds one only where DFO stores none. `strict` raises the
    facts' first warning above `info`. `deadline` is that of a call that already
    selected the versions.
    """
    check_strict(strict)
    if not versions:
        raise client_error(INVALID_ARGUMENT, "A /v2 fetch names at least one version")
    for dataset_id, version in versions:
        _check_ids(dataset_id, version)
    if deadline is CLIENT_TIMEOUT:
        deadline = transport.deadline(transport.call_timeout(timeout))
    # Members keyed by the version the server served, so requests it moved to one
    # version make one member, which answers each and downloads its file once.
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
    dataset_id, version = requested
    return f"{dataset_id} (latest)" if version is None else f"{dataset_id} at {version}"


def _moves(
    requested: tuple[str, str | None], served: VersionRefMember
) -> tuple[VersionRefMember, ...]:
    dataset_id, version = requested
    if version is None or (dataset_id, version) == (served.dataset, served.version):
        return ()
    return (VersionRefMember(dataset=dataset_id, version=version),)


def _with_moves(
    member: FetchedMember, moves: Sequence[VersionRefMember]
) -> FetchedMember:
    moved_from = list(member.moved_from)
    moved_from.extend(move for move in moves if move not in moved_from)
    return dataclasses.replace(member, moved_from=tuple(moved_from))


def _check_ids(dataset_id: object, version: object) -> None:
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
    """One requested version. An exact one that answers `410 version_expired` is rebuilt
    once, unless a copy on disk serves it. Under `unreachable` a copy is read with no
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


_TAKEN_DOWN = frozenset({"version_withdrawn", "version_replaced"})


async def _kept_copy(
    transport: AsyncTransport, dataset_id: str, version: str
) -> _Version | None:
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
    """Keep a version's facts on disk under its ids and the requested ids DFO moved to
    it, so a ref of either reads them offline."""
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
    """The facts of the stored version at `url`, the response that carried them, and the
    version `served_identity` reads. It builds nothing."""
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
    dataset and version of other ids. Nothing is built."""
    url = f"{transport.base_url}/datasets/{dataset}/versions/{version}"
    _, _, served = await _stored_facts(transport, url, deadline)
    return served


_DATASET_PATH = re.compile(r"/datasets/([^/]+)$")


async def latest_versions(
    transport: AsyncTransport, dataset_ids: Sequence[str], *, deadline: float | None
) -> dict[str, str | None]:
    """The latest version of each dataset, by the id asked, or None for a dataset with
    no version yet. Nothing is built."""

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
    """What `GET /v2/datasets/{id}` answers about a dataset, and the response."""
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
    """The URL of a stored version's file in `rendering`. Nothing is built or kept."""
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
    """The URL and body of the rebuild a `410 version_expired` for `version` names in
    its problem's `next`, sent as given, or None."""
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


_REBUILD_PATH = re.compile(r"/datasets/[^/]+/versions")


def _rebuilt_elsewhere(
    expired: DfoError, requested: VersionRefMember, built: object
) -> VersionUnavailableError:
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
    """The member of a version's facts and the Parquet file they name.

    A file on disk is read in place of a download, and a download is kept. A file read
    that answers `410 version_expired` rebuilds the version once.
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
