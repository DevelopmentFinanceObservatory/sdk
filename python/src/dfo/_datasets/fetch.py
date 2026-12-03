"""Building a spec's latest version, and the steps every fetch shares.

A `Spec` builds its latest version as bare Parquet, narrowed by `window`,
`entities` and `facets`. A narrowing gives the build its own `spec_id`, so the
member keeps the spec, the version and the definition the server answered with.

Each member's sentence is Search's. It is the one the caller holds when the built
`spec_id` equals the posted one, else the sentence Search gives the built identity
when it is resubmitted, checked on `spec_id`. Readings whose narrowed builds
name one `spec_id` become one member, which downloads once and answers each
reading's parts. A narrowing that holds no data
builds an empty version, and Search answers its identity with one `no_data` part,
whose sentence labels the empty member. Every download asks the files route
and fetches the URL its `Location` names: bare on the storage host, with the
client's headers on the API's origin, checked against its digest before the fetch
returns. A manifest artifact's `url` must be on the API's origin. Members build
one after another, under one deadline. Cache reads and writes, hashing and
Parquet decoding run through `async_offload`, off the event loop. Concurrent
fetches of one artifact download it once, through `Cache.downloading`.

`dfo._datasets.resolve` holds `fetch`, which reads a `DatasetRef` through these steps.
"""

import json
import math
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from urllib.parse import urljoin

from dfo._core.codes import (
    CONTRACT_VIOLATION,
    DIGEST_MISMATCH,
    INVALID_ARGUMENT,
    OFFLINE,
    UNEXPECTED_RESPONSE,
)
from dfo._core.errors import (
    DataWarning,
    DfoError,
    InvalidRequestError,
    SearchWarning,
    client_error,
    warn,
    with_hint,
)
from dfo._core.nearest import nearest
from dfo._core.parse import parse_notices, parse_parts
from dfo._core.refusals import describing, error_class, trace_id_of
from dfo._core.text import capped, cited
from dfo._core.timeouts import SEARCH_TIMEOUT
from dfo._core.types import (
    CUT_SPELLINGS,
    RENDERING_SELECTORS,
    DefinitePart,
    Gap,
    Layout,
    NoDataPart,
    Notice,
    Part,
    PriceBasis,
    Rendering,
    Spec,
    UnsupportedPart,
    Window,
    Wire,
    party_totals_cut,
)
from dfo._datasets.build import (
    UNNAMED_PART,
    Asked,
    Cache,
    Entities,
    Reading,
    UnitRequest,
    asked,
    build_body,
    check_strict,
    conversion_body,
    converted_parts,
    counted_rows,
    dcid_entities,
    listed_entities,
    narrowings,
    pick_artifact,
    rendering_for,
    response_json,
    resubmit_body,
    unit_request,
)
from dfo._datasets.cache import sha256_digest
from dfo._datasets.dataset import (
    Dataset,
    FetchedMember,
    build_dataset,
    fetch_time,
)
from dfo._datasets.interrupt import async_interrupt_note
from dfo._datasets.operation import (
    Built,
    Poller,
    ProgressHook,
    finishing,
    post_build,
    progress_hook,
    still_running,
)
from dfo._datasets.progress import ProgressRenderer
from dfo._generated.error_map import ACTIONS
from dfo._generated.strict import RESOLUTION_KIND
from dfo._http.hooks import Hold, async_offload
from dfo._http.transport import DOWNLOAD_MAX_BYTES, AsyncTransport, offline


@dataclass(frozen=True, slots=True)
class Session:
    """What a client's calls go through: its transport and its cache.

    Attributes:
        transport: The transport requests go through.
        cache: The local cache, or None to fetch without one.
    """

    transport: AsyncTransport
    cache: Cache | None = None
    # A default-client session holds its client only while an operation uses it.
    # That keeps a replaced default client's transport open through its request.
    owner: object | None = field(default=None, compare=False, repr=False)


type SessionSource = Callable[[], Session]
"""Returns the session a call goes through, read when the call runs."""


@dataclass(frozen=True, slots=True)
class Conversion:
    """What a fetch's conversion said about one reading.

    Attributes:
        label: The words that name the conversion, as `Converting "bilateral
            ODA" to EUR at constant 2022 prices`, which lead each warning.
        warnings: Search's warnings on the converted reading, as `SearchWarning`s.
    """

    label: str
    warnings: tuple[SearchWarning, ...] = ()


_SEARCH_AGAIN = (
    "The server can no longer build this reading; search the question again "
    "for a current one."
)
# The code of a refusal of a role's entities the graph does not hold.
_INVALID_ROLE_REF = "invalid_role_ref"


