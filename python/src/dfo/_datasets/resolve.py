"""Fetching a target: a spec through the build path, a ref's exact versions, a
recipe or derived ref through DFO's analysis runner (`dfo._datasets.analysis`),
or the frame a share's slot shows.

A `DatasetRef` fetched with `latest=True` builds the newest version of each
member's spec, in the ref's one rendering, stacked under the members' parts as an
answer's fetch stacks them. With `latest="stored"`, each member reads the version
DFO stores as its spec's newest, in the member's rendering (`current_manifest`),
and the Dataset's `freshness` is the worst its answers state. Otherwise a
`DatasetRef` returns the versions it names, found in this order: the local cache
by digest; the snapshot route and the files route at the stored digest; the file
selector, which renders the version again from its stored frame; a fresh build,
which must return the same version; and otherwise `VersionUnavailableError`,
whose `newest_version` names the version the build answered, else the newest
plain build. A rebuilt file whose digest
differs from the ref's issues a `DfoWarning` (`ref_digest_changed`) naming both,
and the fetch returns its data, since the ref pins the version and the digest
names one rendering of it. A snapshot or build that answers another spec raises
`ContractError`, so a recovered member keeps the ref's identity. The steps after the
snapshot run only for a version whose file has expired. A version the server never
built (`snapshot_not_found`) raises at once. Concurrent fetches of one member wait
while the first reads the cache or fetches the stored file, so the file downloads
once. A cached manifest counts only when it lists the member's digest. Bytes the
file selector served for a manifest that does not list them are stored with an
artifact entry naming the selector, so they count on the next fetch.

A share fetch finds the frame a slot shows (`dfo._datasets.shares.shown_frame`)
and reads that exact version in the frame layout. A `spec_` frame reads its
stored manifest at `GET /datasets/{spec_id}/{content_version}`, which holds the
definition and lists the frame artifact a ref member names, and then takes a
ref's lookup order. A version that lists no frame artifact, as a long-layout
fetch leaves it, reads the file the file selector renders from its stored
frame, and the manifest read again must list that file's digest as the frame
artifact. When it does not, the selector is asked once more; a selector that
finds no file rebuilds the version, as a ref member's lookup does. Once the data
is read, it asks Search the definition's sentence; when Search refuses, fails,
or answers another spec, the Dataset reads as the card's title, so Search never
decides whether the fetch succeeds. An `ops_` frame reads through its bare
derived root (`fetch_computed_frame`). The Dataset's repr names the share, slot,
card title and day.
"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Literal

import httpx2

from dfo._core.codes import (
    CONTRACT_VIOLATION,
    DIGEST_MISMATCH,
    INVALID_ARGUMENT,
    OFFLINE,
    REF_DIGEST_CHANGED,
    VERSION_UNAVAILABLE,
)
from dfo._core.errors import (
    ContractError,
    DfoError,
    DfoWarning,
    InvalidRequestError,
    NotFoundError,
    VersionUnavailableError,
    client_error,
    client_warning,
    recast,
    warn,
)
from dfo._core.parse import violation
from dfo._core.refs import (
    OPS_ID,
    DatasetRef,
    DerivedRefMember,
    Member,
    RefMember,
    VersionRefMember,
)
from dfo._core.refusals import describing, trace_id_of
from dfo._core.text import capped, cited
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import (
    CONTENT_VERSION,
    SPEC_ID,
    FormatError,
    Layout,
    PriceBasis,
    Rendering,
    Spec,
    Window,
    Wire,
    matches,
    party_totals_cut,
)
from dfo._datasets.analysis import fetch_computed_frame, fetch_derived, run_recipe
from dfo._datasets.build import (
    Cache,
    Entities,
    Reading,
    build_body,
    check_built,
    check_served_manifest,
    check_strict,
    file_params,
    layout_of,
    lists_digest,
    pick_artifact,
    response_json,
)
from dfo._datasets.cache import sha256_digest
from dfo._datasets.dataset import (
    FRESHNESS,
    Dataset,
    FetchedMember,
    Freshness,
    build_dataset,
    fetch_time,
    worst_freshness,
)
from dfo._datasets.edits import change_of, edited_datasets
from dfo._datasets.fetch import (
    _latest_cached,
    build_version,
    built_sentence,
    download,
    fetch_members,
    finish_member,
    holding,
    note_warnings,
    store,
)
from dfo._datasets.operation import (
    Built,
    ProgressHook,
    finishing,
    progress_hook,
    read_built,
)
from dfo._datasets.progress import ProgressRenderer
from dfo._datasets.publication import Moment, ShareTarget, share_id_in
from dfo._datasets.recipe import Recipe
from dfo._datasets.shares import shown_frame
from dfo._datasets.v2 import fetch_version, fetch_versions
from dfo._http.hooks import async_offload
from dfo._http.transport import AsyncTransport, offline

# Refusals after which the next step of a stored version's lookup order runs: the
# version exists but its stored file has expired. An unknown version
# (`snapshot_not_found`) ends the lookup, since a build cannot bring it back.
_FILE_EXPIRED = "artifact_expired"
_FILE_GONE = frozenset({_FILE_EXPIRED, "artifact_not_found", "not_found"})
# The versions one page of the versions route lists, the route's default page size.
_VERSIONS_PAGE = 100
# The most versions pages a newest-version lookup reads. Past them the lookup
# reports no newest version.
VERSIONS_PAGE_BUDGET = 20
# The rendering a share fetch reads a dataset frame in: the bare Parquet frame.
# Whether it leaves party totals out is the listed artifact's.
_FRAME = Rendering("parquet", False, "frame")
# The `latest` value that reads each ref member's stored newest version.
_STORED = "stored"
# The header that says how new the version a spec's route serves is.
_FRESHNESS_HEADER = "x-dfo-freshness"


# One return per kind of target.
async def fetch(  # noqa: PLR0911
    transport: AsyncTransport,
    target: Spec | DatasetRef | Recipe | ShareTarget,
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
    cache: Cache | None = None,
) -> Dataset:
    """Fetch a spec's latest version, the exact versions a ref names, the newest
    versions of a ref's specs with `latest=True`, the versions DFO stores as
    the newest of a ref's specs with `latest="stored"`, the result of a recipe
    run on DFO, or the exact version a share's slot shows.

    A recipe with `latest="stored"` posts its tree with `latest: "stored"`, so
    DFO runs it on the versions the stored heads of its datasets name, and
    `dataset.ref` names the frame computed from them. The answer carries the
    derived manifest, so the run costs the post and the file. The Dataset's
    `freshness` is the worst DFO states for those datasets.

    On a transport with a `v2_base_url`, a `spec_` or `ops_` id fetches the
    latest version through the `/v2` data path (`dfo._datasets.v2.fetch_version`)
    as a Dataset in the frame layout. When the call narrows or converts it, the
    dataset is first edited in one request (`dfo._datasets.edits`). Every other
    target keeps the `/api/v1` path.

    A `Recipe` and a ref of a frame DFO computed take `latest`, `strict` and
    `timeout`, and refuse `progress`, which DFO does not report for them, and
    the options that narrow or render a spec. A share
    takes `as_of`, `slot`, `strict`, `timeout` and `progress`, and `layout`
    only as `frame`. Only a spec takes `currency`, `price_basis` and
    `base_year`.

    Args:
        transport: The transport requests go through.
        target: A `Spec` to build, a `DatasetRef` to read back, a `Recipe` to
            run, or a `Share` or its page or embed URL.
        as_of: For a share, the moment whose frame to read: the newest the slot
            first served on or before it. None reads what the slot shows now.
        slot: For a share, the slot to read, from 1; None for a share of one.
        window: Narrow a spec to `"all"`, `"latest"` or `(start_year, end_year)`.
        entities: Rebind the named roles of a spec to dcids, or to the matches
            and entities `lookup.resolve` returns; None drops a role. The keys
            are the spec's role keys, `spec.roles`. The spec's other roles keep
            their binding, and an empty map narrows nothing.
        facets: Bind a spec's provenance, measurement method or unit.
        currency: Convert a spec's amounts to this ISO 4217 currency, as
            `fetch_members` does, on the identity the narrowing leaves.
        price_basis: `current`, the default, or `constant` prices.
        base_year: The base year of constant prices.
        layout: `long` (the default for a spec) or `frame`. A ref holds its own
            layout; naming another raises.
        party_totals: Keep the rows of parties the code index declares totals,
            on each party role a spec leaves open; None is False for a spec,
            which leaves them out. A ref holds its own choice; naming another
            raises.
        latest: True builds the newest version of each of a ref's specs, in
            the rendering the ref holds, in place of the exact versions it
            names. `"stored"` reads the version DFO stores as the newest of each
            member's spec, in the member's rendering, or runs a recipe, or the
            recipe behind a frame DFO computed, on the versions DFO stores as
            the newest of the datasets it reads, and refuses a share. A spec
            always fetches its newest version and refuses it.
        strict: Raise the first dataset warning instead of issuing it.
        timeout: The longest the fetch takes, in seconds, downloads included;
            None waits as long as the build takes, and `CLIENT_TIMEOUT` takes
            the transport's `timeout`, else None.
        progress: False silences long-build progress.
        cache: The local cache, or None to fetch without one.

    Raises:
        InvalidRequestError: The target is neither a `Spec` nor a `DatasetRef`,
            such as a spec id; a ref is narrowed or given another layout or
            `party_totals`; `latest` is not True, False or `"stored"`, is
            given a spec, `latest=True` a ref whose members differ in
            rendering, or `latest="stored"` a share; a recipe or a
            frame DFO computed is given `progress`; a ref, share or recipe is
            given `currency`, `price_basis` or `base_year`; `window`,
            `entities`, `facets`, the conversion, `layout`, `strict`,
            `progress` or `timeout` is malformed; `entities` holds a match that
            did not resolve or names a role the spec does not declare; or
            `entities` rebinds a spec whose definition holds no identity.
            No request is sent. Search refused a conversion with a code the
            contract maps to it, such as `rate_coverage_gap`.
        VersionUnavailableError: A ref's version can no longer be fetched.
        FormatError: A ref's stored version lists the member's digest under
            another rendering than the member's (`format_invalid` at
            `/members/{i}/artifact/rendering`); its file is not downloaded.
        ContractError: An artifact is not Parquet (`unexpected_response`), or
            lacks a `time_period` or numeric `value` column
            (`contract_violation`); the cache drops it.
        DfoError: The server refused a request.
    """
    dataset_id = target.spec_id if isinstance(target, Spec) else target
    if (
        isinstance(dataset_id, str)
        and transport.v2_base_url is not None
        and (SPEC_ID.fullmatch(dataset_id) or OPS_ID.fullmatch(dataset_id))
    ):
        given = [
            name
            for name, value in (
                (f"layout={layout!r}", layout not in (None, "frame")),
                ("as_of", as_of is not None),
                ("slot", slot is not None),
                ("latest", latest is not False),
                ("progress", progress is not None),
            )
            if value
        ]
        if given:
            raise client_error(
                INVALID_ARGUMENT,
                f"A /v2 fetch of a dataset takes no {', '.join(given)}. It reads the "
                "latest version in the frame layout",
            )
        change = change_of(
            window=window,
            entities=entities,
            facets=facets,
            currency=currency,
            price_basis=price_basis,
            base_year=base_year,
            party_totals=party_totals,
        )
        deadline = transport.deadline(transport.call_timeout(timeout))
        if change is not None:
            (dataset_id,) = await edited_datasets(
                transport, [dataset_id], change, deadline=deadline
            )
        return await fetch_version(
            transport, dataset_id, strict=strict, deadline=deadline
        )
    if not isinstance(latest, bool) and latest != _STORED:
        raise client_error(
            INVALID_ARGUMENT,
            f'latest is True, False or "stored", not {capped(repr(latest))}.',
        )
    timeout = transport.call_timeout(timeout)
    caller = transport.caller
    if share_id_in(target) is not None:
        given = _given(
            window=window,
            entities=entities,
            facets=facets,
            layout=layout,
            party_totals=party_totals,
            converted=(currency, price_basis, base_year),
        )
        if latest:
            given.append("latest=True" if latest is True else 'latest="stored"')
        if given:
            raise client_error(
                INVALID_ARGUMENT,
                "A share fetch reads the exact frame a slot shows and takes no "
                f"{', '.join(given)}; narrow the Dataset it returns with "
                f"{caller}.analysis.filter, or pick another moment with as_of",
            )
        return await _fetch_shown(
            transport,
            target,
            as_of=as_of,
            slot=slot,
            strict=strict,
            timeout=timeout,
            progress=progress,
            cache=cache,
        )
    if as_of is not None or slot is not None:
        raise client_error(
            INVALID_ARGUMENT,
            "as_of and slot pick what a share showed, so they go with a Share or "
            f"its URL, such as {caller}.fetch(share, slot=1), not with "
            f"{type(target).__name__}",
        )
    if isinstance(target, DatasetRef) and any(
        isinstance(member, VersionRefMember) for member in target.members
    ):
        given = _given(
            window=window,
            entities=entities,
            facets=facets,
            layout=layout,
            party_totals=party_totals,
            converted=(currency, price_basis, base_year),
        )
        if latest == _STORED:
            given.append('latest="stored"')
        if progress is not None:
            given.append("progress")
        if given:
            raise client_error(
                INVALID_ARGUMENT,
                "A ref of /v2 versions takes latest, strict and timeout alone, "
                f"not {', '.join(given)}",
            )
        return await _fetch_v2_ref(
            transport, target, latest=latest is True, strict=strict, timeout=timeout
        )
    derived = isinstance(target, DatasetRef) and any(
        isinstance(member, DerivedRefMember) for member in target.members
    )
    if isinstance(target, Recipe) or derived:
        if given := _given(
            window=window,
            entities=entities,
            facets=facets,
            layout=layout,
            party_totals=party_totals,
            converted=(currency, price_basis, base_year),
        ):
            raise client_error(
                INVALID_ARGUMENT,
                f"A recipe or a frame DFO computed takes no {', '.join(given)}; set "
                "them on the readings the recipe starts from",
            )
        if progress is not None:
            raise client_error(
                INVALID_ARGUMENT,
                "DFO reports no progress while it computes a recipe, so a recipe "
                "or a frame DFO computed takes no progress; drop it",
            )
        if isinstance(target, Recipe):
            return await run_recipe(
                transport,
                target,
                latest=latest,
                strict=strict,
                timeout=timeout,
                cache=cache,
            )
        assert isinstance(target, DatasetRef)
        return await fetch_derived(
            transport,
            target,
            latest=latest,
            strict=strict,
            timeout=timeout,
            cache=cache,
        )
    if isinstance(target, DatasetRef):
        members = _dataset_members(target)
        if window is not None:
            raise client_error(
                INVALID_ARGUMENT, _ref_window_refusal(window, latest, caller)
            )
        if entities or facets:
            raise client_error(
                INVALID_ARGUMENT,
                "A ref fetch takes no entities or facets; narrow a dataset member's "
                f"spec instead: {caller}.fetch(member.spec, entities=...) for a "
                "RefMember in ref.members.",
            )
        if converting := _converting(currency, price_basis, base_year):
            raise client_error(
                INVALID_ARGUMENT,
                f"A ref fetch reads the exact versions it names and takes no "
                f"{', '.join(converting)}; convert a member's spec instead: "
                f"{caller}.fetch(member.spec, currency={_shown_currency(currency)}) "
                "for a RefMember in ref.members.",
            )
        layout = _checked_ref_layout(members, layout=layout, party_totals=party_totals)
        if latest is True:
            return await _fetch_newest(
                transport,
                members,
                layout=layout,
                strict=strict,
                timeout=timeout,
                progress=progress,
                cache=cache,
            )
        read = _fetch_stored if latest == _STORED else _fetch_ref
        return await read(
            transport,
            members,
            layout=layout,
            strict=strict,
            timeout=timeout,
            progress=progress,
            cache=cache,
        )
    if not isinstance(target, Spec):
        raise client_error(
            INVALID_ARGUMENT,
            "fetch takes a Spec, such as answer.specs[0], a DatasetRef, a Recipe, "
            f"or a Share or its URL, not {_named(target)}; a spec id alone does "
            "not build",
        )
    if latest:
        raise client_error(
            INVALID_ARGUMENT,
            "A spec always fetches its newest version, so latest is for a "
            f"DatasetRef; drop it: {caller}.fetch(spec).",
        )
    return await fetch_members(
        transport,
        [Reading((), target, target.sentence)],
        layout="long" if layout is None else layout,
        party_totals=False if party_totals is None else party_totals,
        strict=strict,
        timeout=timeout,
        progress=progress,
        cache=cache,
        window=window,
        entities=entities,
        facets=facets,
        currency=currency,
        price_basis=price_basis,
        base_year=base_year,
    )


def _named(target: object) -> str:
    """A refused target as its message names it: text quoted, else its type."""
    return repr(target) if isinstance(target, str) else type(target).__name__


def _given(
    *,
    window: object,
    entities: object,
    facets: object,
    layout: object,
    party_totals: object,
    converted: tuple[object, object, object],
) -> list[str]:
    """The options a call names that narrow, convert or render a spec, which a
    share, a recipe and a frame DFO computed refuse: each reads a frame in the
    frame layout as DFO stored or computed it. An empty `entities` or `facets`
    names nothing, as for a spec or a ref, and `layout="frame"` is the frame's
    own."""
    given = [
        name
        for name, value in (
            ("window", window is not None),
            ("entities", bool(entities)),
            ("facets", bool(facets)),
            ("party_totals", party_totals is not None),
        )
        if value
    ]
    given.extend(_converting(*converted))
    if layout not in (None, "frame"):
        given.append(f"layout={layout!r}")
    return given


def _shown_currency(currency: object) -> str:
    """A currency as a refusal's example call shows it: the caller's when it is
    a string."""
    return cited(capped(currency) if isinstance(currency, str) else "EUR")


def _converting(currency: object, price_basis: object, base_year: object) -> list[str]:
    """The conversion options a call names, which only a spec takes."""
    return [
        name
        for name, value in (
            ("currency", currency),
            ("price_basis", price_basis),
            ("base_year", base_year),
        )
        if value is not None
    ]


async def _fetch_shown(
    transport: AsyncTransport,
    target: object,
    *,
    as_of: object,
    slot: object,
    strict: bool,
    timeout: float | None,
    progress: bool | None,
    cache: Cache | None,
) -> Dataset:
    """The exact version a share's slot shows, named in the Dataset's repr.

    Raises:
        NetworkError: `DFO_OFFLINE=1` is set, since only the server knows what
            a share shows (`offline`); no request is sent.
        ContractError: The slot names a frame that is neither `spec_` nor
            `ops_` (`contract_violation`).
    """
    check_strict(strict)
    if offline():
        raise client_error(
            OFFLINE,
            "DFO_OFFLINE=1 is set, and what a share shows is known only to the "
            "server; fetch the slot's data.ref instead",
        )
    deadline = transport.deadline(timeout)
    shown = await shown_frame(
        transport, target, slot=slot, as_of=as_of, deadline=deadline
    )
    if transport.v2_base_url is not None:
        dataset = await fetch_version(
            transport,
            shown.spec_id,
            version=shown.content_version,
            strict=strict,
            deadline=deadline,
        )
    elif matches(OPS_ID, shown.spec_id):
        dataset = await fetch_computed_frame(
            transport,
            shown.spec_id,
            shown.content_version,
            strict=strict,
            deadline=deadline,
            timeout=timeout,
            cache=cache,
        )
    elif matches(SPEC_ID, shown.spec_id):
        dataset = await _fetch_frame(
            transport,
            shown.spec_id,
            shown.content_version,
            title=shown.title or f"Slot {shown.slot} of share {shown.share_id}",
            fix=(
                "For what the slot shows now: "
                f"{transport.caller}.fetch(share, slot={shown.slot})"
                if shown.newer_now
                else f"The frame is gone, so share {shown.share_id} cannot show "
                f"slot {shown.slot}'s data"
            ),
            strict=strict,
            deadline=deadline,
            timeout=timeout,
            progress=progress,
            cache=cache,
        )
    else:
        raise client_error(
            CONTRACT_VIOLATION,
            f"Slot {shown.slot} of share {shown.share_id} names the frame "
            f"{shown.spec_id!r}, which is neither a spec_ nor an ops_ id",
        )
    return replace(dataset, _shown_by=shown.line())


async def _fetch_frame(
    transport: AsyncTransport,
    spec_id: str,
    content_version: str,
    *,
    title: str,
    fix: str,
    strict: bool,
    deadline: float | None,
    timeout: float | None,
    progress: bool | None,
    cache: Cache | None,
) -> Dataset:
    """A dataset version in the frame layout, from its ids alone: the stored
    manifest names its definition and frame artifact, or else the file
    selector renders the file (`_rendered_frame`). Once the data is read,
    Search words its sentence, or else `title` does. Every read ends by the
    clock reading `deadline`, which `timeout` set.

    Raises:
        VersionUnavailableError: DFO no longer stores the version or its file
            (`artifact_expired`), and the error ends with `fix`.
        ContractError: The selector twice served a file the manifest does not
            list as the frame artifact (`contract_violation`).
    """
    try:
        stored = await stored_manifest(
            transport, spec_id, content_version, deadline=deadline
        )
    except DfoError as error:
        if error.code != _FILE_EXPIRED:
            raise
        newest = await _newest(transport, spec_id, deadline=deadline)
        raise _unavailable(spec_id, content_version, newest, error, fix=fix) from error
    artifact = pick_artifact(stored[0], _FRAME)
    with ProgressRenderer(enabled=progress) as renderer:
        if artifact is None:
            fetched = await _rendered_frame(
                transport,
                stored[0],
                title=title,
                fix=fix,
                strict=strict,
                on_progress=progress_hook(renderer),
                cache=cache,
                deadline=deadline,
                timeout=timeout,
            )
        else:
            fetched = await _fetch_version(
                transport,
                _frame_member(stored[0], artifact, title),
                pointer="/members/0",
                strict=strict,
                on_progress=progress_hook(renderer),
                cache=cache,
                cache_only=False,
                deadline=deadline,
                timeout=timeout,
                stored=stored,
                fix=fix,
            )
    sentence = await _sentence_or(transport, fetched.manifest, title, deadline=deadline)
    fetched = replace(
        fetched, sentence=sentence, spec=replace(fetched.spec, sentence=sentence)
    )
    return await async_offload(
        build_dataset,
        [fetched],
        layout="frame",
        complete=True,
        missing=(),
        stale=False,
        cache=cache,
        caller=transport.caller,
    )


def _frame_member(manifest: Wire, artifact: Wire, title: str) -> RefMember:
    """The ref member of a version's listed frame artifact, read as `title`."""
    return RefMember(
        parts=(),
        sentence=title,
        spec=Spec(manifest["definition"]["spec_id"], manifest["definition"], title),
        content_version=manifest["content_version"],
        digest=artifact["artifact_digest"],
        rendering=replace(
            _FRAME,
            without_party_totals=party_totals_cut(artifact["rendering"]) is True,
        ),
    )


