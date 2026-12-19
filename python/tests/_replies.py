"""The one seam every reply a test serves passes through, and the check it applies.

Tests serve HTTP replies with `httpx2.MockTransport`. `install` wraps its two
handle methods, so each reply to a path under `/v2`, `/v` or `/internal` is
checked against the strict contract in `contract/v2/openapi.strict.json`:

- the operation, by method and path template (the template with the most literal
  segments wins);
- the status, among the operation's declared responses; a status of 400 or above
  that only `default` covers is a violation;
- the media type, among that status's `content`;
- a JSON body (`application/json` or any `+json` type) against the declared
  schema under JSON Schema 2020-12, formats unchecked, with the members in
  `INTERIM_REMOVED` refused;
- the declared response headers: present when marked `required` or named in
  `SDK_READ_HEADERS`, and matching their schema when present;
- a problem: its code among the operation's `x-problem-codes` and the document's
  `x-common-problem-codes`, its `status` equal to the HTTP status, and a code in
  `x-problem-registry` against that code's status and action.

A path whose first segment is `v2`, `v` or `internal` is checked as it is, and
any other path from its first `v2` segment, so a client whose v2 base URL sits
under a prefix (`/w/run/v2`) is checked too. A reply that
streams its body is checked once the client has read the whole of it.

A test that serves a reply off the contract on purpose (a status or enum value
the client must tolerate, a malformed body, a truncated reply) carries
`@pytest.mark.off_contract("<reason>")`, optionally with `paths=(...)` naming the
exact request paths it exempts. `tests/conftest.py` installs the seam and fails a
test with violations at teardown.
"""

import functools
import gzip
import json
import re
import zlib
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx2
import jsonschema

STRICT_CONTRACT = (
    Path(__file__).resolve().parents[2] / "contract" / "v2" / "openapi.strict.json"
)
# The first path segments a checked reply's path starts from.
SCOPED_ROOTS = ("v2", "v", "internal")
MODES = frozenset({"off", "report", "enforce"})
_MAX_SCHEMA_ERRORS = 5
# The declared response headers the SDK reads on a scoped route, with the statuses
# it reads each on, which a reply must send where its route declares them:
# `Location` on a redirect, `Retry-After` on an error it may retry. The SDK reads
# no Cache-Control, WWW-Authenticate, Accept-Post or Accept-Patch, no `Location`
# on a 201, and no `Retry-After` on a 202.
SDK_READ_HEADERS: dict[str, range] = {
    "Location": range(300, 400),
    "Retry-After": range(400, 600),
}
# Members the API no longer sends, which the strict document at the pinned commit
# still lets through because `Component` and `Node` stay open for the schemas that
# extend them. Each entry names the schema, the member's path within it, and the
# schemas that extend it and keep the member. Delete the list when the pin reaches
# the commit that closes both schemas; `test_replies.py` fails once the document
# refuses an entry itself.
INTERIM_REMOVED: dict[str, tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]] = {
    "Component": ((("cite",), ("payload", "chart")), ("ComponentDrawing",)),
    "Node": ((("detail",),), ("TypedNode_Item",)),
}


def mode(environ: Mapping[str, str]) -> str:
    """The check's mode, `DFO_REPLY_CHECK` in `environ`: `enforce` when unset.

    Raises:
        ValueError: the variable holds a value outside `MODES`.
    """
    value = environ.get("DFO_REPLY_CHECK", "enforce")
    if value not in MODES:
        raise ValueError(
            f"DFO_REPLY_CHECK must be off, report or enforce, not {value!r}"
        )
    return value


@dataclass(frozen=True)
class Violation:
    """One way a served reply breaks the contract."""

    operation: str
    status: int
    kind: str
    detail: str
    method: str = ""
    path: str = ""

    def record(self) -> dict[str, Any]:
        return asdict(self)

    def line(self) -> str:
        return (
            f"{self.method} {self.path} -> {self.status} [{self.operation}] "
            f"{self.kind}: {self.detail}"
        )


