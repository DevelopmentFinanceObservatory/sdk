"""The HTTP transport every DFO client call goes through.

The key travels only to the base URL's origin, and never over plain http to a host that
is not loopback (`insecure_transport`). Two URLs share an origin when their scheme, host
and port match after lower-casing, dropping the scheme's default port and a host's
trailing dot. Under `DFO_OFFLINE=1` every request raises `offline` before it is sent,
and a fetch of an exact version reads the copy `dfo._http.cache` keeps.

A caller's header that frames the message or names a hop, such as `Content-Length`, is
refused, because httpx2 sets it. `X-DFO-Client` is refused too, because the client sets
it on every request to the API's origin and on none to another.

A forked child keeps its parent's transports and settings. Its first request builds a
fresh connection pool, and the inherited pool stays open and untouched, since its
connections belong to the parent.

`attempt_timeout` bounds one whole attempt, body included, and a call's deadline bounds
the whole call. The asynchronous transport can cancel platform name resolution at those
limits. Its generated synchronous form cannot, so blocking name resolution may run past
them, and it calls a header provider on the caller's thread without a bound. After name
resolution, both forms clamp the connect, TLS handshake, and each read and write to the
time left on the attempt.
"""

import copy
import ipaddress
import json as jsonlib
import math
import os
import platform
import re
import ssl
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Callable,
    Generator,
    Iterable,
    Mapping,
)
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal, NoReturn, Self
from urllib.parse import urlsplit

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
from dfo._http.cache import VersionCache, cache_directory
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

DEFAULT_BASE_URL = "https://developmentfinance.org/v2"

_RETIRED_PATHS = ("/api", "/api/v1")

USER_AGENT = f"dfo-python/{__version__}"

CLIENT_HEADER = "X-DFO-Client"


def client_identity(version: str, runtime: str, runtime_version: str) -> str:
    major, minor = runtime_version.split(".")[:2]
    return f"dfo-python/{version} ({runtime} {major}.{minor})"


CLIENT_IDENTITY = client_identity(
    __version__, platform.python_implementation(), platform.python_version()
)

STORAGE_ORIGIN = "https://storage.googleapis.com"

_BACKOFF_FIRST = 0.5
_BACKOFF_CAP = 8.0

# The longest `Retry-After` a refusal is waited for. A longer one, or one past the
# call's deadline, raises the refusal at once with its `retry_after` set.
RETRY_AFTER_MAX_S = 60.0

DOWNLOAD_MAX_BYTES = 2 * 2**30

# The longest a signed download waits for its connection, TLS handshake included, or for
# its next byte.
DOWNLOAD_STALL_S = 30.0

JSON_BODY_MAX_BYTES = 16 * 2**20

_RETRIES_MAX = 10
_DEFAULT_MAX_RETRIES = 2

# The variables read when a client's `timeout` or `max_retries` is left out, and the
# ASCII text each takes: seconds such as `300` or `2.5`, and a count such as `5`.
TIMEOUT_VARIABLE = "DFO_TIMEOUT"
MAX_RETRIES_VARIABLE = "DFO_MAX_RETRIES"
_SECONDS_TEXT = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_COUNT_TEXT = re.compile(r"[0-9]+")

# A host other than an IPv6 address whose last label is a number, which a URL parser
# reads as an IPv4 address, such as `127.1`, `0x7f.1` or `2130706433`.
_NUMERIC_HOST = re.compile(r"(?:[^:]*\.)?(?:0x[0-9a-f]*|[0-9]+)")

# The headers that frame a message or concern one hop, lower case. httpx2 and h11 set
# the framing and the host themselves, and a caller's value would contradict the body
# sent or the connection used.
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

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})

_SECONDS = re.compile(r"[0-9]+")
_IMF_FIXDATE = re.compile(
    r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun), [0-9]{2} "
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) [0-9]{4} "
    r"[0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
)

# The pools a forked child inherited, kept so that no collection closes the parent's
# connections from the child.
_inherited: list[object] = []


def offline() -> bool:
    return os.environ.get("DFO_OFFLINE") == "1"


type BaseUrlSource = Literal["argument", "environment", "default"]


@dataclass(frozen=True)
class BaseUrl:
    """A checked base URL and where it came from.

    `in_clear` says whether a request to it crosses the network unencrypted, over plain
    http to a host that is not loopback.
    """

    url: str
    origin: str
    source: BaseUrlSource
    in_clear: bool


def resolve_base_url(
    base_url: str | None, *, env: Mapping[str, str] | None = None
) -> BaseUrl:
    """The URL `/v2` paths resolve under: `base_url`, else a non-empty `DFO_BASE_URL`,
    else the public API."""
    source: BaseUrlSource = "argument"
    if base_url is None:
        from_env = (os.environ if env is None else env).get("DFO_BASE_URL")
        base_url, source = (
            (from_env, "environment") if from_env else (DEFAULT_BASE_URL, "default")
        )
    url, origin = _split_base_url(base_url, source)
    return BaseUrl(url, origin, source, _sends_in_clear(base_url))


