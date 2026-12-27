"""Stored versions: the version DFO holds of each dataset now.

`spec_ids(targets, data_api=...)` gives the ids a check names, each once, sorted
by code point: a Spec's own; for a ref, or a Dataset by its ref, each member's;
for a recipe, each root's. `/api/v1` holds no head for a frame DFO computed, so
there a derived member names its roots' ids. On `/v2` a computed frame is a
dataset with versions of its own, and its id is asked about directly.

On `/api/v1` one `GET /datasets/heads` answers for every spec, and `read_heads`
reads it. On `/v2`, `dfo._datasets.v2.latest_versions` reads each dataset at
`GET /v2/datasets/{id}`. Both make a `StoredVersions`, whose `to_json` writes the
saved form and `StoredVersions.from_json` reads it back. Format 1 holds a check
of `/api/v1`, and format 2 a check of `/v2`.

This module is sync and shared by both clients.
"""

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, cast, override

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import ContractError, InvalidRequestError, client_error
from dfo._core.parse import require, violation
from dfo._core.refs import (
    OPS_ID,
    DatasetRef,
    DerivedRefMember,
    load_ref,
    member_version,
)
from dfo._core.refusals import describing
from dfo._core.types import (
    CONTENT_VERSION,
    SPEC_ID,
    DataApi,
    FormatError,
    Spec,
    check_keys,
    decode,
    matches,
    object_at,
)
from dfo._datasets.dataset import Dataset
from dfo._datasets.recipe import Recipe, root_nodes
from dfo._generated.wire import DatasetHead, DatasetHeads

HEADS_PATH = "/datasets/heads"
"""The route that answers each spec's stored head."""

MAX_SPECS = 64
"""The most specs one check names, as `GET /datasets/heads` takes them."""

FORMAT_VERSION = 1
"""The format of the JSON `StoredVersions.to_json` writes for a `/api/v1` check."""

V2_FORMAT_VERSION = 2
"""The format it writes for a `/v2` check, whose ids can be `ops_` ids too."""

# The saved format of a check of each API.
_FORMATS: Mapping[DataApi, int] = {"v1": FORMAT_VERSION, "v2": V2_FORMAT_VERSION}

_ROUTE = f"GET {HEADS_PATH}"

type StoredTarget = Spec | DatasetRef | Dataset | Recipe
"""What a stored-versions check reads spec ids from."""