class Contract:
    """One contract document's path templates and cached validators."""

    def __init__(self, document: Mapping[str, Any]) -> None:
        self.document = document
        templates = []
        for template, item in document.get("paths", {}).items():
            segments = template.strip("/").split("/") if template != "/" else []
            literal = sum(1 for s in segments if not s.startswith("{"))
            pattern = re.sub(r"\\\{[^/]+?\\\}", "[^/]+", re.escape(template))
            templates.append(
                (-literal, -len(segments), template, re.compile(f"{pattern}\\Z"), item)
            )
        templates.sort(key=lambda entry: entry[:3])
        self._templates = [(t, regex, item) for _, _, t, regex, item in templates]
        self._validators: dict[int, jsonschema.Draft202012Validator] = {}

    def match(self, path: str) -> tuple[str, Mapping[str, Any]] | None:
        for template, regex, item in self._templates:
            if regex.match(path):
                return template, item
        return None

    def resolve(self, node: Mapping[str, Any]) -> Mapping[str, Any]:
        while isinstance(ref := node.get("$ref"), str) and ref.startswith("#/"):
            target: Any = self.document
            for part in ref[2:].split("/"):
                target = target[part.replace("~1", "/").replace("~0", "~")]
            node = target
        return node

    def validator(self, schema: Mapping[str, Any]) -> jsonschema.Draft202012Validator:
        key = id(schema)
        if (found := self._validators.get(key)) is None:
            root = {**schema, "components": self.document.get("components", {})}
            found = self._validators[key] = jsonschema.Draft202012Validator(root)
        return found


def _refused(members: tuple[tuple[str, ...], ...]) -> dict[str, Any]:
    """A schema that refuses each member path in `members` and allows the rest."""
    properties: dict[str, Any] = {}
    for member in members:
        level = properties
        for part in member[:-1]:
            level = level.setdefault(part, {"properties": {}})["properties"]
        level[member[-1]] = False
    return {"properties": properties}


def with_interim_removals(document: Mapping[str, Any]) -> dict[str, Any]:
    """`document` with each `INTERIM_REMOVED` member refused where a response names
    its schema, and the schemas that extend it left as they are."""
    copied = json.loads(json.dumps(document))
    schemas = copied["components"]["schemas"]
    for name, (members, extenders) in INTERIM_REMOVED.items():
        open_name = f"{name}_Interim_Open"
        schemas[open_name] = schemas[name]
        schemas[name] = {
            "allOf": [{"$ref": f"#/components/schemas/{open_name}"}, _refused(members)]
        }
        for extender in extenders:
            text = json.dumps(schemas[extender])
            schemas[extender] = json.loads(
                text.replace(
                    f'"#/components/schemas/{name}"',
                    f'"#/components/schemas/{open_name}"',
                )
            )
    return copied


@functools.cache
def strict_contract() -> Contract:
    """The strict contract the copy in `contract/` holds, with `INTERIM_REMOVED`."""
    document = json.loads(STRICT_CONTRACT.read_text(encoding="utf-8"))
    return Contract(with_interim_removals(document))


def contract_path(path: str) -> str | None:
    """The contract path of `path`: itself when its first segment is `v2`, `v` or
    `internal`, else the part from its first `v2` segment, which a prefixed v2 base
    URL puts there. None for any other path, which leaves its reply unchecked."""
    segments = path.split("/")
    if len(segments) > 1 and segments[1] in SCOPED_ROOTS:
        return path
    if "v2" in segments:
        return "/" + "/".join(segments[segments.index("v2") :])
    return None


def check(  # noqa: PLR0911 - one return per step of the check
    method: str,
    path: str,
    status: int,
    headers: httpx2.Headers | Mapping[str, str],
    body: bytes | None,
    *,
    contract: Contract | None = None,
) -> list[Violation]:
    """Every way a reply to `method path` breaks `contract`, by default the
    strict one. `path` is the request path; `body` is None when it was not read.
    A path with no scoped segment gives no violations."""
    contract = contract or strict_contract()
    method = method.lower()
    headers = httpx2.Headers(headers)
    if (scoped := contract_path(path)) is None:
        return []

    def violation(operation: str, kind: str, detail: str) -> Violation:
        return Violation(operation, status, kind, detail, method.upper(), path)

    matched = contract.match(scoped)
    if matched is None:
        if status in (404, 405):
            return []
        return [violation("", "undeclared_path", f"no template matches {scoped}")]
    template, item = matched
    operation = item.get(method)
    if operation is None and method == "head":
        operation = item.get("get")
    if not isinstance(operation, Mapping):
        if status == 405 or method == "options":
            return []
        return [violation(f"{method.upper()} {template}", "undeclared_method", "")]
    operation_id = operation.get("operationId") or f"{method.upper()} {template}"

    declared = operation.get("responses", {})
    entry = declared.get(str(status)) or declared.get(f"{status // 100}XX")
    if entry is None:
        keys = ", ".join(declared)
        kind = "default_status" if status >= 400 and "default" in declared else None
        return [
            violation(operation_id, kind or "undeclared_status", f"declared: {keys}")
        ]
    entry = contract.resolve(entry)

    found = _header_violations(contract, entry, headers, status)
    found += _content_violations(contract, entry, headers, body, head=method == "head")
    if _media_type(headers) == "application/problem+json" and body:
        found += _problem_violations(contract, operation, status, body)
    return [violation(operation_id, kind, detail) for kind, detail in found]


