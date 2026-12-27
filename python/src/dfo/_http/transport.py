"""The HTTP transport every DFO client call goes through.

The transport owns the base URL, the key, retries, deadlines and the reading of
problem documents. A path resolves under the base URL and a root-relative URL
the server returns resolves against the base URL's origin. The key travels only
to that origin. A file a files route redirects to is fetched by `download`, with
the client's headers and key on the API's origin and with a bare request on the
storage host. Under `DFO_OFFLINE=1` every request raises `offline` before it is
sent.

The base URL is an absolute http or https URL with no userinfo, query, fragment,
dot segment or backslash, whose port, when it names one, is 1 to 65535, and
whose host, when it reads as an IPv4 address, is four decimal numbers such as
127.0.0.1, not `127.1` or `2130706433` (`base_url_invalid`). A
client built with no base URL reads `DFO_BASE_URL`, and with that unset or empty
uses the public API. Two
URLs share an origin when their scheme, host and port match after lower-casing,
dropping the scheme's default port and a host's trailing dot. A key never
travels over plain http to a host that is not loopback (`insecure_transport`).
Loopback is `localhost`, a name under `.localhost`, an address in 127.0.0.0/8 or
`[::1]`, compared lower case without one trailing dot. A key, header name or
header value with a character the header cannot hold is refused before any
request (`key_invalid`, `header_invalid`), and so is a header that frames the
message or names a hop, such as `Content-Length` or `Connection`, which httpx2
sets itself, or names `X-DFO-Client`, which the client sets on every request to
the API's origin and on none to another. A path with a dot segment is refused
(`invalid_argument`).

A forked child keeps its parent's transports and settings. The first request in a
new process builds a fresh connection pool over the proxies the parent read, and
keeps the inherited pool open and untouched, since its connections belong to the
parent.

The client's `attempt_timeout` bounds one whole attempt, body included, and a
call's deadline bounds the whole call. The client's `timeout` sets that deadline
for a call that names none, such as a lookup. A signed download's attempt runs to
the call's deadline, and fails retryably (`network_error`) once no byte arrives for
`DOWNLOAD_STALL_S`. A files route that answers the file with a 200 has its body
read the same way, the attempt's timeout bounding only the wait for its headers.
The asynchronous transport can cancel platform name resolution at those limits. Its generated synchronous form cannot: blocking
platform name resolution may run past a timeout or deadline. After name
resolution, both forms clamp the connect, TLS handshake, and each read and write
to the time left on the attempt. A header provider gets the time left on the
attempt too, except in the generated synchronous form, which calls it on the
caller's thread without a bound. The key resolves when the transport is built,
and again after a 401.
"""

import copy
import ipaddress
import json as jsonlib
import math
import os
import platform
import re
import ssl
from collections.abc import AsyncIterable, AsyncIterator, Generator, Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal, NoReturn, Self
from urllib.parse import unquote, urlsplit

import httpcore2
import httpx2

from dfo._config.keys import ApiKeyArgument, KeyState, ResolvedKey
from dfo._core.base_error import mark_landed
from dfo._core.codes import (
    BASE_URL_INVALID,
    CONTRACT_VIOLATION,
    DEADLINE_EXCEEDED,
    DOWNLOAD_FAILED,
    HEADER_INVALID,
    INSECURE_TRANSPORT,
    INVALID_ARGUMENT,
    NETWORK_ERROR,
    OFFLINE,
    PROXY_INVALID,
    RESPONSE_TOO_LARGE,
    ROUTE_DEPRECATED,
    SERVER_WARNING,
    UNEXPECTED_RESPONSE,
)
from dfo._core.errors import DfoError, client_error, client_warning, warn_once
from dfo._core.refusals import (
    json_body,
    maps_to_class,
    problem_error,
    trace_header,
    trace_id_of,
)
from dfo._core.text import (
    authority_parts,
    control_fault,
    has_dot_segment,
    header_fault,
    is_token,
    key_fault,
    origin_of,
    quoted,
    redacted,
    same_origin_url,
)
from dfo._core.timeouts import (
    CLIENT_TIMEOUT,
    FROM_ENVIRONMENT,
    CallTimeout,
    ClientDeadline,
    ClientSeconds,
    ClientTimeout,
    ClientTimeoutArgument,
    MaxRetriesArgument,
    passed,
)
from dfo._core.types import ComponentApi, DataApi, GraphApi, SearchApi
from dfo._http.hooks import (
    AsyncHeaderProvider,
    AsyncSleep,
    Clock,
    OverranError,
    async_sleep,
    async_within,
    event_loop,
    monotonic,
)
from dfo._http.proxies import (
    KEEPALIVE_EXPIRY_S,
    MAX_CONNECTIONS,
    MAX_KEEPALIVE_CONNECTIONS,
    core_url,
    environment_proxies,
    httpx_errors,
)
from dfo._version import __version__

DEFAULT_BASE_URL = "https://developmentfinance.org/api/v1"
USER_AGENT = f"dfo-python/{__version__}"

# The header naming the client, its version and the runtime on every API request.
CLIENT_HEADER = "X-DFO-Client"


def client_identity(version: str, runtime: str, runtime_version: str) -> str:
    """The `X-DFO-Client` value of `dfo-python` at `version` on `runtime`, with the
    runtime's major and minor version, as `dfo-python/0.1.0 (CPython 3.14)`."""
    major, minor = runtime_version.split(".")[:2]
    return f"dfo-python/{version} ({runtime} {major}.{minor})"


CLIENT_IDENTITY = client_identity(
    __version__, platform.python_implementation(), platform.python_version()
)

# The host that serves the signed URLs a files route redirects to.
STORAGE_ORIGIN = "https://storage.googleapis.com"

_BACKOFF_FIRST = 0.5
_BACKOFF_CAP = 8.0

# The longest `Retry-After` a refusal is waited for. A longer one, or one past
# the call's deadline, raises the refusal at once with its `retry_after` set.
RETRY_AFTER_MAX_S = 60.0

# The decoded bytes a downloaded file may hold when its manifest names no size.
DOWNLOAD_MAX_BYTES = 2 * 2**30

# The longest a signed download waits for its connection, TLS handshake
# included, or for its next byte, in seconds. A download that waits this long
# fails retryably (`network_error`).
DOWNLOAD_STALL_S = 30.0

# The decoded bytes an API response's body may hold, the larger of 16 MiB and ten
# times the largest JSON body recorded, rounded. That body is `/search/schema` in
# tests/data/search-schema.json, 345,617 bytes, above every response body in
# contract/scenarios (184,201 bytes at most, serialized without spaces), so the
# 16 MiB floor applies.
JSON_BODY_MAX_BYTES = 16 * 2**20

# The most retries a client takes, and the count it takes by default.
_RETRIES_MAX = 10
_DEFAULT_MAX_RETRIES = 2

# The variables a client's `timeout` and `max_retries` left out read, and the
# ASCII text each takes: seconds such as `300` or `2.5`, and a count such as `5`.
TIMEOUT_VARIABLE = "DFO_TIMEOUT"
MAX_RETRIES_VARIABLE = "DFO_MAX_RETRIES"
_SECONDS_TEXT = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_COUNT_TEXT = re.compile(r"[0-9]+")

# A host other than an IPv6 address whose last label is a number, which a URL
# parser reads as an IPv4 address, such as `127.1`, `0x7f.1` or `2130706433`.
_NUMERIC_HOST = re.compile(r"(?:[^:]*\.)?(?:0x[0-9a-f]*|[0-9]+)")

# The headers that frame a message or concern one hop, lower case. httpx2 and
# h11 set the framing and the host themselves, and a caller's value would
# contradict the body sent or the connection used.
_TRANSPORT_HEADERS = frozenset(
    {
        "content-length",
        "transfer-encoding",
        "host",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
    }
)

# The methods a request may use.
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})

# A `Retry-After` value: ASCII digits, or an IMF-fixdate.
_SECONDS = re.compile(r"[0-9]+")
_IMF_FIXDATE = re.compile(
    r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun), [0-9]{2} "
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) [0-9]{4} "
    r"[0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
)

# The pools a forked child inherited, held so that no collection closes the
# parent's connections from the child.
_inherited: list[object] = []


def offline() -> bool:
    """Whether `DFO_OFFLINE=1` limits the client to its local cache."""
    return os.environ.get("DFO_OFFLINE") == "1"


def _refuse_offline(request: str) -> None:
    """Raise `offline` before `request` when `DFO_OFFLINE=1` forbids the network."""
    if offline():
        raise client_error(
            OFFLINE, f"DFO_OFFLINE=1 is set, and {request} needs the network"
        )


type BaseUrlSource = Literal["argument", "environment", "default"]


