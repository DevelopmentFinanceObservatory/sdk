"""Lookups on the default client: what names mean, a graph node and its members, a
DFO error code's registry entry, and every StatVar Search serves.

`dfo.lookup.resolve("Kenya")` and `client.lookup.resolve("Kenya")` make the same
request; `dfo.configure` sets the client these functions use. The results are the
`Match`, `Node`, `Members`, `Code` and `StatVars` types in `dfo.types`.
"""

from dfo._client.default import (
    code,  # ty: ignore[deprecated] -- re-exported until `code` is removed
    error_code,
    members,
    node,
    resolve,
    stat_vars,
)

__all__ = ["code", "error_code", "members", "node", "resolve", "stat_vars"]