async def _rendered_frame(
    transport: AsyncTransport,
    manifest: Wire,
    *,
    title: str,
    fix: str,
    strict: bool,
    on_progress: ProgressHook,
    cache: Cache | None,
    deadline: float | None,
    timeout: float | None,
) -> FetchedMember:
    """The frame-layout file the file selector renders from a version's stored
    frame, for a `manifest` that lists none.

    The selector lists the file it renders in the version's manifest, so the
    manifest read again must list the served bytes' digest as the frame
    artifact. When it does not, the selector is asked once more, as for bytes
    that fail their digest. A selector or snapshot refusal that the file is
    gone rebuilds the version, as a ref member's lookup does.

    Raises:
        ContractError: Both answers were files the manifest does not list as the
            frame artifact (`contract_violation`).
    """
    spec_id = manifest["definition"]["spec_id"]
    content_version = manifest["content_version"]
    try:
        for _ in range(2):
            data = await download(
                transport,
                f"/datasets/{spec_id}/{content_version}/file",
                None,
                params=file_params(_FRAME),
                deadline=deadline,
            )
            digest = await async_offload(sha256_digest, data)
            listed, trace_id = await stored_manifest(
                transport, spec_id, content_version, deadline=deadline
            )
            artifact = pick_artifact(listed, _FRAME, digest=digest)
            if artifact is not None:
                break
    except DfoError as error:
        if error.code not in _FILE_GONE:
            raise
        cut = any(
            isinstance(artifact["rendering"], Mapping)
            and party_totals_cut(artifact["rendering"]) is True
            for artifact in manifest["artifacts"]
        )
        return await _rebuilt(
            transport,
            Reading((), Spec(spec_id, manifest["definition"], title), title),
            replace(_FRAME, without_party_totals=cut),
            content_version,
            error,
            strict=strict,
            on_progress=on_progress,
            cache=cache,
            deadline=deadline,
            timeout=timeout,
            fix=fix,
        )
    if artifact is None:
        raise client_error(
            CONTRACT_VIOLATION,
            f"The file selector twice served {spec_id} at {content_version} as a "
            f"file the manifest does not list as its {_FRAME.to_object()} "
            f"artifact, last {digest}",
            trace_id=trace_id,
        )
    fetched_at = fetch_time()
    member = _frame_member(listed, artifact, title)
    note_warnings(listed, strict=strict, trace_id=trace_id)
    await async_offload(
        store,
        cache,
        listed,
        member.rendering,
        member.digest,
        data,
        fetched_at=fetched_at,
    )
    return _stored(member, listed, data, fetched_at=fetched_at)


