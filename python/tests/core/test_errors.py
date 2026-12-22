"""Tests for the error tree, the error map and codes, and the warning helpers."""

import ast
import builtins
import json
import pickle
import warnings
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import TypeAliasType, get_args

import httpx2
import pytest

import dfo
from dfo._config.credentials import render_credentials
from dfo._config.keys import ApiKey
from dfo._core import codes as _codes
from dfo._core import errors as _errors
from dfo._core.errors import (
    AuthenticationError,
    ClientCode,
    ContractError,
    DfoDeprecationWarning,
    DfoError,
    DfoTimeoutError,
    DfoWarning,
    IncompleteAnswerError,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    PermissionDeniedError,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    VersionNotPinnedError,
    VersionUnavailableError,
    WarningCode,
    recast,
    status_class,
    warn,
    warn_once,
    with_hint,
)
from dfo._core.raw_response import RawResponse
from dfo._core.refusals import error_class, problem_error
from dfo._core.types import FormatErrorReason
from dfo._datasets.bundle import BundleErrorReason
from dfo._datasets.v2 import _job_problem, v2_error
from dfo._generated.error_map import (
    ACTIONS,
    CLIENT_CODES,
    GAP_KINDS,
    REFUSAL_WITHOUT_CODE,
    WARNING_CODES,
)
from dfo._sync._http.transport import Transport
from dfo.errors import BundleError, FormatError
from tests._v2_bodies import NEVER_RETRIED
from tests.rule_vectors import CONTRACT

ORIGIN = "https://api.example.org"

# The contract README's table of actions and the class each maps to.
ACTION_CLASSES = {
    "fix_request": InvalidRequestError,
    "check_id": NotFoundError,
    "choose": IncompleteAnswerError,
    "ask_data_question": IncompleteAnswerError,
    "take_newest_version": VersionUnavailableError,
    "log_in": AuthenticationError,
    "request_scope": PermissionDeniedError,
    "stop": PermissionDeniedError,
    "wait": RateLimitError,
    "wait_for_reset": QuotaExceededError,
    "report": ServerError,
    "upgrade": ContractError,
    "extend_deadline": DfoTimeoutError,
}

_ROWS = json.loads((CONTRACT / "actions.json").read_text(encoding="utf-8"))["codes"]


_STATED = {"action": "retry", "retryable": True}


def _refused(code: str) -> DfoError:
    return problem_error(503, {"code": code, **_STATED}, reason="", origin=ORIGIN)


def _under_success(code: str) -> DfoError | None:
    request = httpx2.Request("GET", ORIGIN)
    with Transport(base_url=ORIGIN, api_key=False) as transport:
        return transport.success_problem(
            httpx2.Response(200, request=request), {"code": code, **_STATED}
        )


# Every way the client builds an error from a code a server can send, with a retry
# stated each time.
BUILDERS: dict[str, Callable[[str], DfoError | None]] = {
    "constructor": lambda code: DfoError("refused", code=code, retryable=True),
    "problem_error": _refused,
    "problem_error-fallback": lambda code: problem_error(
        503, None, reason="", origin=ORIGIN, fallback_code=code
    ),
    "success_problem": _under_success,
    "v2_error": lambda code: v2_error(_refused(code)),
    "job_problem": lambda code: _job_problem(
        {"problem": {"status": 503, "code": code, **_STATED}},
        httpx2.Response(200),
        ORIGIN,
    ),
    "recast": lambda code: recast(
        DfoError("refused", code=code), ServerError, retryable=True
    ),
    "with_hint": lambda code: with_hint(_refused(code), "Try again later."),
    "pickle": lambda code: pickle.loads(pickle.dumps(_refused(code))),
}


