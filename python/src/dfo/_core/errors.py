"""The errors and warnings a DFO client raises.

Each error class groups codes by what the caller does next. An error or warning the
client issues itself goes through `client_error` or `client_warning`, so its code, class
and retryable flag come from one row of the contract. Every message and `detail` drops
the characters that steer a terminal or reorder text, since both can quote the
server.
"""

import copy
import os
import sys
import warnings
from collections.abc import Hashable
from dataclasses import dataclass
from typing import Any, override

from dfo._core.base_error import DfoError, message_of, with_suffix
from dfo._core.text import printable
from dfo._core.types import Gap

# Warnings skip the frames under the package directory, so each names the caller's line.
_PACKAGE_PREFIX = os.path.dirname(os.path.dirname(__file__)) + os.sep


class InvalidRequestError(DfoError):
    """The request is malformed. The caller fixes it."""


class NotFoundError(DfoError):
    """A spec, version or other id is unknown. The caller checks it."""


class IncompleteAnswerError(DfoError):
    """A part of the question has no reading. The caller chooses or takes the rest.

    Attributes:
        answer: The answer whose fetch raised it, or None for a server refusal.
        gaps: The parts with no reading, each with its kind, message and options.
            Choose through `answer`, or fetch a candidate alone with
            `dfo.fetch(candidate.spec)`.
    """

    answer: Any = None
    gaps: tuple[Gap, ...] = ()


class DeclinedError(DfoError):
    """Search declined the question."""


class VersionUnavailableError(DfoError):
    """A stored version cannot be rebuilt. The caller takes the newest version.

    Attributes:
        newest_version: The version a rebuild of an expired one returned in its
            place, or None when none did.
    """

    newest_version: str | None = None


class AuthenticationError(DfoError):
    """A key is missing, unknown, revoked or expired. The caller logs in."""


class PermissionDeniedError(DfoError):
    """The key lacks a scope. The caller asks for it."""


class RateLimitError(DfoError):
    """The caller is over the rate limit after the client's retries. It waits."""


class QuotaExceededError(DfoError):
    """The caller is over the build quota. It waits for the reset."""


class ServerError(DfoError):
    """The server failed after the client's retries. The caller reports the trace id."""


class ContractError(DfoError):
    """A field the client acts on is missing or renamed. The caller upgrades.

    Attributes:
        pointer: The JSON Pointer, into the response body, of the member the
            client found missing or null, or None when no one member is at fault.
    """

    pointer: str | None = None


class NetworkError(DfoError, ConnectionError):
    """The connection failed. The caller retries later."""


class DfoTimeoutError(DfoError, TimeoutError):
    """A deadline passed. The caller extends the timeout or resumes."""


class DfoWarning(UserWarning):
    """The base of every warning a DFO client issues.

    `str` ends the message with its code in brackets, as in `The materialised
    frame holds zero observations. [empty_result]`, on a line of its own after a
    message of several lines. The trace id stays out, so the `warnings` module
    shows one text once however many responses carry it.

    Attributes:
        code: The client's own code from the contract's `warning-codes.json`, or
            the server's code for a `DataWarning` or `SearchWarning`.
        trace_id: For a `DataWarning` or `SearchWarning`, the trace id of the
            response that carried it, to quote when reporting it. None for any
            other warning.
    """

    def __init__(
        self, message: str, /, *, code: str | None = None, trace_id: str | None = None
    ) -> None:
        super().__init__(printable(message))
        self.code = code
        self.trace_id = trace_id

    @override
    def __str__(self) -> str:
        return with_suffix(message_of(self), [self.code] if self.code else [])

    @override
    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self)!r})"


class DataWarning(DfoWarning):
    """A warning the server attached to a dataset's manifest.

    Attributes:
        code: The warning code.
        severity: The server's severity for it.
    """

    def __init__(
        self, message: str, /, *, code: str, severity: str, trace_id: str | None = None
    ) -> None:
        super().__init__(message, code=code, trace_id=trace_id)
        self.severity = severity


class SearchWarning(DfoWarning):
    """A departure, skipped operation or default Search applied to an answer.

    Attributes:
        code: The warning or departure code, or None when the readings differ
            from the question in several ways.
    """


class DfoDeprecationWarning(DfoWarning, DeprecationWarning):
    """A call, or a route the server marked, that goes away in a later release."""


_STATUS_CLASSES: dict[int, type[DfoError]] = {
    401: AuthenticationError,
    403: PermissionDeniedError,
    404: NotFoundError,
    408: DfoTimeoutError,
    410: NotFoundError,
    429: RateLimitError,
}


def status_class(status: int | None) -> type[DfoError]:
    if status is None:
        return DfoError
    if (cls := _STATUS_CLASSES.get(status)) is not None:
        return cls
    if status >= 500:
        return ServerError
    if status >= 400:
        return InvalidRequestError
    return DfoError