def _setting(source: BaseUrlSource) -> str:
    return "DFO_BASE_URL" if source == "environment" else "base_url"


def _split_base_url(base_url: str, source: BaseUrlSource) -> tuple[str, str]:
    """The base URL with no trailing slash, `/v2` for a URL with no path, and its
    origin.

    A host that reads as an IPv4 address must be four decimal numbers, since a URL
    parser also reads `127.1` as one.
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
    path = parts.path.rstrip("/")
    if path.endswith(_RETIRED_PATHS):
        raise client_error(
            BASE_URL_INVALID,
            f"{_setting(source)} ends in {path[path.rindex('/api') :]}, and DFO no "
            f"longer serves that API. Use {origin}/v2.",
        )
    return origin + (path or "/v2"), origin


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removesuffix(".")


def _dotted_quad(host: str) -> ipaddress.IPv4Address | None:
    """The IPv4 address `host` writes as four decimal numbers from 0 to 255 with no
    leading zero, or None for any other host."""
    try:
        return ipaddress.IPv4Address(host)
    except ValueError:
        return None


def _sends_in_clear(url: str) -> bool:
    """Whether a request to `url` crosses the network unencrypted: plain http to a host
    that is not loopback.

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
    """Return `headers` once every name and value is one a caller may send. A refusal
    names the header and omits the value."""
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
    """Return `timeout` once it is a finite number of seconds above 0. `option` is the
    argument a refusal names."""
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
    """A client's bound on each call, in seconds, or None, and where it came from. A
    `timeout` passed in leaves `DFO_TIMEOUT` unread."""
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
    """A client's retry count and where it came from. A `max_retries` passed in leaves
    `DFO_MAX_RETRIES` unread."""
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

    A past date asks for 0. A value that is neither digits nor an IMF-fixdate asks for
    nothing, and the caller backs off instead.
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

# The clock and the reading the attempt in flight must end by, or None when it has no
# deadline. `_DeadlineBackend` reads it at each network operation.
_ATTEMPT: ContextVar[tuple[Clock, float] | None] = ContextVar(
    "dfo_attempt", default=None
)


@contextmanager
def attempt_deadline(clock: Clock, deadline: float | None) -> Generator[None]:
    token = _ATTEMPT.set(None if deadline is None else (clock, deadline))
    try:
        yield
    finally:
        _ATTEMPT.reset(token)


def _time_left(timeout: float | None, expired: type[Exception]) -> float | None:
    """Return `timeout` clamped to the time left on the attempt in flight, or raise
    `expired` once its deadline has passed."""
    bound = _ATTEMPT.get()
    if bound is None:
        return timeout
    clock, deadline = bound
    left = deadline - clock()
    if left <= 0:
        raise expired("The attempt's deadline passed")
    return left if timeout is None else min(timeout, left)


async def _read_within(response: httpx2.Response, limit: int) -> bool:
    """Read `response`'s body as it decodes, and return whether it fit in `limit` bytes.
    A body that does not fit is left empty.

    httpx2 decodes a compressed body in pieces of at most 1 MiB, so at most one piece
    past `limit` is in memory before reading stops.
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
    def __init__(self, stream: httpcore2.AsyncNetworkStream) -> None:
        self._stream = stream

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._stream.read(
            max_bytes, _time_left(timeout, httpcore2.ReadTimeout)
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

    httpx2 times each phase separately, and on HTTP/1.1 httpcore2 takes a body's read
    timeout once, when the body starts, so neither bounds a whole attempt.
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
    """An httpcore2 pool, direct or through `proxy_url`, whose connections keep to the
    attempt's deadline.

    TLS verifies against the system's trust store, or `SSL_CERT_FILE` and `SSL_CERT_DIR`
    when set, as httpx2's transport does.
    """
    ssl_context = httpx2.create_ssl_context(verify=True, trust_env=True)
    # httpcore2 declares a stand-in class when anyio or socksio is missing, so the
    # isinstance checks narrow its types.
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
    """An httpx2 transport whose every network operation keeps to the attempt's
    deadline. Otherwise it sends as httpx2's transport does."""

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

    The first use in a forked child builds a fresh client and keeps the inherited one,
    unclosed, in `_inherited`. Sending on the parent's connections, or closing them,
    would garble the parent's traffic. An async client's connections belong to the event
    loop that opened them, so the first use on another loop builds a fresh client too. A
    client over a transport the caller passed in is kept as it is, since that transport
    manages its connections itself. Once closed, the pool refuses every use.

    The proxies are read once, when the pool is built, since the macOS lookup crashes a
    child forked from a process with running threads.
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
        return self._closed

    async def aclose(self) -> None:
        """Close the client, unless it belongs to the process this one forked from or to
        another event loop, whose connections this loop cannot close."""
        self._closed = True
        if self._pid == os.getpid() and self._loop in (None, event_loop(self._client)):
            await self._client.aclose()


