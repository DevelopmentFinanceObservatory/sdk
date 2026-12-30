"""A search by publisher series codes: the body it posts and the checks on Search's
answer.

`parts_body` builds one part per code, so each code answers on its own, and
`held_code_gap` tells whether a definite part read from a code is that code's
series alone.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from dfo._core.codes import CONTRACT_VIOLATION, INVALID_ARGUMENT
from dfo._core.errors import client_error
from dfo._core.text import WHITESPACE, cited
from dfo._core.types import Gap, Notice, Part, Window
from dfo._datasets.build import Entities, listed_entities, scope
from dfo._datasets.edits import V2_ROLES
from dfo._generated.role_keys import FLOW_KEYS, ROLE_KEYS

# The warning Search gives a `time_text` it cannot read, which then reads every year.
_TIME_TEXT_NOT_PARSED = "time_text_not_parsed"


def parts_body(
    codes: object,
    *,
    variable: object = None,
    entities: Entities | None = None,
    window: Window | None = None,
    open_roles: object = None,
    source: object = None,
) -> dict[str, Any]:
    """The body of a search by series codes: one separate part per code, each
    carrying the same variable words, entities, years and source.

    Raises:
        InvalidRequestError: An argument breaks its rule (`invalid_argument`).
            No request is sent.
    """
    asked = checked_codes(codes)
    words = _text("variable", variable)
    shared: dict[str, Any] = {}
    if entities is not None:
        shared["entities"] = _entities(entities)
    if window is not None:
        time_text = _time_text(window)
        if time_text is not None:
            shared["time"] = time_text
    if open_roles is not None:
        shared["open_roles"] = _open_roles(open_roles)
    if source is not None:
        shared["sources"] = [{"text": _text("source", source)}]
    parts = [
        {
            "text": words or code,
            "code": code,
            "separate": True,
            **shared,
        }
        for code in asked
    ]
    return {"parts": parts}


def checked_codes(codes: object) -> list[str]:
    """The codes a search asks for, each without the surrounding white space
    `WHITESPACE` lists, as both clients trim it.

    Raises:
        InvalidRequestError: `codes` is a string, not a non-empty list or tuple
            of non-empty strings, or names one code twice, compared upper-cased
            as Search compares them (`invalid_argument`).
    """
    if isinstance(codes, str):
        raise client_error(
            INVALID_ARGUMENT,
            f"codes is a list of series codes; for one code pass [{codes!r}]",
        )
    if not isinstance(codes, list | tuple) or not codes:
        raise client_error(
            INVALID_ARGUMENT,
            f"codes is a list of series codes, such as ['DT.TDS.DEGG.CD'], not "
            f"{cited(codes)}",
        )
    listed = [code.strip(WHITESPACE) if isinstance(code, str) else "" for code in codes]
    for given, code in zip(codes, listed, strict=True):
        if not code:
            raise client_error(
                INVALID_ARGUMENT,
                f"codes holds {cited(given)}; each code is a non-empty string",
            )
    seen: set[str] = set()
    for code in listed:
        if code.upper() in seen:
            raise client_error(
                INVALID_ARGUMENT,
                f"codes names {cited(code)} twice; Search reads codes upper-cased, "
                "so name each code once",
            )
        seen.add(code.upper())
    return listed


def check_reply(
    parts: Sequence[Part],
    warnings: Sequence[Notice],
    codes: Sequence[str | None],
    *,
    years: bool,
) -> None:
    """Refuse an answer checked against codes that the client cannot read part by
    part: one whose parts do not match the codes one to one, or, when `years`
    says the client sent years as text, that could not read them.

    Raises:
        ContractError: Search answered with another number of parts than codes,
            or warned `time_text_not_parsed` with `years` true
            (`contract_violation`).
    """
    if len(parts) != len(codes):
        raise client_error(
            CONTRACT_VIOLATION,
            f"Search answered {len(codes)} series codes with {len(parts)} parts; "
            "a search by codes reads one part per code",
        )
    if not years:
        return
    notices = [*warnings, *(notice for part in parts for notice in part.warnings)]
    if any(notice.code == _TIME_TEXT_NOT_PARSED for notice in notices):
        raise client_error(
            CONTRACT_VIOLATION,
            "Search could not read the years the client sent "
            f"({_TIME_TEXT_NOT_PARSED}), so its answer would read every year",
        )


def held_code_gap(
    index: int,
    part: Part,
    code: str,
    held: Sequence[Mapping[str, Any]],
    /,
    *,
    take: str,
) -> Gap | None:
    """The gap a part asked by `code` leaves unless every entry of `held` names
    `code`, compared upper-cased as Search compares codes, with
    `exact` true. An empty `held`, or an entry whose `exact` is false or
    missing, leaves a gap: the reading is not known to be the code's series
    alone. `take` is the call that fetches the reading as it is."""
    if held and all(_exact(entry, code) for entry in held):
        return None
    if not held:
        fact = (
            f"Search's reading for series code {cited(code)} names no series code, "
            "so it may hold another series"
        )
    else:
        listed = ", ".join(_held_line(entry) for entry in held)
        fact = (
            f"Search's reading for series code {cited(code)} holds {listed}, not "
            "that series alone"
        )
    exits = (
        f"Narrow it with variable= or source=, as in dfo.search(codes=[{cited(code)}], "
        f"source=...), or take the reading as it is: {take}"
    )
    return Gap(index, part, "no_data", f"{fact}. {exits}")


def _exact(entry: Mapping[str, Any], code: str) -> bool:
    """Whether a held entry names `code` exactly."""
    held = entry.get("code")
    return (
        isinstance(held, str)
        and held.upper() == code.upper()
        and entry.get("exact") is True
    )


def _held_line(entry: Mapping[str, Any]) -> str:
    """One held entry as a gap names it: its code, marked when it is not exact."""
    shown = cited(entry.get("code"))
    return shown if entry.get("exact") is True else f"{shown} (not exact)"


def _text(name: str, value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise client_error(
        INVALID_ARGUMENT, f"{name} is non-empty text, not {cited(value)}"
    )


def _role_key(argument: str, key: object, keys: Sequence[str]) -> str:
    if isinstance(key, str) and key in keys:
        return key
    raise client_error(
        INVALID_ARGUMENT,
        f"{argument} names {cited(key)}; its role keys are {', '.join(keys)}",
    )


def _entities(entities: Entities) -> list[dict[str, str]]:
    """The rows of `entities` as a part names them: each dcid with its role.

    Raises:
        InvalidRequestError: `entities` is not a map of role keys to non-empty
            lists of dcids, as `fetch` reads it, or binds a role to None or to no
            entity (`invalid_argument`).
    """
    if not isinstance(entities, Mapping):
        raise client_error(
            INVALID_ARGUMENT,
            f"entities is a map of role keys, such as {{'destination': "
            f"['country/KEN']}}, not {cited(entities)}",
        )
    listed = listed_entities(entities) or {}
    given: dict[str, list[str]] = {}
    for role, bound in listed.items():
        _role_key("entities", role, tuple(ROLE_KEYS))
        if bound is None or bound == []:
            raise client_error(
                INVALID_ARGUMENT,
                f"entities[{role!r}] is {cited(bound)}; a search binds each role it "
                "names to at least one entity, so leave the role out to leave it "
                "open",
            )
        given[role] = bound
    # `scope` refuses what `fetch` refuses, so one form of `entities` serves both.
    checked = (scope(entities=given) or {}).get("entities", {})
    return [
        {"text": dcid, "node": dcid, "role": V2_ROLES.get(role, role)}
        for role, dcids in checked.items()
        for dcid in dcids
    ]


def _time_text(window: Window) -> str | None:
    """The `time` a window posts, read by `fetch`'s window rule. None for
    `"all"`, which posts none."""
    checked = (scope(window=window) or {})["window"]
    match checked["kind"]:
        case "range":
            return f"{checked['start_year']} to {checked['end_year']}"
        case "latest":
            return "latest"
    return None


def _open_roles(open_roles: object) -> list[str]:
    if isinstance(open_roles, str) or not isinstance(open_roles, list | tuple):
        raise client_error(
            INVALID_ARGUMENT,
            f"open_roles is a list of role keys, such as ['origin'], not "
            f"{cited(open_roles)}",
        )
    return [V2_ROLES[_role_key("open_roles", key, FLOW_KEYS)] for key in open_roles]
