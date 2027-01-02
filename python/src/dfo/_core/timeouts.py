"""The value a call's `timeout` takes when the caller leaves it out.

A client's `timeout` bounds each whole call, retries, waits and downloads included,
unless the call passes one, where None means no bound. With `timeout=None` on the
client, `search` waits `SEARCH_TIMEOUT` and `fetch` as long as the server takes.

`ClientSeconds` and `ClientDeadline` mark a bound that came from the client, so a
message about it names the client's `timeout`.
"""

from enum import Enum
from typing import Final, Literal, override


class ClientTimeout(Enum):
    CLIENT_TIMEOUT = "client timeout"

    @override
    def __repr__(self) -> str:
        return "CLIENT_TIMEOUT"


CLIENT_TIMEOUT: Final = ClientTimeout.CLIENT_TIMEOUT
"""A call's `timeout` left out: the client's `timeout` bounds the call, else the
call's own default."""

type CallTimeout = float | Literal[ClientTimeout.CLIENT_TIMEOUT] | None
"""A call's `timeout`: seconds, None for no bound, or `CLIENT_TIMEOUT`."""

SEARCH_TIMEOUT: Final = 60.0
"""The bound on a Search request a call's `timeout` leaves open, in seconds:
longer than Search's 45-second soft deadline, so a slow answer arrives whole."""


class FromEnvironment(Enum):
    FROM_ENVIRONMENT = "from environment"

    @override
    def __repr__(self) -> str:
        return "FROM_ENVIRONMENT"


FROM_ENVIRONMENT: Final = FromEnvironment.FROM_ENVIRONMENT
"""A client's `timeout` or `max_retries` left out: `DFO_TIMEOUT` or
`DFO_MAX_RETRIES` sets it when non-empty, else the default applies."""

type ClientTimeoutArgument = float | Literal[FromEnvironment.FROM_ENVIRONMENT] | None
"""A client's `timeout`: seconds, None for no client bound, or `FROM_ENVIRONMENT`."""

type MaxRetriesArgument = int | Literal[FromEnvironment.FROM_ENVIRONMENT]
"""A client's `max_retries`: a count from 0 to 10, or `FROM_ENVIRONMENT`."""


class ClientSeconds(float):
    """A call's bound in seconds that came from the client's `timeout`."""


class ClientDeadline(float):
    """A call's deadline, as a clock reading, that the client's `timeout` set."""


def passed(deadline: float) -> str:
    whose = "client's" if isinstance(deadline, ClientDeadline) else "call's"
    return f"the {whose} timeout passed"


def ran_out(timeout: float | None) -> str:
    if timeout is None:
        return ""
    whose = "client's" if isinstance(timeout, ClientSeconds) else "call's"
    return f" after {timeout:g} s, the {whose} timeout"