async def fetch_members(
    transport: AsyncTransport,
    readings: Sequence[Reading],
    *,
    layout: Layout = "long",
    party_totals: bool = False,
    strict: bool = False,
    timeout: float | None = None,
    progress: bool | None = None,
    cache: Cache | None = None,
    missing: Sequence[Gap] = (),
    window: Window | None = None,
    entities: Entities | None = None,
    facets: Mapping[str, str | None] | None = None,
    currency: str | None = None,
    price_basis: PriceBasis | None = None,
    base_year: int | None = None,
    question: str | None = None,
) -> Dataset:
    """Build the latest version of each spec and assemble one dataset.

    With `currency`, one Search request first converts every reading to it, one
    entry per answer part, each posting the reading's identity as the
    narrowing leaves it, so Search judges the years and places the build
    reads. The converted readings, each with its spec, sentence and entity
    groups and the converted parts it answers, replace the readings the caller
    holds, and build with no further scope, since their identities hold the
    narrowing.

    Args:
        transport: The transport requests go through.
        readings: The readings to build, in query order. A spec listed twice
            builds once, answering both readings' parts, and readings whose
            narrowed builds name one spec become one member, downloaded once,
            in the first one's place.
        layout: `long`, or `frame` for one reading.
        party_totals: Keep the rows of parties the code index declares totals
            on each party role a reading leaves open. False, the default, builds
            the cut that leaves them out; a role the reading binds keeps what it
            binds.
        strict: Raise the first dataset warning instead of issuing it.
        timeout: The longest the fetch takes, in seconds; None waits as long as
            the build takes.
        progress: Show long-build progress; None shows it unless `DFO_PROGRESS=0`.
        cache: The local cache, or None to fetch without one.
        missing: The gaps a partial answer leaves out; the dataset is complete
            when there are none.
        window: Narrow every reading to `"all"`, `"latest"` or
            `(start_year, end_year)`.
        entities: Rebind the named roles of every reading to dcids, or to the
            entities and resolved matches `lookup.resolve` returns; None drops
            a role. Each reading keeps its other roles' binding.
        facets: Bind every reading's provenance, measurement method or unit.
        currency: Convert every reading's amounts to this ISO 4217 currency.
        price_basis: `current`, the default, or `constant` prices.
        base_year: The base year of constant prices.
        question: The question of the answer the readings answer, which the
            dataset keeps; None for a spec or ref.

    Raises:
        InvalidRequestError: `layout="frame"` with several members, `strict`
            is not a bool or `progress` neither a bool nor None, the narrowing
            or, after it, the conversion is malformed, `entities` holds a match
            that did not resolve, or `entities` names a role a reading does not
            declare (`invalid_argument`), all before any request; the server refused a
            build as malformed; or Search refused the conversion with a code
            the contract maps to it, such as `rate_coverage_gap` for a rate
            the narrowed years lack.
        NetworkError: `DFO_OFFLINE=1` is set, and the cache holds no version of
            a spec, or the fetch narrows or converts it (`offline`).
        ContractError: Search answered the conversion with another number of
            parts than entries posted, a part neither definite nor refused, or a
            spec whose unit request is not the one posted (`contract_violation`).
        DfoTimeoutError: The deadline passed; the message says the build carries
            on on the server. A long build the poll at the deadline reads done
            still downloads, each request for one attempt of the client's
            `attempt_timeout`.
        DfoError: The server refused a request.
    """
    wants = _distinct(readings)
    rendering = rendering_for(layout, party_totals=party_totals)
    check_strict(strict)
    _check_frame(layout, wants)
    dcids = dcid_entities(listed_entities(entities))
    scopes = narrowings(wants, window=window, entities=dcids, facets=facets)
    named = asked(entities=dcids, facets=facets)
    unit = unit_request(
        currency=currency, price_basis=price_basis, base_year=base_year, facets=facets
    )
    stale = offline()
    if stale and any(narrowed is not None for narrowed in scopes):
        raise client_error(
            OFFLINE,
            "DFO_OFFLINE=1 is set, and a narrowed spec's version is known only to "
            "the server; fetch it without window, entities or facets",
        )
    if stale and unit is not None:
        raise client_error(
            OFFLINE,
            "DFO_OFFLINE=1 is set, and a converted spec is known only to the "
            "server; fetch it without currency, price_basis or base_year",
        )
    deadline = transport.deadline(timeout)
    converted: list[Conversion | None] = [None] * len(wants)
    if unit is not None:
        try:
            wants, conversions = await _converted(
                transport, wants, scopes, unit, deadline=deadline
            )
        except InvalidRequestError as error:
            # Search refuses an entity the narrowed identity binds.
            if (hinted := _narrowing_refusal(error, named, transport.caller)) is error:
                raise
            raise hinted from error
        converted = list(conversions)
        # Folded parts can convert to several specs, so a frame holds one
        # converted reading too.
        _check_frame(layout, wants)
        # Each converted identity holds its reading's narrowing already.
        scopes = [None] * len(wants)
    fetched: dict[str, FetchedMember] = {}
    with ProgressRenderer(enabled=progress) as renderer:
        on_progress = progress_hook(renderer)
        for want, narrowing, warned in zip(wants, scopes, converted, strict=True):
            if stale:
                manifest, cached_data = await _latest_cached(
                    cache, want.spec.spec_id, rendering
                )
                built = Built(manifest, None)
            else:
                built = await _build_latest(
                    transport,
                    build_body(want.spec, rendering, narrowing),
                    named,
                    deadline=deadline,
                    timeout=timeout,
                    on_progress=on_progress,
                )
                cached_data = None
            spec_id = built.manifest["definition"]["spec_id"]
            if (seen := fetched.get(spec_id)) is not None:
                # Two specs can narrow to one built spec, which a dataset holds once.
                fetched[spec_id] = replace(
                    seen,
                    parts=_joined(seen.parts, want.parts),
                    answer_parts=seen.answer_parts + want.answer_parts,
                )
                continue
            with finishing(transport, built, deadline, timeout=timeout) as (
                finisher,
                bound,
            ):
                try:
                    member = await finish_member(
                        finisher,
                        built.manifest,
                        built.trace_id,
                        want=want,
                        rendering=rendering,
                        strict=strict,
                        cache=cache,
                        deadline=bound,
                        cached_data=cached_data,
                        converted=warned,
                    )
                except InvalidRequestError as error:
                    # Search refuses an entity of the built identity when it is
                    # resubmitted for its sentence.
                    hinted = _narrowing_refusal(error, named, transport.caller)
                    if hinted is error:
                        raise
                    raise hinted from error
                fetched[spec_id] = member
    return await async_offload(
        build_dataset,
        list(fetched.values()),
        layout=layout,
        complete=not missing,
        missing=missing,
        stale=stale,
        cache=cache,
        caller=transport.caller,
        question=question,
    )


