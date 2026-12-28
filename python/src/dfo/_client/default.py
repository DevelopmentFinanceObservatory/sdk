"""The module functions `dfo.search`, `dfo.fetch`, `dfo.pin`, `dfo.file_url`,
`dfo.share`, `dfo.snapshot`, `dfo.unshare`, `dfo.history`,
`dfo.stored_versions` and `dfo.configure`,
and the lookups of `dfo.lookup`, over a default client.

The default client is built on first use, under a lock, so importing `dfo` reads
neither the environment nor the network, and an invalid `DFO_TIMEOUT` raises at
the first call. `configure` replaces it. An answer from `dfo.search` reads the
default client when each of its requests runs, so it stays usable after
`configure`. A replaced client closes once nothing uses it, since another thread
may still be in a call on it, and the default client closes at exit.

A forked child keeps the default client, and with it the options `configure`
set. Its transport builds a fresh connection pool on the child's first request
and leaves the parent's connections untouched. The child takes a fresh lock,
since another thread may have held the parent's as the process forked. That
pool routes through the proxy settings the parent resolved. A client the child
builds for itself looks the platform's proxy settings up in the child.
"""

import os
import threading
import weakref
from collections.abc import Mapping, Sequence
from datetime import date
from os import PathLike
from typing import Literal, overload

from typing_extensions import deprecated

from dfo._config.keys import ApiKeyArgument
from dfo._core.codes import NAME_DEPRECATED
from dfo._core.errors import client_warning, warn
from dfo._core.lookup_results import Catalogue, Code, Match, Node
from dfo._core.refs import (
    DatasetRef,
    DerivedMember,
    DerivedRefMember,
    Member,
    RefMember,
)
from dfo._core.timeouts import (
    CLIENT_TIMEOUT,
    FROM_ENVIRONMENT,
    CallTimeout,
    ClientTimeoutArgument,
    MaxRetriesArgument,
)
from dfo._core.types import (
    ComponentApi,
    DataApi,
    GraphApi,
    Layout,
    PriceBasis,
    SearchApi,
    Spec,
    Window,
)
from dfo._datasets.build import Entities
from dfo._datasets.dataset import Dataset
from dfo._datasets.publication import (
    Card,
    ComponentCitation,
    Moment,
    Served,
    Share,
    ShareTarget,
    ShownFrame,
)
from dfo._datasets.recipe import Recipe
from dfo._datasets.stored_versions import StoredTarget, StoredVersions
from dfo._generated.wire import ResolveKind
from dfo._http.hooks import HeaderProvider
from dfo._search.stat_vars import StatVarOrigin, StatVars
from dfo._sync._client.client import Client
from dfo._sync._datasets.fetch import Session
from dfo._sync._datasets.resolve import fetch as _fetch
from dfo._sync._search.answer import Answer
from dfo._sync._search.search import search as _search


class _DefaultClient(Client):
    """The client behind the module functions, whose hints name `dfo.fetch` and
    `dfo.lookup` as the calls to run."""

    _caller = "dfo"


_lock = threading.Lock()
_client: Client | None = None


def default_client() -> Client:
    """The default client, built with no options on first use."""
    client = _client
    if client is not None:
        return client
    with _lock:
        if _client is None:
            _install(_DefaultClient())
        assert _client is not None
        return _client


def _install(client: Client) -> None:
    global _client  # noqa: PLW0603  # the module holds the one default client
    _client = client
    # Close each default client when it is collected, or at exit if it never is.
    weakref.finalize(client, client._current().transport.close)


def _session() -> Session:
    client = default_client()
    session = client._current()
    return Session(session.transport, session.cache, owner=client)


# `Answer.from_json` with no client reads through the default client.
Answer._default_source = _session