@dataclass(frozen=True, slots=True, eq=False)
class StoredVersions:
    """The version DFO held of each dataset when the check ran.

    In a check of `/v2` it is the dataset's latest version, or None when the
    dataset has no version yet. In a check of `/api/v1` it is the version a
    `latest="stored"` read of the spec would serve from its stored head, or None
    when that read would not serve from the head: no head, a head whose import
    was replaced, a head too old to serve, a revoked version, or a spec DFO has
    not registered.

    `dfo.stored_versions(targets)` returns one. Save `to_json()` beside what
    you built from the data, check again later, and re-read the specs
    `changed_since` names. Two are equal when they read the same API and hold
    the same heads.

    Attributes:
        heads: Each id the check named, sorted, with its version (`cv_…`) or
            None. An old id that DFO moved to its `/v2` dataset keeps the id
            the check named.
        data_api: The API the check read, `v1` or `v2`. The two hold separate
            versions, so `changed_since` compares checks of one API.

    Raises:
        InvalidRequestError: `heads` is not a mapping of 1 to 64 spec ids
            (`spec_…`, or `ops_…` in a `/v2` check) to a dataset version
            (`cv_…`) or None, or `data_api` is neither `v1` nor `v2`
            (`invalid_argument`).
    """

    heads: Mapping[str, str | None]
    data_api: DataApi = "v1"

    def __post_init__(self) -> None:
        if self.data_api not in ("v1", "v2"):
            raise _refusal(
                f"StoredVersions takes data_api 'v1' or 'v2', not {self.data_api!r}"
            )
        given = self.heads
        if not isinstance(given, Mapping) or not 1 <= len(given) <= MAX_SPECS:
            raise _refusal(
                f"StoredVersions takes a mapping of 1 to {MAX_SPECS} spec ids to "
                "their versions"
            )
        for spec_id, version in given.items():
            if not _is_dataset_id(spec_id, self.data_api):
                raise _refusal(f"StoredVersions names {spec_id!r}, not a spec id")
            if version is not None and not matches(CONTENT_VERSION, version):
                raise _refusal(
                    f"StoredVersions gives {spec_id} the version {version!r}, "
                    "neither a dataset version nor None"
                )
        heads = MappingProxyType(dict(sorted(given.items())))
        object.__setattr__(self, "heads", heads)

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, StoredVersions):
            return NotImplemented
        return self.data_api == other.data_api and dict(self.heads) == dict(other.heads)

    @override
    def __hash__(self) -> int:
        return hash((self.data_api, tuple(self.heads.items())))

    @override
    def __repr__(self) -> str:
        count = len(self.heads)
        stored = sum(version is not None for version in self.heads.values())
        noun = "spec" if count == 1 else "specs"
        return f"StoredVersions({count} {noun}, {stored} with a stored version)"

    def changed_since(self, built: "StoredVersions", /) -> list[str]:
        """The spec ids, sorted, whose stored version differs from the one
        `built` records: another version, a version where `built` holds None
        or the reverse, or a spec `built` does not list. A spec None in both
        has not changed.

        Args:
            built: An earlier check, as `StoredVersions.from_json` reads it
                back from what the build saved.

        Raises:
            InvalidRequestError: `built` is not a `StoredVersions`, or one of
                the two checks read `/api/v1` and the other `/v2`, whose
                versions do not compare (`invalid_argument`).
        """
        if not isinstance(built, StoredVersions):
            hint = (
                "; read saved JSON with StoredVersions.from_json first"
                if isinstance(built, str | bytes | Mapping)
                else ""
            )
            raise client_error(
                INVALID_ARGUMENT,
                f"changed_since takes a StoredVersions, not {type(built).__name__}"
                f"{hint}",
            )
        if built.data_api != self.data_api:
            raise _refusal(
                f"This check read the {self.data_api} API and the earlier one the "
                f"{built.data_api} API, whose versions do not compare; read the data "
                "again and save a new check with it"
            )
        before = built.heads
        return [
            spec_id
            for spec_id, version in self.heads.items()
            if spec_id not in before or before[spec_id] != version
        ]

    def to_json(self) -> str:
        """The check as JSON text, `{format_version, heads}`, each head
        `{spec_id, content_version}` sorted by spec id, with no whitespace.
        `format_version` is 1 for a check of `/api/v1` and 2 for one of `/v2`.
        The text is the bytes `JSON.stringify` writes for the same check in
        TypeScript, and `StoredVersions.from_json` reads it in any DFO client."""
        return json.dumps(
            {
                "format_version": _FORMATS[self.data_api],
                "heads": [
                    {"spec_id": spec_id, "content_version": version}
                    for spec_id, version in self.heads.items()
                ],
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, value: str | bytes | Mapping[str, Any], /) -> "StoredVersions":
        """Read a check any DFO client saved, from its JSON text, as str or
        bytes, or from a mapping such as the object `json.loads` gives for it. The TypeScript
        client's `StoredVersions.fromJSON` takes the text or the parsed value
        too.

        Raises:
            FormatError: The value is neither JSON text nor a JSON object,
                comes from a later format version, holds a key the format does
                not name, lists no head or more than 64, names a spec twice,
                or holds a version that is not `cv_…` or an id that is not
                `spec_…`, or `ops_…` in format 2 (`format_invalid`), with the
                pointer of the fault.
        """
        if isinstance(value, str | bytes):
            record = decode(value)
        else:
            record = object_at(dict(value) if isinstance(value, Mapping) else value, "")
        check_keys(record, "", required=("format_version", "heads"))
        version = record["format_version"]
        data_api = next(
            (api for api, number in _FORMATS.items() if number == version), None
        )
        if data_api is None or isinstance(version, bool):
            raise FormatError(
                "format_invalid",
                "/format_version",
                f"not {FORMAT_VERSION} or {V2_FORMAT_VERSION}; a later client reads it",
            )
        entries = record["heads"]
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_SPECS:
            raise FormatError(
                "format_invalid", "/heads", f"not a list of 1 to {MAX_SPECS} heads"
            )
        heads: dict[str, str | None] = {}
        for index, entry in enumerate(entries):
            pointer = f"/heads/{index}"
            head = object_at(
                dict(entry) if isinstance(entry, Mapping) else entry, pointer
            )
            check_keys(head, pointer, required=("spec_id", "content_version"))
            spec_id, content_version = head["spec_id"], head["content_version"]
            if not _is_dataset_id(spec_id, data_api):
                raise FormatError(
                    "format_invalid", f"{pointer}/spec_id", "not a spec id"
                )
            if spec_id in heads:
                raise FormatError(
                    "format_invalid", f"{pointer}/spec_id", f"{spec_id} is listed twice"
                )
            if content_version is not None and not matches(
                CONTENT_VERSION, content_version
            ):
                raise FormatError(
                    "format_invalid",
                    f"{pointer}/content_version",
                    "neither a dataset version nor null",
                )
            heads[spec_id] = content_version
        return cls(heads, data_api)


def _is_dataset_id(value: object, data_api: DataApi) -> bool:
    """Whether a check of `data_api` can name `value`: a spec id, or on `/v2` a
    computed frame's id too."""
    return matches(SPEC_ID, value) or (data_api == "v2" and matches(OPS_ID, value))


def spec_ids(targets: object, *, data_api: DataApi = "v1") -> list[str]:
    """The ids a check of `targets` on `data_api` names, each once, sorted by code
    point.

    Raises:
        InvalidRequestError: `targets` is not a list of Specs, DatasetRefs,
            Datasets and Recipes, names no spec or more than `MAX_SPECS`, or a
            recipe root reads, on `/api/v1`, a frame DFO computed, which holds no
            stored head there (`invalid_argument`); a Dataset names no version, as
            a website bundle opened from a folder does not (`ref_unavailable`).
    """
    if isinstance(targets, Spec | DatasetRef | Dataset | Recipe):
        raise _refusal(
            f"stored_versions takes a list of targets, as [{type(targets).__name__}]"
        )
    if isinstance(targets, str | bytes | Mapping) or not isinstance(targets, Sequence):
        raise _refusal(
            "stored_versions takes a list of Specs, DatasetRefs, Datasets and "
            "Recipes, not "
            f"{type(targets).__name__}"
        )
    found = {spec_id for target in targets for spec_id in _read_ids(target, data_api)}
    if not found:
        raise _refusal("stored_versions names no spec; pass the specs, refs or recipes")
    if len(found) > MAX_SPECS:
        raise _refusal(
            f"stored_versions names {len(found)} specs, past the {MAX_SPECS} one check "
            "takes; split the targets over several checks"
        )
    return sorted(found)


def _read_ids(target: object, data_api: DataApi) -> Iterator[str]:
    """The ids one target reads on `data_api`."""
    if isinstance(target, Spec):
        yield _stored_id(target.spec_id, f"The Spec {target!r}", data_api)
    elif isinstance(target, DatasetRef):
        yield from _ref_ids(target, data_api)
    elif isinstance(target, Dataset):
        yield from _ref_ids(target.ref, data_api)
    elif isinstance(target, Recipe):
        for node in root_nodes(target):
            if "ref" in node:
                yield from _ref_ids(load_ref(node["ref"], "/ref"), data_api)
            else:
                yield _stored_id(
                    node.get("spec_id"), f"The recipe {target!r}", data_api
                )
    else:
        raise _refusal(
            "stored_versions takes Specs, DatasetRefs, Datasets and Recipes, not "
            f"{type(target).__name__}"
        )


def _stored_id(spec_id: object, reader: str, data_api: DataApi) -> str:
    """`spec_id` when a check of `data_api` can name it.

    Raises:
        InvalidRequestError: `spec_id` names, on `/api/v1`, a frame DFO computed,
            or is not a spec id (`invalid_argument`).
    """
    if _is_dataset_id(spec_id, data_api):
        return str(spec_id)
    if matches(OPS_ID, spec_id):
        raise _refusal(
            f"{reader} reads {spec_id}, a frame DFO computed, which holds no stored "
            "head; check the DatasetRef it came from, whose derived member names "
            "the datasets it read"
        )
    raise _refusal(f"{reader} reads {spec_id!r}, which is not a spec id (spec_…)")


def _ref_ids(ref: DatasetRef, data_api: DataApi) -> Iterator[str]:
    for member in ref.members:
        if isinstance(member, DerivedRefMember) and data_api == "v1":
            yield from (root.spec_id for root in member.roots)
        else:
            yield member_version(member)[0]


def _refusal(message: str) -> InvalidRequestError:
    return client_error(INVALID_ARGUMENT, message)


def read_heads(
    body: object, asked: Sequence[str], trace_id: str | None
) -> StoredVersions:
    """The check `GET /datasets/heads` answered for the specs `asked`, each
    entry read by its `spec_id` whatever the order.

    Raises:
        ContractError: The body is not an object with a `heads` list, an entry
            is not an object with a `spec_id` string, names a spec the request
            did not or names one twice, an asked spec has no entry, or an entry
            lacks `content_version` or holds one that is neither null nor a
            `cv_` version (`contract_violation`).
    """
    with describing(trace_id):
        answer = cast(DatasetHeads, require(body, "DatasetHeads"))
        wanted = set(asked)
        heads: dict[str, str | None] = {}
        for index, entry in enumerate(answer["heads"]):
            pointer = f"/heads/{index}"
            head = cast(DatasetHead, require(entry, "DatasetHead", pointer))
            spec_id = head["spec_id"]
            if spec_id not in wanted:
                raise _violation(
                    f"{pointer}/spec_id", "names no spec the request named"
                )
            if spec_id in heads:
                raise _violation(f"{pointer}/spec_id", "repeats a spec")
            version = head.get("content_version")
            if "content_version" not in head or not (
                version is None or matches(CONTENT_VERSION, version)
            ):
                raise _violation(
                    f"{pointer}/content_version",
                    "is neither null nor a dataset version",
                )
            heads[spec_id] = version
        if missing := [spec_id for spec_id in asked if spec_id not in heads]:
            raise _violation("/heads", f"leaves out {', '.join(missing)}")
    return StoredVersions(heads)


def _violation(pointer: str, fault: str) -> ContractError:
    return violation(
        f"{_ROUTE} answered heads whose {pointer} {fault}", pointer=pointer
    )