def _check_frame(layout: Layout, wants: Sequence[Reading], /) -> None:
    """Refuse `layout="frame"` over several readings.

    Raises:
        InvalidRequestError: `layout` is `frame` and there are several readings
            (`invalid_argument`).
    """
    if layout == "frame" and len(wants) > 1:
        raise client_error(
            INVALID_ARGUMENT,
            'layout="frame" holds one reading; fetch each spec on its own for its '
            "frame",
        )


async def _build_latest(
    transport: AsyncTransport,
    body: Wire,
    asked: Asked,
    *,
    deadline: float | None,
    timeout: float | None,
    on_progress: ProgressHook,
) -> Built:
    """Build a spec's latest version, hinting a search when a member is gone and
    a fix when the narrowing is refused."""
    try:
        return await build_version(
            transport,
            body,
            deadline=deadline,
            timeout=timeout,
            on_progress=on_progress,
        )
    except DfoError as error:
        if error.code == "member_not_resolvable":
            raise with_hint(error, _SEARCH_AGAIN) from error
        if not isinstance(error, InvalidRequestError):
            raise
        if (hinted := _narrowing_refusal(error, asked, transport.caller)) is error:
            raise
        raise hinted from error


def _narrowing_refusal(
    error: InvalidRequestError, asked: Asked, caller: str, /
) -> InvalidRequestError:
    """A build's refusal with what helps the caller fix the narrowing.

    It names the alternatives the server offers and the nearest of them to what
    the caller posted, and, for a role's entity the graph does not hold, the
    lookup that turns a name into a dcid, on `caller` (`client` or `dfo`). A
    value with no `/` reads as a name,
    since a place's dcid names its namespace, as `country/DEU` does. Without
    either the error stays as it is.
    """
    hints = []
    offered = [
        (item["ref"], item["label"])
        for item in _alternatives(error)
        if isinstance(item, Mapping)
        and isinstance(item.get("ref"), str)
        and item["ref"]
        and isinstance(item.get("label"), str)
    ]
    if offered:
        refs = [ref for ref, _ in offered]
        near = next(
            (
                found
                for word in (*asked.dcids, *asked.refs)
                if (found := nearest(word, refs)) is not None
            ),
            None,
        )
        if near is not None:
            hints.append(f"Did you mean {cited(near)}?")
        listed = ", ".join(f"{ref} ({label})" for ref, label in offered)
        hints.append(f"The server offers {listed}.")
    if error.code == _INVALID_ROLE_REF:
        name = next((dcid for dcid in asked.dcids if "/" not in dcid), None)
        if name is not None:
            hints.append(
                f"Entities take dcids, or what {caller}.lookup.resolve({cited(name)}) "
                "returns."
            )
    return with_hint(error, *hints) if hints else error


def _alternatives(error: InvalidRequestError, /) -> list[object]:
    """The alternatives a refusal offers, its own then its issues'."""
    found: list[object] = list(error.alternatives)
    for issue in error.issues:
        if isinstance(listed := issue.get("alternatives"), list):
            found.extend(listed)
    return found


async def _latest_cached(
    cache: Cache | None, spec_id: str, rendering: Rendering
) -> tuple[Wire, bytes]:
    """The newest plain cached manifest and its verified artifact bytes.

    Raises:
        NetworkError: The cache holds no version of it (`offline`).
    """
    if cache is not None:
        candidates = await async_offload(cache.manifest_candidates, spec_id, rendering)
        for manifest in candidates:
            cached = await _plain_cached_manifest(cache, manifest, rendering)
            if cached is not None:
                return cached
    raise client_error(
        OFFLINE,
        f"DFO_OFFLINE=1 is set, and the cache holds no version of {spec_id}",
    )