@pytest.mark.parametrize("code", NEVER_RETRIED)
@pytest.mark.parametrize("build", BUILDERS.values(), ids=BUILDERS)
def test_no_builder_makes_a_never_retried_code_retryable(
    build: Callable[[str], DfoError | None], code: str
) -> None:
    error = build(code)
    assert error is not None
    assert (error.code, error.retryable) == (code, False)
    # The same builder keeps the retry a server states for any other code.
    other = build("internal_error")
    assert other is not None
    assert (other.code, other.retryable) == ("internal_error", True)


def test_the_contract_lists_codes() -> None:
    assert _ROWS


@pytest.mark.parametrize("row", _ROWS, ids=[row["code"] for row in _ROWS])
def test_every_contract_code_has_its_class(row: dict[str, str]) -> None:
    # The status is one no row's class shares, so only the code can decide.
    assert error_class(row["code"], 418) is ACTION_CLASSES[row["action"]]
    assert GAP_KINDS.get(row["code"]) == row.get("gap_kind")


def test_the_map_holds_exactly_the_contract_codes() -> None:
    assert {row["code"]: row["action"] for row in _ROWS} == ACTIONS


def test_a_write_token_that_does_not_fit_stops_the_caller() -> None:
    body = {"code": "write_token_invalid", "detail": "Refused."}
    error = problem_error(403, body, reason="Forbidden", origin=ORIGIN)
    assert type(error) is PermissionDeniedError
    assert ACTIONS["write_token_invalid"] == "stop"


def test_every_contract_action_maps_to_a_class() -> None:
    schema = json.loads((CONTRACT / "actions.schema.json").read_text(encoding="utf-8"))
    actions = schema["properties"]["codes"]["items"]["properties"]["action"]["enum"]
    assert sorted(actions) == sorted(ACTION_CLASSES)


@pytest.mark.parametrize(
    ("status", "cls"),
    [
        (400, InvalidRequestError),
        (401, AuthenticationError),
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (408, DfoTimeoutError),
        (409, InvalidRequestError),
        (410, NotFoundError),
        (429, RateLimitError),
        (500, ServerError),
        (503, ServerError),
        (None, DfoError),
        (302, DfoError),
    ],
)
def test_an_unknown_code_maps_on_its_status(status: int | None, cls: type) -> None:
    assert error_class("no_such_code", status) is cls
    assert error_class(None, status) is cls


def test_the_standard_classes_are_also_builtin_errors() -> None:
    assert issubclass(NetworkError, ConnectionError)
    assert issubclass(DfoTimeoutError, TimeoutError)
    error = NetworkError("down", retryable=True)
    assert (str(error), error.retryable) == ("down", True)


def test_an_error_pickles_with_its_fields() -> None:
    error = problem_error(
        404, {"code": "spec_not_found", "detail": "Gone."}, reason="", origin=ORIGIN
    )
    copy = pickle.loads(pickle.dumps(error))
    assert (type(copy), copy.code, copy.status) == (
        NotFoundError,
        "spec_not_found",
        404,
    )


def test_a_version_not_pinned_error_pickles_with_its_held_until() -> None:
    error = _errors.client_error(_codes.VERSION_NOT_PINNED, "Pin it first.")
    error.held_until = date(2026, 12, 17)
    copy = pickle.loads(pickle.dumps(error))
    assert (type(copy), copy.code, copy.held_until) == (
        VersionNotPinnedError,
        "version_not_pinned",
        date(2026, 12, 17),
    )


# Each call that raised a builtin in 0.1.0, with the `DfoError` class it raises,
# the builtin that class subclasses, and its code.
_ONCE_BUILTIN = {
    "ref-member-kind": (
        lambda: dfo.DatasetRef((object(),)),  # ty: ignore[invalid-argument-type]
        InvalidRequestError,
        TypeError,
        "invalid_argument",
    ),
    "bundle-limit": (
        lambda: dfo.types.BundleLimits(max_zip_entries=0),
        InvalidRequestError,
        ValueError,
        "invalid_argument",
    ),
    "empty-key": (lambda: ApiKey(""), AuthenticationError, ValueError, "key_empty"),
    "key-not-a-string": (
        lambda: ApiKey(1),  # ty: ignore[invalid-argument-type]
        AuthenticationError,
        TypeError,
        "key_invalid",
    ),
    "profile-name": (
        lambda: render_credentials({"a b": {}}),
        InvalidRequestError,
        ValueError,
        "invalid_argument",
    ),
    "stored-key": (
        lambda: render_credentials({"default": {"key": 'a"b'}}),
        AuthenticationError,
        ValueError,
        "key_invalid",
    ),
    "raw-json": (
        lambda: RawResponse(200, {}, b"not json").json(),
        ContractError,
        ValueError,
        "unexpected_response",
    ),
}


