"""Lookups for names and codes in the graph, the code registry, Search's catalogue
and the StatVars Search serves.

A client carries them as `client.lookup`, and `dfo.lookup` holds the same calls on
the default client.

Each lookup returns a small frozen type from `dfo.types`, `Match`, `Node`, `Code`
or `Catalogue`, which keeps the decoded response as `raw`. The body must be an
object holding the members that type reads, each as its JSON type, else it raises
`ContractError` (`contract_violation`) with the pointer of the member it lacks. Such a body that is
a problem document sent with a success status, a string `code` and no `kind`,
raises as the class the contract maps that code to, else `contract_violation`. The
client reads the rest tolerantly, so an unknown member or enum value passes
through untouched.

`stat_vars` reads the server's StatVar table, a Parquet file
`dfo._search.stat_vars` decodes, from `GET /graph/variables/table`. The client
keeps the file in its cache under the digest the response's `ETag` names, and
names the tables it holds in `If-None-Match`, so a call sends one request, and
the server answers 304 with no body when the cache holds the current table.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, cast
from urllib.parse import quote, urljoin

import httpx2
from typing_extensions import deprecated

from dfo._core.codes import (
    CONTRACT_VIOLATION,
    DEADLINE_EXCEEDED,
    DIGEST_MISMATCH,
    INVALID_ARGUMENT,
    NAME_DEPRECATED,
    UNEXPECTED_RESPONSE,
)
from dfo._core.deprecations import warn_v1
from dfo._core.errors import (
    ContractError,
    DfoError,
    client_error,
    client_warning,
    warn,
)
from dfo._core.lookup_results import (
    Catalogue,
    Code,
    Match,
    Node,
    read_catalogue,
    read_code,
    read_matches,
    read_node,
)
from dfo._core.parse import require_members
from dfo._core.refusals import CODE, describing, trace_id_of
from dfo._core.text import control_fault, has_dot_segment
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout, passed
from dfo._core.types import GraphNode, matches
from dfo._datasets.build import Cache, response_json
from dfo._datasets.cache import sha256_digest
from dfo._datasets.dataset import fetch_time
from dfo._datasets.fetch import holding
from dfo._generated.strict import JsonType
from dfo._generated.wire import ResolveKind
from dfo._http.hooks import KeyedLock, OverranError, async_offload, async_within
from dfo._http.transport import AsyncTransport
from dfo._search.stat_vars import (
    StatVarOrigin,
    StatVars,
    StatVarTable,
    check_filters,
    read_stat_var_table,
)

# The route that serves the StatVar table.
_TABLE_ROUTE = "/graph/variables/table"
_TABLE_HOLD = "stat-vars"  # the key concurrent table loads wait on

# The most decoded bytes the StatVar table's body may hold. The table is about
# 5 MB, so a body past this is a fault, refused before it is all read.
STAT_VAR_TABLE_MAX_BYTES = 256 * 2**20

# An `ETag` naming the table's digest, weak or strong.
_ETAG = re.compile(r'(?:W/)?"([0-9a-f]{64})"')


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


def _check_dcid(dcid: object) -> None:
    """Refuse a dcid that would leave the node route or carry a query.

    Raises:
        InvalidRequestError: `invalid_argument`.
    """
    if not isinstance(dcid, str) or not dcid:
        problem = "is not a non-empty string"
    elif fault := control_fault(dcid):
        problem = f"holds {fault}"
    elif "?" in dcid or "#" in dcid:
        problem = "holds a ? or a #"
    elif has_dot_segment(dcid):
        problem = "holds a . or .. segment"
    else:
        return
    raise client_error(
        INVALID_ARGUMENT, f"The dcid {problem}; pass one such as country/NGA"
    )


# Graph trims Unicode whitespace, which excludes Python's four information separators.
_GRAPH_EDGE_SPACE = re.compile(r"^[^\S\x1c-\x1f]+|[^\S\x1c-\x1f]+\Z")


def _graph_matches(values: list[object], texts: Sequence[str]) -> list[Match]:
    if len(values) != len(texts):
        raise client_error(
            CONTRACT_VIOLATION, "The node lookup did not answer every name"
        )
    results = []
    for value, text in zip(values, texts, strict=True):
        item = require_members(
            value, "NameLookupResult", (("name", "string"), ("resolution", "object"))
        )
        if item["name"] != text:
            raise client_error(
                CONTRACT_VIOLATION, "The node lookup echoed another name"
            )
        results.append(item["resolution"])
    found = read_matches({"results": results})
    if any(
        match.text != _GRAPH_EDGE_SPACE.sub("", text)
        for match, text in zip(found, texts, strict=True)
    ):
        raise client_error(CONTRACT_VIOLATION, "The node lookup resolved another name")
    return found


async def _v2_stat_var_bytes(
    transport: AsyncTransport, *, deadline: float | None
) -> bytes:
    """The indicator table's bytes. A download that fails retryably asks the route
    for a fresh signed URL, once, within `deadline`."""
    failure: DfoError | None = None
    for _ in range(2):
        response = await transport.request(
            "GET",
            f"{transport.graph_base_url}/graph/node",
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


async def _v2_stat_var_table(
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
        data = await _v2_stat_var_bytes(transport, deadline=deadline)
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


async def _stat_var_table(
    transport: AsyncTransport, cache: Cache | None, *, deadline: float | None
) -> bytes:
    """`_request_stat_var_table` held under one key, so concurrent calls on one
    event loop, or on the threads of the sync client, download the table once.
    The rest wait, then send `If-None-Match` naming the digest the first stored
    and read a 304. Each event loop holds the key apart from the others and from
    the threads, so calls on two loops may download the table twice.

    Raises:
        DfoTimeoutError: The wait passed `deadline` (`deadline_exceeded`).
    """
    async with holding(transport, cache, _TABLE_HOLD, deadline=deadline):
        return await _request_stat_var_table(transport, cache, deadline=deadline)


async def _request_stat_var_table(
    transport: AsyncTransport, cache: Cache | None, *, deadline: float | None
) -> bytes:
    """The bytes of the current StatVar table, from one request in the usual case.

    The request names the tables the cache holds in `If-None-Match`, and a 304
    reads the one its `ETag` names from the cache. A 304 naming a table the
    request did not name, or one the cache lacks, asks once more without
    `If-None-Match`, and a 200 whose bytes miss the digest its `ETag` names
    asks once more, so a call sends at most three requests.

    Raises:
        ServerError: The table did not hash to its `ETag`'s digest twice
            (`digest_mismatch`), or passed `STAT_VAR_TABLE_MAX_BYTES`
            (`response_too_large`).
        ContractError: The route answered another status, a 200 without an
            `ETag` naming a sha256 digest, or a 304 to a request that named no
            table (`unexpected_response`).
    """
    held = (
        ()
        if cache is None
        else await _offload_within(
            transport, deadline, "the cache was read", cache.stat_var_tables
        )
    )
    conditional = bool(held)
    mismatched = False
    while True:
        headers = (
            {"If-None-Match": ", ".join(f'W/"{_hex(digest)}"' for digest in held)}
            if conditional
            else None
        )
        response = await transport.request(
            "GET",
            _TABLE_ROUTE,
            headers=headers,
            deadline=deadline,
            max_bytes=STAT_VAR_TABLE_MAX_BYTES,
            file=True,
        )
        digest = _etag_digest(response)
        if response.status_code == 304 and conditional:
            # A 304 counts only for a table the request named. An older one the
            # cache still holds on disk is not current.
            if cache is not None and digest is not None and digest in held:
                data = await _offload_within(
                    transport,
                    deadline,
                    "the cached StatVar table was read",
                    cache.get_bytes,
                    digest,
                )
                if data is not None:
                    await _offload_within(
                        transport,
                        deadline,
                        "the StatVar table was recorded",
                        cache.note_stat_var_table,
                        digest,
                    )
                    return data
            conditional = False
            continue
        if response.status_code != 200 or digest is None:
            untagged = " with no ETag naming a digest" * (response.status_code == 200)
            raise client_error(
                UNEXPECTED_RESPONSE,
                f"GET {_TABLE_ROUTE} answered HTTP {response.status_code}{untagged}; "
                'it answers 200 with the ETag W/"<sha256 hex>", or 304 to a '
                "request whose If-None-Match names the current table",
                status=response.status_code,
                trace_id=trace_id_of(response),
            )
        data = response.content
        found = await _offload_within(
            transport, deadline, "the StatVar table was hashed", sha256_digest, data
        )
        if found == digest:
            if cache is not None:
                # `put_bytes` writes through a temporary file and renames it, so
                # a call cut off here leaves a whole entry or none, and the
                # digest is recorded only after the entry is stored.
                await _offload_within(
                    transport,
                    deadline,
                    "the StatVar table was stored",
                    cache.put_bytes,
                    digest,
                    data,
                    fetched_at=fetch_time(),
                )
                await _offload_within(
                    transport,
                    deadline,
                    "the StatVar table was recorded",
                    cache.note_stat_var_table,
                    digest,
                )
            return data
        if mismatched:
            raise client_error(
                DIGEST_MISMATCH,
                f"The StatVar table hashes to {found}, not {digest}, the digest "
                "its ETag names",
                trace_id=trace_id_of(response),
            )
        mismatched = True


def _etag_digest(response: httpx2.Response) -> str | None:
    """The digest, `sha256:<hex>`, the response's `ETag` names, with or without
    `W/`, or None when it names none."""
    etag = response.headers.get("etag")
    found = None if etag is None else _ETAG.fullmatch(etag.strip())
    return None if found is None else "sha256:" + found[1]


def _hex(digest: str) -> str:
    return digest.removeprefix("sha256:")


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
    """Names to dcids, a graph node by its dcid, a code's registry entry,
    Search's catalogue, and the StatVars Search serves."""

    def __init__(self, transport: AsyncTransport, cache: Cache | None = None) -> None:
        """Look up through `transport`, keeping the StatVar table in `cache`."""
        self._transport = transport
        self._cache = cache
        self._indicators = _HeldTable()

    def __repr__(self) -> str:
        return (
            f"<{type(self).__name__}: resolve(*names), node(dcid), error_code(code), "
            "catalogue(), stat_vars()>"
        )

    async def resolve(
        self,
        *texts: str,
        kinds: Sequence[ResolveKind] | None = None,
        code_system: str | None = None,
        expand_members: bool = False,
    ) -> list[Match]:
        """Resolve names, such as "Nigeria" or "Sahel", to graph nodes.

        Args:
            texts: One to 25 names, resolved as one batch, one match per name in
                their order.
            kinds: The node kinds a name may resolve to; None takes the server's
                default of every kind of place and group.
            code_system: Narrow `code` matches to one code system's graph id,
                such as `CRSPurposeCodeEnum`. Needs `code` in `kinds`.
            expand_members: Inline each group's or region's members.

        Raises:
            InvalidRequestError: The server refused the names or kinds.
        """
        graph = self._transport.graph_base_url
        if graph is not None:
            params: dict[str, object] = {"name": texts, "view": "typed"}
            if kinds is not None:
                params["kinds"] = kinds
            if code_system is not None:
                params["code_system"] = code_system
            if expand_members:
                params["expand_members"] = "true"
            response = await self._transport.request(
                "GET", f"{graph}/graph/node", params=params
            )
            reply = response_json(response)
            with describing(trace_id_of(response, reply)):
                body = require_members(reply, "NameLookup", (("items", "array"),))
                return _graph_matches(body["items"], texts)
        body: dict[str, Any] = {"texts": list(texts)}
        if kinds is not None:
            body["kinds"] = list(kinds)
        if code_system is not None:
            body["code_system"] = code_system
        if expand_members:
            body["expand"] = ["members"]
        warn_v1("lookup.resolve", "graph")
        response = await self._transport.request("POST", "/graph/resolve", json=body)
        return _lookup_body(
            self._transport,
            response,
            "ResolveResponse",
            (("results", "array"),),
            read_matches,
        )

    async def node(self, dcid: str, /, *, as_of: date | None = None) -> Node:
        """One graph node by its dcid, such as `country/NGA`.

        Args:
            dcid: The node's dcid.
            as_of: Read the node as the graph held it on this date.

        Raises:
            InvalidRequestError: `dcid` is empty or holds a `.` or `..`
                segment, a `?`, a `#` or a control character
                (`invalid_argument`); no request is sent.
            NotFoundError: The graph holds no node with that dcid.
        """
        _check_dcid(dcid)
        graph = self._transport.graph_base_url
        if graph is not None:
            params = {"id": dcid, "view": "typed"}
            if as_of is not None:
                params["as_of"] = as_of.isoformat()
            response = await self._transport.request(
                "GET", f"{graph}/graph/node/detail", params=params
            )
            reply = response_json(response)
            with describing(trace_id_of(response, reply)):
                packed = require_members(reply, "NodeDetail", (("detail", "object"),))
                body = require_members(
                    packed["detail"],
                    "GraphNode",
                    (("ref", "string"), ("kind", "string"), ("types", "array")),
                )
                if body["ref"] != dcid:
                    raise client_error(
                        CONTRACT_VIOLATION, "Node detail returned another id"
                    )
                return read_node(cast(GraphNode, body))
        params = None if as_of is None else {"as_of": as_of.isoformat()}
        warn_v1("lookup.node", "graph")
        response = await self._transport.request(
            "GET", f"/graph/node/{quote(dcid, safe='/')}", params=params
        )
        return _lookup_body(
            self._transport,
            response,
            "GraphNode",
            (("kind", "string"), ("ref", "string"), ("types", "array")),
            read_node,
        )

    async def error_code(self, code: str, /) -> Code:
        """The registry entry for one of DFO's own error or warning codes, such as
        `spec_not_found`, which says what that refusal or warning means.

        This looks up a code DFO raises or warns with.
        `resolve(..., kinds=["code"])` finds a publisher's codes.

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

    async def catalogue(self, *, place: str | None = None) -> Catalogue:
        """What Search holds data on: counts and example questions.

        Args:
            place: A country dcid, such as `country/NGA`, to scope the counts
                and examples to that country.
        """
        params = None if place is None else {"place": place}
        response = await self._transport.request(
            "GET", "/search/catalogue", params=params
        )
        return _lookup_body(
            self._transport,
            response,
            "CatalogueResponse",
            (
                ("catalogue_version", "string"),
                ("counts", "object"),
                ("examples", "array"),
            ),
            read_catalogue,
        )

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
        build, keeps it in its cache under the file's digest, and applies the
        filters itself, which combine. A call sends one request, which names
        the tables the cache holds, and the server answers 304 with no body
        when one is current, so only a new build downloads the file. With the
        cache off every call downloads it. With `graph_api="v2"` each call
        downloads the file, concurrent calls share one download, and the client
        keeps the decoded table in memory while the file is unchanged.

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
            ServerError: The file did not hash to the digest its `ETag` names
                twice (`digest_mismatch`), or passed 256 MiB
                (`response_too_large`).
            ContractError: The route answered anything but a 200 with an `ETag`
                naming the file's digest, or a 304 to a request naming cached
                tables (`unexpected_response`), or the file is not a Parquet
                table of the contract's columns and metadata, or a `source` or
                `dataset` filter meets a table that does not list the refs it
                holds (`contract_violation`).
            DfoTimeoutError: `timeout` passed, while the file downloaded or
                while it was decoded or filtered (`deadline_exceeded`). The
                async client raises at the deadline and leaves a decode or
                filter under way to finish on its worker thread. The sync
                client decodes and filters on the calling thread, which cannot
                be interrupted, so it raises once the step ends.
            NetworkError: `DFO_OFFLINE=1` is set (`offline`), since only the
                server names the current table.
        """
        check_filters(origin=origin, source=source, dataset=dataset)
        transport = self._transport
        deadline = transport.deadline(transport.call_timeout(timeout))
        if transport.graph_base_url is not None:
            table = await _v2_stat_var_table(
                transport, self._indicators, deadline=deadline
            )
        else:
            warn_v1("lookup.stat_vars", "graph")
            data = await _stat_var_table(transport, self._cache, deadline=deadline)
            table = await _offload_within(
                transport,
                deadline,
                "the StatVar table was decoded",
                read_stat_var_table,
                data,
            )
        return await _offload_within(
            transport,
            deadline,
            "the StatVar table was filtered",
            table.select,
            origin=origin,
            source=source,
            dataset=dataset,
        )
