"""Fetching a target: a dataset's latest version, a ref's exact versions, or the
version a share's slot shows.

A dataset id fetches the latest version through `dfo._datasets.v2.fetch_version`.
When the call narrows or converts it, the dataset is first edited in one request
(`dfo._datasets.edits`). A ref fetches the version each member names, or with
`latest=True` each dataset's latest version, as one Dataset whose members follow
the ref's order. A ref whose members were fetched from `/api/v1`, which DFO does
not serve, is refused before any request.

A recipe is stored in one request, which answers a dataset id, and that dataset's
latest version is fetched. A refusal that points at a step or an input of the recipe
names it.

A share fetch finds the version a slot shows
(`dfo._datasets.components.shown_frame_v2`) and reads that exact version. The
Dataset's repr names the share, slot, card title and day.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Literal

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import DfoError, client_error
from dfo._core.refs import OPS_ID, DatasetRef, VersionRefMember
from dfo._core.text import capped
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import SPEC_ID, PriceBasis, Spec, Window
from dfo._datasets.analysis import Recipe, step_hint
from dfo._datasets.build import Entities, check_strict
from dfo._datasets.components import shown_frame_v2
from dfo._datasets.dataset import Dataset
from dfo._datasets.edits import change_of, edited_datasets, stored_edit
from dfo._datasets.publication import Moment, ShareTarget, share_id_in
from dfo._datasets.v2 import fetch_version, fetch_versions
from dfo._http.transport import AsyncTransport


async def fetch(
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
    layout: Literal["frame"] | None = None,
    party_totals: bool | None = None,
    latest: bool = False,
    strict: bool = False,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> Dataset:
    """Fetch a dataset's latest version, the exact versions a ref names, the latest
    versions of a ref's datasets with `latest=True`, the result of a recipe, or the
    exact version a share's slot shows, each in the frame layout.

    Args:
        transport: The transport requests go through.
        target: A `Spec` or a `spec_` or `ops_` id, a `DatasetRef` to read back, a
            `Recipe` to compute, or a `Share` or its page or embed URL.
        as_of: For a share, the moment whose frame to read: the newest the slot
            first served on or before it. None reads what the slot shows now.
        slot: For a share, the slot to read, from 1; None for a share of one.
        window: Narrow a dataset to `"all"`, `"latest"` or
            `(start_year, end_year)`.
        entities: Rebind the named roles of a dataset to dcids; None drops a role.
            The dataset's other roles keep their binding, and an empty map
            narrows nothing.
        facets: Bind a dataset's provenance, measurement method or unit.
        currency: Convert a dataset's amounts to this ISO 4217 currency.
        price_basis: `current`, the default, or `constant` prices.
        base_year: The base year of constant prices.
        layout: `frame`, the one layout a fetch returns.
        party_totals: Keep the rows of parties the code index declares totals,
            on each party role a dataset leaves open; None keeps what the
            dataset's definition says.
        latest: True reads the latest version of each of a ref's datasets in
            place of the exact versions it names.
        strict: Raise the first dataset warning instead of issuing it.
        timeout: The longest the fetch takes, in seconds, downloads included;
            None waits as long as the build takes, and `CLIENT_TIMEOUT` takes
            the transport's `timeout`, else None.

    Raises:
        InvalidRequestError: The target is none of these; an option is given that
            its target does not take, or is malformed; or a ref names versions
            of the API DFO no longer serves (`invalid_argument`). No request is
            sent.
        VersionUnavailableError: A version can no longer be fetched.
        ContractError: A reply or a file breaks the contract.
        DfoError: The server refused a request.
    """
    dataset_id = target.spec_id if isinstance(target, Spec) else target
    if isinstance(dataset_id, str) and (
        SPEC_ID.fullmatch(dataset_id) or OPS_ID.fullmatch(dataset_id)
    ):
        given = [
            name
            for name, value in (
                (f"layout={layout!r}", layout not in (None, "frame")),
                ("as_of", as_of is not None),
                ("slot", slot is not None),
                ("latest", latest is not False),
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
    if not isinstance(latest, bool):
        raise client_error(
            INVALID_ARGUMENT, f"latest is True or False, not {capped(repr(latest))}."
        )
    deadline = transport.deadline(transport.call_timeout(timeout))
    caller = transport.caller
    given = _given(
        window=window,
        entities=entities,
        facets=facets,
        layout=layout,
        party_totals=party_totals,
        currency=currency,
        price_basis=price_basis,
        base_year=base_year,
    )
    if isinstance(target, Recipe):
        given += [
            name
            for name, value in (
                ("latest", latest),
                ("as_of", as_of is not None),
                ("slot", slot is not None),
            )
            if value
        ]
        if given:
            raise client_error(
                INVALID_ARGUMENT,
                f"A fetch of a recipe takes no {', '.join(given)}. It reads the "
                f"latest version of the result. Change what goes in first, with "
                f"{caller}.edit or a filter step",
            )
        return await _computed(transport, target, strict=strict, deadline=deadline)
    if share_id_in(target) is not None:
        if latest:
            given.append("latest=True")
        if given:
            raise client_error(
                INVALID_ARGUMENT,
                "A share fetch reads the exact frame a slot shows and takes no "
                f"{', '.join(given)}; narrow the rows of the Dataset it returns, "
                "or pick another moment with as_of",
            )
        return await _fetch_shown(
            transport, target, as_of=as_of, slot=slot, strict=strict, deadline=deadline
        )
    if as_of is not None or slot is not None:
        raise client_error(
            INVALID_ARGUMENT,
            "as_of and slot pick what a share showed, so they go with a Share or "
            f"its URL, such as {caller}.fetch(share, slot=1), not with "
            f"{type(target).__name__}",
        )
    if not isinstance(target, DatasetRef):
        raise client_error(
            INVALID_ARGUMENT,
            "fetch takes a dataset id or a Spec of one, such as answer.datasets[0], "
            f"a DatasetRef, a Recipe, or a Share or its URL, not {_named(target)}",
        )
    versions = _versions(target, caller)
    if given:
        raise client_error(
            INVALID_ARGUMENT,
            "A ref of /v2 versions takes latest, strict and timeout alone, "
            f"not {', '.join(given)}",
        )
    return await fetch_versions(
        transport,
        [(each.dataset, None if latest else each.version) for each in versions],
        strict=strict,
        deadline=deadline,
    )


def _versions(ref: DatasetRef, caller: str) -> list[VersionRefMember]:
    """The version members of `ref`.

    Raises:
        InvalidRequestError: A member was fetched from `/api/v1`
            (`invalid_argument`).
    """
    versions = []
    for member in ref.members:
        if not isinstance(member, VersionRefMember):
            raise client_error(
                INVALID_ARGUMENT,
                f"The ref names {member.spec.spec_id} at {member.content_version}, "
                "fetched from /api/v1, an API DFO no longer serves. The file "
                "data.save wrote still opens with dfo.load. For the newest version, "
                f"fetch the member's id: {caller}.fetch({member.spec.spec_id!r})",
            )
        versions.append(member)
    return versions


def _named(target: object) -> str:
    """What a refused target is: its text, a string's, or its type."""
    return repr(target) if isinstance(target, str) else type(target).__name__


