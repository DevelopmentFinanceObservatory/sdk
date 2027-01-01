"""Every public value object prints one or two short lines that name it."""

import json
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

import dfo
from dfo._core.errors import (
    DataWarning,
    DfoWarning,
    NotFoundError,
    SearchWarning,
)
from dfo._core.lookup_results import Code, Match, Members, Node, NodeMember
from dfo._core.parse import parse_part
from dfo._core.periods import latest_year
from dfo._core.raw_response import RawResponse
from dfo._core.refs import DatasetRef, Member, RefMember
from dfo._core.types import (
    Assumption,
    CandidatesPart,
    Citation,
    CitationSource,
    DefinitePart,
    Departure,
    Gap,
    NoDataPart,
    Notice,
    Option,
    Part,
    PartSource,
    Rendering,
    RequestedOperation,
    Spec,
    UnknownPart,
    UnsupportedPart,
)
from dfo._datasets.analysis import rank
from dfo._datasets.bundle import BundleLimits
from dfo._datasets.cards import AsyncCards
from dfo._datasets.dataset import Dataset, LeftOutSeries, LeftOutStep, build_dataset
from dfo._datasets.publication import Card, Served, Share
from dfo._search.lookups import AsyncLookup
from dfo._search.stat_vars import StatVars, read_stat_var_table
from dfo._sync._search.answer import Answer
from tests._data import DATA, load
from tests._datasets import recorded_member
from tests._stat_vars import ROWS as STAT_VAR_ROWS
from tests._stat_vars import table_bytes

SPEC_ID = "spec_" + "3f1a" * 8
LONG = "Kenya's percent of total government expenditure on education, 2015 to 2022"


def _parts(name: str) -> list[Part]:
    return [parse_part(part) for part in load(name)["parts"]]


def _definite() -> DefinitePart:
    (part,) = _parts("search-1.json")
    assert isinstance(part, DefinitePart)
    return part


def _candidates() -> CandidatesPart:
    parts = _parts("search-two-parts-candidates.json")
    (part,) = (part for part in parts if isinstance(part, CandidatesPart))
    return part


def _gap() -> Gap:
    part = _candidates()
    return Gap(1, part, "choice", "Choose a reading.", part.candidates)


def _lookup() -> object:
    with dfo.Client(base_url="https://api.example.org", api_key=False) as client:
        return client.lookup


def _async_lookup() -> object:
    # The repr reads no state, so the lookup needs no transport.
    return object.__new__(AsyncLookup)


def _dataset() -> Dataset:
    return build_dataset([recorded_member()])


def _member() -> object:
    return _dataset().members[0]


def _ref_member() -> object:
    return _dataset().ref.members[0]


_KENYA = Node("country/KEN", "place", "Kenya", "base")
_OPTION = Option("Congo [DRC]", ("Congo",), {})


def _stat_vars(**filters: str) -> StatVars:
    return read_stat_var_table(table_bytes()).select(**filters)  # ty: ignore[invalid-argument-type]


def _hostile_stat_vars() -> StatVars:
    table = table_bytes(STAT_VAR_ROWS[:1], metadata={"gaps": [HOSTILE]})
    return read_stat_var_table(table).select()


_EDUCATION = Notice("empty_result", "warn", "The frame holds zero observations.")