@dataclass(frozen=True, slots=True)
class ClientCode[E: DfoError]:
    code: str
    error_class: type[E]
    retryable: bool


@dataclass(frozen=True, slots=True)
class WarningCode[W: DfoWarning]:
    code: str
    warning_class: type[W]


def client_error[E: DfoError](
    code: ClientCode[E],
    message: str,
    /,
    *,
    status: int | None = None,
    detail: str | None = None,
    trace_id: str | None = None,
    docs_url: str | None = None,
    retry_after: float | None = None,
    builtin: type[ValueError] | type[TypeError] | None = None,
) -> E:
    """Build the error for a condition the client detects itself. `builtin`,
    `ValueError` or `TypeError`, becomes a second base, so an `except` for it still
    catches the error."""
    cls = (
        code.error_class
        if builtin is None
        else _with_builtin(code.error_class, builtin)
    )
    return cls(
        message,
        code=code.code,
        status=status,
        detail=detail,
        trace_id=trace_id,
        retryable=code.retryable,
        docs_url=docs_url,
        retry_after=retry_after,
    )


_WITH_BUILTIN: dict[tuple[type[DfoError], type[Exception]], type[Any]] = {}


def _with_builtin[E: DfoError](cls: type[E], builtin: type[Exception], /) -> type[E]:
    if (cls, builtin) not in _WITH_BUILTIN:
        _WITH_BUILTIN[cls, builtin] = type(
            cls.__name__,
            (cls, builtin),
            {
                "__module__": cls.__module__,
                "__qualname__": cls.__qualname__,
                "__doc__": cls.__doc__,
                "__reduce__": _reduce_with_builtin,
                "_builtin_pair": (cls, builtin),
            },
        )
    return _WITH_BUILTIN[cls, builtin]


def _reduce_with_builtin(error: Any) -> tuple[Any, ...]:
    """Pickle the error as its pair of bases and arguments, since a class
    `_with_builtin` built is not a module attribute."""
    return (_revive_with_builtin, (*error._builtin_pair, error.args), error.__dict__)


def _revive_with_builtin(
    cls: type[DfoError], builtin: type[Exception], args: tuple[Any, ...], /
) -> DfoError:
    return _with_builtin(cls, builtin)(*args)


def recast[E: DfoError](
    error: DfoError, cls: type[E], /, *, message: str | None = None, **overrides: Any
) -> E:
    """Copy `error` as a `cls`, keeping every `DfoError` field `overrides` leaves out.

    A `message` of None keeps the error's message.
    """
    fields: dict[str, Any] = {
        "code": error.code,
        "status": error.status,
        "detail": error.detail,
        "trace_id": error.trace_id,
        "retryable": error.retryable,
        "problem": error.problem,
        "docs_url": error.docs_url,
        "retry_after": error.retry_after,
    }
    return cls(message_of(error) if message is None else message, **fields | overrides)


def with_hint[E: DfoError](error: E, /, *hints: str) -> E:
    """A copy of `error`, with its class and every attribute, whose message ends with
    `hints`, each a sentence."""
    hinted = copy.copy(error)
    hinted.args = (printable(f"{message_of(error).rstrip('. \n')}. {' '.join(hints)}"),)
    return hinted


def client_warning[W: DfoWarning](code: WarningCode[W], message: str, /) -> W:
    return code.warning_class(message, code=code.code)


# The hashes of the keys `warn_once` has seen, and the registry in which the `warnings`
# module records each warning text it has shown, which it would otherwise keep in the
# caller's module for good. At `_WARNED_MAX` entries each starts again, so a server that
# sends a new warning text with every response cannot grow either without bound. A
# warning seen before the restart can show once more.
_WARNED_MAX = 1024
_warned: set[int] = set()
_registry: dict[Any, Any] = {}


def warn(warning: Warning, /) -> None:
    """Issue `warning` against the first frame outside the client."""
    frame = sys._getframe(1)
    while frame.f_back is not None and frame.f_code.co_filename.startswith(
        _PACKAGE_PREFIX
    ):
        frame = frame.f_back
    if len(_registry) >= _WARNED_MAX:
        _registry.clear()
    warnings.warn_explicit(
        warning,
        type(warning),
        frame.f_code.co_filename,
        frame.f_lineno,
        module=frame.f_globals.get("__name__", "<string>"),
        registry=_registry,
    )


def warn_once(key: Hashable, warning: Warning, /) -> None:
    marker = hash(key)
    if marker in _warned:
        return
    if len(_warned) >= _WARNED_MAX:
        _warned.clear()
    _warned.add(marker)
    warn(warning)