async def _sentence_or(
    transport: AsyncTransport, manifest: Wire, fallback: str, *, deadline: float | None
) -> str:
    """Search's sentence for a stored version, or `fallback` when Search refuses,
    fails, or no longer resolves the definition to its own spec: the data is
    already read, and the sentence only words it."""
    try:
        return await built_sentence(transport, manifest, (), None, deadline=deadline)
    except DfoError:
        return fallback


def _ref_window_refusal(window: object, latest: bool | str, caller: str) -> str:
    """Why a ref fetch refuses `window`, and the call that does what it asks:
    `latest=True` for the newest version, else a dataset member's spec for a narrower
    window."""
    if window == "latest" and latest is not True:
        return "A ref fetch takes no window; for the newest version use latest=True."
    return (
        "A ref fetch takes no window; to narrow the years, fetch a dataset member's "
        f"spec: {caller}.fetch(member.spec, window={cited(window)}) for a RefMember "
        "in ref.members."
    )


async def _fetch_v2_ref(
    transport: AsyncTransport,
    ref: DatasetRef,
    *,
    latest: bool,
    strict: bool,
    timeout: CallTimeout,
) -> Dataset:
    """Fetch every version member of a ref through the `/v2` data path: each
    exact version, or with `latest` each dataset's latest version, as one
    Dataset whose members follow the ref's order.

    Raises:
        InvalidRequestError: The client was not built with `data_api="v2"`
            (`invalid_argument`); no request is sent.
    """
    if transport.v2_base_url is None:
        raise client_error(
            INVALID_ARGUMENT,
            "The ref names versions fetched through /v2, which a client built "
            'with data_api="v2" fetches again; build one with data_api="v2", or '
            "set DFO_DATA_API=v2",
        )
    versions = [
        (member.dataset, None if latest else member.version)
        for member in ref.members
        if isinstance(member, VersionRefMember)
    ]
    return await fetch_versions(transport, versions, strict=strict, timeout=timeout)