def _given(
    *,
    window: object,
    entities: object,
    facets: object,
    layout: object,
    party_totals: object,
    currency: object,
    price_basis: object,
    base_year: object,
) -> list[str]:
    """The options that change a dataset a call was given, by name. An empty
    `entities` or `facets` changes nothing, and `layout="frame"` is what every
    fetch returns."""
    given = [
        name
        for name, value in (
            ("window", window is not None),
            ("entities", bool(entities)),
            ("facets", bool(facets)),
            ("party_totals", party_totals is not None),
            ("currency", currency is not None),
            ("price_basis", price_basis is not None),
            ("base_year", base_year is not None),
        )
        if value
    ]
    if layout not in (None, "frame"):
        given.append(f"layout={layout!r}")
    return given


async def _computed(
    transport: AsyncTransport, recipe: Recipe, *, strict: bool, deadline: float | None
) -> Dataset:
    """The latest version of the dataset DFO stores `recipe` as."""
    check_strict(strict)
    try:
        dataset_id = await stored_edit(
            transport, {"derive": recipe.derive()}, deadline=deadline
        )
        return await fetch_version(
            transport, dataset_id, strict=strict, deadline=deadline
        )
    except DfoError as error:
        hinted = step_hint(recipe, error)
        if hinted is error:
            raise
        raise hinted from error


async def _fetch_shown(
    transport: AsyncTransport,
    target: object,
    *,
    as_of: object,
    slot: object,
    strict: bool,
    deadline: float | None,
) -> Dataset:
    """The exact version a share's slot shows, named in the Dataset's repr."""
    check_strict(strict)
    shown = await shown_frame_v2(
        transport, target, slot=slot, as_of=as_of, deadline=deadline
    )
    dataset = await fetch_version(
        transport,
        shown.spec_id,
        version=shown.content_version,
        strict=strict,
        deadline=deadline,
    )
    return replace(dataset, _shown_by=shown.line())