@pytest.mark.parametrize(
    ("call", "cls", "builtin", "code"),
    _ONCE_BUILTIN.values(),
    ids=_ONCE_BUILTIN.keys(),
)
def test_a_call_that_raised_a_builtin_still_raises_one(
    call: Callable[[], object], cls: type[DfoError], builtin: type, code: str
) -> None:
    with pytest.raises(cls) as caught:
        call()
    assert isinstance(caught.value, builtin)
    assert caught.value.code == code
    # It shows, and pickles as, the class a caller imports.
    assert repr(caught.value).startswith(f"{cls.__name__}(")
    copy = pickle.loads(pickle.dumps(caught.value))
    assert (type(copy), copy.code, str(copy)) == (
        type(caught.value),
        code,
        str(caught.value),
    )


def test_a_body_without_json_uses_the_reason_phrase() -> None:
    error = problem_error(503, None, reason="Service Unavailable", origin=ORIGIN)
    assert (type(error), str(error), error.retryable) == (
        ServerError,
        "HTTP 503 with no refusal code. [refusal_without_code]",
        True,
    )
    assert (error.code, error.problem, error.docs_url) == (
        "refusal_without_code",
        None,
        None,
    )


@pytest.mark.parametrize(
    ("status", "cls"),
    [(401, AuthenticationError), (410, NotFoundError), (418, InvalidRequestError)],
)
def test_a_problem_document_without_a_code_takes_the_status_class(
    status: int, cls: type
) -> None:
    error = problem_error(status, {"title": "Refused"}, reason="", origin=ORIGIN)
    assert (type(error), error.code) == (cls, "refusal_without_code")


def test_a_body_with_error_and_retry_members_carries_no_code() -> None:
    body = {"error": "rate_limited", "retry": "do_not_retry", "detail": "Stop."}
    error = problem_error(429, body, reason="", origin=ORIGIN)
    assert (type(error), error.code, error.retryable) == (
        RateLimitError,
        "refusal_without_code",
        True,
    )


def test_warn_names_the_callers_line() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        warn(DfoWarning("look"))
    assert caught[0].filename == __file__


def test_warn_once_shows_a_key_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_errors, "_warned", set())
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        warn_once("k", DfoWarning("first"))
        warn_once("k", DfoWarning("second"))
        warn_once("j", DfoWarning("third"))
    assert [str(warning.message) for warning in caught] == ["first", "third"]


def test_warn_once_keeps_a_bounded_record(monkeypatch: pytest.MonkeyPatch) -> None:
    # The `warnings` registry counts too: under the default filter it records
    # every text shown, which it would keep in this module for good.
    monkeypatch.setattr(_errors, "_warned", set())
    monkeypatch.setattr(_errors, "_registry", {})
    monkeypatch.setattr(_errors, "_WARNED_MAX", 4)
    monkeypatch.delitem(globals(), "__warningregistry__", raising=False)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("default")
        for index in range(10):
            text = "x" * 5000 + str(index)
            warn_once(("x-dfo-warning", text), DfoWarning(text))
    assert len(caught) == 10
    assert len(_errors._warned) <= 4
    assert len(_errors._registry) <= 4
    assert len(globals().get("__warningregistry__", {})) <= 1  # its version