@dataclass(frozen=True)
class BaseUrl:
    """A checked base URL and where it came from.

    Attributes:
        url: The base URL, its origin and path with no trailing slash.
        origin: Its scheme, host and port.
        source: `argument` for a `base_url` passed in, `environment` for
            `DFO_BASE_URL`, `default` for the public API.
        in_clear: Whether a request to it crosses the network unencrypted,
            over plain http to a host that is not loopback.
    """

    url: str
    origin: str
    source: BaseUrlSource
    in_clear: bool

    @property
    def legacy(self) -> bool:
        """Whether the caller configured a legacy base path."""
        return self.source != "default" and urlsplit(self.url).path.endswith(
            ("/api", "/api/v1")
        )


def resolve_base_url(
    base_url: str | None, *, env: Mapping[str, str] | None = None
) -> BaseUrl:
    """The base URL a client uses: `base_url`, else a non-empty `DFO_BASE_URL`,
    else the public API.

    Args:
        base_url: The client's argument; None looks the URL up.
        env: The environment, defaulting to this process's.

    Raises:
        InvalidRequestError: The URL is not a string, is empty, holds a
            character outside visible ASCII, is not an absolute http or https
            URL, carries userinfo, a query, a fragment, a dot segment or a
            backslash, or names a port that is not 1 to 65535
            (`base_url_invalid`). The message names `DFO_BASE_URL` when the
            URL came from it.
    """
    source: BaseUrlSource = "argument"
    if base_url is None:
        from_env = (os.environ if env is None else env).get("DFO_BASE_URL")
        base_url, source = (
            (from_env, "environment") if from_env else (DEFAULT_BASE_URL, "default")
        )
    url, origin = _split_base_url(base_url, source)
    return BaseUrl(url, origin, source, _sends_in_clear(base_url))


# The variables a client's `data_api`, `v2_base_url` and `search_api` left out read.
DATA_API_VARIABLE = "DFO_DATA_API"
V2_BASE_URL_VARIABLE = "DFO_V2_BASE_URL"
SEARCH_API_VARIABLE = "DFO_SEARCH_API"