def _dataset_members(ref: DatasetRef) -> tuple[RefMember, ...]:
    """The dataset members of a ref, which holds no derived member."""
    return tuple(member for member in ref.members if isinstance(member, RefMember))


def _checked_ref_layout(
    members: tuple[RefMember, ...], *, layout: Layout | None, party_totals: bool | None
) -> Layout:
    """The layout a ref holds, once the call's `layout` and `party_totals`, when
    given, are the ref's own.

    Raises:
        InvalidRequestError: The ref holds a rendering this client does not read,
            or the call names another layout or `party_totals`
            (`invalid_argument`).
    """
    ref_layout = _ref_layout(members)
    if layout is not None and layout != ref_layout:
        raise client_error(
            INVALID_ARGUMENT,
            f'The DatasetRef holds the {ref_layout} layout, not "{layout}"; '
            "fetch its specs for another layout",
        )
    for member in members:
        held = not member.rendering.without_party_totals
        if party_totals is not None and party_totals is not held:
            raise client_error(
                INVALID_ARGUMENT,
                f"The DatasetRef holds {member.spec.spec_id} with "
                f"party_totals {held}, not {party_totals!r}; "
                "fetch its specs for the other rendering",
            )
    return ref_layout


async def _fetch_newest(
    transport: AsyncTransport,
    members: tuple[RefMember, ...],
    *,
    layout: Layout,
    strict: bool,
    timeout: float | None,
    progress: bool | None,
    cache: Cache | None,
) -> Dataset:
    """The newest version of each member's spec in the ref's rendering, stacked
    under the members' parts as an answer's fetch stacks them.

    Raises:
        InvalidRequestError: The members hold different renderings, since one
            fetch builds one (`invalid_argument`).
    """
    first, *others = members
    for index, other in enumerate(others, start=1):
        if other.rendering != first.rendering:
            raise client_error(
                INVALID_ARGUMENT,
                f"The DatasetRef holds {first.spec.spec_id} and "
                f"{other.spec.spec_id} in different renderings, and a latest "
                "fetch builds one; fetch each spec on its own, as "
                f'{transport.caller}.fetch(ref.members[{index}].spec, layout="'
                f'{layout_of(other.rendering)}", party_totals='
                f"{not other.rendering.without_party_totals}).",
            )
    return await fetch_members(
        transport,
        [Reading(member.parts, member.spec, member.sentence) for member in members],
        layout=layout,
        party_totals=not first.rendering.without_party_totals,
        strict=strict,
        timeout=timeout,
        progress=progress,
        cache=cache,
    )