_CLIENT_ROWS = json.loads((CONTRACT / "client-codes.json").read_text(encoding="utf-8"))[
    "codes"
]
_CLIENT_CODES = {
    name: value for name, value in vars(_codes).items() if isinstance(value, ClientCode)
}
# A FormatError or BundleError sets its `code` to its `reason`, so these rows have
# no `dfo._core.codes` constant.
_REASON_CLASSES = {"FormatError", "BundleError"}
_SOURCE = Path(dfo.__file__).parent
_ERROR_CLASSES = {
    name
    for name, value in vars(_errors).items()
    if isinstance(value, type) and issubclass(value, DfoError)
}


def test_the_map_and_codes_hold_exactly_the_contract_client_codes() -> None:
    by_status = [row["code"] for row in _CLIENT_ROWS if row["class"] == "by_status"]
    assert by_status == [REFUSAL_WITHOUT_CODE]
    assert {
        row["code"]: (row["class"], row["retryable"])
        for row in _CLIENT_ROWS
        if row["class"] != "by_status"
    } == CLIENT_CODES
    assert {
        name: (code.code, code.error_class.__name__, code.retryable)
        for name, code in _CLIENT_CODES.items()
    } == {
        row["code"].upper(): (row["code"], row["class"], row["retryable"])
        for row in _CLIENT_ROWS
        if row["class"] != "by_status" and row["class"] not in _REASON_CLASSES
    }


@pytest.mark.parametrize(
    ("reasons", "name"),
    [(FormatErrorReason, "FormatError"), (BundleErrorReason, "BundleError")],
)
def test_a_reason_is_the_code_of_its_contract_row(
    reasons: TypeAliasType, name: str
) -> None:
    rows = {row["code"] for row in _CLIENT_ROWS if row["class"] == name}
    assert set(get_args(reasons.__value__)) == rows


def test_a_format_or_bundle_error_carries_its_reason_as_its_code() -> None:
    format_error = FormatError("repeated_spec_id", "/members/1", "twice")
    bundle_error = BundleError("no_descriptor", "no datapackage.json")
    assert (format_error.code, bundle_error.code) == (
        "repeated_spec_id",
        "no_descriptor",
    )
    assert (format_error.retryable, bundle_error.retryable) == (False, False)


def _raises() -> list[tuple[str, str, ast.Call]]:
    """Every call in the package that builds an error: where, the callee, the call."""
    calls = []
    for path in sorted(_SOURCE.rglob("*.py")):
        name = path.relative_to(_SOURCE).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id == "client_error" or node.func.id in _ERROR_CLASSES:
                calls.append((f"{name}:{node.lineno}", node.func.id, node))
    return calls


def _constant(call: ast.Call) -> str | None:
    """The `dfo._core.codes` constant a `client_error` call names, or None."""
    first = call.args[0] if call.args else None
    if isinstance(first, ast.Name) and first.id in _CLIENT_CODES:
        return first.id
    return None


def test_the_package_builds_errors() -> None:
    assert len(_raises()) > 50


# The builtin raises the package keeps, by file and enclosing function. Each is an
# internal check whose caller raises a `DfoError` in its place, a check of a
# value the client built itself, or a refusal the Python data model defines as a
# `TypeError`.
_BUILTIN_RAISES = {
    # `main` prints it and exits 1.
    ("_client/cli.py", "_cache_clear"),
    # Callers raise `FormatError` or `ContractError` in its place.
    ("_core/json_text.py", "_no_constant"),
    ("_core/json_text.py", "loads"),
    ("_core/json_text.py", "jcs_text"),
    ("_core/json_text.py", "_jcs_number"),
    ("_core/json_text.py", "_utf16"),
    # `cache_path` raises `InvalidRequestError` in its place.
    ("_config/paths.py", "_explicit_root"),
    # The cache skips an id that is not a server id; a download checks its digest
    # before it is stored.
    ("_datasets/cache.py", "file_entry"),
    ("_datasets/cache.py", "manifest_entry"),
    ("_datasets/cache.py", "put_bytes"),
    # A fetch records an aware time, and `put_bytes` passes on the naive refusal.
    ("_datasets/cache.py", "fetch_time_text"),
    # Members and row counts the client assembled itself.
    ("_datasets/dataset.py", "__post_init__"),
    ("_datasets/dataset.py", "build_dataset"),
    # Iteration, indexing and pickling refuse with the data model's TypeError.
    ("_datasets/dataset.py", "__iter__"),
    ("_datasets/dataset.py", "__getitem__"),
    ("_search/stat_vars.py", "__iter__"),
    ("_search/stat_vars.py", "__getitem__"),
    ("_config/keys.py", "__reduce__"),
}


