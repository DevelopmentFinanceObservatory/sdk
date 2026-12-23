"""Answers from `POST /v2/search/resolve`, read into the same `AsyncAnswer` a
`/api/v1` search returns.

A client built with `search_api="v2"` posts a question as `{"question": ...}`
and a search by series codes as a `parts` body, one part per code
(`parts_body`), buffered, under the client's `v2_base_url`. A problem maps as
every `/v2` problem does (`dfo._datasets.v2.v2_error`).

`answer_from_v2_body` reads the answer. Each member lands where the `/api/v1`
reader puts the same fact:

- a definite part's `dataset` is its `spec`, a `Spec` holding the dataset id
  and the part's sentence and no definition, as a `/v2` fetch's member spec
  is; `answer.datasets` lists the ids, and `answer.specs` is empty, since no
  spec holds a definition to build from;
- a candidate's `dataset` is its spec, its `sentence` its label's stand-in,
  and its `reason` and `warnings` are kept;
- a part's `question` is its `variable_text`, `steps` its `operations`, a
  refusal's code a no-data or unsupported part's `reason` and its `detail` the
  `message`, and an `edit` alternative carrying an `ask` an `Option` whose
  `data_query` is that body;
- `scope` alternatives on axis `source` are the part's `sources`, none of
  which carries a request;
- every alternative is on the part's `alternatives`, a refusal's on its
  `refusal.alternatives`;
- a warning's `detail` is its `message`, the id of the `dataset` it is about its
  `spec_id`, and its `params`, such as `loose_match`'s, are kept;
- a declined answer's refusal code is its `reason`, and its `next` requests
  are on `answer.refusal`.

A part's `tokens` are its sentence and are not read for references. A part
asked by a series code is checked against its `names` of kind `code`: a
definite part whose code names are not that code alone, each with `exact`
true, is a gap of kind `no_data`, as in a `/api/v1` answer. A code name whose
`exact` is false or missing leaves the gap, so `fetch` asks the reader to
confirm the series.

The actions on a `/v2` answer post to `/v2` alone:

- a chosen candidate, or a followed alternative that names a dataset and
  carries no edit, posts `{"base": <dataset id>}` to `/v2/search/resolve`,
  which describes that dataset as a one-part answer with no model call; a
  base body carries nothing else;
- a followed alternative that carries an `edit` posts the edit to
  `POST /v2/datasets`, then the stored dataset's id as a `base`, as above;
- a chosen option, or a followed alternative that carries only an `ask`,
  posts the ask.

Each reply of one part replaces the chosen part alone (`replace_part`): the
new answer keeps every other part as it was, and its status is the parts'
shared status and its sentence the parts' sentences. An ask answered with
another number of parts, or declined, and an alternative of a declined
answer's refusal, are a new question, and the new answer is Search's answer
to it whole. An ask with a coded part reads one part per part it asks, so a
reply with another number of parts is a contract violation
(`contract_violation`).

Each reply is checked against the series codes of the request posted
(`request_codes`): a part an ask asks by a code is a gap unless its code names
name that code alone, each with `exact` true, whatever the answer it came from
carried, and a described dataset's part is checked against none. An
`Alternative` binds to its own place in the answer, and `follow` posts the
server object the answer holds. `fetch` reads the latest version of one
dataset whole, and refuses an answer of several datasets, or a narrowing or
conversion, before any request.
"""

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from dfo._core.codes import CHOICE_INVALID, CONTRACT_VIOLATION, UNEXPECTED_RESPONSE
from dfo._core.errors import client_error
from dfo._core.refusals import describing, trace_id_of
from dfo._core.text import cited
from dfo._core.timeouts import CLIENT_TIMEOUT, SEARCH_TIMEOUT, CallTimeout
from dfo._core.types import (
    SPEC_ID,
    Alternative,
    Assumption,
    Candidate,
    CandidatesPart,
    DefinitePart,
    Departure,
    Gap,
    NextRequest,
    NoDataPart,
    Notice,
    Option,
    Part,
    PartSource,
    Refusal,
    RequestedOperation,
    Spec,
    UnknownPart,
    UnsupportedPart,
)
from dfo._datasets.build import response_json
from dfo._datasets.fetch import SessionSource
from dfo._datasets.v2 import _object, _send, _unexpected
from dfo._search import display as _display
from dfo._search.answer import AsyncAnswer, _gap
from dfo._search.answer_json import V2_FORMAT_VERSION
from dfo._search.structured import check_reply, held_code_gap