class AsyncTransport:
    """One HTTP client with the DFO API's base URL, key, retries and deadlines. Only the
    transport that built the pool closes it."""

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
        cache: bool = False,
    ) -> None:
        """Build the transport and resolve its key. The options are those of
        `AsyncClient`.

        `http_transport`, for tests, times itself, while the default one keeps to the
        attempt's deadline at every network operation. `caller` is the name a hint gives
        the client in a call it suggests: `client` for a client the user builds, and
        `dfo` for the default client behind `dfo.fetch`.
        """
        call_timeout, _ = resolve_timeout(timeout)
        attempt_timeout = _checked_timeout(attempt_timeout, "attempt_timeout")
        retries, _ = resolve_max_retries(max_retries)
        if not isinstance(cache, bool):
            raise client_error(
                INVALID_ARGUMENT,
                f"cache is True or False, not {cache!r}. DFO_CACHE_DIR names the "
                "directory",
            )
        resolved = resolve_base_url(base_url)
        self._base_url, self._origin = resolved.url, resolved.origin
        self._base_url_source = resolved.source
        self._in_clear = resolved.in_clear
        self._keys = KeyState(api_key)
        self._authorization()
        self._call_timeout = call_timeout
        self._attempt_timeout = attempt_timeout
        self._max_retries = retries
        self._fixed_headers = dict(_checked_headers(headers or {}, "headers"))
        self._header_provider = header_provider
        self._sleep = sleep
        self._clock = clock
        self._pool = _Pool(http_transport)
        self._owner = True
        self._caller = caller
        directory = cache_directory() if cache else None
        self._cache = (
            None if directory is None else VersionCache(self._base_url, directory)
        )

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def base_url_source(self) -> BaseUrlSource:
        return self._base_url_source

    @property
    def caller(self) -> str:
        return self._caller

    @property
    def cache(self) -> VersionCache | None:
        """The copies of exact versions on disk, or None when it keeps none."""
        return self._cache

    def _refuse_offline(self, request: str) -> None:
        if not offline():
            return
        saved = f"{self._caller}.fetch(data.ref) of data fetched before, or "
        raise client_error(
            OFFLINE,
            f"DFO_OFFLINE=1 is set, and {request} needs the network. Offline, use "
            f"{'' if self._cache is None else saved}dfo.load(path) of a saved file",
        )

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def key(self) -> ResolvedKey:
        return self._keys.resolved

    @property
    def timeout(self) -> float | None:
        return None if self._call_timeout is None else ClientSeconds(self._call_timeout)

    @property
    def attempt_timeout(self) -> float:
        return self._attempt_timeout

    @property
    def max_retries(self) -> int:
        return self._max_retries

    def with_options(
        self,
        *,
        timeout: CallTimeout = CLIENT_TIMEOUT,
        attempt_timeout: float | None = None,
        max_retries: int | None = None,
    ) -> Self:
        """Return a copy with other limits that shares the pool and the key. A limit
        left out keeps this transport's."""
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

    def now(self) -> float:
        return self._clock()

    def call_timeout(
        self, timeout: CallTimeout, /, *, default: float | None = None
    ) -> float | None:
        """The bound on one call, in seconds, or None for none: `timeout` when the call
        names one, else the transport's `timeout` as `ClientSeconds`, else `default`."""
        if timeout is CLIENT_TIMEOUT:
            if self._call_timeout is None:
                return default
            return ClientSeconds(self._call_timeout)
        return None if timeout is None else _checked_timeout(timeout)

    def deadline(self, seconds: float | None) -> float | None:
        """Return the clock reading `seconds` from now, or None for no deadline.

        `ClientSeconds` give a `ClientDeadline`, so a deadline the client's `timeout`
        set says so when it passes.
        """
        if seconds is None:
            return None
        reading = self._clock() + _checked_timeout(seconds)
        return (
            ClientDeadline(reading) if isinstance(seconds, ClientSeconds) else reading
        )

    async def sleep(self, seconds: float) -> None:
        await self._sleep(seconds)

    def backoff(self, attempt: int) -> float:
        """The wait before retry `attempt` (from 0) of a refusal with no `Retry-After`,
        starting at 0.5 seconds and doubling to 8."""
        return min(_BACKOFF_FIRST * 2**attempt, _BACKOFF_CAP)

    def refusal_wait(
        self, error: DfoError, attempt: int, deadline: float | None
    ) -> float | None:
        """The wait before retry `attempt` (from 0) after `error`, or None when the
        error raises now.

        A `Retry-After` past `RETRY_AFTER_MAX_S`, or a wait that ends at or past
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
        """Resolve a URL the server returned on the base URL's origin, by the rule
        `same_origin_url` gives."""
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
            return target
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
        return self._base_url + target

    def _attempt_bounds(
        self, timeout: float | None, deadline: float | None
    ) -> tuple[float | None, float | None, str]:
        """One attempt's timeout for httpx2, its post-resolution end time, and what an
        attempt that runs out of it says ran out. Both are None for an infinite
        `timeout` and no deadline."""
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
    ) -> httpx2.Response:
        """Send `request` and read its body by `deadline`, after name resolution.

        `stall` is the timeout `request` has on every phase, or None when that is the
        attempt's timeout. A phase that waits that long before `deadline` fails
        retryably as a network fault. `bound` names the limit an attempt that times out
        ran out of, for its message.

        `limit` bounds the decoded bytes of a 2xx body. Any other body is bounded by
        `JSON_BODY_MAX_BYTES`, so a redirect or a refusal reads as on any route. One
        past that keeps an empty body, so a refusal raises the class of its status.
        """
        try:
            with attempt_deadline(self._clock, deadline):
                response = await self._pool.client.send(request, stream=True)
                try:
                    if not response.is_success:
                        limit = JSON_BODY_MAX_BYTES
                    fits = await _read_within(response, limit)
                finally:
                    await response.aclose()
        except httpx2.TimeoutException as exc:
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
        """The error for a problem document the server sent with a 2xx status, or None
        when `body` is no problem document.

        A problem document is a JSON object with a string `code` and no `kind`. A code
        the contract maps to no class gives `contract_violation`, since a success status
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
        """Resolve the key again after `refusal`, a 401, and return whether it changed.

        A lookup that fails leaves the key as it was and becomes the refusal's cause, so
        the server's `AuthenticationError` is the one that raises.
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
    ) -> httpx2.Response:
        """Send one API request, retrying what can succeed later.

        A 2xx or 3xx response, a redirect included, returns as it is. A refusal retries
        when its problem document says `retryable` (or, with no such member, when its
        status is one that clears). A `Retry-After` past `RETRY_AFTER_MAX_S`, or past
        the deadline, raises the refusal at once, and so does a code whose action is
        `wait_for_reset`, whatever its document says. A 401 resolves the key again and,
        when the key changed, sends once more.

        `may_have_landed` says of the error raised, a cancellation included, whether DFO
        may have done the request's work: whether any attempt was sent and then got no
        reply, a reply that could not be read, or a 5xx, whatever the last attempt
        answered. An attempt that failed to connect did not, but one cancelled while it
        connects counts.

        `target` is a path under the base URL or an absolute URL on its origin.
        `timeout` bounds one attempt, and `math.inf` lets each run until the deadline.
        `deadline` is a clock reading that bounds the whole call, waits included. None
        sets no bound, and `CLIENT_TIMEOUT` takes the transport's `timeout` from now.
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
        self._refuse_offline(f"{method} {url}")
        if deadline is CLIENT_TIMEOUT:
            deadline = self.deadline(self.timeout)
        retries = self._max_retries if max_retries is None else max_retries
        attempt = 0
        rekeyed = False
        landed = False
        try:
            while True:
                limit, attempt_end, bound = self._attempt_bounds(timeout, deadline)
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
                        JSON_BODY_MAX_BYTES,
                        bound=bound,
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
                        v2=urlsplit(url).path.startswith(
                            f"{urlsplit(self._base_url).path}/"
                        ),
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

        On the API's origin the request has the client's headers and key. A signed URL
        on the storage host gets a bare request, with no client header, no key and
        nothing from the header provider. The fetch reads until `deadline`, but waits at
        most `DOWNLOAD_STALL_S` for the connection, the request's write and each byte. A
        failed fetch is not retried: a signed URL can expire, so the caller asks the
        files route for a fresh one.
        """
        origin = origin_of(url)
        if origin not in (self._origin, STORAGE_ORIGIN):
            raise client_error(
                CONTRACT_VIOLATION,
                f"A files route redirected to {quoted(url, self._secret())}, which "
                "is on neither the API "
                f"at {self._origin} nor the storage host {STORAGE_ORIGIN}",
            )
        self._refuse_offline("the signed download")
        on_api = origin == self._origin
        limit, attempt_end, bound = self._attempt_bounds(math.inf, deadline)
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


@dataclass(frozen=True, slots=True)
class Session:
    transport: AsyncTransport
    # A default-client session keeps its client only while an operation uses it, so a
    # replaced default client's transport stays open through its request.
    owner: object | None = field(default=None, compare=False, repr=False)


type SessionSource = Callable[[], Session]
"""Returns the session a call goes through, read when the call runs."""