# Each row builds the object and names what its repr must hold: the whole repr
# when the row builds it from literals, else the identity it must name.
ROWS: list[tuple[str, Callable[[], object], str, bool]] = [
    ("spec", lambda: Spec(SPEC_ID, {}), f"Spec({SPEC_ID})", True),
    (
        "spec-sentence",
        lambda: Spec(SPEC_ID, {}, LONG),
        f"Spec({SPEC_ID}, \"Kenya's percent of total government expenditure on "
        'educatio…")',
        True,
    ),
    ("definite-part", _definite, "DefinitePart(", False),
    ("candidates-part", _candidates, "3 candidates", False),
    (
        "no-data-part",
        lambda: NoDataPart(
            status="no_data", variable_text="GDP", reason="awaiting", options=(_OPTION,)
        ),
        'NoDataPart("GDP", awaiting, 1 option)',
        True,
    ),
    (
        "unsupported-part",
        lambda: UnsupportedPart(
            status="unsupported",
            variable_text="GDP",
            reason="forecast",
            warnings=(_EDUCATION, _EDUCATION),
        ),
        'UnsupportedPart("GDP", forecast, 2 warnings)',
        True,
    ),
    (
        "unknown-part",
        lambda: UnknownPart(status="later"),
        'UnknownPart(status "later")',
        True,
    ),
    ("gap", _gap, "Gap(part 1 ", False),
    (
        "gap-options",
        lambda: Gap(
            0,
            NoDataPart(status="no_data", variable_text="Congo", reason="x"),
            "choice",
            "",
            (_OPTION, _OPTION, _OPTION, _OPTION),
        ),
        'Gap(part 0 "Congo", choice, 4 options: Congo [DRC] | Congo [DRC] | '
        "Congo [DRC] | +1 more)",
        True,
    ),
    (
        # The widest a gap prints: long labels, a long kind, more than three options.
        "gap-widest",
        lambda: Gap(
            999,
            NoDataPart(status="no_data", variable_text=LONG, reason="x"),
            "not_understood",
            "",
            (Option(LONG, (), {}),) * 120,
        ),
        "Gap(part 999 ",
        False,
    ),
    ("candidate", lambda: _candidates().candidates[0], 'Candidate("', False),
    ("option", lambda: _OPTION, 'Option("Congo [DRC]")', True),
    (
        "notice",
        lambda: _EDUCATION,
        "Notice(empty_result, warn: The frame holds zero observations.)",
        True,
    ),
    (
        "departure",
        lambda: Departure("closest_match", "Shows the closest year."),
        "Departure(closest_match: Shows the closest year.)",
        True,
    ),
    (
        "assumption",
        lambda: Assumption("declared_default", "how:dac2aAidType", "official aid"),
        'Assumption(declared_default how:dac2aAidType: "official aid")',
        True,
    ),
    (
        "requested-operation",
        lambda: RequestedOperation("rank", "top 5 donors", over="donor"),
        'RequestedOperation(rank "top 5 donors" over donor)',
        True,
    ),
    (
        "citation",
        lambda: Citation("OECD (2024).", (CitationSource("x", "OECD DAC1"),)),
        'Citation("OECD (2024).", 1 source)',
        True,
    ),
    (
        "citation-source",
        lambda: CitationSource("x", "OECD DAC1", licence="CC BY 4.0"),
        'CitationSource("OECD DAC1", CC BY 4.0)',
        True,
    ),
    ("member", _member, "Member(spec_", False),
    ("ref-member", _ref_member, "RefMember(spec_", False),
    (
        "raw-response",
        lambda: RawResponse(200, {"content-type": "application/json"}, b"{}"),
        "RawResponse(200, application/json, 2 bytes)",
        True,
    ),
    (
        "bundle-limits",
        lambda: BundleLimits(max_zip_entries=10),
        "BundleLimits(max_zip_entries=10)",
        True,
    ),
    (
        "lookup",
        _lookup,
        "<Lookup: resolve(*names), node(id), members(id), error_code(code), "
        "stat_vars()>",
        True,
    ),
    (
        "async-lookup",
        _async_lookup,
        "<AsyncLookup: resolve(*names), node(id), members(id), error_code(code), "
        "stat_vars()>",
        True,
    ),
    ("node", lambda: _KENYA, "Node(Kenya  country/KEN  (place))", True),
    (
        "match-found",
        lambda: Match("kenya", "found", _KENYA),
        "Match(kenya -> Kenya  country/KEN  (place))",
        True,
    ),
    (
        "match-ambiguous",
        lambda: Match(LONG, "ambiguous", None, (_KENYA,) * 5),
        "Match(Kenya's percent of total government exp… -> ambiguous: "
        "Kenya  country/KEN | Kenya  country/KEN | Kenya  country/KEN | +2 more)",
        True,
    ),
    (
        "match-not-held",
        lambda: Match("Atlantis", "not_held"),
        "Match(Atlantis -> not held)",
        True,
    ),
    (
        "match-not-held-with-near-matches",
        lambda: Match("Kenyaa", "not_held", near_matches=(_KENYA,) * 4),
        "Match(Kenyaa -> not held; nearest: "
        "Kenya  country/KEN | Kenya  country/KEN | Kenya  country/KEN | +1 more)",
        True,
    ),
    (
        "match-not-held-with-its-node",
        lambda: Match("Kenya", "not_held", _KENYA),
        "Match(Kenya -> not held: Kenya  country/KEN  (place))",
        True,
    ),
    (
        "node-member",
        lambda: NodeMember("Purpose/11220", "Primary education", "11220"),
        "NodeMember(Primary education  Purpose/11220  code 11220)",
        True,
    ),
    (
        "members",
        lambda: Members((NodeMember("a", "A"),), 1200, ("dates_not_held",)),
        "Members(1 of 1200 members; gaps: dates_not_held)",
        True,
    ),
    (
        "members-all",
        lambda: Members((NodeMember("a", "A"),)),
        "Members(1 member)",
        True,
    ),
    ("recipe", lambda: rank(SPEC_ID), f"rank({SPEC_ID})", True),
    ("code-undefined", lambda: Code("x_y", None, {}), "Code(x_y)", True),
    (
        "code",
        lambda: Code("spec_not_found", "No definition is registered.", {}),
        "Code(spec_not_found: No definition is registered.)",
        True,
    ),
    (
        "stat-vars",
        _stat_vars,
        "StatVars(5 StatVars, complete; gaps: labels_not_held)",
        True,
    ),
    (
        "stat-vars-one",
        lambda: _stat_vars(source="source/OECD"),
        "StatVars(1 StatVar, complete; gaps: labels_not_held)",
        True,
    ),
    (
        "stat-vars-origin-not-served",
        lambda: read_stat_var_table(
            table_bytes(metadata={"origins_served": ["dfo"]})
        ).select(origin="un"),
        "StatVars(0 StatVars, incomplete; gaps: labels_not_held, origin_not_served)",
        True,
    ),
    (
        "error",
        lambda: NotFoundError("No entry.", code="code_not_found", trace_id="4f2a"),
        "NotFoundError('No entry. [code_not_found trace=4f2a]')",
        True,
    ),
    (
        "search-warning",
        lambda: SearchWarning("Shows 2022.", code="closest_match"),
        "SearchWarning('Shows 2022. [closest_match]')",
        True,
    ),
    ("latest-year", lambda: latest_year(-4), "latest_year(-4)", True),
    (
        "left-out-series",
        lambda: LeftOutSeries(
            {"financingRecipient": "country/NGA"},
            LeftOutStep("growth", 0),
            "data",
            "endpoint_missing",
            1,
        ),
        "LeftOutSeries(financingRecipient=country/NGA: growth dropped 1 row from "
        "data, endpoint_missing)",
        True,
    ),
    (
        "left-out-series-of-a-computed-frame",
        lambda: LeftOutSeries(
            {
                "stat_var": "dcid:ops_" + "f72f" * 8,
                "financingRecipient": "country/NGA",
            },
            LeftOutStep("growth", 0),
            "data",
            "endpoint_missing",
            1,
        ),
        "LeftOutSeries(financingRecipient=country/NGA: growth dropped 1 row from "
        "data, endpoint_missing)",
        True,
    ),
    (
        "left-out-series-long-entity",
        lambda: LeftOutSeries(
            {"donor": "dcid:" + "a" * 70, "stat_var": "dcid:MalariaGrants"},
            LeftOutStep("quotient_of", 1),
            "other",
            "unmatched_key",
            2,
        ),
        f"LeftOutSeries(donor=dcid:{'a' * 70}, stat_var=dcid:MalariaGrants: "
        "quotient_of dropped 2 rows from other, unmatched_key)",
        True,
    ),
    (
        "card",
        lambda: Card(
            "comp_ad956b407b1623ec17cfcd5501",
            1,
            "line",
            _dataset().ref,
            "German ODA, last ten years",
        ),
        'Card(line comp_ad956b407b1623ec17cfcd5501, "German ODA, last ten years", '
        f"draws {_dataset().members[0].spec.spec_id} at "
        f"{_dataset().members[0].content_version})",
        True,
    ),
    (
        "share",
        lambda: Share(
            "comp_1",
            "https://developmentfinance.org/s/k3Qx8vTa",
            "https://developmentfinance.org/embed/k3Qx8vTa",
            ("https://developmentfinance.org/v2/components/comp_1/slots/1/data",),
            2,
            True,
        ),
        "Share(live https://developmentfinance.org/s/k3Qx8vTa, 1 slot, revision 2)",
        True,
    ),
    (
        "served",
        lambda: Served(
            1,
            "comp_ad956b407b1623ec17cfcd5501",
            1,
            "ops_" + "a" * 32,
            "ocv_" + "b" * 32,
            datetime(2026, 9, 24, 8, 0, tzinfo=UTC),
            True,
        ),
        f"Served(slot 1 comp_ad956b407b1623ec17cfcd5501 from 24 Sep 2026: ops_{'a' * 32} "
        f"at ocv_{'b' * 32} · fetchable)",
        True,
    ),
    (
        "served-no-card",
        lambda: Served(
            2,
            None,
            None,
            None,
            None,
            datetime(2026, 9, 24, 8, 0, tzinfo=UTC),
            False,
        ),
        "Served(slot 2 showed no card from 24 Sep 2026)",
        True,
    ),
    (
        "async-cards",
        lambda: object.__new__(AsyncCards),
        "<AsyncCards: line, bar, table, stat, source>",
        True,
    ),
    (
        "source-row",
        lambda: PartSource(
            key="dataset/InternationalAidTransparencyInitiative",
            label="IATI",
            kind="equivalent",
            status="offered",
            measure_label="disbursements",
            measure_differs=True,
            caveats=("overlapping_reporters",),
        ),
        'PartSource("IATI", key="dataset/InternationalAidTransparencyInitiative", '
        "offered, measure differs: disbursements, 1 caveat)",
        True,
    ),
    (
        "data-warning",
        lambda: DataWarning("No rows.", code="empty_result", severity="warn"),
        "DataWarning('No rows. [empty_result]')",
        True,
    ),
]