RESOLVE_V2_PATH = "/search/resolve"
# Route 5, which stores a definition or applies an edit.
DATASETS_PATH = "/datasets"
_DECLINED = "declined"
# The statuses `Answer.status` takes in the `/v2` contract. Another string reads as
# `mixed`.
_STATUSES = frozenset(
    ("definite", "candidates", "no_data", "unsupported", "mixed", _DECLINED)
)
# The v2 role each `role_text` a parsed entity posts reads as.
_ROLES = {"from": "provider", "to": "recipient"}
# The v2 role each v1 flow role key in `open_roles` reads as.
_OPEN_ROLES = {"origin": "provider", "destination": "recipient"}


def parts_body(parsed: Mapping[str, Any]) -> dict[str, Any]:
    """The `/v2` parts body that asks what a parsed input from
    `dfo._search.structured.parsed_input` asks, member for member.

    `variable_text` is `text`, `source_code` `code`, `time_text` `time`, each
    entity a row naming its `node` and its role (`from` as `provider`, `to` as
    `recipient`, none as `place`), each source mention a `sources` row,
    `open_roles` map `origin` to `provider` and `destination` to `recipient`, and
    `separate` is carried word for word.
    """
    return {"parts": [_part_request(part) for part in parsed["parts"]]}


def _part_request(part: Mapping[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {"text": part["variable_text"]}
    if part.get("separate"):
        body["separate"] = True
    if open_roles := part.get("open_roles"):
        body["open_roles"] = [_OPEN_ROLES.get(role, role) for role in open_roles]
    if entities := part.get("entities"):
        body["entities"] = [
            {
                "text": entity["text"],
                "node": entity["dcid"],
                "role": _ROLES.get(entity.get("role_text", ""), "place"),
            }
            for entity in entities
        ]
    if (time := part.get("time_text")) is not None:
        body["time"] = time
    if sources := part.get("sources"):
        body["sources"] = [{"text": source["text"]} for source in sources]
    if (code := part.get("source_code")) is not None:
        body["code"] = code
    return body


async def resolve_v2(
    source: SessionSource,
    body: Mapping[str, Any],
    /,
    *,
    question: str | None,
    timeout: CallTimeout,
    codes: Sequence[str | None] | None = None,
) -> AsyncAnswer:
    """Post one body to `/v2/search/resolve` and read the answer.

    Args:
        source: Returns the session to post through; its transport has a
            `v2_base_url`.
        body: A question or parts body.
        question: The question the answer stands for, kept on it.
        timeout: As `dfo._search.answer.resolve` takes it.
        codes: The series code each part is checked against, in part order,
            for a search by codes.

    Raises:
        DfoError: The server answered a problem, mapped by its `action`.
        ContractError: The body is not JSON (`unexpected_response`), or not an
            answer the client can read (`contract_violation`).
    """
    answer, trace_id = await _post_answer(source, body, timeout=timeout)
    with describing(trace_id):
        return answer_from_v2_body(
            answer,
            question=question,
            source=source,
            trace_id=trace_id,
            codes=codes,
        )


def _v2_base(source: SessionSource) -> str:
    base = source().transport.v2_base_url
    if base is None:
        raise client_error(
            CONTRACT_VIOLATION,
            'A /v2 answer\'s requests need a client built with data_api="v2"',
        )
    return base


async def _post_answer(
    source: SessionSource, body: Mapping[str, Any], /, *, timeout: CallTimeout
) -> tuple[Any, str | None]:
    """Post one body to `/v2/search/resolve`: the decoded answer and its trace id."""
    base = _v2_base(source)
    transport = source().transport
    response = await _send(
        transport,
        "POST",
        f"{base}{RESOLVE_V2_PATH}",
        json=dict(body),
        deadline=transport.deadline(
            transport.call_timeout(timeout, default=SEARCH_TIMEOUT)
        ),
        attempt_timeout=math.inf,
    )
    if response.status_code != 200:
        raise client_error(
            UNEXPECTED_RESPONSE,
            f"POST {response.request.url.path} answered HTTP "
            f"{response.status_code}, which the /v2 contract does not give it",
            status=response.status_code,
            trace_id=trace_id_of(response),
        )
    answer = response_json(response)
    return answer, trace_id_of(response, answer)


async def _described(
    source: SessionSource, dataset_id: str, /, *, timeout: CallTimeout
) -> tuple[Mapping[str, Any], str | None]:
    """The one-part answer `/v2/search/resolve` gives for `{"base": dataset_id}`,
    and its trace id.

    Raises:
        ContractError: The answer is not an object of one part
            (`contract_violation`).
    """
    body, trace_id = await _post_answer(source, {"base": dataset_id}, timeout=timeout)
    parts = body.get("parts") if isinstance(body, Mapping) else None
    if (
        not isinstance(body, Mapping)
        or not isinstance(parts, list)
        or len(parts) != 1
        or not isinstance(parts[0], Mapping)
    ):
        raise client_error(
            CONTRACT_VIOLATION,
            f"Search described {dataset_id} with no answer of one part",
            trace_id=trace_id,
        )
    return body, trace_id


async def _stored_edit(
    source: SessionSource, edit: Mapping[str, Any], /, *, timeout: CallTimeout
) -> str:
    """Post an edit to `POST /v2/datasets` and return the stored dataset's id.

    Raises:
        DfoError: The server answered a problem, mapped by its `action`.
        ContractError: The answer is not a dataset with a `spec_` id
            (`contract_violation`), or has a status the contract does not give
            (`unexpected_response`).
    """
    base = _v2_base(source)
    transport = source().transport
    response = await _send(
        transport,
        "POST",
        f"{base}{DATASETS_PATH}",
        json=dict(edit),
        deadline=transport.deadline(transport.call_timeout(timeout)),
    )
    if response.status_code not in (200, 201):
        raise _unexpected(response)
    dataset = _object(response).get("id")
    if not isinstance(dataset, str) or not SPEC_ID.fullmatch(dataset):
        raise client_error(
            CONTRACT_VIOLATION,
            f"POST {response.request.url.path} answered no spec_ id at /id",
            trace_id=trace_id_of(response),
        )
    return dataset


async def choose_v2(
    answer: AsyncAnswer, index: int, chosen: Candidate | Option, /
) -> AsyncAnswer:
    """The answer `answer.choose` returns for a `/v2` answer: a chosen candidate
    described in place of part `index`, or a chosen option's ask answered in
    place of it."""
    if isinstance(chosen, Option):
        return await _asked(answer, index, chosen.data_query)
    return await _described_in_place(
        answer, index, chosen.spec.spec_id, codes=_cleared(answer._codes, index)
    )


def _cleared(
    codes: Sequence[str | None] | None, index: int | None
) -> list[str | None] | None:
    """`codes` with part `index`'s code cleared: a described dataset's part is
    the reader's choice, checked against no code."""
    if codes is None:
        return None
    cleared = list(codes)
    if index is not None:
        cleared[index] = None
    return cleared


async def follow_v2(
    answer: AsyncAnswer, source: int | str | Alternative, part: int | str | None, /
) -> AsyncAnswer:
    """The answer `answer.follow` returns for a `/v2` answer."""
    with describing(answer.trace_id):
        index, alternative = _followed(answer, source, part)
    codes = _cleared(answer._codes, index)
    edit = alternative.raw.get("edit")
    if isinstance(edit, Mapping):
        dataset = await _stored_edit(answer._source, edit, timeout=CLIENT_TIMEOUT)
    elif alternative.dataset is not None:
        dataset = alternative.dataset
    else:
        return await _asked(answer, index, alternative.raw["ask"])
    return await _described_in_place(answer, index, dataset, codes=codes)


async def _asked(
    answer: AsyncAnswer, index: int | None, ask: Mapping[str, Any]
) -> AsyncAnswer:
    """Search's answer to an alternative's or option's ask, in place of part
    `index` when it answers with one part to an ask of at most one coded part,
    else whole, as a new question. Either way the answer holds no `/api/v1`
    search."""
    question = ask.get("question")
    question = question if isinstance(question, str) else None
    body, trace_id = await _post_answer(answer._source, ask, timeout=CLIENT_TIMEOUT)
    parts = body.get("parts") if isinstance(body, Mapping) else None
    asks = request_codes(ask)
    if (
        index is None
        or not isinstance(body, Mapping)
        or body.get("status") == _DECLINED
        or not isinstance(parts, list)
        or len(parts) != 1
        or not isinstance(parts[0], Mapping)
        or (asks is not None and len(asks) != 1)
    ):
        with describing(trace_id):
            return answer_from_v2_body(
                body,
                question=question,
                source=answer._source,
                trace_id=trace_id,
                codes=asks,
            )
    codes: list[str | None] = (
        [None] * len(answer.parts) if answer._codes is None else list(answer._codes)
    )
    codes[index] = None if asks is None else asks[0]
    with describing(trace_id):
        return answer_from_v2_body(
            replace_part(answer.raw, index, body),
            question=answer.question,
            source=answer._source,
            trace_id=trace_id,
            codes=None if answer._codes is None and not any(codes) else codes,
        )


def request_codes(request: Mapping[str, Any], /) -> list[str | None] | None:
    """The series code each part of a submitted `/v2` request asks by, in part
    order, None for a part that names none; None for a request with no part that
    names a code, such as a question in words or a `base`. The answer to the
    request is checked against these codes whatever the answer it came from
    carried."""
    parts = request.get("parts")
    codes = [
        code if isinstance(code := _mapping(part).get("code"), str) and code else None
        for part in (parts if isinstance(parts, list) else [])
    ]
    return codes if any(codes) else None


async def _described_in_place(
    answer: AsyncAnswer,
    index: int | None,
    dataset: str,
    *,
    codes: Sequence[str | None] | None,
) -> AsyncAnswer:
    """`answer` with part `index` replaced by Search's description of
    `dataset`, or that description whole when `index` is None."""
    described, trace_id = await _described(
        answer._source, dataset, timeout=CLIENT_TIMEOUT
    )
    if index is None:
        with describing(trace_id):
            return answer_from_v2_body(
                described,
                question=None,
                source=answer._source,
                trace_id=trace_id,
            )
    with describing(trace_id):
        return answer_from_v2_body(
            replace_part(answer.raw, index, described),
            question=answer.question,
            source=answer._source,
            trace_id=trace_id,
            codes=codes,
        )


def replace_part(
    answer: Mapping[str, Any], index: int, reply: Mapping[str, Any], /
) -> dict[str, Any]:
    """The `/v2` answer body `answer` with part `index` replaced by the one part
    of `reply`, and every other part kept as it is.

    The new body's status is the parts' shared status, else `mixed`, and it has
    no `sentence`, so the reader joins the parts' sentences. Its warnings are
    `answer`'s with `reply`'s added, each once, and its `next` requests
    `answer`'s and `reply`'s, less the derive request when no part still has
    steps and a dataset, the condition under which Search adds it.

    `release` names the release every part was read against and is required.
    The new body takes `reply`'s when the replaced part is the only one, and
    keeps the shared value when both answers name the same. When the kept parts
    were read against another release, the body would belong to none, so the
    call raises `choice_invalid` and the caller asks the question again.
    `as_of` follows `release`, and is dropped when the days differ.
    """
    parts = list(answer["parts"])
    if len(parts) > 1 and answer.get("release") != reply.get("release"):
        raise client_error(
            CHOICE_INVALID,
            "Search read the new part against another release than the other "
            "parts, so one answer cannot hold them; ask the question again.",
        )
    part = dict(reply["parts"][0])
    if "index" in part:
        part["index"] = index
    parts[index] = part
    statuses = {each.get("status") for each in parts if isinstance(each, Mapping)}
    body: dict[str, Any] = {
        **{
            name: value
            for name, value in answer.items()
            if name not in ("sentence", "warnings", "next", *_READ_AGAINST)
        },
        "status": statuses.pop() if len(statuses) == 1 else "mixed",
        "parts": parts,
    }
    for name in _READ_AGAINST:
        if name in reply and (len(parts) == 1 or answer.get(name) == reply[name]):
            body[name] = reply[name]
    if warnings := _joined(answer.get("warnings"), reply.get("warnings")):
        body["warnings"] = warnings
    stepped = any(
        isinstance(each, Mapping) and each.get("steps") and each.get("dataset")
        for each in parts
    )
    if requests := [
        each
        for each in _joined(answer.get("next"), reply.get("next"))
        if stepped or not _derives(each)
    ]:
        body["next"] = requests
    return body


# The top-level members of a `/v2` answer that name what all its parts were
# read against.
_READ_AGAINST = ("release", "as_of")


def _derives(request: Mapping[str, Any]) -> bool:
    """Whether a `next` request of an answer is a derive, whose body the caller
    writes to the `DatasetCreateRequest` schema: a POST to the datasets route."""
    return (
        request.get("method") == "POST"
        and request.get("href") == "/v2/datasets"
        and request.get("body_schema") == "DatasetCreateRequest"
    )


def _joined(first: object, second: object) -> list[Mapping[str, Any]]:
    """The objects of two lists, each once, in order."""
    joined: list[Mapping[str, Any]] = []
    for item in (*_objects(first), *_objects(second)):
        if item not in joined:
            joined.append(item)
    return joined


def _followed(
    answer: AsyncAnswer, source: int | str | Alternative, part: int | str | None
) -> tuple[int | None, Alternative]:
    """The part `follow` reads again, None for an alternative of the declined
    answer's refusal, and the alternative it follows."""
    if part is not None and (isinstance(part, bool) or not isinstance(part, int | str)):
        raise client_error(CHOICE_INVALID, f"{part!r} is not an index or a key.")
    if isinstance(source, Alternative):
        index, alternative = _held(answer, source, part)
    elif isinstance(source, bool) or not isinstance(source, int | str):
        raise client_error(
            CHOICE_INVALID, f"{source!r} is not an index, a key or an Alternative."
        )
    else:
        index = _sourced_part(answer) if part is None else answer._part_named(part)
        alternative = _source_alternative(answer.parts[index], index, source)
    named = cited(alternative.label)
    at = "this answer" if index is None else f"part {index}"
    if alternative.active is True:
        raise client_error(CHOICE_INVALID, f"{named} is what {at} reads already.")
    if alternative.available is False:
        raise client_error(
            CHOICE_INVALID,
            f"{named} cannot answer {at} ({alternative.reason or 'not available'}).",
        )
    if not _followable(alternative):
        raise client_error(
            CHOICE_INVALID, f"{named} carries no dataset, edit or ask to follow."
        )
    return index, alternative


def _held(
    answer: AsyncAnswer, alternative: Alternative, part: int | str | None
) -> tuple[int | None, Alternative]:
    """The part that offers `alternative`, None for the refusal of a declined
    answer, and the alternative as this answer holds it, whose server object
    `follow` posts.

    `part` names the part, else the alternative's own place in this answer
    binds it: the object itself, else the one place with an equal alternative.
    A copy equal to alternatives of several places is refused, since each would
    replace another part.
    """
    indices = range(len(answer.parts)) if part is None else (answer._part_named(part),)
    places: list[tuple[int | None, Alternative]] = [
        (index, each) for index in indices for each in _offered(answer.parts[index])
    ]
    if part is None and answer.refusal is not None:
        places += [(None, each) for each in answer.refusal.alternatives]
    for place in places:
        if place[1] is alternative:
            return place
    found = [place for place in places if place[1] == alternative]
    at = list(dict.fromkeys(index for index, _ in found))
    if len(at) == 1:
        return found[0]
    named = cited(alternative.label)
    if at:
        listed = " and ".join(
            "the refusal" if index is None else f"part {index}" for index in at
        )
        raise client_error(
            CHOICE_INVALID,
            f"{named} is an alternative of {listed}; name the part: "
            "answer.follow(alternative, part=part).",
        )
    where = "this answer" if part is None else f"part {indices[0]}"
    raise client_error(CHOICE_INVALID, f"{named} is not an alternative of {where}.")


def _offered(part: Part) -> tuple[Alternative, ...]:
    refusal = getattr(part, "refusal", None)
    return part.alternatives + (refusal.alternatives if refusal is not None else ())


def _followable(alternative: Alternative) -> bool:
    """Whether an alternative names a dataset, carries an edit, or carries an
    ask to follow."""
    raw = alternative.raw
    return (
        isinstance(raw.get("edit"), Mapping)
        or alternative.dataset is not None
        or isinstance(raw.get("ask"), Mapping)
    )


def _source_rows(part: Part) -> list[tuple[PartSource, Alternative]]:
    """A part's source rows, each with the `scope` alternative it reads."""
    by_raw = {id(each.raw): each for each in part.alternatives}
    return [(row, by_raw[id(row.raw)]) for row in part.sources]


def _sourced_part(answer: AsyncAnswer) -> int:
    """The index of the only part with a source row to follow."""
    listed = [
        index
        for index, part in enumerate(answer.parts)
        if any(
            row.status == "offered" and not row.current and _followable(alternative)
            for row, alternative in _source_rows(part)
        )
    ]
    if len(listed) == 1:
        return listed[0]
    if not listed:
        raise client_error(
            CHOICE_INVALID, "No part of this answer has another source to follow."
        )
    raise client_error(
        CHOICE_INVALID,
        f"{len(listed)} parts of this answer have another source to follow; "
        "name the part: answer.follow(source, part=part).",
    )


def _source_alternative(part: Part, index: int, key: int | str) -> Alternative:
    """The source alternative `key` names among a part's rows: by index, else by
    `key` (its node), else by exact label."""
    rows = _source_rows(part)
    if not rows:
        raise client_error(CHOICE_INVALID, f"Part {index} lists no sources.")
    if isinstance(key, int):
        if 0 <= key < len(rows):
            return rows[key][1]
        raise client_error(
            CHOICE_INVALID,
            f"Source {key} is out of range; part {index} lists {len(rows)}.",
        )
    for found in (
        [each for row, each in rows if row.key == key],
        [each for row, each in rows if row.label == key],
    ):
        if len(found) == 1:
            return found[0]
        if found:
            raise client_error(
                CHOICE_INVALID,
                f"{len(found)} sources of part {index} are named {cited(key)}; "
                "name one by its index.",
            )
    listed = ", ".join(f"{at} = {row.key}" for at, (row, _) in enumerate(rows))
    raise client_error(
        CHOICE_INVALID, f"Part {index} lists no source {cited(key)}: {listed}."
    )


def answer_from_v2_body(
    body: object,
    /,
    *,
    question: str | None,
    source: SessionSource,
    trace_id: str | None = None,
    codes: Sequence[str | None] | None = None,
) -> AsyncAnswer:
    """Read a decoded `/v2` answer into an `AsyncAnswer`.

    `codes` are as `dfo._search.answer.answer_from_body` takes them. A question
    in words is checked against no code.

    Raises:
        ContractError: The body is not an object, it names no status, a declined answer has no refusal, any other answer
            has no parts, a part names no status or lacks a member the client
            acts on, or, for a search by codes, the parts do not match the
            codes one to one (`contract_violation`).
    """
    if not isinstance(body, Mapping):
        raise client_error(CONTRACT_VIOLATION, "The Search answer is not an object")
    status = body.get("status")
    if not isinstance(status, str):
        raise client_error(CONTRACT_VIOLATION, "The Search answer names no status")
    if status not in _STATUSES:
        status = "mixed"  # the contract reads a status it does not list as mixed
    warnings = _notices(body.get("warnings"))
    if status == _DECLINED:
        refusal = _refusal(body.get("refusal"), "/refusal")
        if refusal is None:
            raise client_error(
                CONTRACT_VIOLATION, "The declined Search answer names no refusal"
            )
        return AsyncAnswer(
            kind=_DECLINED,
            status=_DECLINED,
            sentence=None,
            question=question,
            reason=refusal.code,
            refusal=refusal,
            warnings=warnings,
            trace_id=trace_id,
            raw=body,
            _source=source,
            _json=_saved(question, body, None, trace_id),
            _v2=True,
        )
    listed = body.get("parts")
    if not isinstance(listed, list) or not listed:
        raise client_error(
            CONTRACT_VIOLATION,
            "The Search answer has no parts, which this client acts on",
        )
    parts = tuple(_part(part, f"/parts/{index}") for index, part in enumerate(listed))
    if codes is not None:
        check_reply(parts, warnings, codes, years=question is None)
    gaps = tuple(
        gap
        for index, part in enumerate(parts)
        if (
            gap := _gap(index, part)
            or _code_gap(index, part, codes[index] if codes is not None else None)
        )
        is not None
    )
    read = _display.answered(parts, gaps)
    sentence = body.get("sentence")
    return AsyncAnswer(
        kind="resolution",
        status=status,
        sentence=sentence
        if isinstance(sentence, str) and sentence
        else " ".join(part.sentence for part in parts if part.sentence),
        parts=parts,
        datasets=tuple(
            dict.fromkeys(
                part.spec.spec_id
                for index, part in enumerate(parts)
                if isinstance(part, DefinitePart) and index in read
            )
        ),
        complete=not gaps,
        gaps=gaps,
        question=question,
        warnings=warnings,
        timed_out=any(
            part.raw.get("partial") is True
            or (isinstance(part, NoDataPart) and part.reason == "timed_out")
            for part in parts
        ),
        trace_id=trace_id,
        raw=body,
        _source=source,
        _codes=tuple(codes) if codes is not None else None,
        _json=_saved(question, body, codes, trace_id),
        _v2=True,
    )


def _saved(
    question: str | None,
    body: Mapping[str, Any],
    codes: Sequence[str | None] | None,
    trace_id: str | None,
) -> str:
    """The answer as `to_json` writes it: format 4, holding the answer whole
    with its trace id as `trace_id`, which `from_json` takes off again."""
    saved: dict[str, Any] = {
        "format_version": V2_FORMAT_VERSION,
        "question": question,
        "answer": body if trace_id is None else {**body, "trace_id": trace_id},
    }
    if codes is not None:
        saved["codes"] = list(codes)
    return json.dumps(saved, ensure_ascii=False)


def _part(part: object, pointer: str) -> Part:
    if not isinstance(part, Mapping):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The Search answer's part at {pointer} is not an object",
        )
    status = part.get("status")
    if not isinstance(status, str):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The Search answer's part at {pointer} names no status",
        )
    common = _common(part, status)
    match status:
        case "definite":
            dataset = _dataset_id(part.get("dataset"), f"{pointer}/dataset")
            return DefinitePart(spec=Spec(dataset, {}, common["sentence"]), **common)
        case "candidates":
            listed = _list(part, "candidates")
            total = part.get("candidates_total")
            return CandidatesPart(
                candidates=tuple(
                    _candidate(item, f"{pointer}/candidates/{index}")
                    for index, item in enumerate(listed)
                ),
                truncated=isinstance(total, int) and total > len(listed),
                **common,
            )
        case "no_data" | "unsupported":
            refusal = _refusal(part.get("refusal"), f"{pointer}/refusal")
            if refusal is None:
                raise client_error(
                    CONTRACT_VIOLATION,
                    f"The Search answer's {status} part at {pointer} names no refusal",
                )
            if status == "unsupported":
                return UnsupportedPart(
                    reason=refusal.code,
                    message=refusal.detail,
                    refusal=refusal,
                    **common,
                )
            return NoDataPart(
                reason=refusal.code,
                message=refusal.detail,
                options=tuple(
                    Option(label=each.label, mentions=(), data_query=each.raw["ask"])
                    for each in (*common["alternatives"], *refusal.alternatives)
                    if each.relation == "edit"
                    and isinstance(each.raw.get("ask"), Mapping)
                ),
                refusal=refusal,
                **common,
            )
    return UnknownPart(**common)