def _builtin_raises() -> set[tuple[str, str]]:
    """Each file and function outside `dfo._sync` that raises a builtin
    `ValueError` or `TypeError`, or a builtin subclass of one."""
    builtin = {
        name
        for name, value in vars(builtins).items()
        if isinstance(value, type) and issubclass(value, ValueError | TypeError)
    }
    found = set()
    for path in sorted(_SOURCE.rglob("*.py")):
        name = path.relative_to(_SOURCE).as_posix()
        if name.startswith("_sync/"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if (
                    isinstance(node, ast.Raise)
                    and isinstance(node.exc, ast.Call)
                    and isinstance(node.exc.func, ast.Name)
                    and node.exc.func.id in builtin
                ):
                    found.add((name, function.name))
    return found


def test_a_public_call_raises_no_builtin_value_or_type_error() -> None:
    """Every fault in a caller's input or file raises a `DfoError`, so `except
    DfoError` catches it; only the raises listed above are builtin."""
    assert _builtin_raises() == _BUILTIN_RAISES


def test_every_client_raise_names_a_contract_code() -> None:
    """A raise takes its code and class from one row of `client-codes.json`.

    `client_error` takes a `dfo._core.codes` constant, never a string. A class built by
    name outside `dfo._core.errors` must carry a refusal's code (`code=<error>.code`),
    or a code the contract maps to that class in `actions.json`, so no raise can set
    a code the contract lacks, or none at all.
    """
    problems = []
    for where, callee, call in _raises():
        if callee == "client_error":
            if _constant(call) is None:
                problems.append(f"{where}: client_error takes no contract constant")
            continue
        if where.startswith("_core/errors.py:"):
            continue
        code = next((kw.value for kw in call.keywords if kw.arg == "code"), None)
        if isinstance(code, ast.Constant) and isinstance(code.value, str):
            mapped = error_class(code.value, None)
            if code.value in ACTIONS and mapped.__name__ == callee:
                continue
        if not (isinstance(code, ast.Attribute) and code.attr == "code"):
            problems.append(f"{where}: {callee} built without client_error")
    assert problems == []


def test_every_contract_client_code_is_raised() -> None:
    used = {
        _constant(call) for _, callee, call in _raises() if callee == "client_error"
    }
    assert sorted(set(_CLIENT_CODES) - used) == []


@pytest.mark.parametrize(
    ("code", "retryable"),
    [(_codes.DIGEST_MISMATCH, False), (_codes.DOWNLOAD_FAILED, True)],
)
def test_a_client_error_takes_its_rows_class_and_flag(
    code: ClientCode[ServerError], retryable: bool
) -> None:
    error = _errors.client_error(code, "bad bytes", status=200)
    assert (type(error), error.code, error.status, error.retryable) == (
        ServerError,
        code.code,
        200,
        retryable,
    )


@pytest.mark.parametrize("code", _CLIENT_CODES.values(), ids=lambda code: code.code)
def test_a_client_error_prints_its_code(code: ClientCode[DfoError]) -> None:
    error = _errors.client_error(code, "Bad input.")
    assert str(error) == f"Bad input. [{code.code}]"
    assert repr(error) == f"{code.error_class.__name__}('Bad input. [{code.code}]')"


# One code per action, so every error class a refusal maps to is covered.
_ACTION_CODES = {row["action"]: row["code"] for row in reversed(_ROWS)}


@pytest.mark.parametrize("action", sorted(_ACTION_CODES))
def test_a_refusal_prints_its_code_and_trace_id(action: str) -> None:
    code = _ACTION_CODES[action]
    body = {"code": code, "detail": "Refused.", "trace_id": "4f2a91c0"}
    error = problem_error(400, body, reason="Bad Request", origin=ORIGIN)
    assert type(error) is ACTION_CLASSES[action]
    assert str(error) == f"Refused. [{code} trace=4f2a91c0]"


@pytest.mark.parametrize(
    ("message", "fields", "shown"),
    [
        ("Gone.", {}, "Gone."),
        ("Gone.", {"trace_id": "t1"}, "Gone. [trace=t1]"),
        ("Gone.\n  Try again.", {"code": "x_gone"}, "Gone.\n  Try again.\n[x_gone]"),
    ],
    ids=["neither", "trace-only", "several-lines"],
)
def test_an_error_prints_what_it_has(
    message: str, fields: dict[str, str], shown: str
) -> None:
    error = DfoError(message, **fields)
    assert str(error) == shown
    assert str(_errors.recast(error, ServerError)) == shown


_WARNING_ROWS = json.loads(
    (CONTRACT / "warning-codes.json").read_text(encoding="utf-8")
)["codes"]
_WARNING_CODES = {
    name: value
    for name, value in vars(_codes).items()
    if isinstance(value, WarningCode)
}
# The classes of the warnings the client issues itself, and the row type: only
# `client_warning` builds the first, and only `dfo._core.codes` the second.
_OWN_WARNING_BUILDERS = frozenset(
    {"DfoWarning", "DfoDeprecationWarning", "WarningCode"}
)
_BUILDERS = frozenset({"_core/errors.py", "_core/codes.py"})


def test_the_map_and_codes_hold_exactly_the_contract_warning_codes() -> None:
    assert {row["code"]: row["class"] for row in _WARNING_ROWS} == WARNING_CODES
    assert {
        name: (code.code, code.warning_class.__name__)
        for name, code in _WARNING_CODES.items()
    } == {row["code"].upper(): (row["code"], row["class"]) for row in _WARNING_ROWS}


def test_every_client_warning_names_a_contract_code() -> None:
    """A warning of the client's own takes its code and class from one row.

    Only `client_warning` builds one, from a `WarningCode` in `dfo._core.codes`, so
    no warning can carry a code `warning-codes.json` lacks, and every row is used.
    """
    problems = []
    used = set()
    for path in sorted(_SOURCE.rglob("*.py")):
        name = path.relative_to(_SOURCE).as_posix()
        if name in _BUILDERS:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name) and node.id in _WARNING_CODES:
                used.add(node.id)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in _OWN_WARNING_BUILDERS
            ):
                problems.append(f"{name}:{node.lineno}: builds {node.func.id}")
    assert problems == []
    assert sorted(set(_WARNING_CODES) - used) == []