async def _fetch_stored(
    transport: AsyncTransport,
    members: tuple[RefMember, ...],
    *,
    layout: Layout,
    strict: bool,
    timeout: float | None,
    progress: bool | None,
    cache: Cache | None,
) -> Dataset:
    """The version DFO stores as the newest of each member's spec, in the
    member's rendering (`current_manifest`), each file downloaded and checked
    against the manifest's digest. Each member keeps the ref's parts and
    sentence, so the fetch asks Search nothing. The Dataset's `freshness` is the
    worst the members' answers state, and None when any states none. Under
    `DFO_OFFLINE=1` each member reads its newest cached version, and the Dataset
    is `stale` with `freshness` None. A member with nothing cached raises
    `offline`."""
    check_strict(strict)
    deadline = transport.deadline(timeout)
    stale = offline()
    fetched: list[FetchedMember] = []
    stated: list[Freshness | None] = []
    with ProgressRenderer(enabled=progress) as renderer:
        on_progress = progress_hook(renderer)
        for member in members:
            cached_data = None
            if stale:
                manifest, cached_data = await _latest_cached(
                    cache, member.spec.spec_id, member.rendering
                )
                built = Built(manifest, None)
                freshness = None
            else:
                built, freshness = await current_manifest(
                    transport,
                    member.spec.spec_id,
                    member.rendering,
                    deadline=deadline,
                    timeout=timeout,
                    on_progress=on_progress,
                )
            with finishing(transport, built, deadline, timeout=timeout) as (
                finisher,
                bound,
            ):
                fetched.append(
                    await finish_member(
                        finisher,
                        built.manifest,
                        built.trace_id,
                        want=Reading(member.parts, member.spec, member.sentence),
                        rendering=member.rendering,
                        strict=strict,
                        cache=cache,
                        deadline=bound,
                        cached_data=cached_data,
                    )
                )
            stated.append(freshness)
    return await async_offload(
        build_dataset,
        fetched,
        layout=layout,
        complete=True,
        missing=(),
        stale=stale,
        cache=cache,
        caller=transport.caller,
        freshness=None if stale else worst_freshness(stated),
    )