def configure(
    *,
    api_key: ApiKeyArgument = None,
    base_url: str | None = None,
    timeout: ClientTimeoutArgument = FROM_ENVIRONMENT,
    attempt_timeout: float = 30.0,
    max_retries: MaxRetriesArgument = FROM_ENVIRONMENT,
    cache_dir: str | PathLike[str] | None = None,
    cache: bool = True,
    headers: Mapping[str, str] | None = None,
    header_provider: HeaderProvider | None = None,
    data_api: DataApi | None = None,
    v2_base_url: str | None = None,
    search_api: SearchApi | None = None,
    component_api: ComponentApi | None = None,
    graph_api: GraphApi | None = None,
) -> None:
    """Replace the client `dfo.search` and `dfo.fetch` use.

    Takes `dfo.Client`'s options. `timeout` bounds each whole call that passes
    no `timeout` of its own, and `attempt_timeout` each request attempt.
    `timeout` and `max_retries` left out read `DFO_TIMEOUT` and
    `DFO_MAX_RETRIES`, and `timeout=None` leaves each call its own default.
    Answers already returned by `dfo.search` use the new client for their next
    request. `cache=False` fetches without reading or writing the cache.

    Raises:
        InvalidRequestError: The base URL, passed or read from `DFO_BASE_URL`,
            is invalid (`base_url_invalid`), a header's name is not an HTTP
            token or names `X-DFO-Client`, or its value not a string of visible
            ASCII, spaces and tabs (`header_invalid`), the key would travel over
            plain http to a host that is not loopback (`insecure_transport`),
            `timeout` is not None or a finite number above 0, `attempt_timeout`
            not a finite number above 0, the retry count not an integer from 0
            to 10, `DFO_TIMEOUT` or `DFO_MAX_RETRIES`, read for an argument left
            out, not seconds above 0 such as `300` or `2.5` or a count from 0 to
            10 in digits, or, with `cache` on, `cache_dir` an empty path, one
            holding a NUL character, or one starting `~name` for a user with no
            home directory, or `search_api` is `"v2"` without `data_api`
            `"v2"` (`invalid_argument`).
        AuthenticationError: The key lookup failed.
    """
    client = _DefaultClient(
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        attempt_timeout=attempt_timeout,
        max_retries=max_retries,
        cache_dir=cache_dir,
        cache=cache,
        headers=headers,
        header_provider=header_provider,
        data_api=data_api,
        v2_base_url=v2_base_url,
        search_api=search_api,
        component_api=component_api,
        graph_api=graph_api,
    )
    with _lock:
        _install(client)


@overload
def search(question: str, /, *, timeout: CallTimeout = CLIENT_TIMEOUT) -> Answer: ...