@pytest.mark.parametrize(
    ("build", "expected", "whole"),
    [row[1:] for row in ROWS],
    ids=[row[0] for row in ROWS],
)
def test_a_value_object_prints_a_short_summary(
    build: Callable[[], object], expected: str, whole: bool
) -> None:
    text = repr(build())
    lines = text.splitlines()
    assert len(lines) <= 2
    assert all(len(line) <= 200 for line in lines)
    if whole:
        assert text == expected
    else:
        assert expected in text


# Server text that would clear a terminal (ESC [2J), open a C1 control sequence
# (CSI) and break the line.
HOSTILE = "a\u001b[2Jb\u009bc\nd"
_RENDERING = Rendering("parquet", bundle=False)


def _hostile_ref_member() -> RefMember:
    return RefMember(
        (), HOSTILE, Spec(SPEC_ID, {}), HOSTILE, "sha256:" + "0" * 64, _RENDERING
    )


def _hostile_member() -> Member:
    citation = Citation(HOSTILE, (CitationSource("x", HOSTILE),))
    return Member(
        (),
        Spec(SPEC_ID, {}),
        HOSTILE,
        HOSTILE,
        citation,
        "sha256:" + "0" * 64,
        _RENDERING,
    )


def _hostile_dataset() -> Dataset:
    member = recorded_member(sentence=HOSTILE, content_version=HOSTILE)
    return build_dataset([member])


