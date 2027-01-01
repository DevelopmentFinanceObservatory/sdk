"""A `Dataset` from the facts of a `/v2` version and its Parquet file.

Every column of the file but `value`, and the two amounts of a share, is text,
`time_period` included, and `stat_var` has no `dcid:` prefix. Names of codes stand
beside them, such as `unit_label`.

The facts have no definition, so the member's spec has an empty one. A version built
before `cite_text` and `citation` refs were recorded has an empty text, and sources with
an empty `ref`. Only a `permanent` version is `pinned`, and `held_until` is the date a
`temporary` one expires.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from dfo._core.codes import CONTRACT_VIOLATION
from dfo._core.errors import client_error
from dfo._core.parse import parse_citation
from dfo._core.types import CONTENT_VERSION, SPEC_ID, Citation, Spec
from dfo._datasets.dataset import FetchedMember, version_statements


def dataset_id_of(facts: Mapping[str, Any]) -> object:
    dataset = facts.get("dataset")
    return dataset.get("id") if isinstance(dataset, Mapping) else None


def _list(value: object) -> Sequence[Any]:
    return value if isinstance(value, list) else ()


def _object(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def citation_manifest(facts: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "text": _text(facts.get("cite_text")) or "",
        "sources": [
            {
                "ref": _text(cited.get("ref")) or "",
                "label": _text(cited.get("source")) or "",
            }
            | {
                key: stated
                for key in ("licence", "licence_url", "url", "publisher", "attribution")
                if (stated := _text(cited.get(key))) is not None
            }
            for cited in map(_object, _list(facts.get("citation")))
        ],
    }


def facts_citation(facts: Mapping[str, Any]) -> Citation:
    return parse_citation(citation_manifest(facts))


def facts_manifest(facts: Mapping[str, Any]) -> dict[str, Any]:
    warnings = [
        {
            "code": _text(warning.get("code")) or "",
            "severity": _text(warning.get("severity")) or "",
            "message": _text(warning.get("detail")) or "",
            "spec_id": _text(_object(warning.get("dataset")).get("id")),
            "params": _object(warning.get("params")),
        }
        for warning in map(_object, _list(facts.get("warnings")))
    ]
    manifest: dict[str, Any] = {
        "citation": citation_manifest(facts),
        "warnings": warnings,
        "coverage": {"rows": _object(facts.get("coverage")).get("rows")},
    }
    retention = facts.get("retention")
    if isinstance(retention, str):
        # `expires_at` is present exactly when the version is `temporary`. Any value but
        # `permanent` and `temporary`, `kept` included, is neither pinned nor timed.
        manifest["retention"] = {
            "state": retention,
            "pinned": retention == "permanent",
            "held_until": facts.get("expires_at") if retention == "temporary" else None,
        }
    return manifest | version_statements(facts)


def member_from_facts(
    facts: Mapping[str, Any],
    data: bytes,
    *,
    digest: str,
    fetched_at: datetime,
) -> FetchedMember:
    """The member `build_dataset` reads for one `/v2` version. `data` is already checked
    against the `sha256` the facts give, and `digest` is its `sha256:<hex>`."""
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
        spec=Spec(dataset, {}, sentence or None),
        sentence=sentence,
        content_version=version,
        manifest=facts_manifest(facts),
        digest=digest,
        data=data,
        fetched_at=fetched_at,
    )
