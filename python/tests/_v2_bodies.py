"""Reply builders shaped by the strict `/v2` contract, for test doubles to serve.

A problem takes its status and action from the document's `x-problem-registry`, so a
double cannot pair a code with a status or action the service never sends.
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
# The codes the contract's actions forbid retrying, whatever the problem says.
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
    body = problem_body(code, **members)
    sent = {"content-type": "application/problem+json"}
    if "retry_after" in body:
        sent["retry-after"] = str(body["retry_after"])
    return httpx2.Response(
        body["status"], headers={**sent, **(headers or {})}, content=json.dumps(body)
    )


def etag(*parts: object) -> str:
    digest = hashlib.sha256("\0".join(map(str, parts)).encode()).hexdigest()
    return f'"{digest[:32]}"'


def problem_etag(*parts: object) -> str:
    return f'{etag(*parts)[:17]}"'


def component(body: Mapping[str, Any]) -> dict[str, Any]:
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
    tag = etag(body["id"], body["revision"]) if tag is None else tag
    return httpx2.Response(status, json=component(body), headers={"ETag": tag})


def version_facts(
    dataset: str,
    version: str,
    *,
    files: Mapping[str, Any] | None = None,
    **members: Any,
) -> dict[str, Any]:
    return {
        "id": version,
        "dataset": {"id": dataset, "href": f"/v2/datasets/{dataset}"},
        "built_at": "2026-12-12T11:30:00Z",
        "rows_sha256": "0" * 64,
        "coverage": {"places": 1, "from": 2020, "to": 2023, "series": 1, "rows": 4},
        "series": [],
        "series_total": 1,
        "files": dict(files or {}),
        "cite_as": f"https://developmentfinance.org/v/{version}",
        "retention": "temporary",
        "expires_at": "2027-01-11T11:30:00Z",
        **members,
    }
