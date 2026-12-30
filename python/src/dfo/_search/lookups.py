"""Lookups for codes in the code registry and the StatVars Search serves.

A client carries them as `client.lookup`, and `dfo.lookup` holds the same calls on
the default client.

`error_code` returns a `Code`, which keeps the decoded response as `raw`. The body
must be an object holding the members that type reads, each as its JSON type, else
it raises `ContractError` (`contract_violation`) with the pointer of the member it
lacks. Such a body that is a problem document sent with a success status, a string
`code` and no `kind`, raises as the class the contract maps that code to, else
`contract_violation`. The client reads the rest tolerantly, so an unknown member or
enum value passes through untouched.

`stat_vars` reads the server's indicator table, a Parquet file
`dfo._search.stat_vars` decodes, from `GET /v2/graph/node?kind=indicator`, which
answers a signed URL. Each call downloads the file, concurrent calls share one
download, and the lookup keeps the decoded table while the file is unchanged.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx2
from typing_extensions import deprecated

from dfo._core.codes import (
    DEADLINE_EXCEEDED,
    INVALID_ARGUMENT,
    NAME_DEPRECATED,
    UNEXPECTED_RESPONSE,
)
from dfo._core.errors import (
    ContractError,
    DfoError,
    client_error,
    client_warning,
    warn,
)
from dfo._core.lookup_results import Code, read_code
from dfo._core.parse import JsonType, require_members
from dfo._core.refusals import CODE, describing, trace_id_of
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout, passed
from dfo._core.types import matches
from dfo._datasets.build import response_json, sha256_digest
from dfo._http.hooks import KeyedLock, OverranError, async_offload, async_within
from dfo._http.transport import AsyncTransport
from dfo._search.stat_vars import (
    StatVarOrigin,
    StatVars,
    StatVarTable,
    check_filters,
    read_stat_var_table,
)

# The most decoded bytes the StatVar table's body may hold. The table is about
# 5 MB, so a body past this is a fault, refused before it is all read.
STAT_VAR_TABLE_MAX_BYTES = 256 * 2**20


def _lookup_body[T](
    transport: AsyncTransport,
    response: httpx2.Response,
    schema: str,
    required: tuple[tuple[str, JsonType], ...],
    read: Callable[[Any], T],
) -> T:
    """The result `read` makes of a lookup's decoded body, once the body holds
    what `schema` requires. A `ContractError` from `read` carries the response's
    trace id.

    Raises:
        DfoError: The body lacks a required member and is a problem document. It
            raises as the class the contract maps its code to.
        ContractError: The body is not JSON (`unexpected_response`); it lacks a
            required member, or holds one as another JSON type, and is no
            problem document; the problem document's code is one the contract
            does not map; or `read` refuses the body (`contract_violation`).
    """
    body = response_json(response)
    try:
        with describing(trace_id_of(response, body)):
            return read(require_members(body, schema, required))
    except ContractError:
        if (problem := transport.success_problem(response, body)) is not None:
            raise problem from None
        raise


async def _stat_var_bytes(
    transport: AsyncTransport, *, deadline: float | None
) -> bytes:
    """The indicator table's bytes. A download that fails retryably asks the route
    for a fresh signed URL, once, within `deadline`."""
    failure: DfoError | None = None
    for _ in range(2):
        response = await transport.request(
            "GET",
            f"{transport.base_url}/graph/node",
            params={"kind": "indicator", "format": "parquet"},
            deadline=deadline,
        )
        location = response.headers.get("location")
        if response.status_code != 302 or not location:
            raise client_error(
                UNEXPECTED_RESPONSE,
                "The indicator table did not return a signed download",
            )
        try:
            return await transport.download(
                urljoin(str(response.request.url), location),
                deadline=deadline,
                max_bytes=STAT_VAR_TABLE_MAX_BYTES,
            )
        except DfoError as error:
            if not error.retryable:
                raise
            failure = error
    assert failure is not None
    raise failure


@dataclass(slots=True, eq=False)
class _HeldTable:
    """The newest indicator table a lookup decoded, the digest of its bytes and
    the number of loads that have finished."""

    digest: str = ""
    table: StatVarTable | None = None
    loads: int = 0


# One load of the indicator table at a time for each lookup's held table.
_TABLE_LOADS = KeyedLock()


async def _stat_var_table(
    transport: AsyncTransport, held: _HeldTable, *, deadline: float | None
) -> StatVarTable:
    """The current indicator table. A call that waited while another loaded it
    takes that table, and a download with the held table's digest is not decoded
    again. Each event loop waits apart from the others and from the threads.

    Raises:
        DfoTimeoutError: The wait or the load passed `deadline`
            (`deadline_exceeded`).
    """
    loads = held.loads
    wait = None if deadline is None else deadline - transport.now()
    async with _TABLE_LOADS.hold(held, timeout=wait):
        if held.table is not None and held.loads != loads:
            return held.table
        data = await _stat_var_bytes(transport, deadline=deadline)
        digest = await _offload_within(
            transport, deadline, "the StatVar table was hashed", sha256_digest, data
        )
        table = held.table
        if table is None or digest != held.digest:
            table = await _offload_within(
                transport,
                deadline,
                "the StatVar table was decoded",
                read_stat_var_table,
                data,
            )
        held.digest, held.table = digest, table
        held.loads += 1
        return table


def _check_deadline(
    transport: AsyncTransport, deadline: float | None, what: str
) -> None:
    """Raise once `deadline` has passed, since a step on a worker thread runs
    to its end whatever the deadline.

    Raises:
        DfoTimeoutError: `deadline` passed (`deadline_exceeded`).
    """
    if deadline is not None and transport.now() >= deadline:
        raise client_error(
            DEADLINE_EXCEEDED, f"{passed(deadline).capitalize()} while {what}"
        )


async def _offload_within[**P, R](
    transport: AsyncTransport,
    deadline: float | None,
    what: str,
    function: Callable[P, R],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    """`function(*args, **kwargs)` on a worker thread, waited for until `deadline`.

    The async client stops waiting at the deadline and leaves the thread to
    finish in the background. The sync client runs the call on the calling
    thread, which nothing can interrupt, so it checks the deadline once the call
    ends.

    Raises:
        DfoTimeoutError: `deadline` passed (`deadline_exceeded`).
    """
    left = None if deadline is None else max(deadline - transport.now(), 0)
    try:
        result = await async_within(
            left, lambda: async_offload(function, *args, **kwargs)
        )
    except OverranError as exc:
        assert deadline is not None
        raise client_error(
            DEADLINE_EXCEEDED, f"{passed(deadline).capitalize()} while {what}"
        ) from exc
    _check_deadline(transport, deadline, what)
    return result


class AsyncLookup:
    """A code's registry entry, and the StatVars Search serves."""

    def __init__(self, transport: AsyncTransport) -> None:
        """Look up through `transport`."""
        self._transport = transport
        self._indicators = _HeldTable()

    def __repr__(self) -> str:
        return f"<{type(self).__name__}: error_code(code), stat_vars()>"

    async def error_code(self, code: str, /) -> Code:
        """The registry entry for one of DFO's own error or warning codes, such as
        `spec_not_found`, which says what that refusal or warning means.

        The registry sits at the API host's root, the page an error's `docs_url`
        names.

        Raises:
            InvalidRequestError: `code` is not lower-case snake case
                (`invalid_argument`); no request is sent.
            NotFoundError: The registry holds no such code.
        """
        if not matches(CODE, code):
            raise client_error(
                INVALID_ARGUMENT,
                f"{code!r} is not a code, which is a lower-case letter followed "
                "by lower-case letters, digits or _",
            )
        url = self._transport.origin_url(f"/codes/{code}")
        response = await self._transport.request("GET", url)
        return _lookup_body(
            self._transport,
            response,
            "CodeRegistryEntry",
            (("code", "string"), ("mappings", "array")),
            read_code,
        )

    # The marker is for type checkers alone. The call warns through the client.
    @deprecated("Use `lookup.error_code`.", category=None)
    async def code(self, code: str, /) -> Code:
        """The deprecated name of `error_code`, removed in 0.4.0.

        Warns `DfoDeprecationWarning` (`name_deprecated`) at the caller's line.
        """
        warn(
            client_warning(
                NAME_DEPRECATED,
                "lookup.code is deprecated and removed in 0.4.0; use lookup.error_code",
            )
        )
        return await self.error_code(code)

    async def stat_vars(
        self,
        *,
        origin: StatVarOrigin | None = None,
        source: str | None = None,
        dataset: str | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> StatVars:
        """Every StatVar DFO Search serves, about 200,000, as a table with one
        row per StatVar, holding its dcid, name, origins, datasets and sources.

        The client reads one Parquet file the server builds per catalogue
        build and applies the filters itself, which combine. Each call downloads
        the file, concurrent calls share one download, and the client keeps the
        decoded table in memory while the file is unchanged.

        Args:
            origin: Keep the StatVars served under one origin group: `dfo`,
                `data_commons` or `un`. An origin the deployment does not serve
                gives no rows, `complete` False and the gap
                `origin_not_served`.
            source: Keep the StatVars held by a source's datasets, by the
                source's dcid, as the `sources` column holds it.
            dataset: Keep the StatVars a dataset holds, by its ref, as the
                `datasets` column holds it. A base Data Commons dataset holds
                those with data at the places Search scans.
            timeout: The longest the call takes, in seconds, reading and
                filtering the table included. Defaults to the client's
                `timeout`.

        Raises:
            InvalidRequestError: `origin` is not one of the three groups, or
                `source` or `dataset` is not a non-empty string
                (`invalid_argument`), and no request is sent.
            NotFoundError: The table holds no such source or dataset
                (`node_not_held`), and the message names the nearest it holds.
                A source or dataset it holds with no StatVars gives an empty,
                complete list. A deployment with no origin catalogue to list
                from raises it with `not_found`.
            ServerError: The file passed 256 MiB (`response_too_large`).
            ContractError: The route answered anything but a 302 to the file
                (`unexpected_response`), or the file is not a Parquet table of
                the contract's columns and metadata, or a `source` or `dataset`
                filter meets a table that does not list the refs it holds
                (`contract_violation`).
            DfoTimeoutError: `timeout` passed, while the file downloaded or
                while it was decoded or filtered (`deadline_exceeded`). The
                async client raises at the deadline and leaves a decode or
                filter under way to finish on its worker thread. The sync
                client decodes and filters on the calling thread, which cannot
                be interrupted, so it raises once the step ends.
            NetworkError: `DFO_OFFLINE=1` is set (`offline`).
        """
        check_filters(origin=origin, source=source, dataset=dataset)
        transport = self._transport
        deadline = transport.deadline(transport.call_timeout(timeout))
        table = await _stat_var_table(transport, self._indicators, deadline=deadline)
        return await _offload_within(
            transport,
            deadline,
            "the StatVar table was filtered",
            table.select,
            origin=origin,
            source=source,
            dataset=dataset,
        )
