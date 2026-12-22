"""A `Dataset` from the facts of a `/v2` version and its canonical Parquet.

A `/v2` version serves its facts (route 8 or route 10 of the `/v2` contract) and a
canonical Parquet file: the frame as DFO stores it, one column per axis, node ids
and codes, no label column. That file is the rows a `/api/v1` fetch with
`layout="frame"` holds, so the Dataset is the frame layout, with the columns and
cell types of a v1 frame. The CSV holds the same rows with label and code columns
after them, every cell as text, so it reproduces neither v1 layout.

`member_from_facts` reads the facts into the manifest members `build_dataset`
reads, so a `/v2` Dataset is made by the code that makes a `/api/v1` one, and
several versions stack into one Dataset as a `/api/v1` ref's members stack:

- the member's spec is the facts' `dataset`, with the facts' `sentence` and an
  empty definition, since the facts carry no definition;
- `content_version` is the facts' `id`, and `digest` the Parquet's SHA-256;
  the member's ref member is a `VersionRefMember` of the two ids;
- each `citation` entry becomes a source labelled by its `source`, with its
  `licence` and `url`, and the citation text is empty;
- each warning becomes a notice whose message is its `detail` and whose `spec_id`
  is the id of the `dataset` it is about;
- `retention` becomes `state`, and with `expires_at` the `pinned` flag (true for
  `permanent` only) and `held_until` (the date a `temporary` version expires);
- `coverage.rows` counts the rows the file must hold.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from dfo._core.codes import CONTRACT_VIOLATION
from dfo._core.errors import client_error
from dfo._core.types import CONTENT_VERSION, SPEC_ID, Spec
from dfo._datasets.build import rendering_for
from dfo._datasets.dataset import Dataset, FetchedMember, build_dataset

# The Dataset's layout: the canonical Parquet is the pipeline frame.
LAYOUT = "frame"


def dataset_id_of(facts: Mapping[str, Any]) -> object:
    """The dataset id a version's facts name, at `/dataset/id`; None when the
    facts name none."""
    dataset = facts.get("dataset")
    return dataset.get("id") if isinstance(dataset, Mapping) else None


def _list(value: object) -> Sequence[Any]:
    return value if isinstance(value, list) else ()


def _object(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def facts_manifest(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The members of a v1 manifest that `build_dataset` reads, from a version's
    facts: `citation`, `warnings`, `retention` and `coverage.rows`."""
    sources = []
    for entry in _list(facts.get("citation")):
        cited = _object(entry)
        source: dict[str, Any] = {"ref": "", "label": _text(cited.get("source")) or ""}
        if (licence := _text(cited.get("licence"))) is not None:
            source["licence"] = licence
        if (url := _text(cited.get("url"))) is not None:
            source["url"] = url
        sources.append(source)
    warnings = [
        {
            "code": _text(warning.get("code")) or "",
            "severity": _text(warning.get("severity")) or "",
            "message": _text(warning.get("detail")) or "",
            "spec_id": _text(_object(warning.get("dataset")).get("id")),
        }
        for warning in map(_object, _list(facts.get("warnings")))
    ]
    manifest: dict[str, Any] = {
        "citation": {"text": "", "sources": sources},
        "warnings": warnings,
        "coverage": {"rows": _object(facts.get("coverage")).get("rows")},
    }
    retention = facts.get("retention")
    if isinstance(retention, str):
        # `permanent` pins the version; `expires_at` is present exactly when it is
        # `temporary`. Any other value, `kept` included, is neither pinned nor timed.
        manifest["retention"] = {
            "state": retention,
            "pinned": retention == "permanent",
            "held_until": facts.get("expires_at") if retention == "temporary" else None,
        }
    return manifest


def member_from_facts(
    facts: Mapping[str, Any],
    data: bytes,
    *,
    digest: str,
    fetched_at: datetime,
) -> FetchedMember:
    """The member `build_dataset` reads for one `/v2` version: its facts and its
    canonical Parquet.

    Args:
        facts: The version's facts, as route 8 or route 10 served them.
        data: The canonical Parquet's bytes, already checked against the facts'
            `files.parquet.sha256`.
        digest: The SHA-256 of `data`, `sha256:<hex>`.
        fetched_at: When `data` left the server.

    Raises:
        ContractError: The facts' `id` is not a version id or their `dataset` not
            a spec id (`contract_violation`).
    """
    version, dataset = facts.get("id"), dataset_id_of(facts)
    if not isinstance(version, str) or not CONTENT_VERSION.fullmatch(version):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The version's facts name no cv_ id at /id: {version!r}",
        )
    if not isinstance(dataset, str) or not SPEC_ID.fullmatch(dataset):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The version's facts name no spec_ id at /dataset/id: {dataset!r}",
        )
    sentence = _text(facts.get("sentence")) or ""
    return FetchedMember(
        parts=(),
        spec=Spec(dataset, {}, sentence or None),
        sentence=sentence,
        content_version=version,
        manifest=facts_manifest(facts),
        digest=digest,
        data=data,
        rendering=rendering_for(LAYOUT, party_totals=True),
        fetched_at=fetched_at,
        v2=True,
    )


def dataset_from_versions(
    members: Sequence[FetchedMember], *, caller: str = "dfo"
) -> Dataset:
    """The Dataset of one or more `/v2` versions, in the order given. Several
    versions stack into one table whose first column, `part`, holds each
    version's sentence, as the members of a `/api/v1` ref stack.

    Raises:
        ContractError: A Parquet breaks a rule `build_dataset` checks, or two
            versions hold a column whose types cannot widen to one.
    """
    return build_dataset(
        members,
        layout=LAYOUT,
        complete=True,
        missing=(),
        stale=False,
        caller=caller,
    )


def dataset_from_facts(
    facts: Mapping[str, Any],
    data: bytes,
    *,
    digest: str,
    fetched_at: datetime,
    caller: str = "dfo",
) -> Dataset:
    """The Dataset of one `/v2` version: its facts and its canonical Parquet.

    Args:
        facts: The version's facts, as route 8 or route 10 served them.
        data: The canonical Parquet's bytes, already checked against the facts'
            `files.parquet.sha256`.
        digest: The SHA-256 of `data`, `sha256:<hex>`.
        fetched_at: When `data` left the server.
        caller: The fetching client's hint name, `client` or `dfo`.

    Raises:
        ContractError: The facts' `id` is not a version id or their `dataset` not
            a spec id (`contract_violation`); the Parquet breaks a rule
            `build_dataset` checks.
    """
    member = member_from_facts(facts, data, digest=digest, fetched_at=fetched_at)
    return dataset_from_versions([member], caller=caller)
