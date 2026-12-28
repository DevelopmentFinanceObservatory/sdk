"""The one seam every reply a test serves passes through, and the check it applies.

`install` notes each reply as the client's connection pool receives it, before any
check of the client's own, and wraps `_send` of the async and sync transports, the
one method every request passes through, to check it. So each reply the client
receives from a test's double to a path under `/v2`, `/v` or `/internal`, one the
client then refuses included, is checked against the strict contract in
`contract/v2/openapi.strict.json`, however the double was made:

- the operation, by method and path template (the template with the most literal
  segments wins);
- the status, among the operation's declared responses; a status of 400 or above
  that only `default` covers is a violation;
- the media type, among that status's `content`;
- a JSON body (`application/json` or any `+json` type) against the declared
  schema under JSON Schema 2020-12, formats unchecked;
- the declared response headers: present when marked `required` and not in
  `UNREAD_HEADERS`, or when named in `SDK_READ_HEADERS`, and matching their schema
  when present;
- a problem: its code among the operation's `x-problem-codes` and the document's
  `x-common-problem-codes`, its `status` equal to the HTTP status, and a code in
  `x-problem-registry` against that code's status and action.

A path whose first segment is `v2`, `v` or `internal` is checked as it is, and
any other path from its first `v2` segment, so a client whose v2 base URL sits
under a prefix (`/w/run/v2`) is checked too. The body is checked as the client
read it, decoded. When `_send` raises on a reply (a 2xx past its size limit, a body
that does not decode or breaks off, a `Location` that is no URL), the body is
checked only where the double gave it whole. A redirect or refusal past the
client's size limit keeps no body, which is a `body_too_large` violation.

The body of each component write the client sends is checked too, by media type
and against the operation's request schema, so a double cannot accept a body the
API refuses. No marker exempts a request.

A test that serves a reply off the contract on purpose (a status or enum value
the client must tolerate, a malformed body, a truncated reply) carries
`@pytest.mark.off_contract("<reason>", paths=(...))`, naming the requests it
exempts as shell patterns over `"METHOD path"` (`"PATCH /v2/components/*"`), or
`paths="*"` for every reply of the test. A pattern spells out its method and the
start of its first path segment, so none covers every request without saying `"*"`.
Several markers on one test add up. `tests/conftest.py` installs the seam and
fails a test with violations at teardown.
"""

import fnmatch
import functools
import inspect
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx2
import jsonschema

from dfo._http import transport as async_transport
from dfo._sync._http import transport as sync_transport