def _freshness_of(response: httpx2.Response) -> Freshness | None:
    """The freshness an answer's `x-dfo-freshness` header states, or None when it
    states none this client knows."""
    value = response.headers.get(_FRESHNESS_HEADER, "").strip().lower()
    return next((freshness for freshness in FRESHNESS if freshness == value), None)


async def current_manifest(
    transport: AsyncTransport,
    spec_id: str,
    rendering: Rendering,
    *,
    deadline: float | None,
    timeout: float | None,
    on_progress: ProgressHook,
) -> tuple[Built, Freshness | None]:
    """The version DFO stores as the newest of a spec in `rendering`, from
    `GET /datasets/{spec_id}` with the rendering as its query, and the freshness
    its answer states. A 202 is followed to the built manifest through the
    operation it names, and the version is `current` whatever the 202 states,
    since the operation has just checked or built it.

    `timeout` is the caller's, in seconds, which set `deadline`.

    Raises:
        InvalidRequestError: `spec_id` is not a server id (`invalid_argument`);
            no request is sent.
        ContractError: The answer is another spec's (`contract_violation` at
            `/definition/spec_id`).
        DfoTimeoutError: The deadline passed before a build was done
            (`deadline_exceeded`).
    """
    if not matches(SPEC_ID, spec_id):
        raise client_error(
            INVALID_ARGUMENT,
            f"The DatasetRef member {spec_id!r} does not name a spec_ id; load "
            "refs with DatasetRef.from_json",
        )
    # The query is the rendering as a build posts it, each value as text.
    query = {
        key: str(value).lower() if isinstance(value, bool) else str(value)
        for key, value in rendering.to_options().items()
    }
    built, response = await read_built(
        transport,
        f"/datasets/{spec_id}",
        params=query,
        deadline=deadline,
        timeout=timeout,
        on_progress=on_progress,
    )
    answered = built.manifest["definition"]["spec_id"]
    if answered != spec_id:
        error = violation(
            f"The server answered {capped(str(answered))} for {spec_id}",
            pointer="/definition/spec_id",
        )
        error.trace_id = built.trace_id
        raise error
    if response.status_code == 202:
        return built, "current"
    return built, _freshness_of(response)


async def _fetch_ref(
    transport: AsyncTransport,
    members: tuple[RefMember, ...],
    *,
    layout: Layout,
    strict: bool,
    timeout: float | None,
    progress: bool | None,
    cache: Cache | None,
) -> Dataset:
    check_strict(strict)
    deadline = transport.deadline(timeout)
    stale = offline()
    with ProgressRenderer(enabled=progress) as renderer:
        on_progress = progress_hook(renderer)
        fetched = [
            await _fetch_version(
                transport,
                member,
                pointer=f"/members/{index}",
                strict=strict,
                on_progress=on_progress,
                cache=cache,
                cache_only=stale,
                deadline=deadline,
                timeout=timeout,
            )
            for index, member in enumerate(members)
        ]
    return await async_offload(
        build_dataset,
        fetched,
        layout=layout,
        complete=True,
        missing=(),
        stale=stale,
        cache=cache,
        caller=transport.caller,
    )


def _ref_layout(members: tuple[RefMember, ...]) -> Layout:
    layouts = set()
    for member in members:
        if member.rendering.format != "parquet" or member.rendering.bundle:
            raise client_error(
                INVALID_ARGUMENT,
                f"The DatasetRef stores {member.spec.spec_id} as "
                f"{member.rendering.to_object()}; this client reads bare "
                "Parquet versions",
            )
        layouts.add(layout_of(member.rendering))
    if "frame" in layouts and len(members) > 1:
        raise client_error(
            INVALID_ARGUMENT,
            'layout="frame" holds one reading, and this DatasetRef holds several',
        )
    return layouts.pop()