async def _plain_cached_manifest(
    cache: Cache, manifest: Wire, rendering: Rendering, /
) -> tuple[Wire, bytes] | None:
    """A plain artifact from a cached manifest, with verified bytes.

    A `DatasetRef` records only the coarse selector, while an artifact can also
    record a column projection or pivot. Such an artifact remains available to
    its exact-digest ref, but cannot stand in for a plain spec fetch. The cache
    keys a manifest without the party-totals flag, so the artifact's flag must be
    the fetch's: a plain version's file keeps the totals a cut leaves out.
    """
    for artifact in manifest["artifacts"]:
        artifact_rendering = artifact["rendering"]
        if (
            not rendering.matches(artifact_rendering)
            or not _is_plain_rendering(artifact_rendering)
            or party_totals_cut(artifact_rendering)
            is not rendering.without_party_totals
        ):
            continue
        data = await async_offload(cache.get_bytes, artifact["artifact_digest"])
        if data is None:
            continue
        cached = dict(manifest)
        cached["artifacts"] = [artifact]
        return cached, data
    return None


def _is_plain_rendering(rendering: Mapping[str, Any], /) -> bool:
    """Whether an artifact's rendering holds only what `Rendering.matches` compares.

    Besides those members it may carry `metadata` set to `incomplete`. Any other
    member, such as `columns`, `pivot` or `groupby`, reshapes the rows, and a
    cut spelling that `party_totals_cut` cannot read names no plain rendering.
    """
    return party_totals_cut(rendering) is not None and all(
        key in RENDERING_SELECTORS or (key == "metadata" and value == "incomplete")
        for key, value in rendering.items()
    )


def _distinct(readings: Sequence[Reading]) -> list[Reading]:
    """One reading per `spec_id`, in first-seen order, with the parts merged."""
    merged: dict[str, Reading] = {}
    for reading in readings:
        if (seen := merged.get(reading.spec.spec_id)) is None:
            merged[reading.spec.spec_id] = reading
            continue
        merged[reading.spec.spec_id] = Reading(
            _joined(seen.parts, reading.parts),
            seen.spec,
            seen.sentence or reading.sentence,
            seen.answer_parts + reading.answer_parts,
        )
    return list(merged.values())


def _joined(first: tuple[str, ...], second: tuple[str, ...]) -> tuple[str, ...]:
    """`first`, then the parts of `second` it does not hold."""
    return first + tuple(part for part in second if part not in first)


async def build_version(
    transport: AsyncTransport,
    body: Wire,
    *,
    deadline: float | None,
    timeout: float | None,
    on_progress: ProgressHook,
) -> Built:
    """Post a build and wait for it, through a long build if needed, for
    `finishing` to download it under.

    `timeout` is the caller's, in seconds, which set `deadline`. In the sync
    client a `KeyboardInterrupt` while the build runs carries `INTERRUPT_NOTE`:
    the build keeps running on the server, and the same fetch joins it.

    Raises:
        DfoTimeoutError: The deadline passed before the build was done
            (`deadline_exceeded`); the message says it keeps running.
    """
    with async_interrupt_note(), still_running(transport, deadline, timeout):
        reply = await post_build(transport, body, deadline=deadline)
        if reply.manifest is not None:
            return Built(reply.manifest, reply.trace_id)
        poller = Poller(transport, reply, body=body, on_progress=on_progress)
        return await poller.wait(deadline)


