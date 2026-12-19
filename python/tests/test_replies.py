"""The reply check (`tests/_replies.py`) and the sweep that keeps every served `/v2`
reply on it.

The sweep reads each test file's syntax tree. A file serves replies outside the
seam when it subclasses an httpx2 transport or `BaseHTTPRequestHandler`, defines
`handle_request` or `handle_async_request`, opens a socket or `http.server`
server, builds an ASGI or WSGI transport, imports a mocking library other than
httpx2's, or calls a test helper that does one of these. Such a file must name no
path under `/v2`, `/v` or `/internal`. The seam module is not swept, and
`ELSEWHERE` lists the directories whose replies come from a running service
rather than a double.
"""

import ast
import json
import re
from pathlib import Path

import httpx2
import pytest

from tests import _replies
from tests._v2_bodies import etag, problem, problem_body, version_facts

TESTS = Path(__file__).resolve().parent
COMPONENT = "comp_" + "0" * 25 + "1"
DATASET = "spec_" + "1" * 32
VERSION = "cv_" + "3" * 32
JSON = {"content-type": "application/json"}

# The seam itself, which wraps `httpx2.MockTransport`'s handle methods.
SEAM = "_replies.py"
ELSEWHERE = {
    "e2e": "the transports there wrap a real one to a running service",
}
SERVER_BASES = frozenset(
    {"BaseTransport", "AsyncBaseTransport", "MockTransport", "BaseHTTPRequestHandler"}
)
SERVER_METHODS = frozenset({"handle_request", "handle_async_request"})
SERVER_CALLS = frozenset(
    {
        "create_server",
        "HTTPServer",
        "ThreadingHTTPServer",
        "ASGITransport",
        "WSGITransport",
    }
)
MOCK_LIBRARIES = frozenset({"respx", "pytest_httpx", "responses", "aioresponses"})
SCOPED_PATH = re.compile(r"/(?:v2|v|internal)(?:/|\?|$)")


def _name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _serves(node: ast.AST) -> list[str]:
    """What under `node` serves replies outside the seam."""
    found = []
    for child in ast.walk(node):
        if isinstance(child, ast.ClassDef):
            found += [
                f"class {child.name}({_name(base)})"
                for base in child.bases
                if _name(base) in SERVER_BASES
            ]
        elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            if child.name in SERVER_METHODS:
                found.append(f"def {child.name}")
        elif isinstance(child, ast.Call) and _name(child.func) in SERVER_CALLS:
            found.append(f"{_name(child.func)}()")
        elif isinstance(child, ast.Import | ast.ImportFrom):
            modules = (
                [alias.name for alias in child.names]
                if isinstance(child, ast.Import)
                else [child.module or ""]
            )
            found += [
                f"import {module}"
                for module in modules
                if module.split(".")[0] in MOCK_LIBRARIES
            ]
    return found


def server_helpers(trees: dict[str, ast.Module]) -> frozenset[str]:
    """The names of the top-level functions in `trees` that serve replies outside
    the seam."""
    return frozenset(
        node.name
        for tree in trees.values()
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _serves(node)
    )


def scoped_paths(tree: ast.Module) -> list[str]:
    """The string constants in `tree` that name a path under `/v2`, `/v` or
    `/internal`, f-string parts included."""
    return sorted(
        {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and SCOPED_PATH.search(node.value)
        }
    )


def off_seam(tree: ast.Module, helpers: frozenset[str]) -> list[str]:
    """Why `tree` serves a scoped reply outside the seam, or nothing."""
    serves = _serves(tree)
    serves += sorted(
        {
            f"{_name(node.func)}()"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _name(node.func) in helpers
        }
    )
    paths = scoped_paths(tree)
    if not serves or not paths:
        return []
    return [f"serves through {', '.join(serves)} and names {', '.join(paths[:3])}"]


def _sweep(root: Path) -> dict[str, list[str]]:
    trees = {
        path.relative_to(root).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(root.rglob("*.py"))
        if path.relative_to(root).parts[0] not in ELSEWHERE
        and path.relative_to(root).as_posix() != SEAM
    }
    helpers = server_helpers(trees)
    return {
        name: found
        for name, tree in trees.items()
        if (found := off_seam(tree, helpers))
    }


def test_no_test_file_serves_a_scoped_reply_outside_the_seam() -> None:
    assert _sweep(TESTS) == {}