def test_a_client_warning_takes_its_rows_class() -> None:
    warning = _errors.client_warning(_codes.ROUTE_DEPRECATED, "going")
    assert (type(warning), warning.code, str(warning)) == (
        DfoDeprecationWarning,
        "route_deprecated",
        "going [route_deprecated]",
    )


_PROXY_ROWS = json.loads((CONTRACT / "proxy-codes.json").read_text(encoding="utf-8"))[
    "codes"
]


@pytest.mark.parametrize("row", _PROXY_ROWS, ids=[row["code"] for row in _PROXY_ROWS])
def test_a_proxy_refusal_keeps_its_code_and_takes_its_class(
    row: dict[str, object],
) -> None:
    status = row["status"]
    assert isinstance(status, int)
    body = {"code": row["code"], "retryable": True, "detail": "Wait."}
    error = problem_error(status, body, reason="", origin=ORIGIN)
    code = str(row["code"])
    if code in ACTIONS:
        expected = ACTION_CLASSES[ACTIONS[code]]
    elif "class" in row:
        expected = {cls.__name__: cls for cls in ACTION_CLASSES.values()}[
            str(row["class"])
        ]
    else:
        expected = status_class(status)
    assert (type(error), error.code, error.retryable) == (expected, code, True)


def test_a_retired_route_raises_a_contract_error_whatever_its_status() -> None:
    body = {"code": "route_removed", "detail": "Gone."}
    error = problem_error(410, body, reason="Gone", origin=ORIGIN)
    assert type(error) is ContractError