async def finish_member(
    transport: AsyncTransport,
    manifest: Wire,
    trace_id: str | None,
    *,
    want: Reading | None,
    rendering: Rendering,
    strict: bool,
    cache: Cache | None,
    deadline: float | None,
    cached_data: bytes | None = None,
    converted: Conversion | None = None,
) -> FetchedMember:
    """Download a built version's artifact and give it Search's sentence.

    `want` is the reading posted, or None for a build resumed by its id, and
    `trace_id` the trace id of the response that carried the manifest, or None
    for a cached one. `cached_data` is the artifact's bytes when the manifest
    came from the cache, which already lists it, and `cache` gives its fetch
    time. The manifest's warnings and its artifact's `url` are checked before any
    request.

    `converted` is what the conversion that gave `want` said, or None when the
    fetch converts nothing. Its warnings are issued, or the first raised under
    `strict`, after the manifest's, once per code, leaving out any code the manifest
    issued. A build that resubmits its identity for a sentence, as a narrowing
    that changes the `spec_id` does, issues the warnings Search gives that
    resubmit in their place, a `no_data` part's included. That resubmit echoes
    the first converted part's operations, assumptions and `separate` flag, as
    the conversion posted them.
    """
    definition = manifest["definition"]
    spec_id = definition["spec_id"]
    content_version = manifest["content_version"]
    note_warnings(manifest, strict=strict, trace_id=trace_id)
    with describing(trace_id):
        artifact = pick_artifact(manifest, rendering)
        if artifact is None:
            raise client_error(
                CONTRACT_VIOLATION,
                f"The manifest of {spec_id} at {content_version} lists no "
                f"{rendering.to_object()} artifact",
            )
        route = transport.origin_url(artifact["url"])
    parts = () if want is None else want.parts
    sentence = None if want is None else want.sentence or want.spec.sentence
    if want is None or spec_id != want.spec.spec_id or sentence is None:
        sentence, notices, search_trace = await _built_reading(
            transport,
            manifest,
            parts,
            None if want is None else want.spec,
            deadline=deadline,
            echoed=(
                want.answer_parts[0]
                if converted is not None and want is not None and want.answer_parts
                else None
            ),
        )
        if converted is not None:
            converted = replace(
                converted,
                warnings=_search_warnings(notices, converted.label, search_trace),
            )
    if converted is not None:
        _note_search_warnings(converted.warnings, manifest, strict=strict)
    if cached_data is None:
        data, fetched_at, from_cache = await _cached_download(
            transport,
            cache,
            manifest,
            rendering,
            artifact,
            route=route,
            deadline=deadline,
        )
    else:
        data, from_cache = cached_data, True
        fetched_at = (
            None
            if cache is None
            else await async_offload(cache.fetched_at, artifact["artifact_digest"])
        )
    return FetchedMember(
        parts=parts,
        spec=Spec(spec_id, definition, sentence),
        sentence=sentence,
        content_version=content_version,
        manifest=manifest,
        digest=artifact["artifact_digest"],
        data=data,
        answer_parts=() if want is None else want.answer_parts,
        rendering=rendering,
        fetched_at=fetched_at,
        from_cache=from_cache,
    )


async def _cached_download(
    transport: AsyncTransport,
    cache: Cache | None,
    manifest: Wire,
    rendering: Rendering,
    artifact: Wire,
    *,
    route: str,
    deadline: float | None,
) -> tuple[bytes, datetime | None, bool]:
    """An artifact's bytes from the cache, else downloaded from `route` and
    stored, with when they left the server and whether the cache held them."""
    digest = artifact["artifact_digest"]
    async with holding(transport, cache, digest, deadline=deadline):
        data = None if cache is None else await async_offload(cache.get_bytes, digest)
        if cache is not None and data is not None:
            await async_offload(store, cache, manifest, rendering, digest)
            return data, await async_offload(cache.fetched_at, digest), True
        data = await download(
            transport, route, digest, size=artifact.get("bytes"), deadline=deadline
        )
        fetched_at = fetch_time()
        await async_offload(
            store, cache, manifest, rendering, digest, data, fetched_at=fetched_at
        )
        return data, fetched_at, False


def holding(
    transport: AsyncTransport,
    cache: Cache | None,
    digest: str,
    *,
    deadline: float | None,
) -> Hold | nullcontext[None]:
    """`Cache.downloading` for `digest`, waiting until `deadline`. Without a cache
    it holds nothing.

    Concurrent fetches of one artifact wait while the first reads, downloads
    and stores it, then read the stored file, so it downloads once.
    """
    if cache is None:
        return nullcontext()
    wait = None if deadline is None else deadline - transport.now()
    return cache.downloading(digest, timeout=wait)


def store(
    cache: Cache | None,
    manifest: Wire,
    rendering: Rendering,
    digest: str,
    data: bytes | None = None,
    *,
    fetched_at: datetime | None = None,
) -> None:
    """Store `data` under `digest`, and merge the artifact into the cached manifest.

    `fetched_at` is when `data` left the server, which the cache records.

    `Cache.merging` holds the manifest while it is read, merged and written, so
    fetches in one process keep each other's artifacts. A writer in another
    process can still drop an entry, which the contract's cache-layout rule
    allows, and that artifact's next fetch downloads it again.
    """
    if cache is None:
        return
    if data is not None:
        cache.put_bytes(digest, data, fetched_at=fetched_at)
    spec_id = manifest["definition"]["spec_id"]
    content_version = manifest["content_version"]
    cached = dict(manifest)
    downloaded = [
        artifact
        for artifact in manifest["artifacts"]
        if artifact["artifact_digest"] == digest
    ]
    with cache.merging(spec_id, content_version, rendering):
        stored = cache.get_manifest(spec_id, content_version, rendering)
        prior = [] if stored is None else stored["artifacts"]
        cached["artifacts"] = _merge_artifacts(prior, downloaded)
        cache.put_manifest(spec_id, content_version, rendering, cached)


def _merge_artifacts(
    prior: Sequence[Wire], downloaded: Sequence[Wire], /
) -> list[Wire]:
    """Same-version artifact records, distinct by digest and rendering, with the
    `downloaded` ones first in the order the server listed them.

    Readers take the first entry that matches, so an offline read finds an
    artifact under the layout the server last listed it with, ahead of the
    entry an older listing left. Two renderings are one when they agree on
    every member other than the cut's spellings and `party_totals_cut` reads
    the same cut from both, so an artifact re-served in the other spelling is
    one entry, in the spelling last served. `prior` is a stored manifest's
    list, whose entries the cache checked carry both members.
    """
    artifacts: list[Wire] = []
    keys: set[tuple[object, ...]] = set()
    for artifact in (*downloaded, *prior):
        key = (artifact["artifact_digest"], *_rendering_key(artifact["rendering"]))
        if key not in keys:
            keys.add(key)
            artifacts.append(artifact)
    return artifacts