async def _fetch_version(
    transport: AsyncTransport,
    member: RefMember,
    *,
    pointer: str,
    strict: bool,
    on_progress: ProgressHook,
    cache: Cache | None,
    cache_only: bool,
    deadline: float | None,
    timeout: float | None,
    stored: tuple[Wire, str | None] | None = None,
    fix: str | None = None,
) -> FetchedMember:
    """One stored version, through the lookup order. `pointer` locates the
    member in the ref, and `timeout` is the caller's, which set `deadline`.
    `stored` is the version's manifest and its trace id when the caller already
    read it, which spares the snapshot request. `fix` ends the error when the
    version can no longer be fetched; None names a ref's latest fetch.

    Raises:
        InvalidRequestError: The member's spec id or version is not a server id
            (`invalid_argument`); no request is sent.
    """
    spec_id = member.spec.spec_id
    version = member.content_version
    if not matches(SPEC_ID, spec_id) or not matches(CONTENT_VERSION, version):
        raise client_error(
            INVALID_ARGUMENT,
            f"The DatasetRef member {spec_id!r} at {version!r} does not name a "
            "spec_ id and a cv_ version; load refs with DatasetRef.from_json",
        )
    refusal: DfoError | None = None
    async with holding(transport, cache, member.digest, deadline=deadline):
        if cache is not None and (cached := await _cached_version(cache, member)):
            note_warnings(cached[0], strict=strict, trace_id=None)
            return _stored(
                member,
                *cached,
                fetched_at=await async_offload(cache.fetched_at, member.digest),
                from_cache=True,
            )
        if cache_only:
            raise client_error(
                OFFLINE,
                f"DFO_OFFLINE=1 is set, and the cache lacks {spec_id} at {version}",
            )
        try:
            manifest, trace_id = stored or await stored_manifest(
                transport, spec_id, version, deadline=deadline
            )
        except DfoError as error:
            if error.code != _FILE_EXPIRED:
                raise
            refusal = error
        else:
            note_warnings(manifest, strict=strict, trace_id=trace_id)
            data, refusal = await _stored_file(
                transport, member, pointer, manifest, trace_id, deadline=deadline
            )
            if data is not None:
                fetched_at = fetch_time()
                await async_offload(
                    store,
                    cache,
                    _listing(transport, manifest, member, data),
                    member.rendering,
                    member.digest,
                    data,
                    fetched_at=fetched_at,
                )
                return _stored(member, manifest, data, fetched_at=fetched_at)

    fetched = await _rebuilt(
        transport,
        Reading(member.parts, member.spec, member.sentence),
        member.rendering,
        version,
        refusal,
        strict=strict,
        on_progress=on_progress,
        cache=cache,
        deadline=deadline,
        timeout=timeout,
        fix=fix
        or f"For the newest version: {transport.caller}.fetch(ref, latest=True)",
    )
    if fetched.digest != member.digest:
        warn(_digest_changed(member, fetched.digest))
    return fetched


async def _rebuilt(
    transport: AsyncTransport,
    want: Reading,
    rendering: Rendering,
    content_version: str,
    refusal: DfoError | None,
    *,
    strict: bool,
    on_progress: ProgressHook,
    cache: Cache | None,
    deadline: float | None,
    timeout: float | None,
    fix: str,
) -> FetchedMember:
    """A stored version built again in `rendering`, the last step of its lookup.

    Raises:
        VersionUnavailableError: The build refused, or built another version;
            the error carries `refusal`, the lookup's earlier refusal, when
            there was one, and ends with `fix`.
    """
    spec_id = want.spec.spec_id
    try:
        built = await build_version(
            transport,
            build_body(want.spec, rendering),
            deadline=deadline,
            timeout=timeout,
            on_progress=on_progress,
        )
    except (InvalidRequestError, NotFoundError, VersionUnavailableError) as error:
        refusal = refusal or error
        newest = await _newest(transport, spec_id, deadline=deadline)
    else:
        with describing(built.trace_id):
            check_built(built.manifest, spec_id)
        if built.manifest["content_version"] == content_version:
            with finishing(transport, built, deadline, timeout=timeout) as (
                finisher,
                bound,
            ):
                return await finish_member(
                    finisher,
                    built.manifest,
                    built.trace_id,
                    want=want,
                    rendering=rendering,
                    strict=strict,
                    cache=cache,
                    deadline=bound,
                )
        newest = built.manifest["content_version"]
    raise _unavailable(spec_id, content_version, newest, refusal, fix=fix)


async def _cached_version(
    cache: Cache | None, member: RefMember
) -> tuple[Wire, bytes] | None:
    """The cached manifest and bytes of a ref member, or None.

    The manifest must list the member's artifact, and the bytes hash to its
    digest. The cache checks the manifest's shape and version.
    """
    if cache is None:
        return None
    data = await async_offload(cache.get_bytes, member.digest)
    if data is None:
        return None
    manifest = await async_offload(
        cache.get_manifest,
        member.spec.spec_id,
        member.content_version,
        member.rendering,
    )
    if (
        manifest is None
        or pick_artifact(manifest, member.rendering, digest=member.digest) is None
    ):
        return None
    return manifest, data


def _listing(
    transport: AsyncTransport, manifest: Wire, member: RefMember, data: bytes
) -> Wire:
    """`manifest`, listing the member's artifact as an entry naming the file
    selector when it does not list the member's digest.

    The selector served `data`, which hashes to the digest, for this version, so
    the entry is what a later cache read checks the bytes belong to it by.
    """
    if pick_artifact(manifest, member.rendering, digest=member.digest) is not None:
        return manifest
    selector = httpx2.URL(
        transport.base_url.removeprefix(transport.origin) + selector_path(member),
        params=file_params(member.rendering),
    )
    entry = {
        "artifact_digest": member.digest,
        "rendering": member.rendering.to_object(),
        "bytes": len(data),
        "url": str(selector),
    }
    return {**manifest, "artifacts": [*manifest["artifacts"], entry]}


def selector_path(member: RefMember | Member) -> str:
    """The file selector's path for the member's version, under the base URL."""
    return f"/datasets/{member.spec.spec_id}/{member.content_version}/file"


def _digest_changed(member: RefMember, digest: str) -> DfoWarning:
    """The warning that a rebuild of the ref's version has another digest.

    The rebuild returned the ref's version, so the rows are the version the ref
    names, rendered to bytes with another digest.
    """
    return client_warning(
        REF_DIGEST_CHANGED,
        f"{member.spec.spec_id} at {member.content_version} was rebuilt as "
        f"{digest}, not the ref's {member.digest}; the version is the same, and "
        "dataset.ref names the rebuilt file",
    )


async def stored_manifest(
    transport: AsyncTransport,
    spec_id: str,
    content_version: str,
    *,
    deadline: float | None,
) -> tuple[Wire, str | None]:
    """A stored version's manifest, and the trace id of the response that carried
    it."""
    response = await transport.request(
        "GET", f"/datasets/{spec_id}/{content_version}", deadline=deadline
    )
    manifest = response_json(response)
    trace_id = trace_id_of(response, manifest)
    with describing(trace_id):
        check_served_manifest(manifest)
        check_built(manifest, spec_id, content_version)
    return manifest, trace_id