@pytest.mark.parametrize(
    ("source", "flagged"),
    [
        ("import httpx2\nhttpx2.MockTransport(lambda r: r)\nURL = '/v2/jobs'\n", False),
        (
            "import httpx2\nclass T(httpx2.BaseTransport):\n    pass\nURL = '/v2/jobs'\n",
            True,
        ),
        (
            "class T:\n    def handle_async_request(self, r):\n        pass\n"
            "URL = f'{BASE}/internal/graph/nodes'\n",
            True,
        ),
        ("import socket\nsocket.create_server(('', 0))\nURL = '/v/cv_1'\n", True),
        ("import respx\nURL = '/v2'\n", True),
        (
            "import socket\nsocket.create_server(('', 0))\nURL = '/api/v1/datasets'\n",
            False,
        ),
        ("with live_server({}) as s:\n    URL = '/v2/datasets'\n", True),
        ("with live_server({}) as s:\n    URL = '/api/v1/datasets'\n", False),
        ("URL = '/v2/datasets'\nTYPE = 'application/vnd.v2+json'\n", False),
    ],
    ids=[
        "mock-transport",
        "transport-subclass",
        "handler-method",
        "socket-server",
        "mock-library",
        "v1-path",
        "server-helper",
        "server-helper-v1",
        "no-server",
    ],
)
def test_the_sweep_flags_a_server_beside_a_scoped_path(
    source: str, flagged: bool
) -> None:
    helpers = server_helpers(
        {
            "support.py": ast.parse(
                "import socket\ndef live_server(r):\n    socket.create_server(('', 0))\n"
            )
        }
    )
    assert bool(off_seam(ast.parse(source), helpers)) is flagged


def test_the_sweep_names_the_file_and_skips_a_running_service(tmp_path: Path) -> None:
    (tmp_path / "e2e").mkdir()
    server = (
        "import httpx2\nclass T(httpx2.BaseTransport):\n    pass\nURL = '/v2/jobs'\n"
    )
    (tmp_path / "e2e" / "test_live.py").write_text(server)
    (tmp_path / "test_double.py").write_text(server)
    assert list(_sweep(tmp_path)) == ["test_double.py"]


def _served(method: str, path: str, response: httpx2.Response) -> list[str]:
    collector = _replies.COLLECTOR
    saved = list(collector.violations), set(collector.exempt)
    collector.reset()
    try:
        transport = httpx2.MockTransport(lambda request: response)
        with httpx2.Client(transport=transport, base_url="https://dfo.test") as client:
            client.request(method, path).read()
        return [violation.kind for violation in collector.violations]
    finally:
        collector.reset(saved[1])
        collector.violations.extend(saved[0])


def _component(**members: object) -> dict[str, object]:
    return {"id": COMPONENT, "kind": "line", "revision": 1, **members}


def _nodes(**members: object) -> dict[str, object]:
    node = {"id": "country/KEN", "kind": "place", "label": "Kenya", "origin": "base"}
    return {"mode": "batch", "items": [{**node, **members}]}


_READ = f"/v2/components/{COMPONENT}"