def _rendering_key(rendering: Mapping[str, Any], /) -> tuple[object, ...]:
    """A rendering object's members other than the cut's spellings, then its cut."""
    members = {
        key: value for key, value in rendering.items() if key not in CUT_SPELLINGS
    }
    return (json.dumps(members, sort_keys=True), party_totals_cut(rendering))


def note_warnings(manifest: Wire, *, strict: bool, trace_id: str | None) -> None:
    """Issue a manifest's warn-level warnings, or raise the first under strict.

    Each warning carries `trace_id`, the trace id of the response that carried
    the manifest, or None for a cached one.
    """
    for notice in parse_notices(manifest.get("warnings")):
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


async def download(
    transport: AsyncTransport,
    target: str,
    digest: str | None,
    *,
    params: Mapping[str, Any] | None = None,
    size: object = None,
    redirects: bool = True,
    deadline: float | None,
) -> bytes:
    """Fetch a file through the route that redirects to it, checked on `digest`,
    or taken as served when `digest` is None.

    With `redirects` False, the route serves the file itself, so only a 200
    is read and a 302 is an unexpected response.

    The route answers 200, whose body is the file, read until `deadline` while a
    byte arrives at least every `DOWNLOAD_STALL_S`, or a 302, whose `Location`
    resolves against the route's URL and is fetched once, with a bare request on
    the storage host. A signed fetch that fails retryably, or bytes that do not
    hash to `digest`, ask the route once more for a fresh URL. Reading stops
    once the file passes `size`, the manifest's `bytes` for the artifact, or
    `DOWNLOAD_MAX_BYTES`, whichever is smaller. A `size` that is not a byte
    count leaves `DOWNLOAD_MAX_BYTES`.
    A redirect or a refusal is read under `JSON_BODY_MAX_BYTES` whatever the size.

    Raises:
        ServerError: The bytes did not hash to `digest` on either attempt
            (`digest_mismatch`), the signed fetch failed on both
            (`download_failed`), or the file passed its size
            (`response_too_large`).
        ContractError: The route answered another 2xx or 3xx, or a 302 with
            `redirects` False (`unexpected_response`), a 302 with no Location, or a Location on
            neither the API's origin nor the storage host
            (`contract_violation`).
    """
    limit = DOWNLOAD_MAX_BYTES
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        limit = min(size, DOWNLOAD_MAX_BYTES)
    failure: DfoError | None = None
    for _ in range(2):
        response = await transport.request(
            "GET", target, params=params, deadline=deadline, max_bytes=limit, file=True
        )
        if response.status_code == 200:
            data = response.content
        elif redirects and response.status_code == 302:
            location = response.headers.get("location")
            if not location:
                raise client_error(
                    CONTRACT_VIOLATION,
                    f"GET {target} answered HTTP {response.status_code} "
                    "with no Location",
                    status=response.status_code,
                    trace_id=trace_id_of(response),
                )
            try:
                with describing(trace_id_of(response)):
                    data = await transport.download(
                        urljoin(str(response.url), location),
                        deadline=deadline,
                        max_bytes=limit,
                    )
            except DfoError as error:
                if not error.retryable:
                    raise
                failure = error
                continue
        else:
            raise client_error(
                UNEXPECTED_RESPONSE,
                f"GET {target} answered HTTP {response.status_code}; "
                f"a file route answers 200{' or a 302' if redirects else ''}",
                status=response.status_code,
                trace_id=trace_id_of(response),
            )
        if digest is None:
            return data
        if (found := await async_offload(sha256_digest, data)) == digest:
            return data
        failure = client_error(
            DIGEST_MISMATCH, f"The file at {target} hashes to {found}, not {digest}"
        )
    assert failure is not None
    raise failure


async def built_sentence(
    transport: AsyncTransport,
    manifest: Wire,
    parts: tuple[str, ...],
    held: Spec | None,
    *,
    deadline: float | None,
) -> str:
    """Search's sentence for a built identity, from resubmitting it.

    `held` is the spec the client built from, None for a resumed build. Search
    answers one definite part of the same `spec_id`, or one `no_data` part when
    the build holds no data; the manifest's warnings say why.

    Raises:
        ContractError: Search did not answer the identity with one definite part
            of the same `spec_id` and a sentence, or with one `no_data` part
            with a sentence for a manifest that counts no rows.
    """
    sentence, _, _ = await _built_reading(
        transport, manifest, parts, held, deadline=deadline
    )
    return sentence


