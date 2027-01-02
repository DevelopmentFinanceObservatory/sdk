"""Editing a dataset through `POST /v2/datasets`, which stores the edited definition and
answers its dataset id.

A definition binds a role or leaves it open. Aid to Kenya whose definition says nothing
of the provider has the group totals, such as DAC countries, beside their members,
whatever `party_totals` states. So a dropped `provider` or `recipient` is opened, and
`party_totals=False` opens each party the dataset takes and says nothing of.
`open_roles` is replaced whole, so both first read the dataset's definition.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from dfo._core.codes import CONTRACT_VIOLATION, INVALID_ARGUMENT
from dfo._core.errors import (
    DfoError,
    InvalidRequestError,
    client_error,
    with_hint,
)
from dfo._core.refusals import trace_id_of
from dfo._core.types import SPEC_ID, PriceBasis, Window
from dfo._datasets.build import (
    V2_ROLES,
    Entities,
    listed_entities,
    scope,
    unit_request,
)
from dfo._datasets.v2 import (
    _check_ids,
    _object,
    _object_at,
    _send,
    _unexpected,
    dataset_object,
)
from dfo._http.transport import AsyncTransport

DATASETS_PATH = "/datasets"
_PARTIES = frozenset(V2_ROLES.values())
_V2_FACETS = {"measurementMethod": "measurement_method"}


@dataclass(frozen=True, slots=True)
class Change:
    """What an edit changes, in the names `/v2` takes.

    `members` is the edit's `set`, without `open_roles`.
    """

    members: Mapping[str, Any] = field(default_factory=dict)
    dropped: tuple[str, ...] = ()


def change_of(
    *,
    window: Window | None = None,
    entities: Entities | None = None,
    facets: Mapping[str, str | None] | None = None,
    currency: str | None = None,
    price_basis: PriceBasis | None = None,
    base_year: int | None = None,
    party_totals: bool | None = None,
) -> Change | None:
    """The change a fetch's narrowing and conversion ask for, or None when they ask for
    none, as an empty `entities` or `facets` does."""
    unit = unit_request(
        currency=currency, price_basis=price_basis, base_year=base_year, facets=facets
    )
    given = listed_entities(entities)
    bound: Any = given
    dropped: list[str] = []
    if isinstance(given, Mapping):
        bound = {role: dcids for role, dcids in given.items() if dcids is not None}
        dropped = [
            V2_ROLES.get(role, role) for role, dcids in given.items() if dcids is None
        ]
    narrowed = scope(window=window, entities=bound, facets=facets) or {}
    members: dict[str, Any] = {}
    if (years := narrowed.get("window")) is not None:
        members["window"] = {
            {"start_year": "from", "end_year": "to"}.get(key, key): value
            for key, value in years.items()
        }
    roles = narrowed.get("entities") or {}
    if roles:
        members["roles"] = {
            V2_ROLES.get(role, role): dcids for role, dcids in roles.items()
        }
    if len({*members.get("roles", {}), *dropped}) < len(roles) + len(dropped):
        raise client_error(
            INVALID_ARGUMENT,
            "entities names one role by two keys: origin is provider, and "
            "destination is recipient",
        )
    if axes := narrowed.get("facets"):
        members["facets"] = {
            _V2_FACETS.get(axis, axis): binding["ref"] for axis, binding in axes.items()
        }
    if unit is not None:
        members["unit"] = unit.to_wire()
    if party_totals is not None:
        if not isinstance(party_totals, bool):
            raise client_error(
                INVALID_ARGUMENT,
                f"party_totals is True or False, not {party_totals!r}",
            )
        members["party_totals"] = "kept" if party_totals else "left_out"
    return Change(members, tuple(dropped)) if members or dropped else None


async def edited_datasets(
    transport: AsyncTransport,
    datasets: Sequence[str],
    change: Change,
    /,
    *,
    deadline: float | None,
) -> list[str]:
    for dataset in datasets:
        _check_ids(dataset, None)
    edited: list[str] = []
    for dataset in datasets:
        try:
            body = await _edit(transport, dataset, change, deadline)
            stored = await stored_edit(transport, body, deadline=deadline)
        except DfoError as error:
            raise with_hint(error, f"The edit was of {dataset}.") from error
        edited.append(stored)
    return edited


async def _edit(
    transport: AsyncTransport, dataset: str, change: Change, deadline: float | None
) -> dict[str, Any]:
    members = dict(change.members)
    bound = _PARTIES.intersection(members.get("roles", {}))
    clear = [f"roles.{role}" for role in change.dropped]
    parties = _PARTIES.intersection(change.dropped)
    without_totals = members.get("party_totals") == "left_out"
    opened: list[str] | None = None
    if parties or without_totals:
        body, response = await dataset_object(transport, dataset, deadline)
        definition = body.get("definition")
        if not isinstance(definition, Mapping):
            raise client_error(
                CONTRACT_VIOLATION,
                f"{response.request.url.path} answered no definition to edit",
                trace_id=trace_id_of(response),
            )
        held = definition.get("open_roles")
        held = set(held) if isinstance(held, list) else set[str]()
        # A definition of one variable takes no open role, and its options cannot be
        # read, so what the dataset states of its columns names its parties.
        one_variable = "variable" in _object_at(definition.get("shape"))
        if without_totals:
            named = {*_object_at(definition.get("roles")), *bound} - set(change.dropped)
            unstated = _PARTIES - named - held - parties
            if one_variable:
                parties |= unstated.intersection(_columns(body))
            else:
                for role in sorted(unstated):
                    if await _takes(transport, dataset, role, deadline):
                        parties |= {role}
        if not one_variable:
            opened = sorted((held - bound) | parties) if parties else None
        elif without_totals and parties:
            raise client_error(
                INVALID_ARGUMENT,
                "party_totals=False cannot leave out the group totals of "
                f"{' and '.join(sorted(parties))} here, since a dataset of one "
                "variable opens no role. Fetch it without party_totals, and drop "
                "the rows whose _party_kind column is total.",
            )
    if opened is None:
        clear += [f"open_roles.{role}" for role in sorted(bound)]
    else:
        members["open_roles"] = opened
    edit: dict[str, Any] = {"base": dataset}
    if members:
        edit["set"] = members
    if clear:
        edit["clear"] = clear
    return edit


def _columns(body: Mapping[str, Any]) -> list[Any]:
    columns = _object_at(body.get("as_input")).get("columns")
    if not isinstance(columns, list):
        return []
    return [_object_at(column).get("name") for column in columns]


async def _takes(
    transport: AsyncTransport, dataset: str, role: str, deadline: float | None
) -> bool:
    """Whether the rows of `dataset` have the party `role`. Germany's total ODA has no
    recipient, and a build of it with one open is refused."""
    try:
        await _send(
            transport,
            "GET",
            f"{DATASETS_PATH}/{dataset}/options",
            params={"axis": role, "page_size": "1"},
            deadline=deadline,
        )
    except InvalidRequestError as error:
        if error.code == "request_invalid":
            return False
        raise
    return True


async def stored_edit(
    transport: AsyncTransport, edit: Mapping[str, Any], /, *, deadline: float | None
) -> str:
    response = await _send(
        transport,
        "POST",
        DATASETS_PATH,
        json=dict(edit),
        deadline=deadline,
    )
    if response.status_code not in (200, 201):
        raise _unexpected(response)
    dataset = _object(response).get("id")
    if not isinstance(dataset, str) or not SPEC_ID.fullmatch(dataset):
        raise client_error(
            CONTRACT_VIOLATION,
            f"POST {response.request.url.path} answered no spec_ id at /id",
            trace_id=trace_id_of(response),
        )
    return dataset
