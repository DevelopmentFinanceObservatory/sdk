"""Reply builders shaped by the strict `/v2` contract, for test doubles to serve.

A problem takes its status and action from the document's `x-problem-registry`,
so a double cannot pair a code with a status or action the service never sends.
"""

import hashlib
import json
from collections.abc import Mapping
from typing import Any

import httpx2

from tests._replies import STRICT_CONTRACT

TYPE_BASE = "https://docs.developmentfinance.org/codes/"
_REGISTRY: dict[str, Any] = json.loads(STRICT_CONTRACT.read_text(encoding="utf-8"))[
    "x-problem-registry"
]
# The codes whose row in the contract's actions forbids a retry, whatever the
# problem's own `action`, `retryable` or status says.
NEVER_RETRIED: list[str] = [
    row["code"]
    for row in json.loads(
        (STRICT_CONTRACT.parents[1] / "actions.json").read_text(encoding="utf-8")
    )["codes"]
    if row["action"] == "wait_for_reset"
]


def problem_body(
    code: str, *, status: int | None = None, action: str | None = None, **members: Any
) -> dict[str, Any]:
    """A problem for `code`, with its registered status and action, and
    `retry_after` when the action is `retry`. A code outside the registry, which
    a client reads as any other, takes `status` and `action` as given. `members`
    add to or replace the rest.

    Raises:
        KeyError: `code` is not in the registry and `status` or `action` is
            missing.
    """
    row = _REGISTRY.get(code) or {}
    status = status if status is not None else row["status"]
    action = action if action is not None else row["action"]
    body: dict[str, Any] = {
        "type": f"{TYPE_BASE}{code}",
        "title": code.replace("_", " ").capitalize(),
        "status": status,
        "code": code,
        "action": action,
        "detail": f"Refused with {code}.",
        "trace_id": "trace-1",
    }
    if action == "retry":
        body["retry_after"] = 1
    return {**body, **members}


def problem(
    code: str, *, headers: Mapping[str, str] | None = None, **members: Any
) -> httpx2.Response:
    """`problem_body(code, **members)` as an `application/problem+json` reply,
    with `Retry-After` beside a `retry_after`."""
    body = problem_body(code, **members)
    sent = {"content-type": "application/problem+json"}
    if "retry_after" in body:
        sent["retry-after"] = str(body["retry_after"])
    return httpx2.Response(
        body["status"], headers={**sent, **(headers or {})}, content=json.dumps(body)
    )


def etag(*parts: object) -> str:
    """A strong component ETag, the quoted hex digest the contract declares,
    distinct for each `parts`."""
    digest = hashlib.sha256("\0".join(map(str, parts)).encode()).hexdigest()
    return f'"{digest[:32]}"'


def problem_etag(*parts: object) -> str:
    """The shorter strong ETag that a problem on a component's read carries."""
    return f'{etag(*parts)[:17]}"'


def component(body: Mapping[str, Any]) -> dict[str, Any]:
    """`body` with the members every component carries where it leaves them out:
    its revisions, `published`, `listed` and `created_at`, and the `href` of its
    source's dataset. Each expanded item of a page is filled in the same way."""
    created = "2026-01-01T00:00:00Z"
    numbers = range(1, body["revision"] + 1)
    filled = {
        "revisions": [{"revision": n, "created_at": created} for n in numbers],
        "published": True,
        "listed": False,
        "created_at": created,
        **body,
    }
    if isinstance(dataset := filled.get("source", {}).get("dataset"), Mapping):
        dataset = {"href": f"/v2/datasets/{dataset['id']}", **dataset}
        filled["source"] = {**filled["source"], "dataset": dataset}
    if "items" in filled:
        filled["items"] = [
            component(item) if isinstance(item, Mapping) else item
            for item in filled["items"]
        ]
    return filled


def component_reply(
    body: Mapping[str, Any], status: int = 200, *, tag: str | None = None
) -> httpx2.Response:
    """`component(body)` as a reply with its ETag, `tag` or one for its revision."""
    tag = etag(body["id"], body["revision"]) if tag is None else tag
    return httpx2.Response(status, json=component(body), headers={"ETag": tag})


def version_facts(
    dataset: str,
    version: str,
    *,
    files: Mapping[str, Any] | None = None,
    **members: Any,
) -> dict[str, Any]:
    """Route 8 facts for `version` of `dataset` with the required members, one
    temporary version of four rows. `members` add to or replace them."""
    return {
        "id": version,
        "dataset": {"id": dataset, "href": f"/v2/datasets/{dataset}"},
        "built_at": "2026-12-12T11:30:00Z",
        "rows_sha256": "0" * 64,
        "coverage": {"places": 1, "from": 2020, "to": 2023, "series": 1, "rows": 4},
        "series": [],
        "series_total": 1,
        "files": dict(files or {}),
        "facts_format": 1,
        "cite_as": f"https://developmentfinance.org/v/{version}",
        "retention": "temporary",
        "expires_at": "2027-01-11T11:30:00Z",
        **members,
    }