async def _built_reading(
    transport: AsyncTransport,
    manifest: Wire,
    parts: tuple[str, ...],
    held: Spec | None,
    *,
    deadline: float | None,
    echoed: Part | None = None,
) -> tuple[str, tuple[Notice, ...], str | None]:
    """`built_sentence`'s sentence, with the warnings Search gives the part
    that carries it and the trace id of Search's response. `echoed` is the
    converted answer part whose operations, assumptions and `separate` flag the
    resubmit echoes, as the conversion did."""
    definition = manifest["definition"]
    spec_id = definition["spec_id"]
    response = await transport.request(
        "POST",
        "/search/resolve",
        json=resubmit_body(
            definition, parts[0] if parts else UNNAMED_PART, held, echoed
        ),
        deadline=deadline,
    )
    answer = response_json(response)
    trace_id = trace_id_of(response, answer)
    sentence = None
    warned: tuple[Notice, ...] = ()
    with describing(trace_id):
        if isinstance(answer, Mapping) and answer.get("kind") == RESOLUTION_KIND:
            resolved = parse_parts(answer)
            match resolved:
                case [DefinitePart(spec=found) as part] if found.spec_id == spec_id:
                    sentence = found.sentence
                    warned = part.warnings
                case [NoDataPart(sentence=found) as part] if not counted_rows(manifest):
                    sentence = found
                    warned = part.warnings
        if not sentence:
            raise client_error(
                CONTRACT_VIOLATION,
                f"Search did not resolve the built identity {spec_id} to itself "
                "with a sentence",
            )
    return sentence, warned, trace_id


async def _converted(
    transport: AsyncTransport,
    readings: Sequence[Reading],
    scopes: Sequence[Mapping[str, Any] | None],
    request: UnitRequest,
    *,
    deadline: float | None,
) -> tuple[list[Reading], list[Conversion]]:
    """The readings converted to `request` by one Search request, with what
    Search said of each, in first-seen order.

    The request posts one entry per part `converted_parts` gives, each
    reading's identity narrowed by its build scope in `scopes`, so each answer
    part keeps its own operations, assumptions and `separate` flag. The reply's
    parts are grouped by their converted spec, as an answer groups its parts: a
    converted reading answers the original parts whose replies name its spec,
    and takes the spec, its sentence and entity groups, and those reply parts,
    whose departures, operations and assumptions the dataset reports. The reply
    echoes the request when its currency, prices and base year are the posted
    ones, an absent base year reading as null.

    Raises:
        DfoError: Search refused the request, or a part, which raises the class
            the contract maps its code to, with that code.
        ContractError: Search answered with another number of parts than
            entries, a part that is neither definite, `no_data` nor
            `unsupported`, or a spec whose unit request is not `request`
            (`contract_violation`).
    """
    posted = converted_parts(readings, scopes)
    # Search answers within its own time limit, so the conversion waits for it
    # as a search does: each attempt runs to the fetch's deadline, else to
    # `SEARCH_TIMEOUT` from now.
    response = await transport.request(
        "POST",
        "/search/resolve",
        json=conversion_body(posted, request),
        timeout=math.inf,
        deadline=transport.deadline(SEARCH_TIMEOUT) if deadline is None else deadline,
    )
    body = response_json(response)
    trace_id = trace_id_of(response, body)
    if (problem := transport.success_problem(response, body)) is not None:
        raise problem
    grouped: dict[str, tuple[Reading, list[Notice]]] = {}
    with describing(trace_id):
        if not isinstance(body, Mapping) or body.get("kind") != RESOLUTION_KIND:
            raise client_error(
                CONTRACT_VIOLATION,
                "Search did not answer the conversion with a resolution",
            )
        parts = parse_parts(body)
        if len(parts) != len(posted):
            raise client_error(
                CONTRACT_VIOLATION,
                f"Search answered {len(posted)} parts to convert with "
                f"{len(parts)} parts",
            )
        for each, part in zip(posted, parts, strict=True):
            reading, held = each.reading, each.part
            named = (
                reading
                if held is None
                else Reading(_texts(held), reading.spec, reading.sentence, (held,))
            )
            if isinstance(part, NoDataPart | UnsupportedPart):
                raise _conversion_refusal(named, part, request, trace_id)
            if not isinstance(part, DefinitePart):
                raise client_error(
                    CONTRACT_VIOLATION,
                    f"Search answered the conversion of {_named(named)} with a "
                    f"{part.status} part",
                )
            spec = part.spec
            if not _echoes(_unit_request_of(spec), request):
                raise client_error(
                    CONTRACT_VIOLATION,
                    f"Search converted {_named(named)} to a spec whose unit "
                    f"request is not {request.to_wire()}",
                )
            if (seen := grouped.get(spec.spec_id)) is None:
                grouped[spec.spec_id] = (
                    Reading(named.parts, spec, spec.sentence, (part,)),
                    list(part.warnings),
                )
                continue
            first, notices = seen
            grouped[spec.spec_id] = (
                replace(
                    first,
                    parts=_joined(first.parts, named.parts),
                    answer_parts=(*first.answer_parts, part),
                ),
                [*notices, *part.warnings],
            )
    converted: list[Reading] = []
    said: list[Conversion] = []
    for reading, notices in grouped.values():
        label = f"Converting {_named(reading)} to {_request_text(request)}"
        converted.append(reading)
        said.append(Conversion(label, _search_warnings(notices, label, trace_id)))
    return converted, said