@pytest.mark.parametrize(
    ("method", "path", "response", "kinds"),
    [
        (
            "GET",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(200, json=_component(), headers={"ETag": etag(1)}),
            [],
        ),
        (
            "GET",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(200, json=_component(), headers={"ETag": '"rev-1"'}),
            ["header_value"],
        ),
        (
            "POST",
            "/v2/components",
            httpx2.Response(201, json=_component(source={"dataset": DATASET})),
            ["body_schema"],
        ),
        (
            "GET",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(410, json={"status": 410, "code": "component_withdrawn"}),
            ["content_type"],
        ),
        (
            "GET",
            f"/v2/components/{COMPONENT}",
            problem("component_withdrawn", status=404),
            ["problem_registry"],
        ),
        (
            "PATCH",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(201, json={}),
            ["undeclared_status"],
        ),
        (
            "PUT",
            f"/v2/components/{COMPONENT}",
            httpx2.Response(200, json={}),
            ["undeclared_method"],
        ),
        ("GET", "/v2/nowhere/x", httpx2.Response(200, json={}), ["undeclared_path"]),
        ("GET", "/v2/nowhere/x", httpx2.Response(404), []),
        (
            "GET",
            f"/w/T01-run/v2/datasets/{DATASET}/versions/{VERSION}",
            httpx2.Response(200, json={"id": VERSION}),
            ["body_schema"] * 5,
        ),
        (
            "GET",
            f"/v2/datasets/{DATASET}/versions/{VERSION}",
            httpx2.Response(200, json=version_facts(DATASET, VERSION)),
            [],
        ),
        ("GET", "/api/v1/datasets", httpx2.Response(200, text="anything"), []),
        ("GET", "/api/v1/datasets/s/v/files/d", httpx2.Response(200, text="x"), []),
        (
            "GET",
            _READ,
            httpx2.Response(200, json=_component(cite={}), headers={"ETag": etag(1)}),
            ["body_schema"],
        ),
        (
            "GET",
            _READ,
            httpx2.Response(
                200,
                json=_component(payload={"rows": [], "chart": {}}),
                headers={"ETag": etag(1)},
            ),
            ["body_schema"],
        ),
        ("GET", "/v2/graph/node", httpx2.Response(200, json=_nodes()), []),
        (
            "GET",
            "/v2/graph/node",
            httpx2.Response(200, json=_nodes(detail={})),
            ["body_schema"],
        ),
        ("GET", _READ, problem("not_found", status=418), ["default_status"]),
        ("GET", _READ, problem("dataset_unknown"), ["problem_code"]),
        (
            "GET",
            _READ,
            httpx2.Response(
                404,
                headers={"content-type": "application/problem+json"},
                json=problem_body("not_found", status=500),
            ),
            ["problem_status", "problem_registry"],
        ),
        ("GET", _READ, problem("rate_limited"), []),
        (
            "GET",
            _READ,
            httpx2.Response(
                429,
                headers={"content-type": "application/problem+json"},
                json=problem_body("rate_limited"),
            ),
            ["missing_header"],
        ),
        ("GET", _READ, httpx2.Response(308), ["missing_header"]),
        (
            "GET",
            _READ,
            httpx2.Response(308, headers={"Location": f"/v2/components/{COMPONENT}"}),
            [],
        ),
    ],
    ids=[
        "on-contract",
        "weak-etag",
        "dataset-by-id",
        "problem-as-json",
        "registry-status",
        "status",
        "method",
        "path",
        "unknown-path-404",
        "prefixed-base",
        "facts",
        "v1",
        "v1-files-route",
        "removed-cite",
        "removed-chart",
        "node",
        "removed-node-detail",
        "status-only-default",
        "code-not-the-operations",
        "body-status-not-http",
        "common-code",
        "retry-without-retry-after",
        "redirect-without-location",
        "redirect",
    ],
)
def test_a_served_reply_is_checked_against_its_operation(
    method: str, path: str, response: httpx2.Response, kinds: list[str]
) -> None:
    assert _served(method, path, response) == kinds


def _object_level(
    document: dict[str, object], schema: dict[str, object], parts: tuple[str, ...]
) -> dict[str, object]:
    for part in parts:
        member = schema.get("properties", {})[part]  # type: ignore[union-attr]
        schema = _replies.Contract(document).resolve(member)  # type: ignore[arg-type]
    return schema


@pytest.mark.parametrize(
    ("name", "member"),
    [
        (name, member)
        for name, (members, _) in _replies.INTERIM_REMOVED.items()
        for member in members
    ],
)
def test_the_interim_list_holds_only_what_the_document_lets_through(
    name: str, member: tuple[str, ...]
) -> None:
    """Fails once the pinned document refuses the member itself: delete its entry."""
    document = json.loads(_replies.STRICT_CONTRACT.read_text(encoding="utf-8"))
    level = _object_level(
        document, document["components"]["schemas"][name], member[:-1]
    )
    assert member[-1] not in level.get("properties", {})
    assert level.get("additionalProperties") is not False
    assert level.get("unevaluatedProperties") is not False


def test_the_interim_list_leaves_the_extending_schemas_open() -> None:
    document = json.loads(_replies.STRICT_CONTRACT.read_text(encoding="utf-8"))
    closed = _replies.with_interim_removals(document)["components"]["schemas"]
    for name, (_, extenders) in _replies.INTERIM_REMOVED.items():
        for extender in extenders:
            assert f'"#/components/schemas/{name}"' not in json.dumps(closed[extender])
            assert f'"#/components/schemas/{name}_Interim_Open"' in json.dumps(
                closed[extender]
            )


def test_a_streamed_body_is_checked_once_the_client_reads_it() -> None:
    body = json.dumps(_component(source={"dataset": DATASET})).encode()
    response = httpx2.Response(201, headers=JSON, stream=httpx2.ByteStream(body))
    assert _served("POST", "/v2/components", response) == ["body_schema"]


def test_a_problem_takes_its_status_action_and_retry_after_from_the_registry() -> None:
    body = problem_body("rate_limited")
    assert (body["status"], body["action"], body["retry_after"]) == (429, "retry", 1)
    assert problem("rate_limited").headers["retry-after"] == "1"
    with pytest.raises(KeyError):
        problem_body("not_a_registered_code")


@pytest.mark.parametrize("value", [None, "report", "enforce", "off"])
def test_the_mode_defaults_to_enforce(value: str | None) -> None:
    environ = {} if value is None else {"DFO_REPLY_CHECK": value}
    assert _replies.mode(environ) == (value or "enforce")


def test_an_unknown_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="DFO_REPLY_CHECK"):
        _replies.mode({"DFO_REPLY_CHECK": "warn"})