def _common(part: Mapping[str, Any], status: str) -> dict[str, Any]:
    """The members every part status shares, as `Part` keyword arguments."""
    alternatives = _alternatives(part.get("alternatives"))
    return {
        "status": status,
        "variable_text": _text(part.get("question")),
        "sentence": _text(part.get("sentence")),
        "warnings": _notices(part.get("warnings")),
        "departures": tuple(
            Departure(
                code=_text(item.get("code")) or "",
                text=_text(item.get("detail")) or "",
                asked=_text(item.get("asked")),
                shown=_text(item.get("served")),
                binding_ref=_text(item.get("about")),
            )
            for item in _objects(part.get("departures"))
        ),
        "operations": tuple(
            RequestedOperation(
                verb=step["verb"],
                phrase=step["phrase"],
                over=_text(step.get("over")),
                target_year=period
                if isinstance(period := step.get("period"), int)
                and not isinstance(period, bool)
                else None,
            )
            for step in _objects(part.get("steps"))
            if isinstance(step.get("verb"), str) and isinstance(step.get("phrase"), str)
        ),
        "assumptions": _assumptions(part.get("assumptions")),
        "sources": tuple(
            PartSource(
                key=each.node or each.label,
                label=each.label,
                kind="equivalent",
                status="offered" if each.available is not False else "greyed",
                current=each.active is True,
                reason=each.reason if each.available is False else None,
                caveats=each.caveats,
                raw=each.raw,
            )
            for each in alternatives
            if each.relation == "scope" and each.axis == "source"
        ),
        "alternatives": alternatives,
        "alternatives_truncated": part.get("alternatives_truncated") is True,
        "raw": part,
    }