def _header_violations(
    contract: Contract, entry: Mapping[str, Any], headers: httpx2.Headers, status: int
) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, raw in entry.get("headers", {}).items():
        spec = contract.resolve(raw)
        value = headers.get(name)
        if value is None:
            if spec.get("required") or status in _SDK_READ.get(name.lower(), ()):
                found.append(("missing_header", name))
            continue
        schema = spec.get("schema")
        if not isinstance(schema, Mapping):
            continue
        instance: object = value
        if contract.resolve(schema).get("type") == "integer":
            try:
                instance = int(value)
            except ValueError:
                found.append(("header_value", f"{name}: {value!r} is not an integer"))
                continue
        if error := jsonschema.exceptions.best_match(
            contract.validator(schema).iter_errors(instance)
        ):
            found.append(("header_value", f"{name}: {value!r} fails {_explain(error)}"))
    return found


_SDK_READ = {name.lower(): statuses for name, statuses in SDK_READ_HEADERS.items()}


def _explain(error: jsonschema.ValidationError) -> str:
    """The failing keyword and its expectation, with each `oneOf` or `anyOf`
    alternative's closest error, kept short where the message would quote a large
    instance."""
    if error.context:
        branches: dict[int, list[jsonschema.ValidationError]] = {}
        for sub in error.context:
            branches.setdefault(sub.schema_path[0], []).append(sub)
        parts = []
        for branch, errors in sorted(branches.items()):
            closest = jsonschema.exceptions.best_match(errors)
            if closest is not None:
                parts.append(f"[{branch}] {closest.json_path}: {_explain(closest)}")
        return f"{error.validator}: " + " | ".join(parts)
    if len(error.message) <= 200:
        return error.message
    return f"{error.validator} {str(error.validator_value)[:120]}"


def _media_type(headers: httpx2.Headers) -> str | None:
    value = headers.get("content-type")
    return value.split(";", 1)[0].strip().lower() if value else None


def _declared_media(content: Mapping[str, Any], media: str) -> Mapping[str, Any] | None:
    if media in content:
        return content[media]
    kind = media.split("/", 1)[0]
    return content.get(f"{kind}/*") or content.get("*/*")


def _is_json(media: str) -> bool:
    return media == "application/json" or media.endswith("+json")


def _content_violations(  # noqa: PLR0911 - one return per step of the check
    contract: Contract,
    entry: Mapping[str, Any],
    headers: httpx2.Headers,
    body: bytes | None,
    *,
    head: bool,
) -> list[tuple[str, str]]:
    content = entry.get("content") or {}
    media = _media_type(headers)
    if not content:
        if body:
            return [
                (
                    "undeclared_content",
                    f"{media or 'no content type'}, {len(body)} bytes",
                )
            ]
        return []
    if media is None:
        if body == b"" or head:
            return []
        return [("content_type", f"none sent; declared: {', '.join(content)}")]
    declared = _declared_media(content, media)
    if declared is None:
        return [("content_type", f"{media}; declared: {', '.join(content)}")]
    schema = declared.get("schema")
    if head or body is None or not _is_json(media) or not isinstance(schema, Mapping):
        return []
    try:
        instance = json.loads(body)
    except ValueError as error:
        return [("body_not_json", str(error))]
    errors = sorted(
        contract.validator(schema).iter_errors(instance), key=lambda e: e.json_path
    )
    return [
        ("body_schema", f"{error.json_path}: {_explain(error)}")
        for error in errors[:_MAX_SCHEMA_ERRORS]
    ]