def _revived_answer() -> Answer:
    body = json.loads((DATA.parent / "data-v2/search-1.json").read_text())
    saved = {**body, "sentence": HOSTILE, "trace_id": "trace"}
    text = json.dumps({"format_version": 4, "question": None, "answer": saved})
    with dfo.Client(base_url="https://api.example.org", api_key=False) as client:
        answer = Answer.from_json(text, client=client)
    assert answer.sentence == HOSTILE
    return answer


_HOSTILE_PART = NoDataPart(status="no_data", variable_text=HOSTILE, reason=HOSTILE)

# Each row shows server text through one display path. The multi-line rows show
# several lines by design, so only the server's own line break must go.
HOSTILE_ROWS: list[tuple[str, Callable[[], str], bool]] = [
    ("spec", lambda: repr(Spec(SPEC_ID, {}, HOSTILE)), False),
    ("part", lambda: repr(_HOSTILE_PART), False),
    ("unknown-part", lambda: repr(UnknownPart(status=HOSTILE)), False),
    ("notice", lambda: repr(Notice(HOSTILE, HOSTILE, HOSTILE)), False),
    ("departure", lambda: repr(Departure(HOSTILE, HOSTILE)), False),
    (
        "requested-operation",
        lambda: repr(RequestedOperation(HOSTILE, HOSTILE, over=HOSTILE)),
        False,
    ),
    ("assumption", lambda: repr(Assumption(HOSTILE, HOSTILE, HOSTILE)), False),
    ("option", lambda: repr(Option(HOSTILE, (), {})), False),
    (
        "gap",
        lambda: repr(
            Gap(0, _HOSTILE_PART, "choice", HOSTILE, (Option(HOSTILE, (), {}),))
        ),
        False,
    ),
    ("gap-no-options", lambda: repr(Gap(0, _HOSTILE_PART, "choice", HOSTILE)), False),
    ("citation", lambda: repr(Citation(HOSTILE)), False),
    ("code", lambda: str(Code(HOSTILE, HOSTILE, {})), False),
    ("stat-vars", lambda: repr(_hostile_stat_vars()), False),
    (
        "citation-source",
        lambda: repr(CitationSource("x", HOSTILE, licence=HOSTILE)),
        False,
    ),
    (
        "raw-response",
        lambda: repr(RawResponse(200, {"content-type": HOSTILE}, b"")),
        False,
    ),
    ("member", lambda: repr(_hostile_member()), False),
    ("ref-member", lambda: repr(_hostile_ref_member()), False),
    ("dataset-ref", lambda: repr(DatasetRef((_hostile_ref_member(),))), False),
    ("dataset", lambda: repr(_hostile_dataset()), True),
    ("dataset-html", lambda: _hostile_dataset()._repr_html_(), False),
    ("answer", lambda: repr(_revived_answer()), True),
    ("error-code", lambda: str(NotFoundError("No entry.", code=HOSTILE)), False),
    ("error-trace", lambda: str(NotFoundError("No entry.", trace_id=HOSTILE)), False),
    ("warning-code", lambda: str(DfoWarning("No rows.", code=HOSTILE)), False),
    (
        "left-out-series",
        lambda: repr(
            LeftOutSeries(
                {HOSTILE: HOSTILE}, LeftOutStep(HOSTILE, 0), HOSTILE, HOSTILE, 1
            )
        ),
        False,
    ),
    (
        "data-warning",
        lambda: str(DataWarning("No rows.", code=HOSTILE, severity="warn")),
        False,
    ),
    ("search-warning", lambda: str(SearchWarning("Shows 2022.", code=HOSTILE)), False),
]


@pytest.mark.parametrize(
    ("show", "lines"),
    [row[1:] for row in HOSTILE_ROWS],
    ids=[row[0] for row in HOSTILE_ROWS],
)
def test_server_text_reaches_a_display_without_control_characters(
    show: Callable[[], str], lines: bool
) -> None:
    text = show()
    allowed = {"\n"} if lines else set()
    controls = {
        char
        for char in text
        if unicodedata.category(char) == "Cc" and char not in allowed
    }
    assert controls == set()
    # The server's text shows, its line break a space.
    assert "a[2Jbc d" in text
