"""Stored versions: the version DFO holds of each dataset now.

`spec_ids(targets)` gives the ids a check names, each once, sorted by code point: a
Spec's own; and for a ref, or a Dataset by its ref, each member's. A frame DFO
computed is a dataset with versions of its own, and its `ops_` id is asked about
directly.

`dfo._datasets.v2.latest_versions` reads each dataset at `GET /v2/datasets/{id}`
and makes a `StoredVersions`, whose `to_json` writes the saved form and
`StoredVersions.from_json` reads it back. A format 1 record holds the versions of
`/api/v1`, which do not compare with those of `/v2`, so the reader refuses it.

This module is sync and shared by both clients.
"""

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, override

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import InvalidRequestError, client_error
from dfo._core.refs import (
    OPS_ID,
    DatasetRef,
    member_version,
)
from dfo._core.types import (
    CONTENT_VERSION,
    SPEC_ID,
    FormatError,
    Spec,
    check_keys,
    decode,
    matches,
    object_at,
)
from dfo._datasets.dataset import Dataset

MAX_SPECS = 64
"""The most specs one check names."""

FORMAT_VERSION = 2
"""The format of the JSON `StoredVersions.to_json` writes."""

type StoredTarget = Spec | DatasetRef | Dataset
"""What a stored-versions check reads spec ids from."""


@dataclass(frozen=True, slots=True, eq=False)
class StoredVersions:
    """The version DFO held of each dataset when the check ran.

    It is the dataset's latest version, or None when the dataset has no version
    yet.

    `dfo.stored_versions(targets)` returns one. Save `to_json()` beside what
    you built from the data, check again later, and re-read the specs
    `changed_since` names. Two are equal when they hold the same heads.

    Attributes:
        heads: Each id the check named, sorted, with its version (`cv_…`) or
            None. An old id that DFO moved to its `/v2` dataset keeps the id
            the check named.

    Raises:
        InvalidRequestError: `heads` is not a mapping of 1 to 64 spec ids
            (`spec_…` or `ops_…`) to a dataset version (`cv_…`) or None
            (`invalid_argument`).
    """

    heads: Mapping[str, str | None]

    def __post_init__(self) -> None:
        given = self.heads
        if not isinstance(given, Mapping) or not 1 <= len(given) <= MAX_SPECS:
            raise _refusal(
                f"StoredVersions takes a mapping of 1 to {MAX_SPECS} spec ids to "
                "their versions"
            )
        for spec_id, version in given.items():
            if not _is_dataset_id(spec_id):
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
        return dict(self.heads) == dict(other.heads)

    @override
    def __hash__(self) -> int:
        return hash(tuple(self.heads.items()))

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
            InvalidRequestError: `built` is not a `StoredVersions`
                (`invalid_argument`).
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
        before = built.heads
        return [
            spec_id
            for spec_id, version in self.heads.items()
            if spec_id not in before or before[spec_id] != version
        ]

    def to_json(self) -> str:
        """The check as JSON text, `{format_version, heads}`, each head
        `{spec_id, content_version}` sorted by spec id, with no whitespace.
        The text is the bytes `JSON.stringify` writes for the same check in
        TypeScript, and `StoredVersions.from_json` reads it in any DFO client."""
        return json.dumps(
            {
                "format_version": FORMAT_VERSION,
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
        bytes, or from a mapping such as the object `json.loads` gives for it. The
        TypeScript client's `StoredVersions.fromJSON` takes the text or the parsed value
        too.

        Raises:
            FormatError: The value is neither JSON text nor a JSON object,
                is a format 1 check, whose versions are those of `/api/v1`,
                comes from a later format version, holds a key the format does
                not name, lists no head or more than 64, names a spec twice,
                or holds a version that is not `cv_…` or an id that is not
                `spec_…` or `ops_…` (`format_invalid`), with the pointer of the
                fault.
        """
        if isinstance(value, str | bytes):
            record = decode(value)
        else:
            record = object_at(dict(value) if isinstance(value, Mapping) else value, "")
        check_keys(record, "", required=("format_version", "heads"))
        version = record["format_version"]
        if version == 1 and not isinstance(version, bool):
            raise FormatError(
                "format_invalid",
                "/format_version",
                "1, a check of DFO's /api/v1, which DFO does not serve and whose "
                "versions do not compare with these; read the data again and save a "
                "new check with it",
            )
        if version != FORMAT_VERSION:
            raise FormatError(
                "format_invalid",
                "/format_version",
                f"not {FORMAT_VERSION}; a later client reads it",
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
            if not _is_dataset_id(spec_id):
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
        return cls(heads)


def _is_dataset_id(value: object) -> bool:
    """Whether a check can name `value`: a spec id or a computed frame's id."""
    return matches(SPEC_ID, value) or matches(OPS_ID, value)


def spec_ids(targets: object) -> list[str]:
    """The ids a check of `targets` names, each once, sorted by code point.

    Raises:
        InvalidRequestError: `targets` is not a list of Specs, DatasetRefs and
            Datasets, or names no spec or more than `MAX_SPECS`
            (`invalid_argument`); a Dataset names no version, as a website bundle
            opened from a folder does not (`ref_unavailable`).
    """
    if isinstance(targets, Spec | DatasetRef | Dataset):
        raise _refusal(
            f"stored_versions takes a list of targets, as [{type(targets).__name__}]"
        )
    if isinstance(targets, str | bytes | Mapping) or not isinstance(targets, Sequence):
        raise _refusal(
            "stored_versions takes a list of Specs, DatasetRefs and Datasets, not "
            f"{type(targets).__name__}"
        )
    found = {spec_id for target in targets for spec_id in _read_ids(target)}
    if not found:
        raise _refusal("stored_versions names no spec; pass the specs or refs")
    if len(found) > MAX_SPECS:
        raise _refusal(
            f"stored_versions names {len(found)} specs, past the {MAX_SPECS} one check "
            "takes; split the targets over several checks"
        )
    return sorted(found)


def _read_ids(target: object) -> Iterator[str]:
    """The ids one target reads."""
    if isinstance(target, Spec):
        if not _is_dataset_id(target.spec_id):
            raise _refusal(
                f"The Spec {target!r} reads {target.spec_id!r}, which is not a spec "
                "id (spec_…)"
            )
        yield target.spec_id
    elif isinstance(target, DatasetRef | Dataset):
        ref = target.ref if isinstance(target, Dataset) else target
        yield from (member_version(member)[0] for member in ref.members)
    else:
        raise _refusal(
            "stored_versions takes Specs, DatasetRefs and Datasets, not "
            f"{type(target).__name__}"
        )


def _refusal(message: str) -> InvalidRequestError:
    return client_error(INVALID_ARGUMENT, message)