def _candidate(item: object, pointer: str) -> Candidate:
    if not isinstance(item, Mapping):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The Search answer's candidate at {pointer} is not an object",
        )
    sentence = _text(item.get("sentence"))
    return Candidate(
        spec=Spec(_dataset_id(item.get("dataset"), f"{pointer}/dataset"), {}, sentence),
        sentence=sentence,
        label=None,
        source=None,
        unit=None,
        raw=item,
        assumptions=_assumptions(item.get("assumptions")),
        reason=_text(item.get("reason")),
        warnings=_notices(item.get("warnings")),
    )


def saved_gaps(gaps: Sequence[Gap], /) -> tuple[Gap, ...]:
    """The gaps of a `/v2` answer with each part's `raw` in the `/api/v1` part
    form, which a saved Dataset and its provenance store and `dfo.load` reads
    back. The parts are equal, since a part's `raw` takes no part in equality."""
    return tuple(
        replace(gap, part=replace(gap.part, raw=_v1_part(gap.part))) for gap in gaps
    )


def _v1_part(part: Part) -> dict[str, Any]:
    """A `/v2` part in the `/api/v1` form of the facts a gap holds: its status,
    question and sentence, its warnings, and the candidates with theirs,
    refusal options or code its status reads. The candidates' warnings are one
    list per spec, in the order of `specs`, so two of one dataset keep their own."""
    body: dict[str, Any] = {"status": part.status}
    if part.variable_text is not None:
        body["variable_text"] = part.variable_text
    if part.sentence is not None:
        body["rendered_sentence"] = part.sentence
    if part.warnings:
        body["warnings"] = _v1_warnings(part.warnings)
    match part:
        case DefinitePart():
            body["spec"] = _v1_spec(part.spec)
        case CandidatesPart():
            body["candidates"] = {
                "specs": [_v1_spec(each.spec) for each in part.candidates],
                "truncated": part.truncated,
                "warnings": [_v1_warnings(each.warnings) for each in part.candidates],
            }
        case NoDataPart():
            body["no_data"] = {
                "reason": part.reason,
                "message": part.message,
                "options": [
                    {
                        "label": each.label,
                        "mentions": list(each.mentions),
                        "data_query": dict(each.data_query),
                    }
                    for each in part.options
                ],
            }
        case UnsupportedPart():
            body["unsupported"] = {"code": part.reason, "detail": part.message}
    return body


