"""How a server refusal maps to its error class, and the trace id an error has.

A body that parses as a JSON object is read as a problem document, whatever its media
type. A code maps through the contract's `actions.json`, else through its
`proxy-codes.json` row, else on the HTTP status. A missing or malformed code becomes
`refusal_without_code`.

Every JSON body the client reads, success or refusal, has the key its request carried
replaced by `[redacted]` before any member reaches an error, a warning or a dataset.

An error or warning about a response the client read carries that response's trace id.
`answer_declined` and `answer_incomplete` carry the one of the Search response that gave
the answer. Any other client error describes the caller's input or a storage-host fetch
and carries none.
"""

import re
from collections.abc import Generator
from contextlib import contextmanager
from typing import assert_never

import httpx2

from dfo._core.codes import CONTRACT_VIOLATION, UNEXPECTED_RESPONSE
from dfo._core.errors import (
    AuthenticationError,
    ContractError,
    DfoError,
    DfoTimeoutError,
    IncompleteAnswerError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    VersionUnavailableError,
    recast,
    status_class,
)
from dfo._core.json_text import loads
from dfo._core.text import (
    capped,
    is_token,
    redacted,
    redacted_json,
    same_origin_url,
)
from dfo._generated.error_map import (
    ACTIONS,
    PROXY_CLASSES,
    PROXY_STATUSES,
    REFUSAL_WITHOUT_CODE,
    Action,
)

TRACE_HEADER = "x-dfo-trace-id"

_RESPONSE_CODES = frozenset({UNEXPECTED_RESPONSE.code, CONTRACT_VIOLATION.code})

# Other text in a refusal code's place is no code. The longest code the contract names
# has 35 characters.
CODE_MAX_LENGTH = 64
CODE = re.compile(rf"[a-z][a-z0-9_]{{0,{CODE_MAX_LENGTH - 1}}}")

# Statuses worth another attempt when the body does not say `retryable`.
_RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})

# The contract maps this code to "upgrade", which fits a route the client wraps. On a
# raw request the caller chose the method.
_METHOD_NOT_ALLOWED = "method_not_allowed"


def error_class(code: str | None, status: int | None) -> type[DfoError]:
    """Return the class for a refusal, from its code's action, else from the class or
    the status the website proxy's row for its code gives, else from `status`."""
    if code is not None and (action := ACTIONS.get(code)) is not None:
        return _class_for_action(action)
    if code is not None and (name := PROXY_CLASSES.get(code)) is not None:
        return _PROXY_CLASSES[name]
    if code is not None and (proxy_status := PROXY_STATUSES.get(code)) is not None:
        return status_class(proxy_status)
    return status_class(status)


def maps_to_class(code: str) -> bool:
    """Whether the contract maps `code` to a class whatever the status."""
    return code in ACTIONS or code in PROXY_STATUSES


# The classes a proxy row's `class` may name: the ones an action raises.
_PROXY_CLASSES: dict[str, type[DfoError]] = {
    cls.__name__: cls
    for cls in (
        InvalidRequestError,
        NotFoundError,
        IncompleteAnswerError,
        VersionUnavailableError,
        AuthenticationError,
        PermissionDeniedError,
        RateLimitError,
        QuotaExceededError,
        ServerError,
        ContractError,
        DfoTimeoutError,
    )
}


# One return per action keeps the match exhaustive, so ty fails on a new action.
def _class_for_action(action: Action) -> type[DfoError]:  # noqa: PLR0911
    match action:
        case "fix_request":
            return InvalidRequestError
        case "check_id":
            return NotFoundError
        case "choose" | "ask_data_question":
            return IncompleteAnswerError
        case "take_newest_version":
            return VersionUnavailableError
        case "log_in":
            return AuthenticationError
        case "request_scope" | "stop":
            return PermissionDeniedError
        case "wait":
            return RateLimitError
        case "wait_for_reset":
            return QuotaExceededError
        case "report":
            return ServerError
        case "upgrade":
            return ContractError
        case "extend_deadline":
            return DfoTimeoutError
        case _:
            assert_never(action)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _token(value: object) -> str | None:
    return value if isinstance(value, str) and is_token(value) else None


def _at_field(message: str, field: str | None) -> str:
    """`message` naming the field at `pointer` (a body member) or `parameter` (a query
    parameter)."""
    if field is None or field in message:
        return message
    return f"{message.rstrip('.')} at {field}"


def json_body(response: httpx2.Response) -> object:
    if not response.content:
        return None
    try:
        body = loads(response.content)
    except ValueError:  # not UTF-8 JSON, or nested past JSON_MAX_DEPTH
        return None
    return redacted_json(body, sent_key(response))