def _texts(part: Part) -> tuple[str, ...]:
    """A part's variable text as a reading's parts name it: none when it has
    none."""
    return (part.variable_text,) if part.variable_text else ()


def _named(reading: Reading) -> str:
    """A reading as a message names it: its first part, else its spec id."""
    return cited(reading.parts[0]) if reading.parts else reading.spec.spec_id


def _echoes(found: object, request: UnitRequest) -> bool:
    """Whether a converted spec's unit request is `request`: the same currency,
    prices and base year, an absent base year reading as null."""
    return (
        isinstance(found, Mapping)
        and found.get("currency") == request.currency
        and found.get("prices") == request.price_basis
        and found.get("base_year") == request.base_year
    )


def _unit_request_of(spec: Spec) -> object:
    """The unit request a spec's identity holds, or None when it holds none."""
    identity = spec.definition.get("identity")
    facets = identity.get("facets") if isinstance(identity, Mapping) else None
    unit = facets.get("unit") if isinstance(facets, Mapping) else None
    return unit.get("request") if isinstance(unit, Mapping) else None


def _conversion_refusal(
    reading: Reading,
    part: NoDataPart | UnsupportedPart,
    request: UnitRequest,
    trace_id: str | None,
) -> DfoError:
    """The error for a part Search answered a conversion with in place of a spec.

    Its code is the part's `no_data.reason` or `unsupported.code`, and its class
    the one `actions.json` maps that code to; a code it does not list is a
    reason the server added, which raises the base `DfoError` with that code.
    `status` is the reply's 200. `problem` is `{code, detail, cause}`, the
    shape of a refused request's problem document, so `problem["cause"]` names
    what is missing; `cause` is absent when the part has none.

    The message and `detail` are one text naming the reading, the request, the
    part's sentence (at most `MESSAGE_TEXT_MAX` characters of it) and the
    cause's entities, worded as the TypeScript client words them.
    """
    refusal = part.raw.get("no_data" if isinstance(part, NoDataPart) else "unsupported")
    refusal = refusal if isinstance(refusal, Mapping) else {}
    said = next(
        (
            text
            for text in (
                part.sentence,
                refusal.get("message"),
                refusal.get("detail"),
                part.reason,
            )
            if isinstance(text, str) and text
        ),
        part.reason,
    )
    cause = refusal.get("cause")
    lead = f"Search cannot convert {_named(reading)} to {_request_text(request)}: "
    pieces: list[str] = []
    if isinstance(cause, Mapping):
        listed = cause.get("entities")
        entities = [
            item
            for item in (listed if isinstance(listed, list) else ())
            if isinstance(item, str)
        ]
        if entities:
            more = ", and more" if cause.get("truncated") is True else ""
            pieces.append(f"Missing: {', '.join(entities)}{more}.")
    detail = " ".join([lead + capped(said.strip()), *pieces])
    problem: dict[str, Any] = {"code": part.reason, "detail": detail}
    if "cause" in refusal:
        problem["cause"] = cause
    cls = error_class(part.reason, None) if part.reason in ACTIONS else DfoError
    return cls(
        detail,
        code=part.reason,
        status=200,
        detail=detail,
        trace_id=trace_id,
        problem=problem,
    )


def _request_text(request: UnitRequest) -> str:
    """A unit request in words, as `EUR at constant 2022 prices`."""
    if request.price_basis == "constant":
        return f"{request.currency} at constant {request.base_year} prices"
    return f"{request.currency} at current prices"


# The severities of a Search warning a conversion issues.
_ISSUED_SEVERITIES = frozenset({"warn", "degraded"})


def _search_warnings(
    notices: Sequence[Notice], label: str, trace_id: str | None
) -> tuple[SearchWarning, ...]:
    """A part's `warn` and `degraded` warnings as `SearchWarning`s, once per
    code, each message led by `label`."""
    seen: set[str] = set()
    warned = []
    for notice in notices:
        if notice.severity not in _ISSUED_SEVERITIES or notice.code in seen:
            continue
        seen.add(notice.code)
        warned.append(
            SearchWarning(
                f"{label}: {notice.message}", code=notice.code, trace_id=trace_id
            )
        )
    return tuple(warned)


def _note_search_warnings(
    warned: Sequence[SearchWarning], manifest: Wire, *, strict: bool
) -> None:
    """Issue each warning, or raise the first under strict, leaving out a code
    `note_warnings` issued from the manifest, one above `info`."""
    issued = {
        notice.code
        for notice in parse_notices(manifest.get("warnings"))
        if notice.severity != "info"
    }
    for warning in warned:
        if warning.code in issued:
            continue
        if strict:
            raise warning
        warn(warning)
