"""Lookups on the default client: a DFO error code's registry entry, and every
StatVar Search serves.

`dfo.lookup.stat_vars()` and `client.lookup.stat_vars()` make the same request;
`dfo.configure` sets the client these functions use. The results are the `Code`
and `StatVars` types in `dfo.types`.
"""

from dfo._client.default import (
    code,  # ty: ignore[deprecated] -- re-exported until `code` is removed
    error_code,
    stat_vars,
)

__all__ = ["code", "error_code", "stat_vars"]