async def _stored_file(
    transport: AsyncTransport,
    member: RefMember,
    pointer: str,
    manifest: Wire,
    trace_id: str | None,
    *,
    deadline: float | None,
) -> tuple[bytes | None, DfoError | None]:
    """The stored artifact's bytes, from the files route or else the file selector.

    `pointer` locates the member in the ref, and `trace_id` is the trace id of
    the response that carried the manifest. Returns the bytes, or None when
    neither route serves bytes with the stored digest, and the files route's
    refusal when it refused.

    Raises:
        FormatError: The manifest lists the member's digest only under another
            rendering, so the ref's rendering and its file disagree
            (`format_invalid`).
    """
    refusal = None
    artifact = pick_artifact(manifest, member.rendering, digest=member.digest)
    if artifact is None and lists_digest(manifest, member.digest):
        raise FormatError(
            "format_invalid",
            f"{pointer}/artifact/rendering",
            f"{member.rendering.to_object()} is not the rendering the server "
            f"lists for {member.digest}",
        )
    if artifact is not None:
        with describing(trace_id):
            route = transport.origin_url(artifact["url"])
        try:
            data = await download(
                transport,
                route,
                member.digest,
                size=artifact.get("bytes"),
                deadline=deadline,
            )
        except DfoError as error:
            if error.code not in _FILE_GONE:
                raise
            refusal = error
        else:
            return data, None
    try:
        data = await download(
            transport,
            selector_path(member),
            member.digest,
            params=file_params(member.rendering),
            deadline=deadline,
        )
    except DfoError as error:
        if error.code == DIGEST_MISMATCH.code:
            return None, refusal
        if error.code not in _FILE_GONE:
            raise
        return None, refusal or error
    return data, None


async def _newest(
    transport: AsyncTransport,
    spec_id: str,
    *,
    deadline: float | None,
) -> str | None:
    """The newest plain build of a spec, or None.

    The versions route lists versions newest first, `_VERSIONS_PAGE` to a page,
    and each page's `next_cursor` names the next. A version derived from a plain
    build, a groupby collapse or a party-totals cut, names that build as its
    `base_content_version`; the newest plain build is the first version listed
    with none. A list that ends without one, `NotFoundError`, or
    `VERSIONS_PAGE_BUDGET` pages read without one, reads as no version. Any
    other refusal raises.

    Raises:
        ContractError: A page is not a versions page this client can read, or
            its `next_cursor` names a page already read (`contract_violation`);
            see `_newest_on_page`.
    """
    target = f"/datasets/{spec_id}/versions"
    route = f"GET {target}"
    params: dict[str, str | int] = {"limit": _VERSIONS_PAGE}
    seen: set[str] = set()
    for _ in range(VERSIONS_PAGE_BUDGET):
        try:
            response = await transport.request(
                "GET", target, params=params, deadline=deadline
            )
        except NotFoundError:
            return None
        body = response_json(response)
        trace_id = trace_id_of(response, body)
        newest, cursor = _newest_on_page(body, route, trace_id)
        if newest is not None or cursor is None:
            return newest
        if cursor in seen:
            raise _violation(route, "/next_cursor", trace_id)
        seen.add(cursor)
        params = {"limit": _VERSIONS_PAGE, "cursor": cursor}
    return None


def _newest_on_page(
    body: object, route: str, trace_id: str | None
) -> tuple[str | None, str | None]:
    """The first plain build a versions page lists, or None, and the page's
    `next_cursor`.

    Raises:
        ContractError: The page has no `versions` list, a listed version's
            `content_version` is not `cv_` and 32 lowercase hex digits or its
            `base_content_version` is neither a string nor null, or
            `next_cursor` is neither a string nor null (`contract_violation`).
    """
    versions = body.get("versions") if isinstance(body, Mapping) else None
    if not isinstance(body, Mapping) or not isinstance(versions, list):
        raise _violation(route, "/versions", trace_id)
    newest = None
    for index, version in enumerate(versions):
        entry = version if isinstance(version, Mapping) else {}
        content_version = entry.get("content_version")
        if not matches(CONTENT_VERSION, content_version):
            raise _violation(route, f"/versions/{index}/content_version", trace_id)
        if "base_content_version" not in entry or not isinstance(
            base := entry["base_content_version"], str | None
        ):
            raise _violation(route, f"/versions/{index}/base_content_version", trace_id)
        if base is None and newest is None:
            newest = content_version
    cursor = body.get("next_cursor")
    if not isinstance(cursor, str | None):
        raise _violation(route, "/next_cursor", trace_id)
    return newest, cursor


def _violation(route: str, pointer: str, trace_id: str | None) -> ContractError:
    error = client_error(
        CONTRACT_VIOLATION,
        f"{route} answered a page whose {pointer} this client cannot read",
        trace_id=trace_id,
    )
    error.pointer = pointer
    return error


def _stored(
    member: RefMember,
    manifest: Wire,
    data: bytes,
    *,
    fetched_at: datetime | None,
    from_cache: bool = False,
) -> FetchedMember:
    return FetchedMember(
        parts=member.parts,
        spec=member.spec,
        sentence=member.sentence,
        content_version=member.content_version,
        manifest=manifest,
        digest=member.digest,
        data=data,
        rendering=member.rendering,
        fetched_at=fetched_at,
        from_cache=from_cache,
    )


def _unavailable(
    spec_id: str,
    content_version: str,
    newest: str | None,
    refusal: DfoError | None,
    *,
    fix: str,
) -> VersionUnavailableError:
    """The error that a version can no longer be fetched, ending with `fix`, the
    call that reads newer data, unless the newest version is this one."""
    lost = f"{spec_id} at {content_version} can no longer be fetched"
    # The message names no other version: the newest plain build is not
    # comparable with the version of a party-totals cut.
    if newest == content_version:
        message = f"{lost}, though the server lists it as the newest version."
    else:
        message = f"{lost}. {fix}"
    if refusal is None:
        error = client_error(VERSION_UNAVAILABLE, message)
    else:
        error = recast(
            refusal,
            VersionUnavailableError,
            message=message,
            retryable=False,
            retry_after=None,
        )
    error.newest_version = newest
    return error
