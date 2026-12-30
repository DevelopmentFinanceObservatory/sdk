"""Python client for the Development Finance Observatory APIs.

`dfo.search(question)` returns an `Answer` that says what DFO understood.
`answer.fetch()` or `dfo.fetch(spec_or_ref)` returns a `Dataset`, which
`data.save` writes to a Parquet file and `dfo.load` reads back.
`data.provenance` is a `Provenance`, the record of where the data came from,
which `to_json()` gives as JSON text and `Provenance.from_json` reads
back. `Client` and `AsyncClient` carry the same calls for one configuration
each.

`dfo.edit(dataset, window=..., entities=..., currency=...)` stores a changed copy of a
dataset's definition and returns its id, which `dfo.fetch` takes.

`dfo.pin(data)` keeps a Dataset's versions fetchable with no time limit,
`dfo.file_url(member)` links to a member's file for any HTTP client, and
`dfo.latest_year(offset)` names a year DFO settles each time a card is drawn.
`dfo.share(cards, latest=...)` publishes cards from `dfo.cards` as a link that
follows new data or stays fixed; `dfo.snapshot`, `dfo.unshare` and
`dfo.history` fix it, take it down and list what it served.
`dfo.stored_versions(targets)` asks which version of each dataset DFO holds
now, a `StoredVersions` whose `changed_since` names the specs whose version
changed since a build saved an earlier one.

The task modules hold the rest: `dfo.analysis` the calculations DFO runs, each a
recipe `dfo.fetch` takes, `dfo.cards` the charts, tables and numbers DFO draws,
`dfo.errors` the errors and warnings, `dfo.types` what answers and datasets contain,
`dfo.lookup` names, codes and StatVars, and `dfo.auth` keys and headers.
"""

from dfo import analysis, auth, cards, errors, lookup, types
from dfo._client.client import AsyncClient
from dfo._client.default import (
    cite,
    configure,
    edit,
    fetch,
    file_url,
    history,
    keep,
    pin,
    search,
    share,
    shown_frame,
    snapshot,
    stored_versions,
    unshare,
)
from dfo._core.periods import latest_year
from dfo._core.refs import DatasetRef
from dfo._core.types import Spec
from dfo._datasets.bundle import load
from dfo._datasets.dataset import Dataset, Provenance
from dfo._datasets.stored_versions import StoredTarget, StoredVersions
from dfo._sync._client.client import Client
from dfo._sync._search.answer import Answer
from dfo._version import __version__

__all__ = [
    "Answer",
    "AsyncClient",
    "Client",
    "Dataset",
    "DatasetRef",
    "Provenance",
    "Spec",
    "StoredTarget",
    "StoredVersions",
    "__version__",
    "analysis",
    "auth",
    "cards",
    "cite",
    "configure",
    "edit",
    "errors",
    "fetch",
    "file_url",
    "history",
    "keep",
    "latest_year",
    "load",
    "lookup",
    "pin",
    "search",
    "share",
    "shown_frame",
    "snapshot",
    "stored_versions",
    "types",
    "unshare",
]
