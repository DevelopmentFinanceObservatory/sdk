"""The types a caller annotates with: the parts of an answer, the pieces of a
dataset and the results of `dfo.lookup`.

`dfo` itself holds `Answer`, `Dataset`, `Spec` and `DatasetRef`; this module
holds what they contain, the asynchronous `AsyncAnswer`, `LatestYear`, what
`dfo.latest_year` returns, the `Card` a `dfo.cards` call stores, the `Share`
`dfo.share` publishes and the `Served` frames `dfo.history` lists.

It also holds the argument types the public signatures name: `Source`, `Year` and
`StatChange` for `dfo.cards`; `ShareTarget` and `Moment` for the share calls and
`dfo.fetch(share, as_of=...)`; and `PriceBasis` for
`dfo.fetch(spec, price_basis=...)`. `CallTimeout`
types a call's `timeout`, and `CLIENT_TIMEOUT`, its default, stands for the client's
`timeout`, so a wrapper can pass it through. `ClientTimeoutArgument` and
`MaxRetriesArgument` type a client's `timeout` and `max_retries`, and
`FROM_ENVIRONMENT`, their default, reads `DFO_TIMEOUT` and `DFO_MAX_RETRIES`.

`BuildProgress` is what a fetch calls its `on_progress` with, and `ProgressHandler`
types that function. `Recipe` is what the functions of `dfo.analysis` return.

`Match`, `Node` and `Members` are what `dfo.lookup.resolve`, `node` and `members`
return. A `NodeMember` is one of `Members.items`, and `Member` one version inside a
`Dataset`. `StatVars` is what `dfo.lookup.stat_vars` returns, and `StatVarOrigin`
the origin groups its `origin` takes.

A file saved by an earlier client can hold what no fetch returns today, and
`dfo.load` fills `DerivedMember`, `RefMember`, `Root` and `LeftOutSeries` from it.

`Severity`, `SettledBy`, `SourceKind`, `SourceStatus` and `SourceReason` are the
values DFO gives each field. Such a field takes `Name | str`, since a newer server can
send a value this client does not list.
"""

from dfo._core.lookup_results import Code, Match, Members, Node, NodeMember
from dfo._core.periods import LatestYear, Year
from dfo._core.raw_response import RawResponse
from dfo._core.refs import (
    DerivedMember,
    DerivedRefMember,
    DerivedSpec,
    Groupby,
    Member,
    RefMember,
    ResolvedPeriod,
    Root,
    VersionRefMember,
)
from dfo._core.timeouts import (
    CLIENT_TIMEOUT,
    FROM_ENVIRONMENT,
    CallTimeout,
    ClientTimeoutArgument,
    MaxRetriesArgument,
)
from dfo._core.types import (
    Alternative,
    Assumption,
    Candidate,
    CandidatesPart,
    Citation,
    CitationSource,
    DefinitePart,
    Departure,
    Gap,
    GapKind,
    NextRequest,
    NoDataPart,
    Notice,
    Option,
    Part,
    PartSource,
    PriceBasis,
    Refusal,
    Rendering,
    RequestedOperation,
    SettledBy,
    SourceKind,
    SourceReason,
    SourceStatus,
    UnknownPart,
    UnsupportedPart,
    Window,
)
from dfo._datasets.analysis import Recipe
from dfo._datasets.bundle import BundleLimits
from dfo._datasets.dataset import (
    KeptSeries,
    LeftOutSeries,
    LeftOutStep,
    PartyTotalsLeftOut,
)
from dfo._datasets.progress import BuildProgress, ProgressHandler
from dfo._datasets.publication import (
    Card,
    CardKind,
    CardSelection,
    ComponentCitation,
    Moment,
    Served,
    Share,
    ShareTarget,
    ShownFrame,
    Source,
    StatChange,
)
from dfo._generated.wire import Severity
from dfo._search.answer import AsyncAnswer
from dfo._search.stat_vars import StatVarOrigin, StatVars

__all__ = [
    "CLIENT_TIMEOUT",
    "FROM_ENVIRONMENT",
    "Alternative",
    "Assumption",
    "AsyncAnswer",
    "BuildProgress",
    "BundleLimits",
    "CallTimeout",
    "Candidate",
    "CandidatesPart",
    "Card",
    "CardKind",
    "CardSelection",
    "Citation",
    "CitationSource",
    "ClientTimeoutArgument",
    "Code",
    "ComponentCitation",
    "DefinitePart",
    "Departure",
    "DerivedMember",
    "DerivedRefMember",
    "DerivedSpec",
    "Gap",
    "GapKind",
    "Groupby",
    "KeptSeries",
    "LatestYear",
    "LeftOutSeries",
    "LeftOutStep",
    "Match",
    "MaxRetriesArgument",
    "Member",
    "Members",
    "Moment",
    "NextRequest",
    "NoDataPart",
    "Node",
    "NodeMember",
    "Notice",
    "Option",
    "Part",
    "PartSource",
    "PartyTotalsLeftOut",
    "PriceBasis",
    "ProgressHandler",
    "RawResponse",
    "Recipe",
    "RefMember",
    "Refusal",
    "Rendering",
    "RequestedOperation",
    "ResolvedPeriod",
    "Root",
    "Served",
    "SettledBy",
    "Severity",
    "Share",
    "ShareTarget",
    "ShownFrame",
    "Source",
    "SourceKind",
    "SourceReason",
    "SourceStatus",
    "StatChange",
    "StatVarOrigin",
    "StatVars",
    "UnknownPart",
    "UnsupportedPart",
    "VersionRefMember",
    "Window",
    "Year",
]
