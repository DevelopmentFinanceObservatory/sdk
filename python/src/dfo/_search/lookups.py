"""Lookups for names and nodes in the graph, codes in the code registry and the
StatVars Search serves.

A client carries them as `client.lookup`, and `dfo.lookup` holds the same calls on
the default client.

`resolve` reads what names mean at `GET /v2/graph/node?name=`, `node` one node at
`/detail`, and `members` every page of a node's members at `/members`.

Each lookup returns a small frozen type from `dfo.types`. `Match`, `Node` and `Code`
keep the decoded response as `raw`. The body must be an object holding the members
that type reads, each as its JSON type, else it raises `ContractError` (`contract_violation`) with the pointer of the member it
lacks. Such a body that is a problem document sent with a success status, a string
`code` and no `kind`, raises as the class the contract maps that code to, else
`contract_violation`. The client reads the rest tolerantly, so an unknown member or
enum value passes through untouched.

`stat_vars` reads the server's indicator table, a Parquet file
`dfo._search.stat_vars` decodes, from `GET /v2/graph/node?kind=indicator`, which
answers a signed URL. Each call downloads the file, concurrent calls share one
download, and the lookup keeps the decoded table while the file is unchanged.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from urllib.parse import urljoin

import httpx2
from typing_extensions import deprecated

from dfo._core.codes import (
    CONTRACT_VIOLATION,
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
from dfo._core.lookup_results import (
    Code,
    Match,
    Members,
    Node,
    read_code,
    read_matches,
    read_members,
    read_node,
)
from dfo._core.parse import JsonType, require_members
from dfo._core.refusals import CODE, describing, trace_id_of
from dfo._core.text import capped, control_fault, has_dot_segment
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout, passed
from dfo._core.types import matches
from dfo._datasets.build import response_json, sha256_digest
from dfo._datasets.v2 import _send, _unexpected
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

# The route of the graph's nodes, under the base URL.
_NODES = "/graph/node"
# The most names one lookup takes, and the most characters of each.
NAMES_MAX = 25
NAME_LENGTH_MAX = 200
# The most members a page holds.
_PAGE_SIZE = "500"

type Relation = Literal["includes", "child", "code", "variable", "dataset"]
"""How a node's members relate to it."""


def _check_id(node_id: object) -> None:
    """Refuse a node id that no node has: an empty one, or one that holds a control
    character, a `?`, a `#` or a `.` or `..` segment.

    Raises:
        InvalidRequestError: `invalid_argument`.
    """
    if not isinstance(node_id, str) or not node_id:
        problem = "is not a non-empty string"
    elif fault := control_fault(node_id):
        problem = f"holds {fault}"
    elif "?" in node_id or "#" in node_id:
        problem = "holds a ? or a #"
    elif has_dot_segment(node_id):
        problem = "holds a . or .. segment"
    else:
        return
    raise client_error(
        INVALID_ARGUMENT, f"The node id {problem}; pass one such as country/NGA"
    )


