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
`dfo._search.stat_vars` decodes. `GET /graph/variables/table` redirects to the
file's digest URL, and the file is kept in the client's cache under that digest,
so a full list costs two requests with a cold cache and one with a warm one.
"""

from collections.abc import Callable, Sequence
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx2
from typing_extensions import deprecated

from dfo._core.codes import (
    INVALID_ARGUMENT,
    NAME_DEPRECATED,
    UNEXPECTED_RESPONSE,
)
from dfo._core.errors import (
    ContractError,
    NotFoundError,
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
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import matches
from dfo._datasets.build import Cache, response_json
from dfo._datasets.dataset import fetch_time
from dfo._datasets.fetch import download, holding
from dfo._generated.strict import JsonType
from dfo._generated.wire import ResolveKind
from dfo._http.hooks import async_offload
from dfo._http.transport import AsyncTransport
from dfo._search.stat_vars import (
    StatVarOrigin,
    StatVars,
    check_filters,
    read_stat_var_table,
    table_digest,
)

# The route that redirects to the StatVar table's digest URL.
_TABLE_ROUTE = "/graph/variables/table"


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


async def _table_location(
    transport: AsyncTransport, *, deadline: float | None
) -> tuple[str, str]:
    """The URL of the current StatVar table and its digest, `sha256:<hex>`,
    from the redirect `GET /graph/variables/table` answers.

    Raises:
        ContractError: The route answered anything but a 302, 303 or 307
            whose Location resolves on the API's origin to a path ending
            `/graph/variables/table/<sha256 hex>` (`unexpected_response`).
    """
    response = await transport.request("GET", _TABLE_ROUTE, deadline=deadline)
    location = response.headers.get("location")
    url = digest = None
    if response.status_code in (302, 303, 307) and location:
        try:
            url = transport.origin_url(location)
        except ContractError:
            url = None
        digest = None if url is None else table_digest(httpx2.URL(url).path)
    if url is None or digest is None:
        if response.status_code not in (302, 303, 307):
            answered = ""
        elif not location:
            answered = " with no Location"
        else:
            answered = " to another URL"
        raise client_error(
            UNEXPECTED_RESPONSE,
            f"GET {_TABLE_ROUTE} answered HTTP {response.status_code}{answered}; "
            "it answers a 303 to the table's digest URL on the API, "
            "/graph/variables/table/<sha256 hex>",
            status=response.status_code,
            trace_id=trace_id_of(response),
        )
    return url, digest


async def _table_at(
    transport: AsyncTransport,
    cache: Cache | None,
    url: str,
    digest: str,
    *,
    deadline: float | None,
) -> bytes:
    """The table at `url` from the cache, else downloaded, checked on `digest`
    and stored."""
    async with holding(transport, cache, digest, deadline=deadline):
        if (
            cache is not None
            and (data := await async_offload(cache.get_bytes, digest)) is not None
        ):
            return data
        data = await download(
            transport, url, digest, redirects=False, deadline=deadline
        )
        if cache is not None:
            await async_offload(cache.put_bytes, digest, data, fetched_at=fetch_time())
        return data


async def _stat_var_table(
    transport: AsyncTransport, cache: Cache | None, *, deadline: float | None
) -> bytes:
    """The bytes of the current StatVar table. A digest URL that answers 404,
    one a newer build replaced or another instance never held, asks the
    redirect once more for the current digest."""
    url, digest = await _table_location(transport, deadline=deadline)
    try:
        return await _table_at(transport, cache, url, digest, deadline=deadline)
    except NotFoundError:
        url, digest = await _table_location(transport, deadline=deadline)
        return await _table_at(transport, cache, url, digest, deadline=deadline)


class AsyncLookup:
    """Names to dcids, a graph node by its dcid, a code's registry entry,
    Search's catalogue, and the StatVars Search serves."""

    def __init__(self, transport: AsyncTransport, cache: Cache | None = None) -> None:
        """Look up through `transport`, keeping the StatVar table in `cache`."""
        self._transport = transport
        self._cache = cache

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
        body: dict[str, Any] = {"texts": list(texts)}
        if kinds is not None:
            body["kinds"] = list(kinds)
        if code_system is not None:
            body["code_system"] = code_system
        if expand_members:
            body["expand"] = ["members"]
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
        params = None if as_of is None else {"as_of": as_of.isoformat()}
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
        filters itself, which combine. A call with a warm cache sends one
        request, which asks for the current digest. A cold one sends two, and
        with the cache off every call sends both and downloads the file.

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
            timeout: The longest the call takes, in seconds, both requests
                included. Defaults to the client's `timeout`.

        Raises:
            InvalidRequestError: `origin` is not one of the three groups, or
                `source` or `dataset` is not a non-empty string
                (`invalid_argument`), and no request is sent.
            NotFoundError: The table holds no such source or dataset
                (`node_not_held`), and the message names the nearest it holds.
                A source or dataset it holds with no StatVars gives an empty,
                complete list. The digest URL answering 404 after the redirect
                was asked again, or a deployment with no origin catalogue to
                list from, raises it with `not_found`.
            ServerError: The file did not hash to its digest twice
                (`digest_mismatch`).
            ContractError: The route answered anything but a 302, 303 or 307 to
                the table's digest URL on the API, or the digest URL anything
                but a 200 (`unexpected_response`), or the file is not a Parquet
                table of the contract's columns and metadata, or a `source` or
                `dataset` filter meets a table that does not list the refs it
                holds (`contract_violation`).
            NetworkError: `DFO_OFFLINE=1` is set (`offline`), since only the
                server names the current table.
        """
        check_filters(origin=origin, source=source, dataset=dataset)
        transport = self._transport
        deadline = transport.deadline(transport.call_timeout(timeout))
        data = await _stat_var_table(transport, self._cache, deadline=deadline)
        table = await async_offload(read_stat_var_table, data)
        return await async_offload(
            table.select, origin=origin, source=source, dataset=dataset
        )
