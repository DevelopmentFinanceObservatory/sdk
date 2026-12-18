"""The types a caller annotates with: the parts of an answer, the pieces of a
dataset and the results of `dfo.lookup`.

`dfo` itself holds `Answer`, `Dataset`, `Spec` and `DatasetRef`; this module
holds what they contain, the asynchronous `AsyncAnswer`, the `Recipe` that
`dfo.analysis.recipe` describes, `LatestYear`, what `dfo.latest_year` returns,
the `Card` a `dfo.cards` call stores, the `Share` `dfo.share` publishes and the
`Served` frames `dfo.history` lists.

It also holds the argument types the public signatures name: `Start`, `Year`,
`Columns`, `Pairing`, `Aggregation` and `GrowthChange` for `dfo.analysis`;
`Source` and `StatChange` for `dfo.cards`; and `ShareTarget` and `Moment` for
the share calls and `dfo.fetch(share, as_of=...)`; and `PriceBasis` for
`dfo.fetch(spec, price_basis=...)`, whose choices a spec's `UnitConversion`
and its `ConversionCurrency` entries describe. `Freshness` is what
`dfo.fetch(ref, latest="stored")` reports as `dataset.freshness`, and
`SummedReading` each reading a recipe summed over its StatVars, as
`dataset.stat_vars_summed` lists them. `CallTimeout`
types a call's `timeout`, and `CLIENT_TIMEOUT`, its default, stands for the client's
`timeout`, so a wrapper can pass it through. `ClientTimeoutArgument` and
`MaxRetriesArgument` type a client's `timeout` and `max_retries`, and
`FROM_ENVIRONMENT`, their default, reads `DFO_TIMEOUT` and `DFO_MAX_RETRIES`.

`StatVars` is what `dfo.lookup.stat_vars` returns, and `StatVarOrigin` the
origin groups its `origin` takes.

`Severity`, `AssumptionKind`, `DepartureCode`, `NoDataReason`, `DeclinedReason`,
`ResolveKind`, `SettledBy`, `SourceKind`, `SourceStatus` and `SourceReason` are the values the served contract lists for each field. A
field the client reads takes `Name | str`, since a newer server can send a value
the contract does not list yet; an option the client takes, such as `kinds`,
takes `Name`.
"""

from dfo._core.lookup_results import Catalogue, Code, Entity, Match, Node
from dfo._core.periods import LatestYear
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
    ConversionCurrency,
    DefinitePart,
    Departure,
    Gap,
    GapKind,
    Layout,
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
    UnitConversion,
    UnknownPart,
    UnsupportedPart,
    Window,
)
from dfo._datasets.build import Progress
from dfo._datasets.bundle import BundleLimits
from dfo._datasets.dataset import (
    Freshness,
    KeptSeries,
    LeftOutSeries,
    LeftOutStep,
    PartyTotalsLeftOut,
    SummedReading,
)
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
from dfo._datasets.recipe import (
    Aggregation,
    Columns,
    GrowthChange,
    Pairing,
    Recipe,
    Start,
    Year,
)
from dfo._generated.wire import (
    AssumptionKind,
    DeclinedReason,
    DepartureCode,
    NoDataReason,
    ResolveKind,
    Severity,
)
from dfo._search.answer import AsyncAnswer
from dfo._search.stat_vars import StatVarOrigin, StatVars

__all__ = [
    "CLIENT_TIMEOUT",
    "FROM_ENVIRONMENT",
    "Aggregation",
    "Alternative",
    "Assumption",
    "AssumptionKind",
    "AsyncAnswer",
    "BundleLimits",
    "CallTimeout",
    "Candidate",
    "CandidatesPart",
    "Card",
    "CardKind",
    "CardSelection",
    "Catalogue",
    "Citation",
    "CitationSource",
    "ClientTimeoutArgument",
    "Code",
    "Columns",
    "ComponentCitation",
    "ConversionCurrency",
    "DeclinedReason",
    "DefinitePart",
    "Departure",
    "DepartureCode",
    "DerivedMember",
    "DerivedRefMember",
    "DerivedSpec",
    "Entity",
    "Freshness",
    "Gap",
    "GapKind",
    "Groupby",
    "GrowthChange",
    "KeptSeries",
    "LatestYear",
    "Layout",
    "LeftOutSeries",
    "LeftOutStep",
    "Match",
    "MaxRetriesArgument",
    "Member",
    "Moment",
    "NextRequest",
    "NoDataPart",
    "NoDataReason",
    "Node",
    "Notice",
    "Option",
    "Pairing",
    "Part",
    "PartSource",
    "PartyTotalsLeftOut",
    "PriceBasis",
    "Progress",
    "RawResponse",
    "Recipe",
    "RefMember",
    "Refusal",
    "Rendering",
    "RequestedOperation",
    "ResolveKind",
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
    "Start",
    "StatChange",
    "StatVarOrigin",
    "StatVars",
    "SummedReading",
    "UnitConversion",
    "UnknownPart",
    "UnsupportedPart",
    "VersionRefMember",
    "Window",
    "Year",
]