async def _graph_body[T](
    transport: AsyncTransport,
    route: str,
    *,
    params: Mapping[str, str | Sequence[str]],
    schema: str,
    read: Callable[[Any], T],
    required: tuple[tuple[str, JsonType], ...] = (),
    deadline: float | None,
) -> tuple[T, Any]:
    """What `read` makes of a graph route's reply, and the decoded body."""
    response = await _send(
        transport,
        "GET",
        f"{transport.base_url}{route}",
        params=params,
        deadline=deadline,
    )
    if response.status_code != 200:
        raise _unexpected(response)
    return _lookup_body(
        transport, response, schema, required, lambda body: (read(body), body)
    )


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
    """Names to ids, a graph node and its members, a code's registry entry, and the
    StatVars Search serves."""

    def __init__(self, transport: AsyncTransport) -> None:
        """Look up through `transport`."""
        self._transport = transport
        self._indicators = _HeldTable()

    def __repr__(self) -> str:
        return (
            f"<{type(self).__name__}: resolve(*names), node(id), members(id), "
            "error_code(code), stat_vars()>"
        )

    async def resolve(
        self, *names: str, timeout: CallTimeout = CLIENT_TIMEOUT
    ) -> list[Match]:
        """What each name means in the graph, such as "Kenya", "OECD" or "Sahel":
        one `Match` per name, in order.

        A name can mean a place, an organisation, a group or a code of any code
        list. Read each match by its `status`: `found` has its `node`, `ambiguous`
        its `choices`, and `not_held` the `near_matches` of a similar name, if any.
        A found match goes into `entities=` and `dfo.analysis.filter(keep=...)` as
        it is.

        Args:
            names: 1 to 25 names, each of 1 to 200 characters.
            timeout: The longest the call takes, in seconds. Defaults to the
                client's `timeout`.

        Raises:
            InvalidRequestError: There are no names, more than 25, or one that is
                not text of 1 to 200 characters (`invalid_argument`); no request
                is sent.
            ContractError: The answer lacks a member the client reads, or holds
                another number of results than names (`contract_violation`).
            DfoError: The server refused the request.
        """
        if not 1 <= len(names) <= NAMES_MAX:
            raise client_error(
                INVALID_ARGUMENT,
                f"resolve takes 1 to {NAMES_MAX} names, such as resolve('Kenya', "
                f"'Ghana'), not {len(names)}",
            )
        for name in names:
            if not isinstance(name, str) or not 1 <= len(name) <= NAME_LENGTH_MAX:
                raise client_error(
                    INVALID_ARGUMENT,
                    f"A name is text of 1 to {NAME_LENGTH_MAX} characters, not "
                    f"{capped(repr(name))}",
                )
        transport = self._transport
        matches, _ = await _graph_body(
            transport,
            _NODES,
            params={"name": list(names)},
            schema="NameLookup",
            required=(("items", "array"),),
            read=lambda body: read_matches(body, len(names)),
            deadline=transport.deadline(transport.call_timeout(timeout)),
        )
        return matches

    async def node(
        self,
        id: str,
        /,
        *,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Node:
        """One node by its id, such as `country/NGA`. Its `raw` can hold
        `documentation` for a source, `coverage` for an indicator and `neighbours`.

        Args:
            id: The node's id.
            timeout: The longest the call takes, in seconds. Defaults to the
                client's `timeout`.

        Raises:
            InvalidRequestError: `id` is empty, or holds a `.` or `..` segment, a
                `?`, a `#` or a control character (`invalid_argument`); no request
                is sent.
            NotFoundError: The graph holds no node with that id (`not_found`).
            ContractError: The answer lacks a member the client reads
                (`contract_violation`).
        """
        _check_id(id)
        transport = self._transport
        node, _ = await _graph_body(
            transport,
            f"{_NODES}/detail",
            params={"id": id},
            schema="NodeDetail",
            read=read_node,
            deadline=transport.deadline(transport.call_timeout(timeout)),
        )
        return node

    async def members(
        self,
        id: str,
        /,
        *,
        relation: Relation = "includes",
        as_of: date | None = None,
        projection: str | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Members:
        """Every member of a node by one relation, such as the countries of a group.

        The client reads every page of the listing. `gaps` is not empty when the
        listing is incomplete.

        Args:
            id: The node's id, such as `EuropeanUnion`.
            relation: `"includes"` gives the members of a group, `"child"` the
                nodes below one, `"code"` the codes of a code list, `"variable"`
                the variables and `"dataset"` the datasets of a node.
            as_of: The date to read membership on, for `"includes"` alone.
            projection: Which members of a group to list, for `"includes"` alone:
                `"countries"`, the server's default, `"other_states"`,
                `"territories"`, `"former_states"` or `"institutions"`.
            timeout: The longest the whole call takes, in seconds. Defaults to the
                client's `timeout`.

        Raises:
            InvalidRequestError: `id` is malformed, as `node` refuses it, or `as_of`
                is not a date (`invalid_argument`), and no request is sent; or the
                server refused the request, such as a date for a group whose
                authority states none (`request_invalid`).
            NotFoundError: The graph holds no node with that id (`not_found`).
            ContractError: The answer lacks a member the client reads, or names a
                page it gave before (`contract_violation`).
        """
        _check_id(id)
        params: dict[str, str | Sequence[str]] = {
            "id": id,
            "relation": relation,
            "page_size": _PAGE_SIZE,
        }
        if as_of is not None:
            if not isinstance(as_of, date) or isinstance(as_of, datetime):
                raise client_error(
                    INVALID_ARGUMENT,
                    f"as_of is a date such as date(2020, 1, 1), not {as_of!r}",
                )
            params["as_of"] = as_of.isoformat()
        if projection is not None:
            params["projection"] = projection
        transport = self._transport
        deadline = transport.deadline(transport.call_timeout(timeout))
        pages: list[Members] = []
        tokens: set[str] = set()
        while True:
            page, body = await _graph_body(
                transport,
                f"{_NODES}/members",
                params=params,
                schema="MemberPage",
                required=(("items", "array"),),
                read=read_members,
                deadline=deadline,
            )
            pages.append(page)
            token = body.get("next_page_token")
            if not isinstance(token, str) or not token:
                break
            if token in tokens:
                raise client_error(
                    CONTRACT_VIOLATION,
                    "The page of members names a page already read as the next.",
                )
            tokens.add(token)
            params["page_token"] = token
        return Members(
            tuple(item for page in pages for item in page.items),
            next((page.count for page in pages if page.count is not None), None),
            tuple(dict.fromkeys(gap for page in pages for gap in page.gaps)),
        )

    async def error_code(self, code: str, /) -> Code:
        """The registry entry for one of DFO's own error or warning codes, such as
        `dataset_unknown`, which says what that refusal or warning means.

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