@overload
def search(
    *,
    codes: Sequence[str],
    variable: str | None = None,
    entities: Entities | None = None,
    window: Window | None = None,
    open_roles: Sequence[str] | None = None,
    source: str | None = None,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> Answer: ...


def search(
    question: str | None = None,
    /,
    *,
    codes: Sequence[str] | None = None,
    variable: str | None = None,
    entities: Entities | None = None,
    window: Window | None = None,
    open_roles: Sequence[str] | None = None,
    source: str | None = None,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> Answer:
    """Ask Search what a question means, part by part, or ask it for publisher
    series codes, one part per code, with the default client.

    A search by codes takes no question. Each code answers on its own from the
    code's series, and the other keywords apply to every code. A code DFO does
    not hold, and a reading that is not the code's series alone, are gaps of
    the answer, so `answer.fetch()` refuses until `partial=True` builds the
    codes that read.

    Args:
        question: The question, in your words.
        codes: Publisher series codes, such as
            `["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"]`.
        variable: Words that choose among a code's variables, such as "debt
            service". Left out, each code's part reads the code.
        entities: Role keys bound to dcids, such as
            `{"destination": ["country/KEN"]}`, or to what `dfo.lookup.resolve`
            returns, as `dfo.fetch` takes them. `origin` reads as the giving
            side and `destination` as the receiving side. `place` names no side.
        window: `"all"`, `"latest"` or `(start_year, end_year)`, as `dfo.fetch`
            takes it.
        open_roles: Flow role keys, `origin` or `destination`, to answer member
            by member, such as `["origin"]` for one row per creditor.
        source: The source to read the codes from, in words, such as "IDS", for
            a code two sources hold.
        timeout: The longest the call waits, retries included, in seconds. Each
            attempt reads until then, and None waits as long as Search takes.
            Left out, the `timeout` given to `dfo.configure` applies, else a
            non-empty `DFO_TIMEOUT`, else 60 seconds; `timeout=None` given to
            `dfo.configure` also leaves 60 seconds. In the synchronous client,
            platform name resolution can run past this bound; the asynchronous
            client can cancel it.

    Raises:
        InvalidRequestError: `question` is empty or only whitespace; a question
            comes beside a keyword of a search by codes, or such a keyword comes
            without `codes`; a keyword breaks its rule, such as `codes` given as
            one string or naming a code twice; or `timeout` is not None or a
            finite number above 0 (`invalid_argument`).
        ContractError: The answer lacks a member the client acts on.
        DfoError: The server refused the request, such as more codes than it
            takes in one search (`request_invalid`).
    """
    return _search(
        _session,
        question,
        codes=codes,
        variable=variable,
        entities=entities,
        window=window,
        open_roles=open_roles,
        source=source,
        timeout=timeout,
    )


@overload
def fetch(
    target: Spec,
    /,
    *,
    window: Window | None = None,
    entities: Entities | None = None,
    facets: Mapping[str, str | None] | None = None,
    currency: str | None = None,
    price_basis: PriceBasis | None = None,
    base_year: int | None = None,
    layout: Layout | None = None,
    party_totals: bool | None = None,
    strict: bool = False,
    timeout: CallTimeout = CLIENT_TIMEOUT,
    progress: bool | None = None,
) -> Dataset: ...


@overload
def fetch(
    target: DatasetRef,
    /,
    *,
    latest: bool | Literal["stored"] = False,
    strict: bool = False,
    timeout: CallTimeout = CLIENT_TIMEOUT,
    progress: bool | None = None,
) -> Dataset: ...


@overload
def fetch(
    target: Recipe,
    /,
    *,
    latest: bool | Literal["stored"] = False,
    strict: bool = False,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> Dataset: ...


@overload
def fetch(
    target: ShareTarget,
    /,
    *,
    as_of: Moment | None = None,
    slot: int | None = None,
    strict: bool = False,
    timeout: CallTimeout = CLIENT_TIMEOUT,
    progress: bool | None = None,
) -> Dataset: ...


# A dataset id, which a `/v2` client fetches.
@overload
def fetch(
    target: str,
    /,
    *,
    window: Window | None = None,
    entities: Entities | None = None,
    facets: Mapping[str, str | None] | None = None,
    currency: str | None = None,
    price_basis: PriceBasis | None = None,
    base_year: int | None = None,
    layout: Literal["frame"] | None = None,
    party_totals: bool | None = None,
    strict: bool = False,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> Dataset: ...


# A target typed as a union takes the options every target takes.
@overload
def fetch(
    target: Spec | DatasetRef | Recipe | ShareTarget,
    /,
    *,
    strict: bool = False,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> Dataset: ...


def fetch(
    target: Spec | DatasetRef | Recipe | ShareTarget,
    /,
    *,
    as_of: Moment | None = None,
    slot: int | None = None,
    window: Window | None = None,
    entities: Entities | None = None,
    facets: Mapping[str, str | None] | None = None,
    currency: str | None = None,
    price_basis: PriceBasis | None = None,
    base_year: int | None = None,
    layout: Layout | None = None,
    party_totals: bool | None = None,
    latest: bool | Literal["stored"] = False,
    strict: bool = False,
    timeout: CallTimeout = CLIENT_TIMEOUT,
    progress: bool | None = None,
) -> Dataset:
    """Fetch a spec's latest version, the exact versions a ref names, the newest
    versions of a ref's specs with `latest=True`, the versions DFO stores as the
    newest of a ref's specs with `latest="stored"`, the result of a recipe run
    on DFO, on the stored newest versions of its datasets with
    `latest="stored"`, or the exact version a share's slot shows, with the
    default client.

    Takes `Client.fetch`'s arguments, including its timeout behaviour: left out,
    `timeout` is the one given to `dfo.configure`, else a non-empty
    `DFO_TIMEOUT`, else None, which waits as long as the build takes;
    `timeout=None` given to `dfo.configure` also leaves None. Platform name
    resolution can run past a synchronous deadline, while the asynchronous
    client can cancel it.

    Raises:
        InvalidRequestError: The target is not a `Spec`, a `DatasetRef`, a
            `Recipe`, a `Share` or its URL, or a dataset id on a `/v2` client,
            and no request is sent; a ref is narrowed or given another layout or
            `party_totals`; `latest` is not True, False or `"stored"`, is
            given a spec, or `latest=True` a ref whose members differ in
            rendering; a share is given a narrowing, `party_totals`,
            `latest` or a layout other than `frame`, `slot` is 0, or `as_of` is malformed, all
            before any request; a share of several slots is given no `slot`, or one past
            its last; `as_of` is before the slot first served data; `window`,
            `entities`, `facets`, the conversion or `layout` is malformed, or
            a ref, share or recipe is given a conversion; `entities` holds a
            match that did not resolve, or names a role the spec does not
            declare; or `timeout` is not None or a finite number above 0
            (`invalid_argument`). A type checker rejects an option the target
            does not take, except on a share URL, which it reads as it reads a
            dataset id. Search refused the conversion
            (`rate_coverage_gap`, `recipe_not_declared`).
        VersionUnavailableError: A ref's version can no longer be fetched.
        ContractError: An artifact is not Parquet (`unexpected_response`), or
            lacks a `time_period` or numeric `value` column
            (`contract_violation`); the cache drops it.
        DfoTimeoutError: `timeout` passed (`deadline_exceeded`). The build
            keeps running on the server, and the same fetch joins it.
        DfoError: The server refused a request.
    """
    # The session holds the default client open until the fetch returns.
    session = _session()
    return _fetch(
        session.transport,
        target,
        as_of=as_of,
        slot=slot,
        window=window,
        entities=entities,
        facets=facets,
        currency=currency,
        price_basis=price_basis,
        base_year=base_year,
        layout=layout,
        party_totals=party_totals,
        latest=latest,
        strict=strict,
        timeout=timeout,
        progress=progress,
        cache=session.cache,
    )


def edit(
    dataset: Spec | str,
    /,
    *,
    window: Window | None = None,
    entities: Entities | None = None,
    facets: Mapping[str, str | None] | None = None,
    currency: str | None = None,
    price_basis: PriceBasis | None = None,
    base_year: int | None = None,
    party_totals: bool | None = None,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> str:
    """Store an edit of a `/v2` dataset with the default client and return the
    edited dataset's id, which `fetch` takes.

    Takes `Client.edit`'s arguments, such as `window=(2015, 2023)`,
    `entities={"recipient": ["country/NGA"]}` and `currency="EUR"`.
    """
    return default_client().edit(
        dataset,
        window=window,
        entities=entities,
        facets=facets,
        currency=currency,
        price_basis=price_basis,
        base_year=base_year,
        party_totals=party_totals,
        timeout=timeout,
    )


def keep(data: Dataset | DatasetRef, /) -> Card:
    """Keep the exact version in an unpublished source component."""
    return default_client().keep(data)


def cite(data: Dataset | DatasetRef, /) -> ComponentCitation:
    """Cite the exact version and return its citation and permanent link."""
    return default_client().cite(data)


def shown_frame(
    share: ShareTarget, /, *, slot: int | None = None, as_of: Moment | None = None
) -> ShownFrame:
    """The exact version a share draws or drew at the specified time."""
    return default_client().shown_frame(share, slot=slot, as_of=as_of)


def pin(data: Dataset, /) -> Dataset:
    """Keep `data`'s exact versions fetchable by its ref with no time limit, with
    the default client, and return the same Dataset, now pinned.

    Takes `Client.pin`'s argument.

    Raises:
        InvalidRequestError: `data` is not a Dataset, names no version, or holds
            a frame DFO computed, which the pin route does not take
            (`invalid_argument`); no request is sent.
        QuotaExceededError: The daily pin allowance is spent (`allowance_exhausted`).
    """
    return default_client().pin(data)


def file_url(member: Member | RefMember | DerivedMember | DerivedRefMember, /) -> str:
    """The URL of a pinned member's file, with the default client: a link a
    pipeline can commit and read with any HTTP client, with no key.

    Takes `Client.file_url`'s argument, one of `data.members` or
    `data.ref.members`. With `component_api="v2"` the link works for as long as
    DFO holds the version, and `dfo.pin(data)` makes it last.

    Raises:
        VersionNotPinnedError: The version is not pinned (`version_not_pinned`),
            and `held_until` says when DFO stops guaranteeing it. Run
            `dfo.pin(data)` first. Not raised with `component_api="v2"`.
        InvalidRequestError: `member` is not a Member or RefMember, or names a
            frame DFO computed (`invalid_argument`), and no request is sent.
        NotFoundError: DFO never stored the version.
    """
    return default_client().file_url(member)


def share(
    cards: Card | Sequence[Card],
    /,
    *,
    latest: bool,
    replace: ShareTarget | None = None,
    write_token: str | None = None,
) -> Share:
    """Publish cards as a link, or give a live share new cards under the same
    URLs, with the default client.

    Takes `Client.share`'s arguments. `latest` has no default: True follows new
    data, False keeps today's versions for good.

    Raises:
        InvalidRequestError: An argument is malformed (`invalid_argument`), and
            no request is sent; DFO refused a replace without a token
            (`write_token_required`) or of a snapshot (`share_not_replaceable`).
        PermissionDeniedError: The token is not the share's (`write_token_invalid`).
        QuotaExceededError: The daily share allowance is spent (`allowance_exhausted`).
    """
    return default_client().share(
        cards, latest=latest, replace=replace, write_token=write_token
    )


def snapshot(share: ShareTarget, /, *, write_token: str | None = None) -> Share:
    """Fix a live share as a snapshot under the same URLs, with the default
    client.

    Takes `Client.snapshot`'s arguments.

    Raises:
        InvalidRequestError: `share` is not a Share or a share URL
            (`invalid_argument`); or no token was given (`write_token_required`).
        PermissionDeniedError: The token is not the share's (`write_token_invalid`).
    """
    return default_client().snapshot(share, write_token=write_token)


def unshare(share: ShareTarget, /, *, write_token: str | None = None) -> None:
    """Take a share's link down, with the default client. Taking it down again
    with its token succeeds, so a retry is safe.

    Takes `Client.unshare`'s arguments: a share given as a URL needs
    `write_token=share.write_token`, from the `Share` that `dfo.share` returned.
    With `component_api="v2"`, only a `Share` withdraws the live copies of its
    cards with the page.

    Raises:
        InvalidRequestError: `share` is not a Share or a share URL
            (`invalid_argument`); or no token was given (`write_token_required`).
        PermissionDeniedError: The token is not the share's (`write_token_invalid`).
        NotFoundError: No share has that id (`not_found`).
    """
    default_client().unshare(share, write_token=write_token)


def history(share: ShareTarget, /) -> tuple[Served, ...]:
    """What each card of a share served, newest first, with the default client.

    Raises:
        InvalidRequestError: `share` is not a Share or a share URL
            (`invalid_argument`).
        NotFoundError: No share has that id, or it was taken down (`not_found`).
    """
    return default_client().history(share)


def stored_versions(
    targets: Sequence[StoredTarget],
    /,
    *,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> StoredVersions:
    """Ask DFO which version of each dataset it holds now, with the default client:
    its latest version on `/v2`, or with `data_api="v1"` the version a
    `latest="stored"` read of the spec would serve.

    Takes `Client.stored_versions`'s arguments: Specs, DatasetRefs, Datasets and
    Recipes, at most 64 specs between them. `changed_since` on the result names the
    specs whose version changed since an earlier check of the same API.

    Raises:
        InvalidRequestError: `targets` names no spec or more than 64, or, with
            `v1`, a recipe root reads a frame DFO computed
            (`invalid_argument`); no request is sent.
        NotFoundError: With `v2`, DFO does not know a dataset, which the message
            names.
        ContractError: The answer leaves out a spec or holds a version this
            client cannot read (`contract_violation`).
    """
    return default_client().stored_versions(targets, timeout=timeout)


def resolve(
    *texts: str,
    kinds: Sequence[ResolveKind] | None = None,
    code_system: str | None = None,
    expand_members: bool = False,
) -> list[Match]:
    """Resolve names, such as "Nigeria" or "Sahel", to graph nodes, with the
    default client.

    Takes `client.lookup.resolve`'s arguments.

    Raises:
        InvalidRequestError: The server refused the names or kinds.
    """
    return default_client().lookup.resolve(
        *texts, kinds=kinds, code_system=code_system, expand_members=expand_members
    )


def node(dcid: str, /, *, as_of: date | None = None) -> Node:
    """One graph node by its dcid, such as `country/NGA`, with the default client.

    Takes `client.lookup.node`'s arguments.

    Raises:
        InvalidRequestError: `dcid` is empty or holds a `.` or `..` segment, a
            `?`, a `#` or a control character (`invalid_argument`); no request
            is sent.
        NotFoundError: The graph holds no node with that dcid.
    """
    return default_client().lookup.node(dcid, as_of=as_of)


def error_code(code: str, /) -> Code:
    """The registry entry for one of DFO's own error or warning codes, such as
    `spec_not_found`, with the default client.

    Raises:
        InvalidRequestError: `code` is not lower-case snake case
            (`invalid_argument`); no request is sent.
        NotFoundError: The registry holds no such code.
    """
    return default_client().lookup.error_code(code)


# The marker is for type checkers alone. The call warns through the client.
@deprecated("Use `dfo.lookup.error_code`.", category=None)
def code(code: str, /) -> Code:
    """The deprecated name of `error_code`, removed in 0.4.0.

    Warns `DfoDeprecationWarning` (`name_deprecated`) at the caller's line.
    """
    warn(
        client_warning(
            NAME_DEPRECATED,
            "dfo.lookup.code is deprecated and removed in 0.4.0; use "
            "dfo.lookup.error_code",
        )
    )
    return error_code(code)


def catalogue(*, place: str | None = None) -> Catalogue:
    """What Search holds data on, counts and example questions, with the default
    client.

    Args:
        place: A country dcid, such as `country/NGA`, to scope the counts and
            examples to that country.
    """
    return default_client().lookup.catalogue(place=place)


def stat_vars(
    *,
    origin: StatVarOrigin | None = None,
    source: str | None = None,
    dataset: str | None = None,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> StatVars:
    """Every StatVar DFO Search serves, as a table with one row per StatVar,
    with the default client.

    Takes `client.lookup.stat_vars`'s arguments.

    Raises:
        InvalidRequestError: `origin` is not `dfo`, `data_commons` or `un`, or
            `source` or `dataset` is not a non-empty string
            (`invalid_argument`), and no request is sent.
        NotFoundError: The table holds no such source or dataset
            (`node_not_held`), or the deployment holds no origin catalogue to
            list from (`not_found`).
        ServerError: The file did not hash to the digest its `ETag` names
            twice (`digest_mismatch`), or passed 256 MiB
            (`response_too_large`).
        ContractError: The route answered what the contract does not describe
            (`unexpected_response`), or the file is not the contract's table
            (`contract_violation`).
        DfoTimeoutError: `timeout` passed (`deadline_exceeded`).
        NetworkError: `DFO_OFFLINE=1` is set (`offline`).
    """
    return default_client().lookup.stat_vars(
        origin=origin, source=source, dataset=dataset, timeout=timeout
    )


def _reset_after_fork() -> None:
    global _lock  # noqa: PLW0603  # a child cannot release a lock another thread held
    _lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)