def resolve_v2_base_url(
    data_api: DataApi | None,
    v2_base_url: str | None,
    *,
    base: BaseUrl,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """The URL `/v2` paths resolve under, or None for the `/api/v1` data path.

    `data_api` left out reads a non-empty `DFO_DATA_API`, else uses v2 unless
    the configured base ends in `/api` or `/api/v1`. Under
    `v2` the URL is `v2_base_url`, else a non-empty `DFO_V2_BASE_URL`, else the
    origin of `base` followed by `/v2`. The URL must be on the origin of `base`,
    so the key goes only where `base_url` sends it.

    Raises:
        InvalidRequestError: `data_api` or `DFO_DATA_API` is neither `v1` nor
            `v2` (`invalid_argument`), or the v2 base URL is invalid as a
            `base_url` is, or is on another origin (`base_url_invalid`).
    """
    variables = os.environ if env is None else env
    chosen = data_api if data_api is not None else variables.get(DATA_API_VARIABLE)
    if not chosen:
        chosen = "v1" if base.legacy else "v2"
    if chosen == "v1":
        return None
    if chosen != "v2":
        name = "data_api" if data_api is not None else DATA_API_VARIABLE
        raise client_error(INVALID_ARGUMENT, f'{name} is "v1" or "v2", not {chosen!r}')
    default_v2 = (
        base.url if urlsplit(base.url).path.endswith("/v2") else f"{base.origin}/v2"
    )
    url = v2_base_url or variables.get(V2_BASE_URL_VARIABLE) or default_v2
    checked, origin = _split_base_url(url, "argument")
    if origin != base.origin:
        raise client_error(
            BASE_URL_INVALID,
            f"The v2 base URL is on {origin}, not on the API at {base.origin}; "
            "pass a v2_base_url on the base URL's origin",
        )
    return checked


def resolve_search_api(
    search_api: SearchApi | None,
    *,
    v2_base_url: str | None,
    native_default: bool,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Whether `search` posts to `/v2/search/resolve`.

    `search_api` left out reads a non-empty `DFO_SEARCH_API`, else uses the data API version.
    `v2` needs the `/v2` data path, so `v2_base_url` is the one
    `resolve_v2_base_url` gave, None when the client's data path is `/api/v1`.

    Raises:
        InvalidRequestError: `search_api` or `DFO_SEARCH_API` is neither `v1`
            nor `v2`, or is `v2` on a client whose `data_api` is not `v2`
            (`invalid_argument`).
    """
    variables = os.environ if env is None else env
    chosen = (
        search_api if search_api is not None else variables.get(SEARCH_API_VARIABLE)
    )
    name = "search_api" if search_api is not None else SEARCH_API_VARIABLE
    if chosen in (None, ""):
        return native_default
    if chosen == "v1":
        return False
    if chosen != "v2":
        raise client_error(INVALID_ARGUMENT, f'{name} is "v1" or "v2", not {chosen!r}')
    if v2_base_url is None:
        raise client_error(
            INVALID_ARGUMENT,
            f'{name}="v2" reads answers whose datasets fetch through /v2, so it '
            'needs data_api="v2" as well: build the client with data_api="v2"',
        )
    return True


def _surface_v2(option: str | None, surface: str, native_data: bool) -> bool:
    variable = f"DFO_{surface.upper()}_API"
    chosen = option if option is not None else os.environ.get(variable)
    if chosen in (None, ""):
        return native_data
    if chosen == "v1":
        return False
    if chosen == "v2":
        return True
    name = f"{surface}_api" if option is not None else variable
    raise client_error(INVALID_ARGUMENT, f'{name} is "v1" or "v2", not {chosen!r}')


def _setting(source: BaseUrlSource) -> str:
    """What a message calls the setting a base URL from `source` came from."""
    return "DFO_BASE_URL" if source == "environment" else "base_url"


def _split_base_url(base_url: str, source: BaseUrlSource) -> tuple[str, str]:
    """The base URL as its origin and path with no trailing slash, and the origin.

    Raises:
        InvalidRequestError: `base_url` is not a string, is empty, holds a
            character outside visible ASCII, is not an absolute http or https
            URL, carries userinfo, a query, a fragment, a dot segment or a
            backslash, or names a port that is not 1 to 65535
            (`base_url_invalid`).
    """

    def refuse(problem: str) -> NoReturn:
        if source == "environment":
            fix = (
                f"Set it to an absolute https URL, such as {DEFAULT_BASE_URL}, "
                "or unset it for the public API"
            )
        else:
            fix = (
                f"Pass an absolute https URL, such as {DEFAULT_BASE_URL}, "
                "or None for the public API"
            )
        raise client_error(BASE_URL_INVALID, f"{_setting(source)} {problem}. {fix}.")

    if not isinstance(base_url, str):
        refuse(f"is a {type(base_url).__name__}, not a string")
    if not base_url:
        refuse("is empty")
    if fault := key_fault(base_url):
        refuse(f"holds {fault}")
    try:
        parts = urlsplit(base_url)
    except ValueError:
        refuse("is not a URL")
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        refuse("is not an absolute http or https URL")
    if "@" in parts.netloc:
        refuse("carries userinfo; pass the key as api_key")
    if "?" in base_url or "#" in base_url:
        refuse("carries a query or a fragment")
    if has_dot_segment(parts.path):
        refuse("holds a . or .. path segment")
    if "\\" in base_url:
        refuse("holds a backslash")
    authority = authority_parts(parts.netloc)
    if authority is None:
        refuse("names no host, or a port that is not a number")
    if (port := authority[1]) is not None and not (port and 1 <= int(port) <= 65535):
        refuse("names a port that is not a number from 1 to 65535")
    origin = origin_of(base_url)
    if origin is None:
        refuse("names no host")
    host = _host(base_url)
    if _NUMERIC_HOST.fullmatch(host) and _dotted_quad(host) is None:
        refuse(
            "names an IPv4 address in a form other than four decimal numbers, "
            "such as 127.0.0.1"
        )
    return origin + parts.path.rstrip("/"), origin


def _host(url: str) -> str:
    """The host `url` names, lower case, without one trailing dot or the brackets
    of an IPv6 address."""
    return (urlsplit(url).hostname or "").removesuffix(".")


def _dotted_quad(host: str) -> ipaddress.IPv4Address | None:
    """The IPv4 address `host` writes as four decimal numbers from 0 to 255 with
    no leading zero, or None for any other host."""
    try:
        return ipaddress.IPv4Address(host)
    except ValueError:
        return None


def _sends_in_clear(url: str) -> bool:
    """Whether a request to `url` crosses the network unencrypted: plain http
    to a host that is not loopback.

    Loopback is `localhost`, a name under `.localhost`, an address in 127.0.0.0/8
    written as four decimal numbers, or `[::1]`.
    """
    if urlsplit(url).scheme != "http":
        return False
    host = _host(url)
    if host in ("localhost", "::1") or host.endswith(".localhost"):
        return False
    address = _dotted_quad(host)
    return address is None or not address.is_loopback


def _checked_headers(headers: Mapping[str, str], source: str) -> Mapping[str, str]:
    """Return `headers` once every name is an HTTP token that is not a framing or
    hop-by-hop header, and every value is a string of visible ASCII, space and
    tab.

    Raises:
        InvalidRequestError: A value is not a string, or holds a control or
            non-ASCII character, or a name is not a token, or is one of
            `Content-Length`, `Transfer-Encoding`, `Host`, `Connection`,
            `Keep-Alive`, `TE`, `Trailer`, `Upgrade` and `X-DFO-Client`
            (`header_invalid`). The message names the header and the value's faulty character's
            position, and omits the value.
    """
    for name, value in headers.items():
        if not isinstance(value, str):
            raise client_error(
                HEADER_INVALID,
                f"The {name} header from {source} is a {type(value).__name__}; "
                "a header value is a string.",
            )
        if fault := header_fault(value):
            raise client_error(
                HEADER_INVALID,
                f"The {name} header from {source} holds {fault}; a header value "
                "holds visible ASCII, spaces and tabs only. Strip the line break "
                "a command's output ends with.",
            )
        if not isinstance(name, str) or not is_token(name):
            raise client_error(
                HEADER_INVALID,
                f"The header {name!r} from {source} has a name HTTP cannot carry; "
                "a header name holds ASCII letters, digits and !#$%&'*+-.^_`|~ only.",
            )
        if name.lower() in _TRANSPORT_HEADERS:
            raise client_error(
                HEADER_INVALID,
                f"The {name} header from {source} frames the message or the "
                "connection, which the client sets itself; drop it.",
            )
        if name.lower() == CLIENT_HEADER.lower():
            raise client_error(
                HEADER_INVALID,
                f"The {name} header from {source} names the client to the API, "
                "which the client sets itself; drop it, or name your application "
                "in User-Agent.",
            )
    return headers


def _checked_timeout(timeout: float, option: str = "timeout") -> float:
    """Return `timeout` once it is a finite number of seconds above 0. The
    refusal names `option`, the argument that took it.

    Raises:
        InvalidRequestError: It is not (`invalid_argument`).
    """
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int | float)
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise client_error(
            INVALID_ARGUMENT,
            f"{option} is a finite number of seconds above 0, not {timeout!r}",
        )
    return float(timeout)


def _checked_retries(max_retries: int) -> int:
    """Return `max_retries` once it is an integer from 0 to 10.

    Raises:
        InvalidRequestError: It is not (`invalid_argument`).
    """
    if (
        isinstance(max_retries, bool)
        or not isinstance(max_retries, int)
        or not 0 <= max_retries <= _RETRIES_MAX
    ):
        raise client_error(
            INVALID_ARGUMENT,
            f"max_retries is an integer from 0 to {_RETRIES_MAX}, not {max_retries!r}",
        )
    return max_retries


type SettingSource = Literal["argument", "environment", "default"]


def resolve_timeout(
    timeout: ClientTimeoutArgument, *, env: Mapping[str, str] | None = None
) -> tuple[float | None, SettingSource]:
    """A client's bound on each call, in seconds, or None to leave each call
    its own default, and where it came from: `timeout`, else a non-empty
    `DFO_TIMEOUT`, else the default, None. A `timeout` passed in leaves
    `DFO_TIMEOUT` unread.

    Args:
        timeout: The client's argument; `FROM_ENVIRONMENT` looks it up.
        env: The environment, defaulting to this process's.

    Raises:
        InvalidRequestError: `timeout` is not None or a finite number above 0,
            or `DFO_TIMEOUT` is not ASCII digits with an optional fraction,
            such as `300` or `2.5`, naming a finite value above 0
            (`invalid_argument`). The message names the one that held it.
    """
    if timeout is not FROM_ENVIRONMENT:
        return (None if timeout is None else _checked_timeout(timeout)), "argument"
    text = (os.environ if env is None else env).get(TIMEOUT_VARIABLE)
    if not text:
        return None, "default"
    if _SECONDS_TEXT.fullmatch(text) is None or not 0 < float(text) < math.inf:
        raise client_error(
            INVALID_ARGUMENT,
            f"{TIMEOUT_VARIABLE} is seconds above 0 written as digits, such as 300"
            f" or 2.5, not {text!r}. Fix it, or unset it for each call's default",
        )
    return float(text), "environment"


def resolve_max_retries(
    max_retries: MaxRetriesArgument, *, env: Mapping[str, str] | None = None
) -> tuple[int, SettingSource]:
    """A client's retry count and where it came from: `max_retries`, else a
    non-empty `DFO_MAX_RETRIES`, else the default, 2. A `max_retries` passed in
    leaves `DFO_MAX_RETRIES` unread.

    Args:
        max_retries: The client's argument; `FROM_ENVIRONMENT` looks it up.
        env: The environment, defaulting to this process's.

    Raises:
        InvalidRequestError: `max_retries` is not an integer from 0 to 10, or
            `DFO_MAX_RETRIES` is not ASCII digits naming one
            (`invalid_argument`). The message names the one that held it.
    """
    if max_retries is not FROM_ENVIRONMENT:
        return _checked_retries(max_retries), "argument"
    text = (os.environ if env is None else env).get(MAX_RETRIES_VARIABLE)
    if not text:
        return _DEFAULT_MAX_RETRIES, "default"
    # With leading zeros stripped, a count over two digits is out of range. int()
    # refuses a string past 4,300 digits, so the length check comes first.
    digits = text.lstrip("0") or "0"
    if (
        _COUNT_TEXT.fullmatch(text) is None
        or len(digits) > 2
        or int(digits) > _RETRIES_MAX
    ):
        raise client_error(
            INVALID_ARGUMENT,
            f"{MAX_RETRIES_VARIABLE} is a count from 0 to {_RETRIES_MAX} written as"
            f" digits, not {text!r}. Fix it, or unset it for"
            f" {_DEFAULT_MAX_RETRIES} retries",
        )
    return int(digits), "environment"


def _json_content(json: Any, method: str) -> bytes | None:
    """`json` encoded as the body of a `method` request, or None for no body.

    The encoding is httpx2's: UTF-8, no spaces, and no NaN or infinity.

    Raises:
        InvalidRequestError: `json` goes with a GET or HEAD, or cannot be
            encoded as JSON (`invalid_argument`).
    """
    if json is None:
        return None
    if method in ("GET", "HEAD"):
        raise client_error(
            INVALID_ARGUMENT, f"A {method} request carries no body; drop json"
        )
    try:
        text = jsonlib.dumps(
            json, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        return text.encode()
    except (TypeError, ValueError, RecursionError) as error:
        raise client_error(
            INVALID_ARGUMENT, f"The request's json is not JSON: {error}"
        ) from error


def retry_after(response: httpx2.Response) -> float | None:
    """Return the wait a `Retry-After` header asks for, in seconds, or None.

    The value is ASCII digits, a count of seconds, or an IMF-fixdate such as
    `Sun, 06 Nov 1994 08:49:37 GMT`, of which a past date asks for 0. Any other
    value asks for nothing, and the caller backs off on its own.
    """
    value = response.headers.get("retry-after", "").strip()
    if _SECONDS.fullmatch(value):
        return float(value)
    if not _IMF_FIXDATE.fullmatch(value):
        return None
    try:
        moment = parsedate_to_datetime(value)
    except ValueError:
        return None
    return max(0.0, (moment - datetime.now(UTC)).total_seconds())


# The failures of an attempt that never had a connection to send on.
_UNSENT = (
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
    httpx2.ProxyError,
)

# The clock and the reading the attempt in flight must end by, or None when it
# has no deadline. `_DeadlineBackend` reads it at each network operation.
_ATTEMPT: ContextVar[tuple[Clock, float] | None] = ContextVar(
    "dfo_attempt", default=None
)


@contextmanager
def attempt_deadline(clock: Clock, deadline: float | None) -> Generator[None]:
    """Bound post-resolution network operations inside the block to `deadline`."""
    token = _ATTEMPT.set(None if deadline is None else (clock, deadline))
    try:
        yield
    finally:
        _ATTEMPT.reset(token)


# The wait for each byte that a body read inside `stalling_reads` takes, in place of
# the request's own read timeout, or None outside one.
_READ_STALL: ContextVar[float | None] = ContextVar("dfo_read_stall", default=None)


@contextmanager
def stalling_reads(
    clock: Clock, deadline: float | None, stall: float
) -> Generator[None]:
    """Bound reads inside the block to `deadline`, each waiting at most `stall`."""
    token = _READ_STALL.set(stall)
    try:
        with attempt_deadline(clock, deadline):
            yield
    finally:
        _READ_STALL.reset(token)


def _time_left(timeout: float | None, expired: type[Exception]) -> float | None:
    """Return `timeout` clamped to the time left on the attempt in flight.

    Raises:
        Exception: An `expired` timeout, once the attempt's deadline has passed.
    """
    bound = _ATTEMPT.get()
    if bound is None:
        return timeout
    clock, deadline = bound
    left = deadline - clock()
    if left <= 0:
        raise expired("The attempt's deadline passed")
    return left if timeout is None else min(timeout, left)


async def _read_within(response: httpx2.Response, limit: int) -> bool:
    """Read `response`'s body as it decodes, and return whether it fit in `limit`
    bytes. Reading stops once the body passes `limit`, and the response keeps an
    empty body.

    httpx2 decodes a compressed body in pieces of at most 1 MiB, so at most one
    piece past `limit` is held before reading stops.
    """
    pieces = []
    size = 0
    async for piece in response.aiter_bytes():
        size += len(piece)
        if size > limit:
            response._content = b""
            return False
        pieces.append(piece)
    # As `Response.aread` keeps the body it reads.
    response._content = b"".join(pieces)
    return True


class _DeadlineStream(httpcore2.AsyncNetworkStream):
    """A connection whose every read and write waits at most the time left."""

    def __init__(self, stream: httpcore2.AsyncNetworkStream) -> None:
        self._stream = stream

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        stall = _READ_STALL.get()
        return await self._stream.read(
            max_bytes,
            _time_left(timeout if stall is None else stall, httpcore2.ReadTimeout),
        )

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._stream.write(buffer, _time_left(timeout, httpcore2.WriteTimeout))

    async def aclose(self) -> None:
        await self._stream.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        return _DeadlineStream(
            await self._stream.start_tls(
                ssl_context,
                server_hostname,
                _time_left(timeout, httpcore2.ConnectTimeout),
            )
        )

    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class _DeadlineBackend(httpcore2.AsyncNetworkBackend):
    """A network backend whose connections keep to the attempt's deadline.

    httpx2 times each phase on its own, and on HTTP/1.1 httpcore2 takes a body's
    read timeout once, when the body starts. Clamping each operation's timeout
    here bounds the connect, TLS handshake, and every read and write after name
    resolution. The asynchronous backend can cancel name resolution; the
    generated synchronous backend cannot.
    """

    def __init__(self, backend: httpcore2.AsyncNetworkBackend) -> None:
        self._backend = backend

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        return _DeadlineStream(
            await self._backend.connect_tcp(
                host,
                port,
                _time_left(timeout, httpcore2.ConnectTimeout),
                local_address,
                socket_options,
            )
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        return _DeadlineStream(
            await self._backend.connect_unix_socket(
                path, _time_left(timeout, httpcore2.ConnectTimeout), socket_options
            )
        )

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


class _ResponseStream(httpx2.AsyncByteStream):
    """A response body from httpcore2, read with httpx2's errors.

    Closing it returns the connection to the pool.
    """

    def __init__(self, stream: AsyncIterable[bytes]) -> None:
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        with httpx_errors():
            # The generated sync loop stays a loop, as `yield from` has no async form.
            async for part in self._stream:  # noqa: RUF100, UP028
                yield part

    async def aclose(self) -> None:
        close = getattr(self._stream, "aclose", None)
        if close is not None:
            with httpx_errors():
                await close()


def _connection_pool(proxy_url: str | None) -> httpcore2.AsyncConnectionPool:
    """An httpcore2 pool, direct or through `proxy_url`, whose connections keep to
    the attempt's deadline through `_DeadlineBackend`.

    TLS verifies against the system's trust store, or `SSL_CERT_FILE` and
    `SSL_CERT_DIR` when set, as httpx2's own transport does. A socks5 or socks5h
    proxy needs `socksio` installed.

    Raises:
        InvalidRequestError: `proxy_url`'s scheme is not http, https, socks5 or
            socks5h (`proxy_invalid`).
    """
    ssl_context = httpx2.create_ssl_context(verify=True, trust_env=True)
    # httpcore2 declares a stand-in class when anyio or socksio is missing, so
    # the isinstance checks narrow its types.
    network = httpcore2.AnyIOBackend()
    assert isinstance(network, httpcore2.AsyncNetworkBackend)
    backend = _DeadlineBackend(network)
    limits: dict[str, Any] = {
        "max_connections": MAX_CONNECTIONS,
        "max_keepalive_connections": MAX_KEEPALIVE_CONNECTIONS,
        "keepalive_expiry": KEEPALIVE_EXPIRY_S,
    }
    if proxy_url is None:
        return httpcore2.AsyncConnectionPool(
            ssl_context=ssl_context, network_backend=backend, **limits
        )
    scheme = urlsplit(proxy_url).scheme
    if scheme not in ("http", "https", "socks5", "socks5h"):
        raise client_error(
            PROXY_INVALID,
            f"A proxy URL's scheme is http, https, socks5 or socks5h, not {scheme!r}",
            builtin=ValueError,
        )
    proxy = httpx2.Proxy(proxy_url)
    if scheme in ("http", "https"):
        return httpcore2.AsyncHTTPProxy(
            proxy_url=core_url(proxy.url),
            proxy_auth=proxy.raw_auth,
            proxy_headers=proxy.headers.raw,
            proxy_ssl_context=proxy.ssl_context,
            ssl_context=ssl_context,
            network_backend=backend,
            **limits,
        )
    pool = httpcore2.AsyncSOCKSProxy(
        proxy_url=core_url(proxy.url),
        proxy_auth=proxy.raw_auth,
        ssl_context=ssl_context,
        network_backend=backend,
        **limits,
    )
    assert isinstance(pool, httpcore2.AsyncConnectionPool)
    return pool


class _DeadlineTransport(httpx2.AsyncBaseTransport):
    """An httpx2 transport over an httpcore2 pool whose every network operation
    keeps to the attempt's deadline.

    It sends as httpx2's own transport does: HTTP/1.1, no connection retries,
    the request's extensions (its timeouts among them) passed to httpcore2 and
    the response's passed back, and httpcore2's errors raised as httpx2's.
    """

    def __init__(self, proxy_url: str | None = None) -> None:
        self._pool = _connection_pool(proxy_url)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        assert isinstance(request.stream, httpx2.AsyncByteStream)
        core_request = httpcore2.Request(
            method=request.method,
            url=core_url(request.url),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        with httpx_errors():
            response = await self._pool.handle_async_request(core_request)
        assert isinstance(response.stream, AsyncIterable)
        return httpx2.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_ResponseStream(response.stream),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        with httpx_errors():
            await self._pool.aclose()


async def _check_location(response: httpx2.Response) -> None:
    """Refuse a redirect whose `Location` does not resolve to an http or https
    URL with a host, such as one with a malformed IPv6 host or port, or a
    `javascript:` URL.

    Raises:
        ContractError: The `Location` is not such a URL (`unexpected_response`).
    """
    if not response.has_redirect_location:
        return
    try:
        target = response.request.url.join(response.headers["location"])
        if target.scheme not in {"http", "https"} or not target.host:
            raise httpx2.InvalidURL("not an http or https URL with a host")
    except httpx2.InvalidURL:
        request = response.request
        raise client_error(
            UNEXPECTED_RESPONSE,
            f"{request.method} {request.url} answered a redirect whose Location "
            "is not a URL",
            status=response.status_code,
            trace_id=trace_header(response),
        ) from None


class _Pool:
    """The httpx2 client a transport and its copies send through.

    The first use in a process other than the one that built it, a forked child,
    builds a fresh client and keeps the inherited one, unclosed, in
    `_inherited`. Sending on the parent's connections, or closing them, would
    garble the parent's traffic. An async client's connections belong to the
    event loop that opened them, so the first use on another loop builds a fresh
    client too. The old loop has usually closed, and its connections with it. A
    client over a transport the caller passed in is kept as it is, since that
    transport holds its own connections. Once closed, the pool refuses every use.

    The proxies come from the environment, or on macOS and Windows the system
    settings, read once when the pool is built. Every client the pool builds
    later routes through those, since the macOS lookup crashes a child forked
    from a process with running threads.
    """

    def __init__(self, http_transport: httpx2.AsyncBaseTransport | None) -> None:
        self._http_transport = http_transport
        self._proxies = {} if http_transport is not None else environment_proxies()
        self._pid = os.getpid()
        self._loop: object | None = None
        self._closed = False
        self._client = self._build()

    def _build(self) -> httpx2.AsyncClient:
        # An explicit transport keeps httpx2 from looking the proxies up again.
        transport = self._http_transport
        return httpx2.AsyncClient(
            transport=_DeadlineTransport() if transport is None else transport,
            mounts={
                pattern: None if url is None else _DeadlineTransport(url)
                for pattern, url in self._proxies.items()
            },
            follow_redirects=False,
            event_hooks={"response": [_check_location]},
        )

    @property
    def client(self) -> httpx2.AsyncClient:
        """The client for this process and event loop, built afresh after a fork
        or on another loop.

        Raises:
            InvalidRequestError: The pool is closed (`invalid_argument`).
        """
        if self._closed:
            raise client_error(
                INVALID_ARGUMENT,
                "The client is closed; build a new client to send requests",
            )
        loop = event_loop(self._client)
        if self._http_transport is None:
            if self._pid != os.getpid():
                _inherited.append(self._client)
                self._client = self._build()
            elif self._loop is not None and loop is not self._loop:
                self._client = self._build()
        self._pid = os.getpid()
        self._loop = loop
        return self._client

    @property
    def closed(self) -> bool:
        """Whether the pool is closed."""
        return self._closed

    async def aclose(self) -> None:
        """Close the client, unless it belongs to the process this one forked from
        or to another event loop, whose connections this loop cannot close."""
        self._closed = True
        if self._pid == os.getpid() and self._loop in (None, event_loop(self._client)):
            await self._client.aclose()


class AsyncTransport:
    """One HTTP client with the DFO API's base URL, key, retries and deadlines.

    A transport is built once per client. `with_options` makes copies that share
    its connection pool and key. Only the transport that built the pool closes it.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: ApiKeyArgument = None,
        timeout: ClientTimeoutArgument = FROM_ENVIRONMENT,
        attempt_timeout: float = 30.0,
        max_retries: MaxRetriesArgument = FROM_ENVIRONMENT,
        headers: Mapping[str, str] | None = None,
        header_provider: AsyncHeaderProvider | None = None,
        http_transport: httpx2.AsyncBaseTransport | None = None,
        sleep: AsyncSleep = async_sleep,
        clock: Clock = monotonic,
        caller: str = "client",
        data_api: DataApi | None = None,
        v2_base_url: str | None = None,
        search_api: SearchApi | None = None,
        component_api: ComponentApi | None = None,
        graph_api: GraphApi | None = None,
    ) -> None:
        """Build the transport and resolve its key.

        Args:
            base_url: The API's base URL, under which paths resolve; None
                reads `DFO_BASE_URL`, then takes the public API.
            api_key: The key, an `ApiKey`, a callable returning one, False for
                anonymous use, or None to look one up.
            timeout: The longest a call takes, in seconds, when it names no
                bound of its own. None leaves each call its own default, and
                left out reads `DFO_TIMEOUT`.
            attempt_timeout: The longest one attempt waits, in seconds.
            max_retries: Further attempts after a retryable failure. Left out
                reads `DFO_MAX_RETRIES`, then takes 2.
            headers: Headers sent with every API request.
            header_provider: Called before every API request for more headers,
                such as an identity token.
            http_transport: The httpx2 transport, for tests. A transport
                passed in times itself, and dfo's own keeps to the attempt's
                deadline at every network operation.
            sleep: Waits between attempts.
            clock: A monotonic clock, in seconds, for deadlines.
            caller: What a hint names the owner of a call it suggests: `client`
                for a client the user builds, as in `client.fetch(spec)`, and
                `dfo` for the default client behind `dfo.fetch`.
            data_api: `v2` sends a dataset fetch by id through the `/v2` data
                path, and `v1` keeps it on `/api/v1`. Left out reads
                `DFO_DATA_API`, then uses v2 unless a legacy base path is configured.
            v2_base_url: The URL `/v2` paths resolve under when `data_api` is
                `v2`, on the base URL's origin. Left out reads
                `DFO_V2_BASE_URL`, then takes the base URL's origin followed
                by `/v2`.
            search_api: `v2` sends `search` to `/v2/search/resolve`, and needs
                `data_api` `v2`; `v1` keeps it on `/api/v1`. Left out reads
                `DFO_SEARCH_API`, then follows the client's API version.

        Raises:
            InvalidRequestError: The base URL is invalid (`base_url_invalid`), a
                header's name is not an HTTP token or names `X-DFO-Client`, or its
                value not visible ASCII, spaces and tabs (`header_invalid`), the key would
                travel over plain http to a host that is not loopback
                (`insecure_transport`), `timeout` or `DFO_TIMEOUT` is not None
                or a finite number above 0, `attempt_timeout` not a finite
                number above 0, or the retry count or `DFO_MAX_RETRIES` not an
                integer from 0 to 10 (`invalid_argument`).
            AuthenticationError: The key lookup failed.
        """
        call_timeout, _ = resolve_timeout(timeout)
        attempt_timeout = _checked_timeout(attempt_timeout, "attempt_timeout")
        retries, _ = resolve_max_retries(max_retries)
        resolved = resolve_base_url(base_url)
        self._base_url, self._origin = resolved.url, resolved.origin
        self._base_url_source = resolved.source
        self._in_clear = resolved.in_clear
        self._v2_base_url = resolve_v2_base_url(data_api, v2_base_url, base=resolved)
        native_default = self._v2_base_url is not None and not resolved.legacy
        self._search_v2 = resolve_search_api(
            search_api, v2_base_url=self._v2_base_url, native_default=native_default
        )
        use_components = _surface_v2(component_api, "component", native_default)
        use_graph = _surface_v2(graph_api, "graph", native_default)
        surface_url = (
            self._v2_base_url or resolve_v2_base_url("v2", v2_base_url, base=resolved)
            if use_components or use_graph
            else None
        )
        self.component_base_url: str | None = surface_url if use_components else None
        self.graph_base_url: str | None = surface_url if use_graph else None
        base_path = urlsplit(resolved.url).path
        if base_path == "/v2" or (not base_path and self._v2_base_url is not None):
            self._base_url = f"{resolved.origin}/api/v1"
        elif base_path and (
            self._v2_base_url is None
            or not all((self._search_v2, use_components, use_graph))
        ):
            v2_setting = v2_base_url or os.environ.get(V2_BASE_URL_VARIABLE)
            configured_v2 = (
                same_origin_url(v2_setting, resolved.origin) if v2_setting else None
            )
            if base_path.endswith("/v2") or (
                configured_v2 and urlsplit(configured_v2).path.rstrip("/") == base_path
            ):
                raise client_error(
                    BASE_URL_INVALID,
                    "Legacy operations need a legacy base_url when the v2 API has a custom mount",
                )
        self._keys = KeyState(api_key)
        self._authorization()
        self._call_timeout = call_timeout
        self._attempt_timeout = attempt_timeout
        self._max_retries = retries
        # A signed download's attempt runs until the deadline unless a
        # `single_attempt` copy bounds it by the attempt timeout. Either way each read
        # waits at most `DOWNLOAD_STALL_S`.
        self._download_timeout = math.inf
        self._fixed_headers = dict(_checked_headers(headers or {}, "headers"))
        self._header_provider = header_provider
        self._sleep = sleep
        self._clock = clock
        self._pool = _Pool(http_transport)
        self._owner = True
        self._caller = caller

    @property
    def base_url(self) -> str:
        """The base URL, without a trailing slash."""
        return self._base_url

    @property
    def v2_base_url(self) -> str | None:
        """The URL `/v2` paths resolve under, without a trailing slash, or None
        when dataset fetches take the `/api/v1` path."""
        return self._v2_base_url

    @property
    def search_v2(self) -> bool:
        """Whether `search` posts to `/v2/search/resolve` under `v2_base_url`."""
        return self._search_v2

    @property
    def base_url_source(self) -> BaseUrlSource:
        """Where the base URL came from: the argument, `DFO_BASE_URL`, or the
        default."""
        return self._base_url_source

    @property
    def caller(self) -> str:
        """What a hint names the owner of a call it suggests, `client` or `dfo`."""
        return self._caller

    @property
    def origin(self) -> str:
        """The base URL's scheme and host."""
        return self._origin

    @property
    def key(self) -> ResolvedKey:
        """The key the transport sends, and the source it came from."""
        return self._keys.resolved

    @property
    def timeout(self) -> float | None:
        """The longest a call that names no bound takes, in seconds, as
        `ClientSeconds`, or None to leave each call its own default."""
        return None if self._call_timeout is None else ClientSeconds(self._call_timeout)

    @property
    def attempt_timeout(self) -> float:
        """The longest one attempt waits, in seconds."""
        return self._attempt_timeout

    @property
    def max_retries(self) -> int:
        """Further attempts after a retryable failure."""
        return self._max_retries

    def with_options(
        self,
        *,
        timeout: CallTimeout = CLIENT_TIMEOUT,
        attempt_timeout: float | None = None,
        max_retries: int | None = None,
    ) -> Self:
        """Return a copy with other limits that shares the pool and the key. A
        limit left out keeps this transport's.

        Raises:
            InvalidRequestError: `timeout` is not None or a finite number above
                0, `attempt_timeout` not a finite number above 0, or the retry
                count not an integer from 0 to 10 (`invalid_argument`).
        """
        clone = copy.copy(self)
        clone._owner = False
        if timeout is not CLIENT_TIMEOUT:
            clone._call_timeout = None if timeout is None else _checked_timeout(timeout)
        if attempt_timeout is not None:
            clone._attempt_timeout = _checked_timeout(
                attempt_timeout, "attempt_timeout"
            )
        if max_retries is not None:
            clone._max_retries = _checked_retries(max_retries)
        return clone

    def single_attempt(self) -> Self:
        """Return a copy that sends each request once, for one attempt of the
        attempt timeout, the signed download included."""
        clone = self.with_options(max_retries=0)
        clone._download_timeout = clone._attempt_timeout
        return clone

    def now(self) -> float:
        """Return the transport's clock reading, in seconds."""
        return self._clock()

    def call_timeout(
        self, timeout: CallTimeout, /, *, default: float | None = None
    ) -> float | None:
        """The bound on one call, in seconds, or None for none: `timeout` when
        the call names one, else the transport's `timeout` as `ClientSeconds`,
        else `default`.

        Raises:
            InvalidRequestError: `timeout` is not None, `CLIENT_TIMEOUT` or a
                finite number above 0 (`invalid_argument`).
        """
        if timeout is CLIENT_TIMEOUT:
            if self._call_timeout is None:
                return default
            return ClientSeconds(self._call_timeout)
        return None if timeout is None else _checked_timeout(timeout)

    def deadline(self, seconds: float | None) -> float | None:
        """Return the clock reading `seconds` from now, or None for no deadline.
        `ClientSeconds` give a `ClientDeadline`, so a deadline the client's
        `timeout` set says so when it passes.

        Raises:
            InvalidRequestError: `seconds` is not None or a finite number above
                0 (`invalid_argument`).
        """
        if seconds is None:
            return None
        reading = self._clock() + _checked_timeout(seconds)
        return (
            ClientDeadline(reading) if isinstance(seconds, ClientSeconds) else reading
        )

    async def sleep(self, seconds: float) -> None:
        """Wait `seconds` through the transport's sleep."""
        await self._sleep(seconds)

    def backoff(self, attempt: int) -> float:
        """The wait before retry `attempt` (from 0) of a refusal with no
        `Retry-After`, starting at 0.5 seconds and doubling to 8."""
        return min(_BACKOFF_FIRST * 2**attempt, _BACKOFF_CAP)

    def refusal_wait(
        self, error: DfoError, attempt: int, deadline: float | None
    ) -> float | None:
        """The wait before retry `attempt` (from 0) after `error`, or None when
        the error raises now.

        The wait is the refusal's `Retry-After`, else `backoff(attempt)`. A
        `Retry-After` past `RETRY_AFTER_MAX_S`, or a wait that ends at or past
        `deadline`, gives None.
        """
        wait = error.retry_after
        if wait is None:
            wait = self.backoff(attempt)
        elif wait > RETRY_AFTER_MAX_S:
            return None
        if deadline is not None and self._clock() + wait >= deadline:
            return None
        return wait

    def origin_url(self, reference: str) -> str:
        """Resolve a URL the server returned on the base URL's origin, by the
        rule `same_origin_url` gives.

        Raises:
            ContractError: The URL holds a control character, is neither a path
                starting with one `/` nor an http or https URL on the API's
                origin with no userinfo, `%` or `\\` in its authority, or its
                path holds a dot segment, raw, percent-encoded or between
                backslashes (`contract_violation`).
        """
        if fault := control_fault(reference):
            raise client_error(
                CONTRACT_VIOLATION,
                f"The server named a URL that holds {fault}",
            )
        url = same_origin_url(reference, self._origin)
        if url is None:
            raise client_error(
                CONTRACT_VIOLATION,
                f"The server named {quoted(reference, self._secret())}, which is "
                f"not a path on the API at {self._origin} with no . or .. segment",
            )
        return url

    def _url(self, target: str) -> str:
        if fault := control_fault(target):
            raise client_error(
                INVALID_ARGUMENT,
                f"The request path holds {fault}; a path holds no control character",
                builtin=ValueError,
            )
        parts = urlsplit(target)
        if parts.scheme or parts.netloc:
            if origin_of(target) != self._origin:
                raise client_error(
                    INVALID_ARGUMENT,
                    f"{target} is outside the API at {self._origin}; "
                    "fetch a signed URL with download()",
                    builtin=ValueError,
                )
            self._check_legacy_url(parts.path)
            return target
        url = self._path_url(target, self._base_url)
        self._check_legacy(parts.path)
        return url

    def raw_url(self, target: str) -> str:
        """Resolve a caller's raw request under the selected data API."""
        return self._path_url(target, self._v2_base_url or self._base_url)

    @staticmethod
    def _path_url(target: str, base: str) -> str:
        if fault := control_fault(target):
            raise client_error(INVALID_ARGUMENT, f"The request path holds {fault}")
        parts = urlsplit(target)
        if (
            not target.startswith("/")
            or target.startswith(("//", "/\\"))
            or parts.scheme
            or parts.netloc
        ):
            raise client_error(
                INVALID_ARGUMENT,
                f"A request path starts with '/': {target!r}",
                builtin=ValueError,
            )
        if has_dot_segment(parts.path):
            raise client_error(
                INVALID_ARGUMENT,
                f"The request path {target!r} holds a . or .. segment, which "
                "would leave the API's base path",
                builtin=ValueError,
            )
        return base + target

    def _check_legacy(self, path: str, *, from_server: bool = False) -> None:
        surface = path.lstrip("/").split("/", 1)[0]
        if surface == "presentation":
            option, native = "component", self.component_base_url is not None
        elif surface == "search":
            option, native = "search", self._search_v2
        elif surface == "graph":
            option, native = "graph", self.graph_base_url is not None
        else:
            option, native = "data", self._v2_base_url is not None
        if native:
            if from_server:
                raise client_error(
                    CONTRACT_VIOLATION, "The v2 response names a legacy API route"
                )
            raise client_error(
                INVALID_ARGUMENT,
                f'This operation needs the legacy API. Set {option}_api="v1" to use it',
            )

    def _serves_v2(self, path: str) -> bool:
        """Whether `path` is under the base path of the `/v2` routes, which can
        itself be under `/api`."""
        bases = (self._v2_base_url, self.component_base_url, self.graph_base_url)
        mounts = [urlsplit(base).path.rstrip("/") for base in bases if base is not None]
        return any(mount and path.startswith(f"{mount}/") for mount in mounts)

    def _check_legacy_url(self, path: str) -> None:
        path = unquote(path)
        if self._serves_v2(path):
            return
        if match := re.match(r"/api(?:/v1)?(?=/|$)", path):
            self._check_legacy(path[match.end() :], from_server=True)

    def _attempt_bounds(
        self, timeout: float | None, deadline: float | None
    ) -> tuple[float | None, float | None, str]:
        """One attempt's timeout for httpx2, its post-resolution end time, and
        what an attempt that runs out of it says ran out.

        The limit is clamped to the time left before `deadline`, so the attempt
        ends by the earlier of the deadline and now plus the limit after platform
        name resolution. The generated synchronous transport cannot interrupt a
        blocking platform resolver; its asynchronous source can. Both are None
        for an infinite `timeout` and no deadline.
        """
        limit = self._attempt_timeout if timeout is None else timeout
        bound = (
            f"one attempt ran past the client's attempt_timeout of {limit:g} s"
            if timeout is None
            else ""
        )
        now = self._clock()
        if deadline is not None:
            remaining = deadline - now
            if remaining <= 0:
                raise client_error(
                    DEADLINE_EXCEEDED,
                    f"{passed(deadline).capitalize()} before it finished",
                )
            if remaining < limit:
                limit, bound = remaining, passed(deadline)
        if math.isinf(limit):
            return None, None, ""
        return limit, now + limit, bound

    async def _send(
        self,
        request: httpx2.Request,
        deadline: float | None,
        what: str,
        limit: int,
        *,
        bound: str = "",
        stall: float | None = None,
        body_stall: float | None = None,
        body_deadline: float | None = None,
        body_bound: str = "",
    ) -> httpx2.Response:
        """Send `request` and read its body by `deadline`, after name resolution.

        `stall` is the timeout `request` carries on every phase: the connect,
        TLS handshake included, the wait for a pooled connection, each write,
        and the wait for each byte read. It is None when the request carries
        the attempt's own timeout. A phase that waits that long before
        `deadline` is a stall, which fails retryably as a network fault.

        With `body_stall`, `deadline` bounds the wait for a 200's headers, and its
        body then reads by `body_deadline`, or without limit when that is None,
        waiting at most `body_stall` for each byte, so a files route that serves
        the file reads as a signed download does. `body_bound` names the limit
        `body_deadline` stands for, for the message.

        The body is read as it decodes, and reading stops at the first piece
        that takes a 2xx body past `limit` bytes, or any other body past
        `JSON_BODY_MAX_BYTES`, so a redirect or a refusal reads as on any route.
        A redirect or refusal past its limit keeps an empty body, so a refusal
        raises the class of its status. `bound` names the limit an attempt
        that times out ran out of, for its message.

        Raises:
            DfoTimeoutError: The attempt timed out, or `deadline` passed while
                the body was read (`deadline_exceeded`, retryable).
            NetworkError: The connection failed, a phase stalled for `stall`
                seconds, or the client was closed while the request was in
                flight (`network_error`, retryable).
            ServerError: A 2xx response's decoded body passed `limit`
                (`response_too_large`).
            ContractError: The body does not decode as its `Content-Encoding`
                says, or a redirect's `Location` is not a URL
                (`unexpected_response`).
        """
        streaming = False
        try:
            with attempt_deadline(self._clock, deadline):
                response = await self._pool.client.send(request, stream=True)
                try:
                    if not response.is_success:
                        limit = JSON_BODY_MAX_BYTES
                    if body_stall is not None and response.status_code == 200:
                        streaming = True
                        with stalling_reads(self._clock, body_deadline, body_stall):
                            fits = await _read_within(response, limit)
                    else:
                        fits = await _read_within(response, limit)
                finally:
                    await response.aclose()
        except httpx2.TimeoutException as exc:
            if streaming:
                stall, deadline, bound = body_stall, body_deadline, body_bound
            if stall is not None and (deadline is None or self._clock() < deadline):
                waited = (
                    "sent no byte"
                    if isinstance(exc, httpx2.ReadTimeout)
                    else "did not connect or take the request"
                )
                raise client_error(
                    NETWORK_ERROR,
                    f"The download from {request.url.host} {waited} for {stall:g} s.",
                ) from exc
            ran_out = f"; {bound}" if bound else ""
            raise client_error(DEADLINE_EXCEEDED, f"{what} timed out{ran_out}") from exc
        except httpx2.TransportError as exc:
            if self._pool.closed:
                raise client_error(
                    NETWORK_ERROR,
                    f"{what} failed: the client was closed while the request "
                    "was in flight",
                ) from exc
            raise client_error(
                NETWORK_ERROR, f"{what} failed: {exc or type(exc).__name__}"
            ) from exc
        except httpx2.DecodingError as exc:
            raise client_error(
                UNEXPECTED_RESPONSE,
                f"{what} answered a body that does not decode as its "
                "Content-Encoding says",
            ) from exc
        except httpx2.InvalidURL as exc:
            raise client_error(
                UNEXPECTED_RESPONSE,
                f"{what} answered a redirect whose Location is not a URL",
            ) from exc
        if not fits and response.is_success:
            raise client_error(
                RESPONSE_TOO_LARGE,
                f"{what} answered a body past its limit of {limit:,} bytes",
                status=response.status_code,
            )
        return response

    def success_problem(
        self, response: httpx2.Response, body: object
    ) -> DfoError | None:
        """The error for a problem document the server sent with a 2xx status, or
        None when `body` is no problem document.

        A problem document is a JSON object with a string `code` and no `kind`. A
        code the contract maps to a class, through its action or the status the
        website proxy answers it with, gives that class, with the body's trace
        id; any other code gives `contract_violation`, since a success status
        leaves no status to map it on.
        """
        if not isinstance(body, Mapping) or "kind" in body:
            return None
        code = body.get("code")
        if not isinstance(code, str):
            return None
        if maps_to_class(code):
            return problem_error(
                response.status_code,
                body,
                reason=response.reason_phrase,
                origin=self._origin,
                trace_id=trace_header(response),
                key=self._secret(),
            )
        request = response.request
        return client_error(
            CONTRACT_VIOLATION,
            f"{request.method} {request.url.path} answered HTTP "
            f"{response.status_code} with a problem document whose code the "
            "client does not know",
            status=response.status_code,
            trace_id=trace_id_of(response, body),
        )

    def _authorization(self) -> str | None:
        """The `Authorization` value for the key, or None for anonymous use.

        Raises:
            InvalidRequestError: The key would travel over plain http to a host
                that is not loopback (`insecure_transport`).
        """
        key = self._keys.resolved.key
        if key is None:
            return None
        if self._in_clear:
            raise client_error(
                INSECURE_TRANSPORT,
                f"The client would send its API key over plain http to "
                f"{self._origin}, which is not a loopback host. Use an https "
                f"{_setting(self._base_url_source)}, or api_key=False to call "
                "it anonymously.",
            )
        return f"Bearer {key.reveal()}"

    async def _headers(
        self, extra: Mapping[str, str] | None, limit: float | None
    ) -> httpx2.Headers:
        """The headers of one API request, with the header provider bounded by
        `limit` seconds, or without limit for None, through `async_within`.

        Raises:
            DfoTimeoutError: The header provider gave nothing within `limit`
                (`deadline_exceeded`).
            InvalidRequestError: A header is invalid (`header_invalid`), or the
                key would travel over plain http (`insecure_transport`).
        """
        headers = httpx2.Headers(
            {
                "User-Agent": USER_AGENT,
                CLIENT_HEADER: CLIENT_IDENTITY,
                "Accept": "application/json",
            }
        )
        headers.update(self._fixed_headers)
        if self._header_provider is not None:
            try:
                provided = await async_within(limit, self._header_provider)
            except OverranError as exc:
                raise client_error(
                    DEADLINE_EXCEEDED,
                    f"The header_provider gave no headers within {limit:g} s, "
                    "the time left on the attempt",
                ) from exc
            if provided:
                headers.update(_checked_headers(provided, "header_provider"))
        if extra:
            headers.update(_checked_headers(extra, "the request"))
        if (authorization := self._authorization()) is not None:
            headers["Authorization"] = authorization
        return headers

    def _secret(self) -> str | None:
        """The key's value, to strip from server text the client shows."""
        key = self._keys.resolved.key
        return None if key is None else key.reveal()

    def _note_headers(self, response: httpx2.Response) -> None:
        deprecation = response.headers.get("deprecation")
        sunset = response.headers.get("sunset")
        if deprecation or sunset:
            request = response.request
            route = f"{request.method} {request.url.path}"
            marks = ", ".join(
                f"{name}: {value}"
                for name, value in (("Deprecation", deprecation), ("Sunset", sunset))
                if value
            )
            warn_once(
                ("deprecation", deprecation, sunset),
                client_warning(
                    ROUTE_DEPRECATED,
                    redacted(
                        f"The DFO API marked {route} for removal ({marks}). "
                        "Upgrade development-finance.",
                        self._secret(),
                    ),
                ),
            )
        if notice := response.headers.get("x-dfo-warning"):
            warn_once(
                ("x-dfo-warning", notice),
                client_warning(SERVER_WARNING, redacted(notice, self._secret())),
            )

    def _rekeyed(self, refusal: DfoError) -> bool:
        """Resolve the key again after `refusal`, a 401, and return whether it
        changed.

        A lookup that fails leaves the key as it was and becomes the refusal's
        cause, so the server's `AuthenticationError` is the one that raises.
        """
        try:
            return self._keys.refresh()
        except Exception as failure:  # the 401 outranks a failed lookup
            refusal.__cause__ = failure
            return False

    async def request(
        self,
        method: str,
        target: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        deadline: float | ClientTimeout | None = CLIENT_TIMEOUT,
        max_retries: int | None = None,
        max_bytes: int = JSON_BODY_MAX_BYTES,
        file: bool = False,
    ) -> httpx2.Response:
        """Send one API request, retrying what can succeed later.

        A 2xx or 3xx response, a redirect included, returns as it is. A refusal retries
        when its problem document says `retryable` (or, with no such member, when its
        status is one that clears), waiting for `Retry-After` or backing off from 0.5 to
        8 seconds. A `Retry-After` past `RETRY_AFTER_MAX_S`, or past the deadline,
        raises the refusal at once with its `retry_after` set, and so does a code whose
        action is `wait_for_reset`, whatever its document says. A 401 resolves the key
        again and, when the key changed, sends once more. When that lookup fails, the
        401 raises with the failure as its cause. A 404 with no refusal code names the
        request, since the base URL is the likely fault, and so does a 404 from a
        server with no `/v2` routes, with `data_api="v1"` as the setting that
        reads it. A refusal's body is read as a
        problem document when it parses as a JSON object, whatever its media type, and
        its trace id falls back to the `x-dfo-trace-id` header. A refusal whose body
        passes `JSON_BODY_MAX_BYTES` raises the class of its status, retryable by its
        status, with no code of its own (`refusal_without_code`).

        `may_have_landed` says of the error raised, a cancellation included,
        whether DFO may have done the request's work: whether any attempt was
        sent and then got no reply, a reply that could not be read, or a 5xx,
        whatever the last attempt answered. An attempt that failed to connect
        did not, but one cancelled while it connects counts.

        Args:
            method: The HTTP method, in any case.
            target: A path under the base URL, or an absolute URL on its origin.
            params: Query parameters.
            json: The JSON body.
            headers: Headers for this request only.
            timeout: The longest one attempt takes after platform name
                resolution, body included. Defaults to the transport's
                `attempt_timeout`.
                `math.inf` lets each attempt run until the deadline, or without
                limit when there is none. The generated synchronous transport
                cannot interrupt blocking platform name resolution.
            deadline: A clock reading the whole call, waits included, that
                bounds every phase after name resolution; each attempt's timeout
                is clamped to it. None sets no bound. `CLIENT_TIMEOUT`, the
                default, bounds the call by the transport's `timeout` from now.
            max_retries: Further attempts; defaults to the transport's.
            max_bytes: The most decoded bytes a 2xx response's body may hold.
                A redirect's or a refusal's is read under `JSON_BODY_MAX_BYTES`
                whatever this says.
            file: Whether the target is a files route, whose 200 body is the
                file. The attempt's timeout then bounds the wait for a 200's
                headers, and the body reads until the deadline, waiting at most
                `DOWNLOAD_STALL_S` for each byte, as a signed download reads. A
                `single_attempt` copy reads it until the attempt timeout. A
                stall fails retryably (`network_error`).

        Raises:
            DfoError: The class the refusal maps to, once retries are spent.
            NetworkError: The connection failed on every attempt, or
                `DFO_OFFLINE=1` is set (`offline`).
            DfoTimeoutError: An attempt timed out with no retry left, or the
                deadline passed, while waiting or while a body was read, or the
                header provider gave nothing in the time left on the attempt.
            InvalidRequestError: A header's name is not an HTTP token or names
                a framing or hop-by-hop header or `X-DFO-Client`, or its value is not visible
                ASCII, spaces and tabs (`header_invalid`), the
                key would travel over plain http (`insecure_transport`), or
                `target` holds a dot segment or a control character, `method` is
                not one the API serves, `json` is not JSON or goes with a GET or
                HEAD, `target` is neither a path nor a URL on the API's origin,
                or the transport is closed (`invalid_argument`).
            ServerError: A 2xx response's decoded body passed `max_bytes`
                (`response_too_large`).
            ContractError: A body does not decode as its `Content-Encoding`
                says, or a redirect's `Location` is not a URL
                (`unexpected_response`).
        """
        if isinstance(method, str):
            method = method.upper()
        if method not in _METHODS:
            raise client_error(
                INVALID_ARGUMENT,
                f"{method!r} is not a method the API serves; use one of "
                f"{', '.join(sorted(_METHODS))}",
            )
        url = self._url(target)
        content = _json_content(json, method)
        _refuse_offline(f"{method} {url}")
        if deadline is CLIENT_TIMEOUT:
            deadline = self.deadline(self.timeout)
        retries = self._max_retries if max_retries is None else max_retries
        attempt = 0
        rekeyed = False
        landed = False
        try:
            while True:
                limit, attempt_end, bound = self._attempt_bounds(timeout, deadline)
                # A files route's 200 body reads by the download's bound, as the
                # signed download does.
                _, body_end, body_bound = (
                    self._attempt_bounds(self._download_timeout, deadline)
                    if file
                    else (None, None, "")
                )
                request_headers = await self._headers(headers, limit)
                if content is not None:
                    request_headers["Content-Type"] = next(
                        (
                            value
                            for name, value in (headers or {}).items()
                            if name.lower() == "content-type"
                        ),
                        "application/json",
                    )
                request = self._pool.client.build_request(
                    method,
                    url,
                    params=params,
                    content=content,
                    headers=request_headers,
                    timeout=limit,
                )
                earlier, landed = landed, True
                try:
                    response = await self._send(
                        request,
                        attempt_end,
                        f"{method} {url}",
                        max_bytes,
                        bound=bound,
                        body_stall=DOWNLOAD_STALL_S if file else None,
                        body_deadline=body_end,
                        body_bound=body_bound,
                    )
                except DfoError as failure:
                    error = failure
                    landed = earlier or not isinstance(failure.__cause__, _UNSENT)
                else:
                    self._note_headers(response)
                    if response.status_code < 400:
                        return response
                    error = problem_error(
                        response.status_code,
                        json_body(response),
                        reason=response.reason_phrase,
                        origin=self._origin,
                        retry_after=retry_after(response),
                        trace_id=trace_header(response),
                        route=f"{method} {url}",
                        v2=self._v2_base_url is not None
                        and self._serves_v2(urlsplit(url).path),
                        key=self._secret(),
                    )
                    landed = earlier or response.status_code >= 500
                    if response.status_code == 401 and not rekeyed:
                        rekeyed = True
                        if self._rekeyed(error):
                            continue
                wait = None
                # A closed client sends nothing more, so its failure is the last.
                if error.retryable and attempt < retries and not self._pool.closed:
                    wait = self.refusal_wait(error, attempt, deadline)
                if wait is None:
                    raise error
                await self._sleep(wait)
                attempt += 1
        except BaseException as raised:
            mark_landed(raised, landed)
            raise

    async def download(
        self,
        url: str,
        *,
        deadline: float | None = None,
        max_bytes: int = DOWNLOAD_MAX_BYTES,
    ) -> bytes:
        """Fetch the file a files route redirected to, once.

        The URL is on the API's origin or the storage host. On the API's origin
        the request carries the client's headers and key, as any API request
        does. A signed URL on the storage host gets a bare request, with no
        client header, no key and nothing from the header provider. The fetch
        reads until the deadline after platform name resolution, or without limit
        when there is none, but waits at most `DOWNLOAD_STALL_S` for the
        connection, its TLS handshake, the request's write and each byte.
        A `single_attempt` copy reads until the attempt timeout. The generated
        synchronous transport cannot interrupt blocking platform name resolution. A failed fetch is not retried. A
        signed URL can expire, so the caller asks the files route for a fresh one.
        Reading stops once the decoded file passes `max_bytes`, or once any
        other response's body passes `JSON_BODY_MAX_BYTES`.

        Raises:
            ContractError: The URL is on neither origin (`contract_violation`),
                or the body does not decode (`unexpected_response`).
            ServerError: The host answered anything but 200 (`download_failed`),
                a refusal past `JSON_BODY_MAX_BYTES` included, or a file past
                `max_bytes` (`response_too_large`).
            NetworkError: The connection failed, the connection or a byte took
                longer than `DOWNLOAD_STALL_S` (`network_error`, retryable), or
                `DFO_OFFLINE=1` is set (`offline`).
            DfoTimeoutError: The fetch timed out or the deadline passed.
            InvalidRequestError: The transport is closed (`invalid_argument`).
        """
        origin = origin_of(url)
        if origin not in (self._origin, STORAGE_ORIGIN):
            raise client_error(
                CONTRACT_VIOLATION,
                f"A files route redirected to {quoted(url, self._secret())}, which "
                "is on neither the API "
                f"at {self._origin} nor the storage host {STORAGE_ORIGIN}",
            )
        _refuse_offline("the signed download")
        on_api = origin == self._origin
        if on_api:
            self._check_legacy_url(urlsplit(url).path)
        limit, attempt_end, bound = self._attempt_bounds(
            self._download_timeout, deadline
        )
        stall = DOWNLOAD_STALL_S if limit is None else min(limit, DOWNLOAD_STALL_S)
        request = self._pool.client.build_request(
            "GET",
            url,
            headers=await self._headers(None, limit) if on_api else None,
            timeout=httpx2.Timeout(stall),
        )
        response = await self._send(
            request,
            attempt_end,
            "the signed download",
            max_bytes,
            bound=bound,
            stall=stall,
        )
        if on_api:
            self._note_headers(response)
        if response.status_code != 200:
            raise client_error(
                DOWNLOAD_FAILED,
                f"The signed download answered HTTP {response.status_code}",
                status=response.status_code,
            )
        return response.content

    async def aclose(self) -> None:
        """Close the connection pool, when this transport built it.

        Later requests through it or its copies raise `InvalidRequestError`.
        """
        if self._owner:
            await self._pool.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()