def _problem_violations(
    contract: Contract, operation: Mapping[str, Any], status: int, body: bytes
) -> list[tuple[str, str]]:
    """How a problem body departs from its operation's codes, its HTTP status and
    its code's row in `x-problem-registry`."""
    try:
        instance = json.loads(body)
    except ValueError:
        return []
    if not isinstance(instance, Mapping) or not isinstance(instance.get("code"), str):
        return []
    code = instance["code"]
    found: list[tuple[str, str]] = []
    common = contract.document.get("x-common-problem-codes", {}).get("codes", [])
    if code not in (*operation.get("x-problem-codes", ()), *common):
        found.append(("problem_code", f"{code} is not among the operation's codes"))
    if instance.get("status") != status:
        found.append(
            ("problem_status", f"body {instance.get('status')!r}, HTTP {status}")
        )
    row = contract.document.get("x-problem-registry", {}).get(code)
    if isinstance(row, Mapping):
        found += [
            (
                "problem_registry",
                f"{code}: {key} {instance.get(key)!r}, registry {row[key]!r}",
            )
            for key in ("status", "action")
            if key in row and instance.get(key) != row[key]
        ]
    return found


class Collector:
    """The running test's violations, and the request paths its marker exempts
    (`ALL` for every path, empty for none)."""

    ALL = "*"

    def __init__(self) -> None:
        self.violations: list[Violation] = []
        self.exempt: set[str] = set()
        self.checked = 0
        self.exempted = 0

    def reset(self, exempt: set[str] | None = None) -> None:
        self.violations.clear()
        self.exempt = set(exempt or ())
        self.checked = self.exempted = 0

    def record(
        self, method: str, path: str, response: httpx2.Response, body: bytes | None
    ) -> None:
        if contract_path(path) is None:
            return
        if self.ALL in self.exempt or path in self.exempt:
            self.exempted += 1
            return
        self.checked += 1
        self.violations.extend(
            check(
                method,
                path,
                response.status_code,
                response.headers,
                _decoded(response, body),
            )
        )


COLLECTOR = Collector()


def _decoded(response: httpx2.Response, body: bytes | None) -> bytes | None:
    """The body as the client reads it; None for an encoding the check does not
    decode."""
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if body is None or encoding == "identity":
        return body
    if encoding == "gzip":
        return gzip.decompress(body)
    if encoding == "deflate":
        return zlib.decompress(body)
    return None


class _CheckedStream(httpx2.SyncByteStream):
    def __init__(
        self, inner: Any, request: httpx2.Request, response: httpx2.Response
    ) -> None:
        self._inner, self._request, self._response = inner, request, response
        self._done = False

    def __iter__(self) -> Iterator[bytes]:
        chunks = []
        for chunk in self._inner:
            chunks.append(chunk)
            yield chunk
        self._finish(b"".join(chunks))

    def _finish(self, body: bytes | None) -> None:
        if not self._done:
            self._done = True
            COLLECTOR.record(
                self._request.method, self._request.url.path, self._response, body
            )

    def close(self) -> None:
        self._finish(None)
        self._inner.close()


class _AsyncCheckedStream(httpx2.AsyncByteStream):
    def __init__(
        self, inner: Any, request: httpx2.Request, response: httpx2.Response
    ) -> None:
        self._inner, self._request, self._response = inner, request, response
        self._done = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        chunks = []
        async for chunk in self._inner:
            chunks.append(chunk)
            yield chunk
        self._finish(b"".join(chunks))

    def _finish(self, body: bytes | None) -> None:
        if not self._done:
            self._done = True
            COLLECTOR.record(
                self._request.method, self._request.url.path, self._response, body
            )

    async def aclose(self) -> None:
        self._finish(None)
        await self._inner.aclose()


def _served(
    request: httpx2.Request, response: httpx2.Response, *, sync: bool
) -> httpx2.Response:
    """Record `response` now when its body is read, or once the client reads it."""
    if contract_path(request.url.path) is None:
        return response
    try:
        body = response.content
    except httpx2.ResponseNotRead:
        stream = _CheckedStream if sync else _AsyncCheckedStream
        response.stream = stream(response.stream, request, response)
        return response
    COLLECTOR.record(request.method, request.url.path, response, body)
    return response


@functools.cache
def install() -> None:
    """Wrap `httpx2.MockTransport`'s handle methods so every reply it serves is
    recorded. Idempotent."""
    sync_handle = httpx2.MockTransport.handle_request
    async_handle = httpx2.MockTransport.handle_async_request

    def handle_request(
        self: httpx2.MockTransport, request: httpx2.Request
    ) -> httpx2.Response:
        return _served(request, sync_handle(self, request), sync=True)

    async def handle_async_request(
        self: httpx2.MockTransport, request: httpx2.Request
    ) -> httpx2.Response:
        return _served(request, await async_handle(self, request), sync=False)

    httpx2.MockTransport.handle_request = handle_request
    httpx2.MockTransport.handle_async_request = handle_async_request
