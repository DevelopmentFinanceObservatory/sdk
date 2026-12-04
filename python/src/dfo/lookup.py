"""Lookups on the default client: names to graph nodes, a node by its dcid, a
DFO error code's registry entry, what Search holds data on, and every StatVar
Search serves.

`dfo.lookup.resolve("Nigeria")` and `client.lookup.resolve("Nigeria")` make the
same request; `dfo.configure` sets the client these functions use. The results
are the `Match`, `Node`, `Code`, `Catalogue` and `StatVars` types in
`dfo.types`.
"""

from dfo._client.default import (
    catalogue,
    code,  # ty: ignore[deprecated] -- re-exported until `code` is removed
    error_code,
    node,
    resolve,
    stat_vars,
)
from dfo._generated.wire import ResolveKind

__all__ = [
    "ResolveKind",
    "catalogue",
    "code",
    "error_code",
    "node",
    "resolve",
    "stat_vars",
]