def _v1_warnings(warnings: Sequence[Notice]) -> list[dict[str, Any]]:
    return [
        {
            "code": each.code,
            "severity": each.severity,
            "message": each.message,
            **({"spec_id": each.spec_id} if each.spec_id is not None else {}),
            **({"params": dict(each.params)} if each.params else {}),
        }
        for each in warnings
    ]


def _v1_spec(spec: Spec) -> dict[str, Any]:
    return {
        "spec_id": spec.spec_id,
        "definition": {"spec_id": spec.spec_id, "identity": {}},
        "resolved": {"rendered_sentence": spec.sentence},
    }


def _code_gap(index: int, part: Part, code: str | None) -> Gap | None:
    """The gap a definite part asked by `code` leaves when its `names` of kind
    `code` are not that code alone, each with `exact` true. None when they are,
    or no code was asked."""
    if code is None or not isinstance(part, DefinitePart):
        return None
    held = [
        {"code": name.get("text"), "exact": name.get("exact")}
        for name in _objects(part.raw.get("names"))
        if name.get("kind") == "code"
    ]
    return held_code_gap(
        index,
        part,
        code,
        held,
        take=f"client.fetch(answer.parts[{index}].spec.spec_id)",
    )


def _refusal(value: object, pointer: str) -> Refusal | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or not isinstance(value.get("code"), str):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The Search answer's refusal at {pointer} names no code",
        )
    return Refusal(
        code=value["code"],
        action=_text(value.get("action")) or "",
        detail=_text(value.get("detail")),
        next=tuple(
            NextRequest(
                method=item["method"],
                href=item["href"],
                body=body if isinstance(body := item.get("body"), Mapping) else None,
                body_schema=_text(item.get("body_schema")),
            )
            for item in _objects(value.get("next"))
            if isinstance(item.get("method"), str) and isinstance(item.get("href"), str)
        ),
        alternatives=_alternatives(value.get("alternatives")),
    )