STRICT_CONTRACT = (
    Path(__file__).resolve().parents[2] / "contract" / "v2" / "openapi.strict.json"
)
# The first path segments a checked reply's path starts from.
SCOPED_ROOTS = ("v2", "v", "internal")
MODES = frozenset({"off", "report", "enforce"})
# The start of a marker's pattern: a method and a path segment, neither a wildcard.
_NAMED_REQUEST = re.compile(r"[A-Z]+ /\w")
_MAX_SCHEMA_ERRORS = 5
# The declared response headers the SDK reads on a scoped route, with the statuses
# it reads each on, which a reply must send where its route declares them:
# `Location` on a redirect, `Retry-After` on an error it may retry.
SDK_READ_HEADERS: dict[str, range] = {
    "Location": range(300, 400),
    "Retry-After": range(400, 600),
}
# The headers the contract requires and the SDK reads nothing from, with the
# statuses, which a double may leave out: no test's result can turn on them. Every
# other required header must be sent. `test_replies.py` finds each place the source
# names one of these headers, and fails on a read it does not list.
UNREAD_HEADERS: dict[str, range] = {
    "Cache-Control": range(200, 600),
    "WWW-Authenticate": range(401, 402),
    "Content-Location": range(200, 201),
    "Location": range(201, 203),
    "Retry-After": range(202, 203),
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


@functools.cache
def strict_contract() -> Contract:
    """The strict contract the copy in `contract/` holds, as it is."""
    document = json.loads(STRICT_CONTRACT.read_text(encoding="utf-8"))
    return Contract(document)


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


def check_request(
    method: str,
    path: str,
    headers: httpx2.Headers | Mapping[str, str],
    body: bytes,
    *,
    contract: Contract | None = None,
) -> list[Violation]:
    """Every way the body of `method path`, a write under `/v2/components`, breaks
    the request schema of `contract`, by default the strict one, an absent body the
    operation requires included. Any other request gives no violations."""
    contract = contract or strict_contract()
    if (scoped := contract_path(path)) is None:
        return []
    matched = contract.match(scoped)
    if matched is None or not matched[0].startswith("/v2/components"):
        return []
    template, item = matched
    operation = item.get(method.lower())
    if not isinstance(operation, Mapping) or "requestBody" not in operation:
        return []
    operation_id = operation.get("operationId") or f"{method.upper()} {template}"
    declared = contract.resolve(operation["requestBody"])
    content = declared["content"]
    media = _media_type(httpx2.Headers(headers))
    if not body:
        required = declared.get("required")
        found = [("request_body_missing", template)] if required else []
    elif media not in content:
        found = [("request_content_type", f"{media}; declared: {', '.join(content)}")]
    else:
        try:
            instance = json.loads(body)
        except ValueError as error:
            found = [("request_not_json", str(error))]
        else:
            validator = contract.validator(content[media]["schema"])
            found = [
                ("request_schema", f"{error.json_path}: {_explain(error)}")
                for error in validator.iter_errors(instance)
            ][:_MAX_SCHEMA_ERRORS]
    return [
        Violation(operation_id, 0, kind, detail, method.upper(), path)
        for kind, detail in found
    ]


def _header_violations(
    contract: Contract, entry: Mapping[str, Any], headers: httpx2.Headers, status: int
) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, raw in entry.get("headers", {}).items():
        spec = contract.resolve(raw)
        value = headers.get(name)
        if value is None:
            required = spec.get("required") and status not in _UNREAD.get(
                name.lower(), ()
            )
            if required or status in _SDK_READ.get(name.lower(), ()):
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
_UNREAD = {name.lower(): statuses for name, statuses in UNREAD_HEADERS.items()}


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
        if head:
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
    """The running test's violations, and the requests its marker exempts: each a
    shell pattern over `"METHOD path"`, such as `"PATCH /v2/components/*"`; `ALL`
    for every request, none for no marker."""

    ALL = "*"

    def __init__(self) -> None:
        self.violations: list[Violation] = []
        self.exempt: set[str] = set()
        self.live = False
        self.checked = 0
        self.exempted = 0

    def reset(self, exempt: set[str] | None = None, *, live: bool = False) -> None:
        """Start a test; a `live` test talks to a running service and is left
        unchecked."""
        self.violations.clear()
        self.exempt = set(exempt or ())
        self.live = live
        self.checked = self.exempted = 0

    def record_request(self, request: httpx2.Request) -> None:
        """Check the body `request` sends. No exemption applies to it."""
        if not self.live:
            self.violations.extend(
                check_request(
                    request.method, request.url.path, request.headers, request.content
                )
            )

    def record(
        self,
        method: str,
        path: str,
        response: httpx2.Response,
        body: bytes | None,
        *,
        past_limit: int = 0,
    ) -> None:
        """Check `response` to `method path`, unless exempt. `body` is None when it
        was not read, and `past_limit` is the size, in bytes, of one the client
        dropped for passing its limit."""
        if self.live or contract_path(path) is None:
            return
        if any(
            fnmatch.fnmatchcase(f"{method} {path}", pattern) for pattern in self.exempt
        ):
            self.exempted += 1
            return
        self.checked += 1
        status = response.status_code
        self.violations.extend(check(method, path, status, response.headers, body))
        if past_limit:
            detail = f"{past_limit} bytes or more, past the client's limit"
            self.violations.append(
                Violation("", status, "body_too_large", detail, method, path)
            )


COLLECTOR = Collector()


def exemptions(reason: str, *, paths: str | Sequence[str] = ()) -> set[str]:
    """The requests an `off_contract` marker with these arguments exempts.

    Raises:
        ValueError: `reason` is blank, or `paths` is neither `"*"` nor a sequence of
            `"METHOD path"` patterns, each with its method and the start of its
            first path segment spelled out.
    """
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("needs a reason string")
    if paths == Collector.ALL:
        return {Collector.ALL}
    if (
        isinstance(paths, str)
        or not paths
        or not all(_NAMED_REQUEST.match(path) for path in paths)
    ):
        raise ValueError(
            'needs paths: the requests it exempts, as "METHOD /path" patterns whose '
            'method and first segment are no wildcard, or "*" for every reply of the '
            "test"
        )
    return set(paths)


# The request extension that holds its reply as the pool received it, with the body
# the double gave whole, or None for a body still to be read from its stream.
_RECEIVED = "dfo.tests.received"


def _note(response: httpx2.Response) -> None:
    response.request.extensions[_RECEIVED] = response, _held(response)


async def _async_note(response: httpx2.Response) -> None:
    _note(response)


def _held(response: httpx2.Response) -> bytes | None:
    try:
        return response.content
    except httpx2.ResponseNotRead:
        return None


def _record_refused(request: httpx2.Request) -> None:
    """Record the reply to `request` that made `_send` raise, if one arrived."""
    if (received := request.extensions.pop(_RECEIVED, None)) is not None:
        COLLECTOR.record(request.method, request.url.path, *received)


def _record_read(request: httpx2.Request, response: httpx2.Response) -> None:
    """Record the reply to `request` that `_send` returned. One past the client's
    size limit arrived with a body and keeps an empty one."""
    _, held = request.extensions.pop(_RECEIVED, (response, None))
    body = response.content
    arrived = len(held) if held is not None else response.num_bytes_downloaded
    past_limit = 0 if body else arrived
    COLLECTOR.record(
        request.method,
        request.url.path,
        response,
        None if past_limit else body,
        past_limit=past_limit,
    )


def _receiving(send: Any) -> Any:
    """`send`, a client transport's `_send`, with every reply it receives recorded,
    whether it returns the reply or raises on it."""
    if inspect.iscoroutinefunction(send):

        async def async_send(
            self: Any, request: httpx2.Request, *args: Any, **kwargs: Any
        ) -> httpx2.Response:
            COLLECTOR.record_request(request)
            try:
                response = await send(self, request, *args, **kwargs)
            except BaseException:
                _record_refused(request)
                raise
            _record_read(request, response)
            return response

        return async_send

    def sync_send(
        self: Any, request: httpx2.Request, *args: Any, **kwargs: Any
    ) -> httpx2.Response:
        COLLECTOR.record_request(request)
        try:
            response = send(self, request, *args, **kwargs)
        except BaseException:
            _record_refused(request)
            raise
        _record_read(request, response)
        return response

    return sync_send


def _noting(build: Any, note: Any) -> Any:
    """`build`, a connection pool's `_build`, whose client calls `note` on each
    response before any hook of its own."""

    def built(self: Any) -> Any:
        client = build(self)
        hooks = client.event_hooks
        client.event_hooks = {**hooks, "response": [note, *hooks["response"]]}
        return client

    return built


@functools.cache
def install() -> None:
    """Have every client pool built afterwards note its replies, and wrap `_send` of
    the async and sync client transports, the one method every request the client
    sends passes through, so every reply the client receives is recorded, however
    the test made it. Idempotent."""
    for module, transport, note in (
        (async_transport, async_transport.AsyncTransport, _async_note),
        (sync_transport, sync_transport.Transport, _note),
    ):
        module._Pool._build = _noting(module._Pool._build, note)
        transport._send = _receiving(transport._send)