def test_a_derive_step_refusal_keeps_its_cause_in_the_problem() -> None:
    body = {
        "type": "/v2/problems/derive_step_invalid",
        "status": 422,
        "code": "derive_step_invalid",
        "action": "fix_request",
        "detail": "Step 2 has no such column.",
        "cause": "derive_column_unknown",
    }
    error = problem_error(422, body, reason="Unprocessable", origin=ORIGIN)
    assert type(error) is InvalidRequestError
    assert error.code == "derive_step_invalid"
    assert error.problem is not None
    assert error.problem["cause"] == "derive_column_unknown"


def test_an_unsupported_media_type_is_the_callers_to_fix() -> None:
    body = {"code": "unsupported_media_type", "detail": "Send application/json."}
    error = problem_error(415, body, reason="Unsupported", origin=ORIGIN)
    assert (type(error), error.status) == (InvalidRequestError, 415)


@pytest.mark.parametrize(
    ("members", "message"),
    [
        ({"parameter": "axis"}, "Unknown axis at ?axis [request_invalid]"),
        (
            {"parameter": "axis", "pointer": "/a"},
            "Unknown axis at /a [request_invalid]",
        ),
        ({"detail": "Unknown ?axis.", "parameter": "axis"}, None),
    ],
    ids=["query-parameter", "pointer-outranks", "already-named"],
)
def test_a_refusal_names_the_query_parameter_its_problem_names(
    members: dict[str, str], message: str | None
) -> None:
    body = {"code": "request_invalid", "detail": "Unknown axis", **members}
    error = problem_error(400, body, reason="Bad Request", origin=ORIGIN)
    assert str(error) == (message or "Unknown ?axis. [request_invalid]")


_ERRORS_DOC = Path(__file__).parents[2] / "docs" / "errors.md"


def _doc_table(heading: str) -> list[list[str]]:
    """The cells of the first table under `heading` in docs/errors.md, header and
    rule left out, each cell stripped of its backticks."""
    text = _ERRORS_DOC.read_text(encoding="utf-8").split(f"\n{heading}\n", 1)[1]
    lines = text.splitlines()
    first = next(index for index, line in enumerate(lines) if line.startswith("|"))
    rows = []
    for line in lines[first + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(
            [cell.strip().replace("`", "") for cell in line.strip("|").split("|")]
        )
    return rows


def test_the_errors_doc_lists_each_server_code_under_its_class() -> None:
    documented = {
        cls: set(codes.split(", ")) for cls, codes in _doc_table("### Server codes")
    }
    mapped: dict[str, set[str]] = {}
    for code in {*ACTIONS, *(row["code"] for row in _PROXY_ROWS)}:
        mapped.setdefault(error_class(code, None).__name__, set()).add(code)
    assert documented == mapped


def test_the_errors_doc_lists_each_client_and_warning_code() -> None:
    client = {
        code: (cls, retryable)
        for code, cls, retryable, _ in _doc_table("### Client codes")
    }
    assert client == {
        row["code"]: (
            "by status" if row["class"] == "by_status" else row["class"],
            {True: "yes", False: "no", "by_status": "by status"}[row["retryable"]],
        )
        for row in _CLIENT_ROWS
    }
    warnings_ = {code: cls for code, cls, _ in _doc_table("### Warnings")}
    assert warnings_ == {row["code"]: row["class"] for row in _WARNING_ROWS}