def sent_key(response: httpx2.Response) -> str | None:
    authorization = response.request.headers.get("authorization", "")
    scheme, _, credential = authorization.partition(" ")
    return credential if scheme.lower() == "bearer" and credential else None


def _trace_token(value: object, response: httpx2.Response) -> str | None:
    if (token := _token(value)) is None:
        return None
    key = sent_key(response)
    return None if key and key in token else token


def trace_header(response: httpx2.Response) -> str | None:
    return _trace_token(response.headers.get(TRACE_HEADER), response)


def trace_id_of(response: httpx2.Response, body: object = None) -> str | None:
    """A response's trace id, from the body's `trace_id`, else the `x-dfo-trace-id`
    header, else None.

    Pass `body` when it is already decoded.
    """
    if body is None:
        body = json_body(response)
    found = body.get("trace_id") if isinstance(body, dict) else None
    return _trace_token(found, response) or trace_header(response)


@contextmanager
def describing(trace_id: str | None) -> Generator[None]:
    """Give `trace_id` to an error raised inside that describes the response it names,
    unless the error has a trace id already.

    A `DataWarning` or `SearchWarning` is built with its response's trace id, so it
    passes through untouched.
    """
    try:
        yield
    except DfoError as error:
        if error.trace_id is None and error.code in _RESPONSE_CODES:
            error.trace_id = trace_id
        raise


def problem_error(
    status: int,
    body: object,
    *,
    reason: str,
    origin: str,
    retry_after: float | None = None,
    trace_id: str | None = None,
    route: str | None = None,
    v2: bool = False,
    key: str | None = None,
) -> DfoError:
    """Build the error for a refused response.

    A problem document's `retryable` outranks the status, but a code whose action is
    `wait_for_reset` is never retryable. A 404 whose body has no code matched no route,
    so the message names `route` and points at `base_url`. Every `/v2` problem has an
    `action`, so under `v2` a 404 without one came from a server that does not serve
    `/v2`. `trace_id` is the header's, used when the body has none, and `key` is
    replaced by `[redacted]` wherever the text quotes it.
    """
    problem = body if isinstance(body, dict) else None
    if problem is not None and key:
        problem = redacted_json(problem, key)
    code = text = page = pointer = None
    retryable = status in _RETRYABLE_STATUSES
    if problem is not None:
        code = _text(problem.get("code"))
        text = (
            _text(problem.get("detail"))
            or _text(problem.get("title"))
            or _text(problem.get("error"))
        )
        if code is not None and not CODE.fullmatch(code):
            text = text or code
            code = None
        pointer = _text(problem.get("pointer"))
        if (parameter := _text(problem.get("parameter"))) is not None:
            pointer = pointer or f"?{parameter}"
        trace_id = _token(problem.get("trace_id")) or trace_id
        if isinstance(flag := problem.get("retryable"), bool):
            retryable = flag
        if type_ := _text(problem.get("type")):
            page = same_origin_url(type_, origin)
    if text is not None:
        text = redacted(text, key)
    if code is None:
        lead = f"HTTP {status} with no refusal code"
        detail = f"{lead}: {text}" if text else f"{lead}."
        shown = f"{lead}: {capped(text)}" if text else f"{lead}."
    else:
        detail = text
        # The key goes before the cut, which could otherwise leave part of it.
        shown = capped(redacted(text or reason or f"HTTP {status}", key))
    message = _at_field(shown, pointer and capped(pointer))
    if route is not None and status == 404:
        if v2 and (problem is None or "action" not in problem):
            message = (
                f"{message.rstrip('.')}. {route} matched no route, so the server may "
                "not serve /v2; check base_url"
            )
        elif code in (None, REFUSAL_WITHOUT_CODE):
            message = f"{message.rstrip('.')}. {route} matched no route; check base_url"
    message = redacted(message, key)
    error = error_class(code, status)(
        message,
        code=code or REFUSAL_WITHOUT_CODE,
        status=status,
        detail=detail,
        trace_id=trace_id,
        retryable=retryable,
        problem=problem,
        docs_url=page,
        retry_after=retry_after,
    )
    return error


def caller_refusal(error: DfoError) -> DfoError:
    """The error a raw request raises for `error`. A refused method is the caller's to
    fix and becomes an `InvalidRequestError`."""
    if error.code != _METHOD_NOT_ALLOWED or isinstance(error, InvalidRequestError):
        return error
    return recast(error, InvalidRequestError)