def _alternatives(value: object) -> tuple[Alternative, ...]:
    return tuple(
        Alternative(
            relation=_text(item.get("relation")) or "",
            label=_text(item.get("label")) or "",
            dataset=_text(_mapping(item.get("dataset")).get("id")),
            axis=_text(item.get("axis")),
            about=_text(item.get("about")),
            sentence=_text(item.get("sentence")),
            reason=_text(item.get("reason")),
            node=_text(item.get("node")),
            active=_flag(item.get("active")),
            available=_flag(item.get("available")),
            settled_by=_text(item.get("settled_by")),
            caveats=tuple(
                each for each in _list(item, "caveats") if isinstance(each, str)
            ),
            rows=rows
            if isinstance(rows := item.get("rows"), int) and not isinstance(rows, bool)
            else None,
            rows_exact=_flag(item.get("rows_exact")),
            raw=item,
        )
        for item in _objects(value)
    )


def _assumptions(value: object) -> tuple[Assumption, ...]:
    return tuple(
        Assumption(
            kind=item["code"],
            binding_ref=_text(item.get("about")) or "",
            text=_text(item.get("detail")) or _text(item.get("value")) or "",
            refs=tuple(
                node["node"]
                for node in _objects(item.get("value"))
                if isinstance(node.get("node"), str)
            ),
        )
        for item in _objects(value)
        if isinstance(item.get("code"), str)
    )


def _notices(value: object) -> tuple[Notice, ...]:
    return tuple(
        Notice(
            code=_text(item.get("code")) or "",
            severity=_text(item.get("severity")) or "",
            message=_text(item.get("detail")) or "",
            spec_id=_text(_mapping(item.get("dataset")).get("id")),
            params=_mapping(item.get("params")),
        )
        for item in _objects(value)
    )


def _dataset_id(value: object, pointer: str) -> str:
    dataset = _mapping(value).get("id")
    if not isinstance(dataset, str) or not dataset:
        raise client_error(
            CONTRACT_VIOLATION, f"The Search answer names no dataset id at {pointer}/id"
        )
    return dataset


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(item: Mapping[str, Any], name: str) -> list[Any]:
    value = item.get(name)
    return value if isinstance(value, list) else []


def _objects(value: object) -> list[Mapping[str, Any]]:
    listed = value if isinstance(value, list) else []
    return [item for item in listed if isinstance(item, Mapping)]
