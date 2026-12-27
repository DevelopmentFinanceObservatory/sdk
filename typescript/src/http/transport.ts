import type { CredentialsFileReader } from "../config/credentials.ts";
import { readProcessEnv } from "../config/env.ts";
import type { EnvReader } from "../config/env.ts";
import {
  capped,
  clientError,
  DfoError,
  errorClassFor,
  InvalidRequestError,
  isRetryable,
  markLanded,
  REFUSAL_CODE,
  faultField,
  refusalMessage,
  serverCode,
} from "../core/errors.ts";
import type { DfoTimeoutError } from "../core/errors.ts";
import { checkKeyFormat, inBrowser, lookUpApiKey, refuseSecretInBrowser } from "../config/keys.ts";
import type { ApiKeyOption, ResolvedKey } from "../config/keys.ts";
import type { LongBuild } from "../datasets/operation.ts";
import { traceIdFrom, traceIdOf } from "../core/trace.ts";
import { CLIENT_HEADER, ownIdentity } from "./client-identity.ts";
import { VERSION } from "../version.ts";
import { clientWarning, emitWarning, warnOnce } from "../core/warnings.ts";
import type { DfoWarning, WarningHandler } from "../core/warnings.ts";
import { isRecord, parseJson } from "../core/json.ts";
import {
  controlFault,
  hasDotSegment,
  headerFault,
  inline,
  keyFault,
  secretPattern,
  trimTrailingSlashes,
} from "../core/text.ts";

/** The public API's base URL. */
export const DEFAULT_BASE_URL = "https://developmentfinance.org/api/v1";
/** The environment variable that sets the base URL when the caller passes none. */
const BASE_URL_VARIABLE = "DFO_BASE_URL";
/** The variables a client's `dataApi`, `v2BaseUrl` and `searchApi` left out read. */
const DATA_API_VARIABLE = "DFO_DATA_API";
const V2_BASE_URL_VARIABLE = "DFO_V2_BASE_URL";
const SEARCH_API_VARIABLE = "DFO_SEARCH_API";

/** The data path a client fetches a dataset id through. */
export type DataApi = "v1" | "v2";

/** The Search path a client posts `search` through. */
export type SearchApi = "v1" | "v2";

/** Where a transport's base URL came from: the `baseUrl` option, `DFO_BASE_URL`, or the public
 *  API's by default. */
export type BaseUrlSource = "argument" | typeof BASE_URL_VARIABLE | "default";
/** The longest one request attempt waits, in milliseconds, unless the client sets
 *  `attemptTimeout`. */
const DEFAULT_ATTEMPT_TIMEOUT_MS = 30_000;
/** The bound on a Search request a call's `timeout` leaves open, in milliseconds: longer than
 *  Search's 45-second soft deadline, so a slow answer arrives whole. */
export const SEARCH_TIMEOUT_MS = 60_000;
const DEFAULT_MAX_RETRIES = 2;
/** The variables a client's `timeout` and `maxRetries` left out read, and the ASCII text each
 *  takes: seconds such as `300` or `2.5`, and a count such as `5`. */
const TIMEOUT_VARIABLE = "DFO_TIMEOUT";
const MAX_RETRIES_VARIABLE = "DFO_MAX_RETRIES";
const SECONDS_TEXT = /^[0-9]+(?:\.[0-9]+)?$/;
const COUNT_TEXT = /^[0-9]+$/;
/** Where a client's timeout or retry count came from: its option, the variable, or the
 *  default. */
export type SettingSource = "argument" | "environment" | "default";
/** The storage host the API's files route redirects a download to. */
const STORAGE_ORIGIN = "https://storage.googleapis.com";

const BACKOFF_START_MS = 500;
const BACKOFF_CAP_MS = 8_000;
/** The longest `Retry-After` a refusal is waited for, in seconds. A longer one, or one past the
 *  call's deadline, raises the refusal at once with its `retryAfterMs` set. */
export const RETRY_AFTER_MAX_S = 60;
/** The decoded bytes a downloaded file may hold when its manifest gives no size. */
export const DEFAULT_MAX_BYTES = 2 * 2 ** 30;
/** The decoded bytes an API response's body may hold, 16 MiB. The largest JSON body recorded
 *  is the `/search/schema` body in python/tests/data/search-schema.json, 345,617 bytes, and the
 *  largest response under contract/scenarios is 184,201 bytes as compact JSON, so the limit
 *  leaves over 48 times the largest as headroom while bounding what a faulty server can make
 *  the client hold. The Python client uses the same value. */
export const JSON_BODY_MAX_BYTES = 16 * 2 ** 20;
/** The most retries a client takes. */
const RETRIES_MAX = 10;
/** The methods a request may use. */
const METHODS = new Set(["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]);
/** A `Retry-After` value: ASCII digits, a count of seconds, or an IMF-fixdate. */
const RETRY_SECONDS = /^[0-9]+$/;
const IMF_FIXDATE =
  /^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), [0-9]{2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT$/;
/** The longest delay a platform timer holds, about 24.8 days; a longer limit is clamped to it. */
const MAX_TIMER_MS = 2 ** 31 - 1;
/** A timer's delay for `ms`: whole milliseconds, at least 1 and at most `MAX_TIMER_MS`. */
const timerMs = (ms: number): number => Math.min(Math.max(1, Math.ceil(ms)), MAX_TIMER_MS);

/** A span of `ms` milliseconds as a message writes it, in seconds: `25 s`, `1.5 s`. */
export const seconds = (ms: number): string => `${ms / 1000} s`;
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);
/** The headers HTTP itself sets, which frame a message or govern one connection, and which a
 *  caller's header would contradict: the framing headers and RFC 9110's hop-by-hop ones. */
const RESERVED_HEADERS = new Set([
  "connection",
  "content-length",
  "host",
  "keep-alive",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

type Fetch = typeof globalThis.fetch;

let fetchObserver: ((fetch: Fetch) => Fetch) | undefined;

/** Wraps the fetch of every transport built afterwards in `observe`, or stops with undefined.
 *  The package's own tests install one to check every reply a transport receives. */
export function observeFetches(observe: ((fetch: Fetch) => Fetch) | undefined): void {
  fetchObserver = observe;
}

export type Sleep = (ms: number, signal?: AbortSignal) => Promise<void>;
export type HeaderProvider = (request: {
  method: string;
  url: URL;
}) => HeadersInit | Promise<HeadersInit>;

export type TransportOptions = {
  /** The API's base URL. A relative one, such as `/api/v1`, resolves against the page. Without
   *  one, `DFO_BASE_URL` from `env`, else the public API's. */
  baseUrl?: string;
  apiKey?: ApiKeyOption;
  /** Sends a secret key from a browser page or worker, where every visitor can read it. */
  dangerouslyAllowBrowser?: boolean;
  /** The platform's `fetch`, or one that stands in for it. */
  fetch?: Fetch;
  /** The longest a whole call takes by default, retries, waits and downloads included, in
   *  milliseconds. A number above 0, or `Infinity` for no bound. A call's own `timeout`
   *  replaces it. `null` leaves each call its own default. Unset, `DFO_TIMEOUT` from `env`, in
   *  seconds, sets it, else each call keeps its own default. */
  timeout?: number | null | undefined;
  /** The longest one request attempt waits, in milliseconds, as a finite number above 0. The
   *  default is 30 seconds. */
  attemptTimeout?: number | undefined;
  /** Further attempts after a failure the server says can clear, an integer from 0 to 10.
   *  Unset, `DFO_MAX_RETRIES` from `env` sets it, else 2. */
  maxRetries?: number;
  /** Headers sent with every request to the API. A signed storage URL gets none. */
  defaultHeaders?: Record<string, string>;
  /** Headers computed for each request to the API. A signed storage URL gets none. An error it
   *  raises reaches the caller as `header_invalid`, with that error as the `cause`. */
  headerProvider?: HeaderProvider;
  onWarning?: WarningHandler;
  /** The clock and sleep the retry waits use. */
  now?: () => number;
  sleep?: Sleep;
  /** Reads `DFO_BASE_URL`, `DFO_TIMEOUT`, `DFO_MAX_RETRIES` and the key lookup's variables.
   *  The default is the process environment, where the platform has one. */
  env?: EnvReader;
  readCredentialsFile?: CredentialsFileReader;
  /** Observes each long build as its polling starts. The contract replay reads its record. */
  onLongBuild?: (build: LongBuild) => void;
  /** The dataset API. Unset, reads `DFO_DATA_API`, then uses v2 unless a legacy base path is configured. */
  dataApi?: DataApi | undefined;
  /** The URL `/v2` paths resolve under when `dataApi` is `v2`, on the base URL's origin. Unset,
   *  `DFO_V2_BASE_URL` from `env`, else the base URL's origin followed by `/v2`. */
  v2BaseUrl?: string | undefined;
  /** `v2` posts `search` to `/v2/search/resolve` and requires `dataApi: "v2"`.
   *  Unset, reads `DFO_SEARCH_API` and follows the client's API version by default. */
  searchApi?: SearchApi | undefined;
  componentApi?: DataApi | undefined;
  graphApi?: DataApi | undefined;
};

/** A request target: a `path` under the base URL, or a `url` the server returned, which
 *  resolves against the base URL's origin when root-relative. */
export type Target = { path: string; url?: never } | { url: string; path?: never };

export type CallOptions = {
  signal?: AbortSignal | undefined;
  /** The longest one attempt waits, in milliseconds, within `deadline`; `Infinity` reads until
   *  the deadline. The transport's `attemptTimeout` by default. */
  attemptTimeout?: number | undefined;
  /** The clock reading the whole call, retries and waits included, must finish by. The
   *  transport's `callDeadline()` by default: its `timeout` from now, else none. A passed
   *  deadline raises `DfoTimeoutError` with `deadline_exceeded`. */
  deadline?: number;
  maxRetries?: number;
  /** The most decoded bytes a 2xx response's body may hold; `JSON_BODY_MAX_BYTES` by default,
   *  and `DEFAULT_MAX_BYTES` for a signed fetch. A redirect or a refusal is read under
   *  `JSON_BODY_MAX_BYTES` whatever this says, so a refusal reads as on any other route. */
  maxBytes?: number;
};

export type RequestOptions = Target &
  CallOptions & {
    method?: string;
    query?: Record<string, string | number | boolean | undefined>;
    json?: unknown;
    headers?: Record<string, string>;
  };

export type JsonResponse = {
  status: number;
  headers: Headers;
  url: URL;
  /** The parsed JSON body. */
  body: unknown;
  /** The response's trace id: the body's `trace_id`, else the `x-dfo-trace-id` header. */
  traceId: string | null;
};

/** Where a files route sends a download: the bytes it served, or the URL `fetchSigned` fetches
 *  them from. That URL is the signed URL the route's redirect names, or, with `follow`, the
 *  route itself, whose redirect a browser hid and follows on the fetch. */
export type Located =
  | { data: Uint8Array<ArrayBuffer>; signed?: never; follow?: never }
  | { signed: URL; follow: boolean; data?: never };

export type SignedFetchOptions = CallOptions & {
  /** Fetches the files route and lets the browser follow its redirect, carrying the key alone. */
  follow?: boolean;
  /** The longest the fetch may go with no byte arriving, response headers included, in
   *  milliseconds. Past it the fetch fails with a retryable `network_error`. None by default. */
  stall?: number;
};

/** A response with its whole body, read under the attempt's limit. */
type Received = { response: Response; body: Uint8Array<ArrayBuffer> };

/** A response with its whole body, or with null for a refusal whose body passed
 *  `JSON_BODY_MAX_BYTES`, so the refusal keeps its status. */
type Attempted = { response: Response; body: Uint8Array<ArrayBuffer> | null };

/** How long one attempt may run, whether the call's deadline or the attempt's own timeout
 *  sets that, and whether that timeout is the client's `attemptTimeout`. */
type Limit = { ms: number; byDeadline: boolean; byOption: boolean };

const defaultSleep: Sleep = (ms, signal) =>
  new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const onAbort = (): void => {
      clearTimeout(timer);
      reject(signal?.reason);
    };
    const timer = setTimeout(
      () => {
        signal?.removeEventListener("abort", onAbort);
        resolve();
      },
      Math.min(ms, MAX_TIMER_MS),
    );
    signal?.addEventListener("abort", onAbort, { once: true });
  });

/** An IPv4 address written as four decimal octets with no leading zeros. */
const DOTTED_QUAD =
  /^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$/;

/** A host lower-cased, with one trailing dot stripped. */
const bareHost = (host: string): string => host.toLowerCase().replace(/\.$/, "");

/** The loopback hosts a key may reach over plain http: `localhost` and its subdomains, a
 *  dotted-quad address in 127.0.0.0/8 and the IPv6 loopback address. */
function isLoopback(hostname: string): boolean {
  const host = bareHost(hostname);
  return (
    host === "localhost" ||
    host.endsWith(".localhost") ||
    (DOTTED_QUAD.test(host) && host.startsWith("127.")) ||
    host === "[::1]"
  );
}

/** An authority as written: a bracketed IPv6 address or a host, then the port's digits after a
 *  `:`, empty when the `:` ends it. An authority whose port holds another character does not
 *  match. */
const AUTHORITY = /^(\[[^\]]*\]|[^:]*)(?::(\d*))?$/;

/**
 * The base URL as an absolute http or https URL. A relative one resolves against the page. The
 * errors leave the URL out, since it may carry a password, and name `DFO_BASE_URL` when the URL
 * came from it.
 *
 * @throws {InvalidRequestError} The base URL is not a string, is empty, holds a character
 *   outside visible ASCII, does not resolve to an absolute http or https URL, carries userinfo,
 *   a query, a fragment, a dot segment or a backslash, names a port that is not 1 to 65535, or
 *   writes an IPv4 host other than as four decimal octets (`base_url_invalid`).
 */
/**
 * The URL `/v2` paths resolve under, or null for the `/api/v1` data path. `dataApi` left out
 * reads `DFO_DATA_API`, else uses `/v2` unless the configured base ends in `/api` or `/api/v1`. Under `v2` the URL is `v2BaseUrl`, else
 * `DFO_V2_BASE_URL`, else the base URL's origin followed by `/v2`. It must be on the base URL's
 * origin, so the key goes only where `baseUrl` sends it.
 *
 * @throws {InvalidRequestError} `dataApi` or `DFO_DATA_API` is neither `v1` nor `v2`
 *   (`invalid_argument`), or the v2 base URL is invalid as a base URL is, or is on another
 *   origin (`base_url_invalid`).
 */
function resolveV2BaseUrl(
  { dataApi, v2BaseUrl }: Pick<TransportOptions, "dataApi" | "v2BaseUrl">,
  baseUrl: URL,
  env: EnvReader,
  legacyBase: boolean,
): URL | null {
  const chosen: unknown = dataApi ?? (env(DATA_API_VARIABLE) || (legacyBase ? "v1" : "v2"));
  if (chosen === "v1") return null;
  if (chosen !== "v2") {
    const name = dataApi === undefined ? DATA_API_VARIABLE : "dataApi";
    throw clientError("invalid_argument", {
      detail: `${name} is "v1" or "v2", not ${capped(JSON.stringify(chosen))}.`,
    });
  }
  const url = resolveBaseUrl(
    v2BaseUrl ??
      env(V2_BASE_URL_VARIABLE) ??
      (/\/v2\/*$/.test(baseUrl.pathname) ? baseUrl.href : `${baseUrl.origin}/v2`),
    "argument",
  );
  if (url.origin !== baseUrl.origin) {
    throw clientError("base_url_invalid", {
      detail:
        `The v2 base URL is on ${url.origin}, not on the API at ${baseUrl.origin}; pass a ` +
        "v2BaseUrl on the base URL's origin.",
    });
  }
  url.pathname = trimTrailingSlashes(url.pathname);
  return url;
}

function usesV2(
  option: DataApi | undefined,
  surface: "component" | "graph",
  env: EnvReader,
  nativeData: boolean,
): boolean {
  const variable = `DFO_${surface.toUpperCase()}_API`;
  const chosen = option ?? env(variable);
  if (chosen === undefined || chosen === "") return nativeData;
  if (chosen === "v1") return false;
  if (chosen === "v2") return true;
  const name = option === undefined ? variable : `${surface}Api`;
  throw clientError("invalid_argument", { detail: `${name} is "v1" or "v2".` });
}

/**
 * Whether `search` posts to `/v2/search/resolve`. `searchApi` left out reads `DFO_SEARCH_API`,
 * else uses the data API version. `v2` needs the `/v2` data path, so `v2BaseUrl` is the one `resolveV2BaseUrl`
 * gave, null when the client's data path is `/api/v1`.
 *
 * @throws {InvalidRequestError} `searchApi` or `DFO_SEARCH_API` is neither `v1` nor `v2`, or is
 *   `v2` on a client whose `dataApi` is not `v2` (`invalid_argument`).
 */
function resolveSearchApi(
  searchApi: SearchApi | undefined,
  v2BaseUrl: URL | null,
  env: EnvReader,
  nativeDefault: boolean,
): boolean {
  const chosen: unknown = searchApi ?? env(SEARCH_API_VARIABLE);
  const name = searchApi === undefined ? SEARCH_API_VARIABLE : "searchApi";
  if (chosen === undefined || chosen === "") return nativeDefault;
  if (chosen === "v1") return false;
  if (chosen !== "v2") {
    throw clientError("invalid_argument", {
      detail: `${name} is "v1" or "v2", not ${capped(JSON.stringify(chosen))}.`,
    });
  }
  if (v2BaseUrl === null) {
    throw clientError("invalid_argument", {
      detail:
        `${name}: "v2" reads answers whose datasets fetch through /v2, so it needs ` +
        'dataApi: "v2" as well: build the client with dataApi: "v2", or set DFO_DATA_API=v2.',
    });
  }
  return true;
}

function resolveBaseUrl(baseUrl: unknown, source: BaseUrlSource): URL {
  const fromEnv = source === BASE_URL_VARIABLE;
  const refuse = (problem: string, cause?: unknown) =>
    clientError("base_url_invalid", {
      detail:
        `${fromEnv ? `The base URL in ${BASE_URL_VARIABLE}` : "The base URL"} ${problem}. ` +
        `Pass an absolute https URL, such as ${DEFAULT_BASE_URL}.`,
      cause,
    });
  if (typeof baseUrl !== "string") throw refuse(`is ${described(baseUrl)}, not a string`);
  if (baseUrl.trim() === "") {
    throw refuse(`is empty; leave ${fromEnv ? "it unset" : "baseUrl out"} for the public API`);
  }
  const fault = keyFault(baseUrl);
  if (fault !== null) throw refuse(`holds ${fault}`);
  if (/[?#]/.test(baseUrl)) throw refuse("carries a query or a fragment");
  if (baseUrl.includes("\\")) throw refuse("holds a backslash");
  const page = (globalThis as { location?: { href?: string } }).location?.href;
  let url: URL;
  try {
    url = new URL(baseUrl, page);
  } catch (error) {
    throw refuse(
      page === undefined
        ? "is not an absolute URL, and no page URL resolves a relative one"
        : "is not a URL",
      error,
    );
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") {
    throw refuse(`has the scheme ${url.protocol}, not https or http`);
  }
  // The authority as written: URL reads `https:///api` and `https:/api` as host `api`, rewrites
  // an IPv4 form such as 127.1, 0x7f.1 or 2130706433 as a dotted quad, and drops an empty
  // userinfo (`https://@host`), so all three are read from the string. A relative URL in a page
  // has no scheme, and so no authority to read, unless it is scheme-relative.
  const written = /^(?:[a-z][a-z0-9+.-]*:)?\/\/([^/]*)/i.exec(baseUrl)?.[1];
  if (written === "" || (written === undefined && /^[a-z][a-z0-9+.-]*:/i.test(baseUrl))) {
    throw refuse("names no host");
  }
  if (url.username !== "" || url.password !== "" || written?.includes("@")) {
    throw refuse("carries userinfo; pass the key as apiKey");
  }
  // URL drops an empty port and keeps 0, so the port is read as written.
  const authority = written === undefined ? undefined : AUTHORITY.exec(written);
  const port = authority?.[2];
  if (authority === null || (port !== undefined && !(Number(port) >= 1 && Number(port) <= 65535))) {
    throw refuse("names a port that is not a number from 1 to 65535");
  }
  if (
    written !== undefined &&
    DOTTED_QUAD.test(url.hostname) &&
    bareHost(written.replace(/:[^:]*$/, "")) !== url.hostname
  ) {
    throw refuse("writes an IPv4 host in a form other than four decimal octets");
  }
  if (hasDotSegment(baseUrl.replace(/^(?:[a-z][a-z0-9+.-]*:)?\/\/[^/]*/i, ""))) {
    throw refuse("holds a . or .. path segment");
  }
  return url;
}

/** The value of each header `init` gives, as name and value pairs, in order. Any iterable of
 *  pairs reads as one, by its shape, since a `Headers` from another realm or package, such as
 *  npm undici's, is no instance of this realm's class. */
const headerPairs = (init: HeadersInit): Iterable<[string, unknown]> =>
  typeof (init as Partial<Iterable<unknown>>)[Symbol.iterator] === "function"
    ? (init as Iterable<[string, string]>)
    : Object.entries(init);

/**
 * Sets each header after checking its value is a string of visible ASCII, spaces and tabs. The
 * error names the header, its source and the character's position, and leaves the value out,
 * since it may be a token.
 *
 * @throws {InvalidRequestError} A value is not a string or holds another character, or a name is
 *   one HTTP cannot carry, one of `RESERVED_HEADERS` or `X-DFO-Client` in any letter case
 *   (`header_invalid`).
 */
function setHeaders(headers: Headers, pairs: Iterable<[string, unknown]>, source: string): void {
  for (const [name, value] of pairs) {
    if (name.toLowerCase() === CLIENT_HEADER.toLowerCase()) {
      throw clientError("header_invalid", {
        detail:
          `The ${name} header from ${source} names the client and its runtime, which the ` +
          "client sets itself; leave it out.",
      });
    }
    if (RESERVED_HEADERS.has(name.toLowerCase())) {
      throw clientError("header_invalid", {
        detail:
          `The ${name} header from ${source} is one HTTP sets itself, to frame the ` +
          "message or govern the connection; leave it out.",
      });
    }
    const fault = typeof value === "string" ? headerFault(value) : "a value that is not a string";
    if (fault !== null || typeof value !== "string") {
      throw clientError("header_invalid", {
        detail:
          `The ${name} header from ${source} holds ${fault}; a header value holds visible ASCII, ` +
          "spaces and tabs only. Strip the line break a command's output ends with.",
      });
    }
    try {
      headers.set(name, value);
    } catch {
      // The platform's error quotes the value, so it is left out.
      throw clientError("header_invalid", {
        detail:
          `The header ${JSON.stringify(name)} from ${source} has a name or a value with a ` +
          "character HTTP cannot carry.",
      });
    }
  }
}

/** Decodes a body as UTF-8, replacing a byte sequence that is not UTF-8. */
const UTF8 = new TextDecoder();
/** Decodes a JSON body, which RFC 8259 requires to be UTF-8, refusing one that is not. */
const STRICT_UTF8 = new TextDecoder("utf-8", { fatal: true });

/** A body as JSON text, parsed.
 *
 * @throws {TypeError} The body is not UTF-8.
 * @throws {SyntaxError} The body is not JSON, or nests too deeply.
 */
const parseBody = (body: Uint8Array): unknown => parseJson(STRICT_UTF8.decode(body));

/** What the client's key reads as in server text it surfaces. */
const REDACTED = "[redacted]";

/** Server text with the key sent, if any, replaced by `[redacted]`, as `redacted` does. */
const redactedText = (text: string, key: string | undefined): string =>
  key === undefined ? text : text.replace(secretPattern(key), REDACTED);

/** The default port of each scheme a URL on the API's origin may name. */
const DEFAULT_PORTS: Readonly<Record<string, string>> = { "http:": "80", "https:": "443" };

/** A host as `URL` writes it, which the base URL's hostname is, or null for an IPv6 literal that
 *  is none. A name is ASCII lower-cased, with no IDNA mapping, since the caller refuses non-ASCII
 *  text first; an IPv6 literal takes its compressed form. */
function hostForm(host: string): string | null {
  if (!host.startsWith("[")) return host.toLowerCase();
  try {
    return new URL(`http://${host}`).hostname;
  } catch {
    return null;
  }
}

/**
 * The URL a server-sent reference names on the API's origin, or the detail of why it names
 * none. It holds no control character, and is either a path starting with exactly one `/`, or
 * `http://` or `https://`, an authority and a path that is empty or starts with `/`. The
 * authority holds no `@`, `%`, `\` or character outside ASCII; its host matches the API's in
 * ASCII lower case, with no IDNA mapping and no trailing dot, an IPv6 address by its compressed
 * form; its port, the scheme's default when empty, matches the API's. The path up to
 * `?` or `#`, read as written since a parser resolves a dot segment away, holds no `.` or `..`
 * segment, as `hasDotSegment` reads one. Everything else, a scheme-relative
 * `//host`, a relative path, `https:x` or a backslash form, names none.
 */
function onOrigin(reference: string, base: URL): URL | { fault: string } {
  const controls = controlFault(reference);
  if (controls !== null) return { fault: `holds ${controls}` };
  const quoted = capped(reference);
  const absolute = /^(https?:)\/\/([^/?#]*)([\s\S]*)/i.exec(reference);
  let rest = reference;
  if (absolute === null) {
    if (!/^\/(?![/\\])/.test(reference)) {
      return { fault: `${quoted} is neither root-relative nor on the API's origin ${base.origin}` };
    }
  } else {
    const [, scheme = "", authority = "", tail = ""] = absolute;
    const parts = AUTHORITY.exec(authority);
    const port = parts?.[2]?.replace(/^0+(?=\d)/, "") || DEFAULT_PORTS[scheme.toLowerCase()];
    if (
      /[@%\\]|[^\p{ASCII}]/u.test(authority) ||
      hostForm(parts?.[1] ?? "") !== base.hostname ||
      scheme.toLowerCase() !== base.protocol ||
      port !== (base.port || DEFAULT_PORTS[base.protocol])
    ) {
      return { fault: `${quoted} is neither root-relative nor on the API's origin ${base.origin}` };
    }
    rest = tail;
  }
  if (hasDotSegment(rest.split(/[?#]/)[0] ?? ""))
    return { fault: `${quoted} holds a . or .. segment` };
  return new URL(`${base.origin}${rest}`);
}

/** An origin a client error quotes: redacted, then cut. The URL parser lowercases a host, so the
 *  key is matched in any case. */
const quotedOrigin = (origin: string, key: string | undefined): string =>
  capped(
    key === undefined ? origin : origin.replace(new RegExp(secretPattern(key), "giu"), REDACTED),
  );

/** Every string in a parsed body, member names included, with the key sent, if any, replaced
 *  by `[redacted]`. The key is matched with the characters an error's message strips between
 *  its characters, so no message, `detail` or `problem` quotes it once those are stripped. */
function redacted(value: unknown, key: string | undefined): unknown {
  if (key === undefined) return value;
  const pattern = secretPattern(key);
  const walk = (item: unknown): unknown => {
    if (typeof item === "string") return item.replace(pattern, REDACTED);
    if (Array.isArray(item)) return item.map(walk);
    if (!isRecord(item)) return item;
    return Object.fromEntries(
      Object.entries(item).map(([name, member]) => [name.replace(pattern, REDACTED), walk(member)]),
    );
  };
  return walk(value);
}

/** Why a fetch failed, from the platform's error: its cause's code, such as `ECONNREFUSED`,
 *  else its message. */
function failureReason(error: unknown): string {
  const cause = error instanceof Error ? error.cause : undefined;
  const code = isRecord(cause) ? cause["code"] : undefined;
  if (typeof code === "string") return code;
  if (cause instanceof Error) return cause.message;
  return error instanceof Error ? error.message : String(error);
}

/** A response from a route the client does not wrap: a 2xx, or a redirect it did not follow. */
export class RawResponse {
  readonly status: number;
  readonly headers: Headers;
  /** The body's bytes. */
  readonly body: Uint8Array;
  /** Whether the response is a redirect a browser hid, whose `Location` no code can read. */
  readonly opaqueRedirect: boolean;
  /** The URL a followed redirect ended on, or null when the request followed none. */
  readonly endedUrl: URL | null;

  constructor(
    status: number,
    headers: Headers,
    body: Uint8Array,
    {
      opaqueRedirect = false,
      endedUrl = null,
    }: { opaqueRedirect?: boolean; endedUrl?: URL | null } = {},
  ) {
    this.status = status;
    this.headers = headers;
    this.body = body;
    this.opaqueRedirect = opaqueRedirect;
    this.endedUrl = endedUrl;
  }

  /** The body decoded as UTF-8. */
  text(): string {
    return UTF8.decode(this.body);
  }

  /**
   * The body decoded as JSON.
   *
   * @throws {ContractError} The body is not UTF-8, is not JSON, or nests arrays and objects
   *   deeper than 256 levels (`unexpected_response`).
   */
  json(): unknown {
    try {
      return parseBody(this.body);
    } catch (error) {
      throw clientError("unexpected_response", {
        detail: "The response body is not JSON.",
        traceId: traceIdOf(this.headers),
        cause: error,
      });
    }
  }

  /** The status, the content type when the response names one, and the body's size, as
   *  `RawResponse(200, application/json, 2 bytes)`, on one line through `inline`. */
  toString(): string {
    const type = this.headers.get("content-type");
    const size = `${this.body.length} byte${this.body.length === 1 ? "" : "s"}`;
    return inline(
      `RawResponse(${[String(this.status), ...(type === null ? [] : [type]), size].join(", ")})`,
    );
  }

  /** Node's `console.log` and `util.inspect` show the response as `String(response)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }
}

/** Milliseconds a `Retry-After` header asks for: ASCII digits, a count of seconds, or an
 *  IMF-fixdate such as `Sun, 06 Nov 1994 08:49:37 GMT`, of which a past date asks for 0. Any
 *  other value, or none, gives undefined, and the caller backs off on its own. */
export function retryAfterMs(headers: Headers, now: number = Date.now()): number | undefined {
  const value = headers.get("retry-after")?.trim() ?? "";
  if (RETRY_SECONDS.test(value)) return Number(value) * 1000;
  if (!IMF_FIXDATE.test(value)) return undefined;
  const date = Date.parse(value);
  return Number.isNaN(date) ? undefined : Math.max(0, date - now);
}

/** A number as text, else a name for the value's type, which keeps a string's text out of an
 *  error message. */
const described = (value: unknown): string =>
  typeof value === "number"
    ? String(value)
    : value === null
      ? "null"
      : typeof value === "object"
        ? "an object"
        : `a ${typeof value}`;

/**
 * A timeout in milliseconds once it is a number above 0: finite, or with `infinite`, `Infinity`
 * for no limit.
 *
 * @throws {InvalidRequestError} It is not (`invalid_argument`).
 */
function checkedTimeout(value: unknown, name: string, infinite: boolean): number {
  if (
    typeof value !== "number" ||
    Number.isNaN(value) ||
    value <= 0 ||
    (!infinite && !Number.isFinite(value))
  ) {
    throw clientError("invalid_argument", {
      detail:
        `${name} is a ${infinite ? "" : "finite "}number of milliseconds above 0` +
        `${infinite ? ", or Infinity" : ""}, not ${described(value)}.`,
    });
  }
  return value;
}

/**
 * A retry count once it is an integer from 0 to 10.
 *
 * @throws {InvalidRequestError} It is not (`invalid_argument`).
 */
function checkedRetries(value: unknown): number {
  if (!Number.isInteger(value) || (value as number) < 0 || (value as number) > RETRIES_MAX) {
    throw clientError("invalid_argument", {
      detail: `maxRetries is an integer from 0 to ${RETRIES_MAX}, not ${described(value)}.`,
    });
  }
  return value as number;
}

/**
 * A client's bound on each call in milliseconds, undefined to leave each call its own default,
 * and where it came from: `timeout`, else a non-empty `DFO_TIMEOUT` in seconds, else none. A
 * `timeout` passed in, `null` included, leaves `DFO_TIMEOUT` unread.
 *
 * @throws {InvalidRequestError} `timeout` is not null or a number above 0, or `DFO_TIMEOUT` is
 *   not ASCII digits with an optional fraction, such as `300` or `2.5`, naming a finite value
 *   above 0 (`invalid_argument`). The message names the one that held it.
 */
export function resolveTimeout(
  timeout: number | null | undefined,
  env: EnvReader,
): { value: number | undefined; source: SettingSource } {
  if (timeout !== undefined) {
    return {
      value: timeout === null ? undefined : checkedTimeout(timeout, "timeout", true),
      source: "argument",
    };
  }
  const text = env(TIMEOUT_VARIABLE);
  if (text === undefined || text === "") return { value: undefined, source: "default" };
  const seconds = Number(text);
  if (!SECONDS_TEXT.test(text) || !(seconds > 0 && Number.isFinite(seconds))) {
    throw clientError("invalid_argument", {
      detail:
        `${TIMEOUT_VARIABLE} is seconds above 0 written as digits, such as 300 or 2.5, not ` +
        `${JSON.stringify(text)}. Fix it, or unset it for each call's default.`,
    });
  }
  return { value: seconds * 1000, source: "environment" };
}

/**
 * A client's retry count and where it came from: `maxRetries`, else a non-empty
 * `DFO_MAX_RETRIES`, else 2. A `maxRetries` passed in leaves `DFO_MAX_RETRIES` unread.
 *
 * @throws {InvalidRequestError} `maxRetries` is not an integer from 0 to 10, or
 *   `DFO_MAX_RETRIES` is not ASCII digits naming one (`invalid_argument`). The message names
 *   the one that held it.
 */
export function resolveMaxRetries(
  maxRetries: number | undefined,
  env: EnvReader,
): { value: number; source: SettingSource } {
  if (maxRetries !== undefined) return { value: checkedRetries(maxRetries), source: "argument" };
  const text = env(MAX_RETRIES_VARIABLE);
  if (text === undefined || text === "") return { value: DEFAULT_MAX_RETRIES, source: "default" };
  if (!COUNT_TEXT.test(text) || Number(text) > RETRIES_MAX) {
    throw clientError("invalid_argument", {
      detail:
        `${MAX_RETRIES_VARIABLE} is a count from 0 to ${RETRIES_MAX} written as digits, not ` +
        `${JSON.stringify(text)}. Fix it, or unset it for ${DEFAULT_MAX_RETRIES} retries.`,
    });
  }
  return { value: Number(text), source: "environment" };
}

/**
 * A request's JSON body as text, as `JSON.stringify` writes it.
 *
 * @throws {InvalidRequestError} The method is GET or HEAD, which carries no body, or the value
 *   is not JSON: a BigInt, a cycle, NaN or an infinity (`invalid_argument`).
 */
function jsonText(json: unknown, method: string): string {
  if (method === "GET" || method === "HEAD") {
    throw clientError("invalid_argument", {
      detail: `A ${method} request carries no body; drop json.`,
    });
  }
  try {
    return JSON.stringify(json, (_name, value: unknown) => {
      if (typeof value === "number" && !Number.isFinite(value)) {
        throw new TypeError(`${String(value)} is not a JSON number`);
      }
      return value;
    });
  } catch (error) {
    throw clientError("invalid_argument", {
      detail: `The request's json is not JSON (${error instanceof Error ? error.message : "unreadable"}).`,
      cause: error,
    });
  }
}

/** Whether a custom `fetch` returned something `Transport` can read as a `Response`: a numeric
 *  status, headers with `get`, and a body stream or `arrayBuffer`. It checks the shape, since a
 *  `fetch` from another package or realm, such as npm undici's, brings its own `Response` and
 *  `Headers` classes. */
function isResponse(value: unknown): value is Response {
  if (!isRecord(value) || typeof value["status"] !== "number") return false;
  const { headers, body } = value;
  return (
    isRecord(headers) &&
    typeof headers["get"] === "function" &&
    ((isRecord(body) && typeof body["getReader"] === "function") ||
      typeof value["arrayBuffer"] === "function")
  );
}

/** Whether a response is a redirect, a browser's opaque one included. */
const isRedirect = (response: Response): boolean =>
  response.type === "opaqueredirect" || REDIRECT_STATUSES.has(response.status);

/**
 * A response's body, its decoded bytes counted as they stream. Once they pass `limit` the reader
 * is cancelled and nothing more is pulled.
 *
 * @returns The body, or null once it passed `limit`.
 */
async function readWithin(
  response: Response,
  limit: number,
  onChunk?: () => void,
): Promise<Uint8Array<ArrayBuffer> | null> {
  const stream = response.body;
  if (!isRecord(stream)) {
    // A Response with no body, or a stand-in that reads its body whole.
    const whole = new Uint8Array(await response.arrayBuffer());
    return whole.byteLength > limit ? null : whole;
  }
  const reader = stream.getReader();
  const chunks: Uint8Array<ArrayBuffer>[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    onChunk?.();
    size += value.byteLength;
    if (size > limit) {
      await reader.cancel().catch(() => undefined);
      return null;
    }
    chunks.push(value);
  }
  if (chunks.length === 1) return chunks[0]!;
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

/** A timer that aborts its signal once `ms` pass, which `arm` can start again with another
 *  wait. An infinite wait arms nothing. */
class Countdown {
  readonly #controller = new AbortController();
  #timer: ReturnType<typeof setTimeout> | undefined;

  get signal(): AbortSignal {
    return this.#controller.signal;
  }

  arm(ms: number): void {
    clearTimeout(this.#timer);
    if (!Number.isFinite(ms)) return;
    this.#timer = setTimeout(() => {
      this.#controller.abort();
    }, timerMs(ms));
  }

  stop(): void {
    clearTimeout(this.#timer);
  }
}

/** A timer that aborts its signal once `ms` pass with no `touch`, bounding a stalled read. One
 *  built with `armed` false waits for its first `touch`. */
class StallTimer {
  readonly #controller = new AbortController();
  readonly #ms: number;
  #timer: ReturnType<typeof setTimeout> | undefined;

  constructor(ms: number, armed = true) {
    this.#ms = ms;
    if (armed) this.touch();
  }

  get signal(): AbortSignal {
    return this.#controller.signal;
  }

  /** Starts the wait again, as a byte has arrived. */
  readonly touch = (): void => {
    clearTimeout(this.#timer);
    this.#timer = setTimeout(() => {
      this.#controller.abort();
    }, timerMs(this.#ms));
  };

  stop(): void {
    clearTimeout(this.#timer);
  }
}

/** The timeouts raised because a call's deadline passed, which another attempt cannot clear.
 *  Their code, `deadline_exceeded`, is retryable for the caller, who may call again with a later
 *  deadline. */
const DEADLINE_PASSED = new WeakSet<DfoError>();

/** Whether an error is a timeout raised because the call's deadline passed, as opposed to one
 *  attempt running past its own timeout. */
export const passedDeadline = (error: DfoError): boolean => DEADLINE_PASSED.has(error);

/** What a body that passed its limit of `maxBytes` decoded bytes from `url` says. */
function tooLarge(url: URL, maxBytes: number): string {
  return `The response from ${url.host} passed its limit of ${maxBytes} decoded bytes.`;
}

/** A refusal body as a problem document: the body parsed when it is a JSON object, whatever
 *  its media type, as a 2xx body is read; else undefined. */
function problemBody(body: Uint8Array): Record<string, unknown> | undefined {
  try {
    const parsed = parseBody(body);
    return isRecord(parsed) ? parsed : undefined;
  } catch {
    return undefined;
  }
}

/** The first of a problem document's texts that is a string: its `detail`, else its `title`,
 *  else the legacy `error`. */
const problemText = (problem: Readonly<Record<string, unknown>> | null): string | undefined =>
  [problem?.["detail"], problem?.["title"], problem?.["error"]].find(
    (text): text is string => typeof text === "string" && text !== "",
  );

/**
 * The HTTP transport every client call goes through. It resolves URLs, sends the key to the API
 * host only, retries what the server says is retryable, bounds each attempt by its timeout and
 * the whole call by its deadline, turns refusals into errors and fetches signed storage URLs
 * bare.
 */
export class Transport {
  readonly baseUrl: URL;
  /** Where `baseUrl` came from. */
  readonly baseUrlSource: BaseUrlSource;
  /** The URL `/v2` paths resolve under, without a trailing slash, or null when dataset fetches
   *  take the `/api/v1` path. */
  readonly v2BaseUrl: URL | null;
  /** Whether `search` posts to `/v2/search/resolve` under `v2BaseUrl`. */
  readonly searchV2: boolean;
  readonly componentBaseUrl: URL | null;
  readonly graphBaseUrl: URL | null;
  /** The client's default bound on a whole call, in milliseconds; undefined leaves each call
   *  its own default. */
  readonly timeout: number | undefined;
  readonly attemptTimeout: number;
  readonly maxRetries: number;
  readonly #options: TransportOptions;
  readonly #fetch: Fetch;
  readonly #now: () => number;
  readonly #sleep: Sleep;
  readonly #onWarning: WarningHandler;
  /** The resolved key, shared with every copy `withOptions` makes. */
  readonly #key: { promise: Promise<ResolvedKey> };

  /** The base URL and key `withOptions` hands the copy it builds, which reads and resolves
   *  none of its own. */
  static #sharing:
    | {
        baseUrl: URL;
        baseUrlSource: BaseUrlSource;
        v2BaseUrl: URL | null;
        searchV2: boolean;
        componentBaseUrl: URL | null;
        graphBaseUrl: URL | null;
        key: { promise: Promise<ResolvedKey> };
      }
    | undefined;

  /**
   * @throws {AuthenticationError} The key resolves to an empty argument or holds a character
   *   outside visible ASCII, or the credentials file cannot be read, is invalid or lacks the
   *   profile or the key the lookup chose.
   * @throws {InvalidRequestError} The base URL, from `baseUrl` or else `DFO_BASE_URL`, is not an
   *   absolute http or https URL or carries userinfo (`base_url_invalid`); a key would go over plain http to a host that is not
   *   loopback (`insecure_transport`); a default header holds a control character
   *   (`header_invalid`); the timeout, or `DFO_TIMEOUT` read in its place, is not a number above
   *   0, the attempt timeout not a finite number above 0, or the retry count, or
   *   `DFO_MAX_RETRIES` read in its place, not an integer from 0 to 10 (`invalid_argument`).
   * @throws {InvalidRequestError} A secret key is given in a browser page or worker without
   *   `dangerouslyAllowBrowser` (`invalid_argument`).
   */
  constructor(options: TransportOptions = {}) {
    this.#options = options;
    const sharing = Transport.#sharing;
    if (sharing === undefined) {
      const fromEnv =
        options.baseUrl === undefined
          ? (options.env ?? readProcessEnv)(BASE_URL_VARIABLE)
          : undefined;
      this.baseUrlSource =
        options.baseUrl !== undefined
          ? "argument"
          : fromEnv !== undefined
            ? BASE_URL_VARIABLE
            : "default";
      this.baseUrl = resolveBaseUrl(
        options.baseUrl ?? fromEnv ?? DEFAULT_BASE_URL,
        this.baseUrlSource,
      );
      const environment = options.env ?? readProcessEnv;
      const legacyBase =
        this.baseUrlSource !== "default" && /\/api(?:\/v1)?\/*$/.test(this.baseUrl.pathname);
      this.v2BaseUrl = resolveV2BaseUrl(options, this.baseUrl, environment, legacyBase);
      const nativeDefault = this.v2BaseUrl !== null && !legacyBase;
      const useComponents = usesV2(options.componentApi, "component", environment, nativeDefault);
      const useGraph = usesV2(options.graphApi, "graph", environment, nativeDefault);
      const surfaceUrl =
        useComponents || useGraph
          ? (this.v2BaseUrl ??
            resolveV2BaseUrl(
              { dataApi: "v2", v2BaseUrl: options.v2BaseUrl },
              this.baseUrl,
              environment,
              legacyBase,
            ))
          : null;
      this.componentBaseUrl = useComponents ? surfaceUrl : null;
      this.graphBaseUrl = useGraph ? surfaceUrl : null;
      this.searchV2 = resolveSearchApi(
        options.searchApi,
        this.v2BaseUrl,
        environment,
        nativeDefault,
      );
      const basePath = trimTrailingSlashes(this.baseUrl.pathname);
      if (basePath === "/v2" || (basePath === "" && this.v2BaseUrl !== null)) {
        this.baseUrl = new URL("/api/v1", this.baseUrl.origin);
      } else if (
        basePath &&
        (this.v2BaseUrl === null || !this.searchV2 || !useComponents || !useGraph)
      ) {
        const v2Setting = options.v2BaseUrl ?? environment(V2_BASE_URL_VARIABLE);
        const configuredV2 = v2Setting === undefined ? null : onOrigin(v2Setting, this.baseUrl);
        if (
          basePath.endsWith("/v2") ||
          (configuredV2 instanceof URL && trimTrailingSlashes(configuredV2.pathname) === basePath)
        ) {
          throw clientError("base_url_invalid", {
            detail: "Legacy operations need a legacy baseUrl when the v2 API has a custom mount.",
          });
        }
      }
    } else {
      this.baseUrlSource = sharing.baseUrlSource;
      this.baseUrl = sharing.baseUrl;
      this.v2BaseUrl = sharing.v2BaseUrl;
      this.searchV2 = sharing.searchV2;
      this.componentBaseUrl = sharing.componentBaseUrl;
      this.graphBaseUrl = sharing.graphBaseUrl;
    }
    setHeaders(new Headers(), Object.entries(options.defaultHeaders ?? {}), "the headers option");
    // A copy `withOptions` builds reads no variable: it passes every limit, undefined for none.
    const env = sharing === undefined ? (options.env ?? readProcessEnv) : () => undefined;
    this.timeout = resolveTimeout(options.timeout, env).value;
    this.attemptTimeout =
      options.attemptTimeout === undefined
        ? DEFAULT_ATTEMPT_TIMEOUT_MS
        : checkedTimeout(options.attemptTimeout, "attemptTimeout", false);
    this.maxRetries = resolveMaxRetries(options.maxRetries, env).value;
    const fetch: Fetch = options.fetch ?? ((input, init) => globalThis.fetch(input, init));
    this.#fetch = fetchObserver?.(fetch) ?? fetch;
    this.#now = options.now ?? (() => performance.now());
    this.#sleep = options.sleep ?? defaultSleep;
    this.#onWarning = options.onWarning ?? emitWarning;
    this.#key = sharing?.key ?? { promise: this.#resolveKey() };
  }

  /** The transport's clock, in milliseconds. */
  now(): number {
    return this.#now();
  }

  /**
   * The clock reading `ms` from now; `Infinity` for no deadline.
   *
   * @throws {InvalidRequestError} `ms` is not a number above 0 (`invalid_argument`).
   */
  deadlineAfter(ms: number): number {
    return this.#now() + checkedTimeout(ms, "timeout", true);
  }

  /**
   * The bound on a whole call, in milliseconds: the call's own `timeout`, else the client's,
   * else `fallback`, the call's own default; `Infinity` for none.
   *
   * @throws {InvalidRequestError} The call's `timeout` is not a number above 0
   *   (`invalid_argument`).
   */
  callTimeout(timeout?: number, fallback = Infinity): number {
    return checkedTimeout(timeout ?? this.timeout ?? fallback, "timeout", true);
  }

  /**
   * The clock reading a whole call must finish by, from `callTimeout(timeout, fallback)`.
   *
   * @throws {InvalidRequestError} The call's `timeout` is not a number above 0
   *   (`invalid_argument`).
   */
  callDeadline(timeout?: number, fallback = Infinity): number {
    return this.#now() + this.callTimeout(timeout, fallback);
  }

  /** Waits `ms` on the transport's sleep, rejecting with the caller's reason on abort. */
  sleep(ms: number, signal?: AbortSignal): Promise<void> {
    return this.#sleep(ms, signal);
  }

  /** Passes a long build whose polling starts to the `onLongBuild` observer. */
  longBuildStarted(build: LongBuild): void {
    this.#options.onLongBuild?.(build);
  }

  /** Passes a warning to the caller's warning handler. */
  warn(warning: DfoWarning): void {
    this.#onWarning(warning);
  }

  /**
   * A copy with other limits that shares this transport's base URL, fetch, headers, warning
   * handler and resolved key. A limit left out keeps this transport's, and `timeout: null` clears
   * its timeout.
   *
   * @throws {InvalidRequestError} The timeout is not a number above 0, the attempt timeout not a
   *   finite number above 0, or the retry count not an integer from 0 to 10
   *   (`invalid_argument`).
   */
  withOptions(
    options: Pick<TransportOptions, "attemptTimeout" | "maxRetries"> & {
      timeout?: number | null | undefined;
    },
  ): Transport {
    Transport.#sharing = {
      baseUrl: this.baseUrl,
      baseUrlSource: this.baseUrlSource,
      v2BaseUrl: this.v2BaseUrl,
      searchV2: this.searchV2,
      componentBaseUrl: this.componentBaseUrl,
      graphBaseUrl: this.graphBaseUrl,
      key: this.#key,
    };
    try {
      return new Transport({
        ...this.#options,
        // null clears the timeout, and undefined keeps this transport's.
        timeout: options.timeout === undefined ? this.timeout : (options.timeout ?? undefined),
        attemptTimeout:
          options.attemptTimeout === undefined ? this.attemptTimeout : options.attemptTimeout,
        maxRetries: options.maxRetries === undefined ? this.maxRetries : options.maxRetries,
      });
    } finally {
      Transport.#sharing = undefined;
    }
  }

  /** The key this transport sends, resolved when the transport was built and again after a
   *  401. */
  apiKey(): Promise<ResolvedKey> {
    return this.#key.promise;
  }

  /**
   * Resolves the key by the key-lookup rule, at once. A fault in the argument or the credentials
   * file raises here. Only a key function that returns a promise settles later, and its failure
   * rejects the first request.
   */
  #resolveKey(): Promise<ResolvedKey> {
    const found = lookUpApiKey({
      apiKey: this.#options.apiKey,
      env: this.#options.env,
      readCredentialsFile: this.#options.readCredentialsFile,
    });
    if (!(found instanceof Promise)) return Promise.resolve(this.#checkedKey(found));
    const pending = found.then((resolved) => this.#checkedKey(resolved));
    // A client never used must not end the process with an unhandled rejection. A request
    // awaits `pending` itself and sees the failure.
    pending.catch(() => undefined);
    return pending;
  }

  /** Refuses a secret key in a browser page or worker and a key over plain http to a host that
   *  is not loopback, and warns once for a key that fails the format check. */
  #checkedKey(resolved: ResolvedKey): ResolvedKey {
    refuseSecretInBrowser(resolved.key?.reveal(), this.#options.dangerouslyAllowBrowser ?? false);
    if (resolved.key === null) return resolved;
    if (this.baseUrl.protocol === "http:" && !isLoopback(this.baseUrl.hostname)) {
      throw clientError("insecure_transport", {
        detail:
          `The API key would travel over plain http to ${this.baseUrl.host}, which is not a ` +
          "loopback host. Use an https base URL, or apiKey: false for anonymous use.",
      });
    }
    const verdict = checkKeyFormat(resolved.key.reveal());
    if (verdict.verdict === "warn") {
      warnOnce(
        `key:${verdict.reason}:${resolved.key.masked}`,
        clientWarning(
          `key_${verdict.reason}`,
          `The API key ${resolved.key.masked} from ${resolved.source} fails the key format ` +
            `check (${verdict.reason}); it is sent anyway.`,
        ),
        this.#onWarning,
      );
    }
    return resolved;
  }

  /**
   * The URL a manifest's artifact `url` names on the API's origin, whatever the base URL's path,
   * under `onOrigin`'s rule: a path starting with one `/`, or an absolute URL whose scheme, host
   * and port are the API's, as `https://api.example:443/x` is for `https://api.example`.
   *
   * @throws {ContractError} The URL holds a control character, is neither root-relative nor on
   *   the API's origin, the storage host's included, or its path holds a `.` or `..` segment,
   *   percent-encoded, backslash-separated or not (`contract_violation`).
   */
  originUrl(url: string): URL {
    const named = onOrigin(url, this.baseUrl);
    if (named instanceof URL) return named;
    throw clientError("contract_violation", { detail: `The file URL ${named.fault}.` });
  }

  /**
   * The absolute URL of a target. A `path` resolves under the base URL's path, whose trailing
   * slashes are dropped, and must stay under it.
   *
   * @throws {InvalidRequestError} A `path` holds a control character or a `.` or `..` segment,
   *   or resolves outside the base URL's path (`invalid_argument`).
   */
  url(target: Target, query?: RequestOptions["query"]): URL {
    const url =
      target.path === undefined
        ? new URL(target.url, this.baseUrl.origin)
        : this.pathUrl(target.path, this.baseUrl);
    if (target.path !== undefined) this.checkLegacy(target.path);
    this.checkLegacyUrl(url);
    for (const [name, value] of Object.entries(query ?? {})) {
      if (value !== undefined) url.searchParams.set(name, String(value));
    }
    return url;
  }

  /** A caller's raw request resolves under the selected data API. */
  rawUrl(path: string): URL {
    return this.pathUrl(path, this.v2BaseUrl ?? this.baseUrl);
  }

  private pathUrl(path: string, root: URL): URL {
    const base = trimTrailingSlashes(root.pathname);
    const fault = controlFault(path);
    if (fault !== null) {
      throw clientError("invalid_argument", { detail: `The path holds ${fault}.` });
    }
    if (path.startsWith("/\\")) {
      throw clientError("invalid_argument", { detail: "The path starts with an authority." });
    }
    if (hasDotSegment(path.split(/[?#]/)[0] ?? "")) {
      throw clientError("invalid_argument", {
        detail: "The path holds a . or .. segment, which would leave the API's base path.",
      });
    }
    const url = new URL(`${base}/${path.replace(/^\//, "")}`, root.origin);
    if (url.origin !== root.origin || !url.pathname.startsWith(`${base}/`)) {
      throw clientError("invalid_argument", {
        detail: `The path ${JSON.stringify(path)} leaves the API's base path ${base || "/"}.`,
      });
    }
    return url;
  }

  private checkLegacy(path: string, fromServer = false): void {
    const surface = path.split(/[/?#]/).filter(Boolean)[0];
    const option =
      surface === "presentation"
        ? "component"
        : surface === "search" || surface === "graph"
          ? surface
          : "data";
    const native = {
      component: this.componentBaseUrl !== null,
      search: this.searchV2,
      graph: this.graphBaseUrl !== null,
      data: this.v2BaseUrl !== null,
    }[option];
    if (native) {
      if (fromServer) {
        throw clientError("contract_violation", {
          detail: "The v2 response names a legacy API route.",
        });
      }
      throw clientError("invalid_argument", {
        detail: `This operation needs the legacy API. Set ${option}Api: "v1" to use it.`,
      });
    }
  }

  /** Whether `path` is under the base path of the `/v2` routes, which can itself be under
   *  `/api`. */
  #servesV2(path: string): boolean {
    return [this.v2BaseUrl, this.componentBaseUrl, this.graphBaseUrl].some((base) => {
      const mount = trimTrailingSlashes(base?.pathname ?? "");
      return mount !== "" && path.startsWith(`${mount}/`);
    });
  }

  private checkLegacyUrl(url: URL): void {
    if (url.origin !== this.baseUrl.origin) return;
    let path: string;
    try {
      path = decodeURIComponent(url.pathname);
    } catch (cause) {
      throw clientError("contract_violation", {
        detail: "The API URL has invalid percent encoding.",
        cause,
      });
    }
    if (this.#servesV2(path)) return;
    const legacy = /^\/api(?:\/v1)?(?=\/|$)/.exec(path);
    if (legacy !== null) this.checkLegacy(path.slice(legacy[0].length), true);
  }

  /** Sends a request and parses its JSON body, raising a `DfoError` for a refusal and
   *  `ContractError` `unexpected_response` for a response with no JSON body. A redirect is never
   *  followed, so no client header reaches another host. The key sent reads as `[redacted]` in
   *  the parsed body, as in a refusal's, so no error built from the body quotes it. With
   *  `noContent`, a 204 returns with a null body. */
  async request(
    options: RequestOptions & { returnRedirect?: boolean; follow?: boolean; noContent?: boolean },
  ): Promise<JsonResponse> {
    const { response, body, key, url: sent } = await this.#send(options);
    if (options.noContent && response.status === 204) {
      const { status, headers } = response;
      return {
        status,
        headers,
        url: sent,
        body: null,
        traceId: traceIdOf(headers, undefined, key),
      };
    }
    if (isRedirect(response)) {
      if (options.returnRedirect) {
        return {
          status: response.status,
          headers: response.headers,
          url: sent,
          body: null,
          traceId: traceIdOf(response.headers, undefined, key),
        };
      }
      throw markLanded(
        clientError("unexpected_response", {
          status: response.status,
          detail: `${sent.pathname} answered with a redirect, which this call does not follow.`,
          traceId: traceIdOf(response.headers, undefined, key),
        }),
      );
    }
    const url = response.url ? new URL(response.url) : sent;
    let parsed: unknown;
    try {
      parsed = redacted(parseBody(body), key);
    } catch (error) {
      throw markLanded(
        clientError("unexpected_response", {
          status: response.status,
          detail: `The response from ${url.pathname} has no JSON body.`,
          traceId: traceIdOf(response.headers, undefined, key),
          cause: error,
        }),
      );
    }
    const { status, headers } = response;
    return { status, headers, url, body: parsed, traceId: traceIdOf(headers, parsed, key) };
  }

  /** Sends a request and reads its body as bytes, raising a `DfoError` for a refusal. A
   *  redirect is returned to the caller, a browser's opaque one included, and so is a 304 with
   *  `notModified`. With `follow`, the runtime follows a redirect, which must end on the
   *  request's origin, as a browser follows one whose `Location` it hides. Such a request carries
   *  the key, `accept`, `content-type` and a `prefer` the call names, and no other header. With `bodyStall`, a 200's body
   *  reads as `locate` reads one. `cache: "reload"` asks the network and skips the browser's
   *  HTTP cache, for bytes that cache may have served stale.
   *
   *  @throws {ContractError} With `follow`, the redirect ended off the request's origin
   *    (`contract_violation`). */
  async requestRaw(
    options: RequestOptions & {
      bodyStall?: number;
      notModified?: boolean;
      cache?: "reload";
      follow?: boolean;
    },
  ): Promise<RawResponse> {
    const { response, body } = await this.#send(options);
    return new RawResponse(response.status, response.headers, body, {
      opaqueRedirect: response.type === "opaqueredirect",
      endedUrl: options.follow === true && response.url ? new URL(response.url) : null,
    });
  }

  /**
   * Asks a files route for a file, retrying as every API request does. The route is on the API's
   * origin. It answers the bytes with a 200, or a 302 to a signed storage URL, which resolves
   * against the response's URL; `fetchSigned` fetches it. A browser hides a redirect's
   * `Location`, so there `locate` returns the route with `follow`, and `fetchSigned` asks it
   * again and lets the browser follow the redirect, as the round's one signed fetch. With
   * `bodyStall`, a 200's body, the file, reads until the deadline while a byte arrives at least
   * every `bodyStall` milliseconds, as a signed fetch reads, and the attempt's timeout bounds only
   * the wait for its headers.
   *
   * @throws {ContractError} The route is off the API's origin, or its redirect names a host
   *   other than the API's or the storage host (`contract_violation`); a redirect has no
   *   `Location` or an empty one (`contract_violation`); the route answered a 2xx other than 200
   *   or a 3xx other than 302, or a `Location` that is not a URL, such as one with a malformed
   *   IPv6 host or port (`unexpected_response`).
   * @throws {DfoError} The route refused the request.
   */
  async locate(options: Target & CallOptions & { bodyStall?: number }): Promise<Located> {
    const target = options.url === undefined ? this.url(options) : this.originUrl(options.url);
    const { response, body, key } = await this.#send({ ...options, method: "GET" });
    if (response.type === "opaqueredirect") return { signed: target, follow: true };
    if (response.status === 200) return { data: body };
    const traceId = traceIdOf(response.headers, problemBody(body), key);
    if (response.status !== 302) {
      throw clientError("unexpected_response", {
        status: response.status,
        detail: `The files route ${target.pathname} answered HTTP ${response.status}, not a 200 or a 302.`,
        traceId,
      });
    }
    const location = response.headers.get("location");
    if (location === null || location === "") {
      throw clientError("contract_violation", {
        status: response.status,
        detail: `The redirect from ${target.pathname} has no Location header.`,
        traceId,
      });
    }
    const signed = this.fileTarget(location, new URL(response.url || target), { key, traceId });
    return { signed, follow: false };
  }

  /**
   * The URL a files route's redirect sends a download to: `location` resolved against `from`,
   * which must be on the API's origin or the storage host. `locate` reads a 302's `Location`
   * through it, and `fetchSigned` checks its own URL through it before any request, so no
   * download reaches another host.
   *
   * @throws {ContractError} The URL is on neither the API's origin nor the storage host
   *   (`contract_violation`).
   * @throws {ContractError} `location` is not a URL, such as one with a malformed IPv6 host or
   *   port (`unexpected_response`).
   */
  fileTarget(
    location: string,
    from: URL,
    { key, traceId = null }: { key?: string | undefined; traceId?: string | null } = {},
  ): URL {
    let target: URL;
    try {
      target = new URL(location, from);
    } catch (error) {
      throw clientError("unexpected_response", {
        detail: `The redirect from ${from.pathname} has a Location that is not a URL.`,
        traceId,
        cause: error,
      });
    }
    if (target.origin !== this.baseUrl.origin && target.origin !== STORAGE_ORIGIN) {
      throw clientError("contract_violation", {
        traceId,
        detail:
          `The redirect from ${from.pathname} is on ${quotedOrigin(target.origin, key)}, which ` +
          `is neither the API's origin nor ${STORAGE_ORIGIN}.`,
      });
    }
    this.checkLegacyUrl(target);
    return target;
  }

  /**
   * Fetches the URL a files route redirected to, once. On the API's origin the request carries
   * the client's headers and key and its warning headers are read, as any API request's are. A
   * signed URL on the storage host gets a bare request, with no client header and no key. A
   * failed fetch is not retried. A signed URL can expire, so the caller asks the files route for
   * a fresh one.
   *
   * With `follow`, the URL is a files route whose redirect a browser hid. The request carries the
   * key alone, which the browser drops on the way to another origin, so none of the client's
   * headers reach the storage host. The browser follows the redirect, and the response's headers
   * issue no warning, since they come from wherever the redirect led. The followed response must
   * end on the API's origin or the storage host.
   *
   * @throws {ContractError} The URL is on neither the API's origin nor the storage host, and no
   *   request is sent; a followed redirect ended on another host (`contract_violation`).
   * @throws {ServerError} The host answered other than 200 (`download_failed`), or a 2xx body
   *   past `maxBytes`, `DEFAULT_MAX_BYTES` by default, or a redirect's past `JSON_BODY_MAX_BYTES`
   *   (`response_too_large`).
   * @throws {DfoError} A refusal's body passed `JSON_BODY_MAX_BYTES`, of the class its status
   *   gives (`refusal_without_code`).
   * @throws {NetworkError} The connection failed.
   * @throws {DfoTimeoutError} The attempt or the call's deadline ran out.
   */
  async fetchSigned(url: URL, options: SignedFetchOptions = {}): Promise<Uint8Array<ArrayBuffer>> {
    options.signal?.throwIfAborted();
    const follow = options.follow ?? false;
    // `#headers` gives no header for a URL off the API's origin.
    const { headers, key } = follow
      ? await this.#keyHeader(url, options)
      : await this.#headers("GET", url, options);
    // The URL is checked before any request, whoever named it.
    this.fileTarget(url.href, url, { key });
    const outcome = await this.#attempt(
      url,
      { ...options, maxBytes: options.maxBytes ?? DEFAULT_MAX_BYTES },
      { method: "GET", headers, redirect: follow ? "follow" : "manual" },
    );
    if (outcome instanceof DfoError) throw outcome;
    const { response, body } = outcome;
    if (body === null) throw this.#refusal(response, null, { method: "GET", url, key });
    const ended = response.url ? new URL(response.url) : url;
    if (follow && ended.origin !== this.baseUrl.origin && ended.origin !== STORAGE_ORIGIN) {
      throw clientError("contract_violation", {
        status: response.status,
        detail:
          `The redirect from ${url.pathname} ended on ${quotedOrigin(ended.origin, key)}, which is ` +
          `neither the ` +
          `API's origin nor ${STORAGE_ORIGIN}.`,
      });
    }
    this.checkLegacyUrl(ended);
    if (!follow && url.origin === this.baseUrl.origin) {
      this.#warnFromHeaders(response.headers, url, key);
    }
    if (response.status !== 200) {
      throw clientError("download_failed", {
        status: response.status,
        detail: `The download from ${ended.host} answered HTTP ${response.status}.`,
      });
    }
    return body;
  }

  /**
   * Sends one request with retries, returning a 2xx response, a redirect, or with `notModified`
   * a 304, with its body, the key it carried and the URL it went to. A redirect is followed
   * only with `follow`, and must then end on the request's origin. A 2xx body is read no further than `maxBytes`, any other no further than
   * `JSON_BODY_MAX_BYTES`.
   *
   * `mayHaveLanded` says of the error thrown whether DFO may have done the request's work: whether
   * any attempt was sent and then got no reply, a reply that could not be read, or a 5xx,
   * whatever the last attempt answered. `fetch` reports a refused connection as it reports a
   * lost one, so a refused connection counts.
   *
   * @throws {InvalidRequestError} The method is not one the API serves, `json` is not JSON or
   *   goes with a GET or HEAD, or the timeout or retry count is out of range
   *   (`invalid_argument`).
   * @throws {ServerError} A decoded body passed its limit (`response_too_large`).
   */
  async #send(
    request: RequestOptions & {
      bodyStall?: number;
      notModified?: boolean;
      cache?: "reload";
      follow?: boolean;
    },
  ): Promise<Received & { key: string | undefined; url: URL }> {
    request.signal?.throwIfAborted();
    const options = { ...request, deadline: request.deadline ?? this.callDeadline() };
    const method = options.method ?? (options.json === undefined ? "GET" : "POST");
    if (!METHODS.has(method)) {
      throw clientError("invalid_argument", {
        detail: `The method is not one the API serves; use one of ${[...METHODS].join(", ")}.`,
      });
    }
    const url = this.url(options, options.query);
    const body = options.json === undefined ? undefined : jsonText(options.json, method);
    const retries =
      options.maxRetries === undefined ? this.maxRetries : checkedRetries(options.maxRetries);
    const { deadline } = options;
    let reauthenticated = false;
    // A key lookup that failed after a 401, the cause of the refusal that raises.
    let failure: unknown;
    let landed = false;

    try {
      for (let attempt = 0; ; attempt += 1) {
        const { headers, key } =
          options.follow === true
            ? await this.#followedHeaders(url, options)
            : await this.#headers(method, url, options);
        const outcome = await this.#attempt(url, options, {
          method,
          headers,
          redirect: options.follow === true ? "follow" : "manual",
          ...(body === undefined ? {} : { body }),
          ...(options.cache === undefined ? {} : { cache: options.cache }),
        });

        let error: DfoError;
        if (outcome instanceof DfoError) {
          error = outcome;
          landed = true;
        } else {
          const { response, body } = outcome;
          const ended = options.follow === true && response.url ? new URL(response.url) : url;
          if (ended.origin !== url.origin) {
            throw clientError("contract_violation", {
              status: response.status,
              detail:
                `The redirect from ${url.pathname} ended on ${quotedOrigin(ended.origin, key)}, ` +
                "which is not the origin it was sent to.",
            });
          }
          this.checkLegacyUrl(ended);
          this.#warnFromHeaders(response.headers, url, key);
          // Only a refusal's body is null, so a 2xx or redirect always has one.
          if (
            body !== null &&
            ((response.status >= 200 && response.status < 300) ||
              isRedirect(response) ||
              (options.notModified === true && response.status === 304))
          ) {
            return { response, body, key, url };
          }
          if (response.status === 401 && !reauthenticated) {
            // The key is resolved again after a 401, and a different key gets one more try.
            reauthenticated = true;
            const rekeyed = await this.#rekey(url, options);
            if (rekeyed.key !== undefined && rekeyed.key !== key) {
              attempt -= 1;
              continue;
            }
            failure = rekeyed.failure;
          }
          error = this.#refusal(response, body, { method, url, key }, failure);
          if (response.status >= 500) landed = true;
        }

        const wait = attempt < retries ? this.refusalWait(error, attempt, deadline) : undefined;
        if (wait === undefined) throw error;
        await this.#sleep(wait, options.signal);
      }
    } catch (error) {
      throw landed ? markLanded(error) : error;
    }
  }

  /**
   * Resolves the key again after a 401: the key, undefined for anonymous use, or the lookup's
   * failure. Later requests share the new resolution while it runs. A key source that fails, or
   * outlives the attempt's timeout, leaves the server's refusal to raise with the failure as its
   * cause, and one that fails puts the earlier key back. A caller's abort or the call's deadline
   * still ends the call.
   */
  async #rekey(
    url: URL,
    options: CallOptions,
  ): Promise<{ key: string | undefined; failure?: unknown }> {
    const previous = this.#key.promise;
    try {
      const fresh = this.#resolveKey();
      this.#key.promise = fresh;
      fresh.catch(() => {
        if (this.#key.promise === fresh) this.#key.promise = previous;
      });
      const resolved = await this.#waitForProvider(
        () => fresh,
        url,
        options,
        "The apiKey function",
      );
      return { key: resolved.key?.reveal() };
    } catch (error) {
      if (options.signal?.aborted) throw error;
      if (error instanceof DfoError && passedDeadline(error)) throw error;
      return { key: undefined, failure: error };
    }
  }

  /** The wait before retrying failed attempt `attempt` (from 0) after `error`, or undefined when
   *  the error raises now: it is not retryable, the deadline passed, its `Retry-After` is past
   *  `RETRY_AFTER_MAX_S`, or the wait would end at or past `deadline`. The wait is the
   *  refusal's `Retry-After`, else a backoff of 0.5 s that doubles with each attempt to at most
   *  8 s. */
  refusalWait(error: DfoError, attempt: number, deadline: number): number | undefined {
    if (!error.retryable || passedDeadline(error)) return undefined;
    const asked = error.retryAfterMs;
    if (asked !== null && asked > RETRY_AFTER_MAX_S * 1000) return undefined;
    const wait = asked ?? Math.min(BACKOFF_START_MS * 2 ** attempt, BACKOFF_CAP_MS);
    return this.#now() + wait < deadline ? wait : undefined;
  }

  async #headers(
    method: string,
    url: URL,
    options: CallOptions & Pick<RequestOptions, "json" | "headers">,
  ): Promise<{ headers: Headers; key: string | undefined }> {
    const headers = new Headers();
    if (url.origin !== this.baseUrl.origin) return { headers, key: undefined };
    // An invalid timeout, then a passed deadline, raise before any header is checked.
    this.#limit(url, options);
    // The caller's headers replace the client's User-Agent, as in the Python client.
    if (!inBrowser()) headers.set("user-agent", `dfo-ts/${VERSION}`);
    setHeaders(headers, Object.entries(this.#options.defaultHeaders ?? {}), "the headers option");
    const { headerProvider } = this.#options;
    if (headerProvider !== undefined) {
      // Plain JavaScript can return nothing, which adds no header.
      const provided = await this.#waitForProvider<HeadersInit | undefined>(
        () =>
          Promise.resolve()
            .then(() => headerProvider({ method, url }))
            .catch((error: unknown) => {
              throw clientError("header_invalid", {
                detail:
                  "The headerProvider raised an error " +
                  `(${error instanceof Error ? error.message : String(error)}).`,
                cause: error,
              });
            }),
        url,
        options,
        "The headerProvider",
      );
      if (provided !== undefined) setHeaders(headers, headerPairs(provided), "the headerProvider");
    }
    headers.set("accept", "application/json");
    if (options.json !== undefined) headers.set("content-type", "application/json");
    setHeaders(headers, Object.entries(options.headers ?? {}), "the call's headers");
    headers.set(CLIENT_HEADER, ownIdentity());
    return this.#keyHeader(url, options, headers);
  }

  /**
   * The headers of a request whose redirect the runtime follows to a destination the client
   * cannot see before it is sent: the key and the headers the client sets itself, `accept`,
   * `content-type` for a JSON body, and a `prefer` the call names. The `headers` option, the
   * `headerProvider` and the client's identity header are left out, so nothing the caller
   * supplied reaches the redirect's target. The browser drops the key across origins.
   */
  async #followedHeaders(
    url: URL,
    options: CallOptions & Pick<RequestOptions, "json" | "headers">,
  ): Promise<{ headers: Headers; key: string | undefined }> {
    const headers = new Headers();
    if (url.origin !== this.baseUrl.origin) return { headers, key: undefined };
    this.#limit(url, options);
    headers.set("accept", "application/json");
    if (options.json !== undefined) headers.set("content-type", "application/json");
    const prefer = new Headers(options.headers ?? {}).get("prefer");
    if (prefer !== null) headers.set("prefer", prefer);
    return this.#keyHeader(url, options, headers);
  }

  /**
   * Sets the key, if any, as the `authorization` header of `headers`: by default a fresh set
   * holding it alone, for a request whose redirect the browser follows.
   *
   * @throws {InvalidRequestError} The `authorization` header carries a secret key, from the key
   *   or a header of the caller's, in a browser page or worker without `dangerouslyAllowBrowser`
   *   (`invalid_argument`).
   */
  async #keyHeader(
    url: URL,
    options: CallOptions,
    headers = new Headers(),
  ): Promise<{ headers: Headers; key: string | undefined }> {
    const key = (
      await this.#waitForProvider(() => this.#key.promise, url, options, "The apiKey function")
    ).key?.reveal();
    if (key !== undefined) headers.set("authorization", `Bearer ${key}`);
    // The Authorization header the request carries, whichever source set it.
    refuseSecretInBrowser(
      headers.get("authorization") ?? undefined,
      this.#options.dangerouslyAllowBrowser ?? false,
    );
    return { headers, key };
  }

  /**
   * Waits for a header or key provider no longer than one attempt may run: the call's timeout,
   * or the time left before its deadline when that is shorter. A caller's abort ends the wait
   * too. The provider itself is never cancelled: a shared key resolution may serve a later
   * request after this caller has stopped waiting.
   *
   * @throws {DfoTimeoutError} The provider outlived the attempt's timeout or the call's deadline
   *   (`deadline_exceeded`).
   */
  async #waitForProvider<T>(
    provider: () => T | Promise<T>,
    url: URL,
    options: CallOptions,
    name: string,
  ): Promise<T> {
    const { signal } = options;
    signal?.throwIfAborted();
    const limit = this.#limit(url, options);
    if (limit.ms === Infinity && signal === undefined) return provider();
    const end = this.#now() + limit.ms;
    const expired = (): DfoTimeoutError =>
      limit.byDeadline
        ? this.#deadlinePassed(url)
        : clientError("deadline_exceeded", {
            detail:
              `${name} gave nothing within ${seconds(limit.ms)}, ` +
              (limit.byOption ? "the client's attemptTimeout." : "the attempt's limit."),
          });

    let stop: (error: unknown) => void = () => undefined;
    const stopped = new Promise<never>((_resolve, reject) => {
      stop = reject;
    });
    const onAbort = (): void => {
      stop(signal?.reason);
    };
    let timer: ReturnType<typeof setTimeout> | undefined;
    const arm = (): void => {
      const remaining = end - this.#now();
      if (remaining <= 0) {
        stop(expired());
        return;
      }
      // A timer holds at most MAX_TIMER_MS, so a longer wait arms another when it fires.
      const wait = timerMs(remaining);
      timer = setTimeout(() => {
        if (wait === Math.ceil(remaining)) stop(expired());
        else arm();
      }, wait);
    };

    signal?.addEventListener("abort", onAbort, { once: true });
    if (end !== Infinity) arm();
    try {
      return await Promise.race([Promise.resolve().then(provider), stopped]);
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
    }
  }

  /** How long the next attempt may run: its own timeout, or the time left before the deadline
   *  when that is shorter. */
  #limit(url: URL, { attemptTimeout, deadline }: CallOptions): Limit {
    const byOption = attemptTimeout === undefined;
    const own = byOption
      ? this.attemptTimeout
      : checkedTimeout(attemptTimeout, "attemptTimeout", true);
    const remaining = (deadline ?? Infinity) - this.#now();
    if (remaining <= 0) throw this.#deadlinePassed(url);
    return remaining <= own
      ? { ms: remaining, byDeadline: true, byOption: false }
      : { ms: own, byDeadline: false, byOption };
  }

  /**
   * One fetch and the read of its whole body, under the attempt's limit. An infinite limit arms
   * no timer. A caller's abort rejects with the caller's reason. A failure the next attempt may
   * clear returns as a retryable error: a network failure, or the attempt's own timeout. The
   * deadline passing returns a `DfoTimeoutError` that `passedDeadline` marks, which no retry
   * follows. A 2xx body past `maxBytes`, or a redirect's past `JSON_BODY_MAX_BYTES`, returns
   * `response_too_large`, which no retry follows either. A refusal whose body passes
   * `JSON_BODY_MAX_BYTES` returns with a null body, so a 401 still resolves the key again.
   * With `stall`, a fetch that goes that long with no byte returns a retryable `network_error`.
   * With `bodyStall`, the attempt's limit bounds the wait for a 200's headers, and its body then
   * reads until the deadline, if any, failing the same way once `bodyStall` passes with no byte:
   * a files route that serves the file is read as a signed download is. A call that sets its own
   * `attemptTimeout` keeps that bound on the whole attempt, body included.
   *
   * @throws {InvalidRequestError} The `fetch` option returned something that is not a Response
   *   (`invalid_argument`).
   */
  async #attempt(
    url: URL,
    options: CallOptions & { stall?: number; bodyStall?: number },
    init: RequestInit,
  ): Promise<Attempted | DfoError> {
    let limit = this.#limit(url, options);
    // A 200 under `bodyStall` arms the timer again for the deadline, so it needs one.
    const timer =
      Number.isFinite(limit.ms) || options.bodyStall !== undefined ? new Countdown() : undefined;
    timer?.arm(limit.ms);
    const stallMs = options.stall ?? options.bodyStall;
    const stall =
      stallMs === undefined ? undefined : new StallTimer(stallMs, options.stall !== undefined);
    const signals = [options.signal, timer?.signal, stall?.signal].filter(
      (signal) => signal !== undefined,
    );
    const signal = signals.length > 1 ? AbortSignal.any(signals) : signals[0];
    try {
      const response: unknown = await this.#fetch(url, { ...init, ...(signal ? { signal } : {}) });
      if (!isResponse(response)) {
        throw clientError("invalid_argument", {
          detail: "The fetch option returned something that is not a Response.",
        });
      }
      const { status } = response;
      const ok = status >= 200 && status < 300;
      const maxBytes = ok ? (options.maxBytes ?? JSON_BODY_MAX_BYTES) : JSON_BODY_MAX_BYTES;
      if (options.bodyStall !== undefined && options.stall === undefined) {
        if (status === 200) {
          // The file's body reads until the deadline while bytes keep arriving. A wait that sets
          // its own `attemptTimeout` keeps the limit armed at the start, which bounds the whole
          // attempt, as it bounds a signed fetch.
          if (options.attemptTimeout === undefined) {
            const remaining = (options.deadline ?? Infinity) - this.#now();
            if (remaining <= 0) {
              await response.body?.cancel().catch(() => undefined);
              return this.#deadlinePassed(url);
            }
            limit = { ms: remaining, byDeadline: true, byOption: false };
            timer?.arm(remaining);
          }
        } else {
          stall?.stop();
        }
      }
      const touch = options.stall !== undefined || status === 200 ? stall?.touch : undefined;
      touch?.();
      const body = await readWithin(response, maxBytes, touch);
      // A refusal too large to read is still a refusal, which `#refusal` raises by its status.
      if (body !== null || status >= 400) return { response, body };
      return clientError("response_too_large", {
        status,
        detail: tooLarge(url, maxBytes),
      });
    } catch (error) {
      if (error instanceof InvalidRequestError) throw error;
      if (options.signal?.aborted) throw options.signal.reason;
      if (timer?.signal.aborted) {
        if (limit.byDeadline) return this.#deadlinePassed(url, error);
        return clientError("deadline_exceeded", {
          detail:
            `One attempt at ${url.pathname} waited ${seconds(limit.ms)} with no whole response` +
            (limit.byOption ? ", the client's attemptTimeout." : "."),
          cause: error,
        });
      }
      if (stallMs !== undefined && stall?.signal.aborted) {
        return clientError("network_error", {
          detail: `The download from ${url.host} sent no byte for ${seconds(stallMs)}.`,
          cause: error,
        });
      }
      return clientError("network_error", {
        detail:
          `The request to ${url.host} failed before its whole response arrived ` +
          `(${failureReason(error)}).`,
        cause: error,
      });
    } finally {
      timer?.stop();
      stall?.stop();
    }
  }

  #deadlinePassed(url: URL, cause?: unknown): DfoTimeoutError {
    const error = clientError("deadline_exceeded", {
      detail: `The call to ${url.pathname} ran past its timeout.`,
      cause,
    });
    DEADLINE_PASSED.add(error);
    return error;
  }

  /**
   * The error a refusal stands for, read from its problem document when it carries one, as
   * `problemError` builds it. The body is read whatever its media type, and the key sent reads
   * as `[redacted]` in it. A 404 with no refusal code matched no route and names the request in
   * the message, since the base URL is the likely fault, and so does a 404 from a server with no
   * `/v2` routes, with `dataApi: "v1"` as the setting that reads it. A body that passed
   * `JSON_BODY_MAX_BYTES`, read as null, raises `refusal_without_code`, of the class and
   * retryable flag its status gives.
   */
  #refusal(
    response: Response,
    received: Uint8Array | null,
    sent: { method: string; url: URL; key: string | undefined },
    cause?: unknown,
  ): DfoError {
    const { status } = response;
    if (received === null) {
      return clientError("refusal_without_code", {
        status,
        detail: `HTTP ${status} with no refusal code: ${tooLarge(sent.url, JSON_BODY_MAX_BYTES)}`,
        traceId: traceIdOf(response.headers, undefined, sent.key),
        retryAfterMs: retryAfterMs(response.headers) ?? null,
        cause,
      });
    }
    const body = redacted(problemBody(received), sent.key);
    return this.problemError(isRecord(body) ? body : null, {
      status,
      traceId: traceIdOf(response.headers, undefined, sent.key),
      untold: `HTTP ${status}`,
      retryAfterMs: retryAfterMs(response.headers) ?? null,
      unmatched: (code) => {
        if (status !== 404) return undefined;
        const route = `${sent.method} ${sent.url.href} matched no route`;
        // Every /v2 problem has an action, so a 404 without one is from a server with no /v2.
        const noV2 = !isRecord(body) || !("action" in body);
        if (noV2 && this.v2BaseUrl !== null && this.#servesV2(sent.url.pathname)) {
          return (
            `${route}, so the server may not serve /v2; set dataApi: "v1" to use /api/v1, ` +
            "or check baseUrl"
          );
        }
        return code === "refusal_without_code" ? `${route}; check baseUrl` : undefined;
      },
      cause,
    });
  }

  /**
   * The error a problem document stands for: a refused response's body, or a failed
   * operation's `error`. The document reaches here as the transport read it, the key sent
   * already `[redacted]` in every string. A `code` that is not a refusal code is no code. A
   * document with a code raises it, its message the `detail`, else `untold`. One with no code
   * raises `fallbackCode` when given, else `refusal_without_code`, its text the `detail`, else
   * the `title`, else the legacy `error`, else the code that is not one. The message quotes at
   * most `MESSAGE_TEXT_MAX` characters of server text and names the `pointer`. The trace id is
   * the document's `trace_id` when it is an HTTP token, else `traceId`; whether to retry is the
   * document's `retryable`, else the status's rule, and never for a code whose action is
   * `wait_for_reset`, which `DfoError` decides. The detail stays the server's.
   */
  problemError(
    problem: Readonly<Record<string, unknown>> | null,
    refused: {
      /** The status the refusal answered, or a failed operation's error gives. */
      status: number;
      /** The response's trace id header, for a document with none. */
      traceId: string | null;
      /** What the message says when the document gives no text. */
      untold: string;
      /** The code of a document that carries none; else `refusal_without_code`. */
      fallbackCode?: "operation_failed";
      retryAfterMs?: number | null;
      /** What a 404 that matched no route adds to the message, given the error's code. */
      unmatched?: (code: string) => string | undefined;
      cause?: unknown;
    },
  ): DfoError {
    const { status, fallbackCode, cause } = refused;
    const traceId = traceIdFrom(problem?.["trace_id"]) ?? refused.traceId;
    const retryAfter = refused.retryAfterMs ?? null;
    const docsUrl = this.#docsUrl(problem?.["type"]);
    const given = problem?.["code"];
    const code = typeof given === "string" && REFUSAL_CODE.test(given) ? given : null;
    const raised = code ?? fallbackCode;
    const retryable = isRetryable(status, problem);
    // A codeless document's text falls back to its code that is no refusal code.
    const text =
      problemText(problem) ??
      (code === null && typeof given === "string" ? given || undefined : undefined);
    const unmatched = refused.unmatched?.(raised ?? "refusal_without_code");
    if (raised !== undefined) {
      const ErrorClass = errorClassFor(raised, status);
      return new ErrorClass({
        code: serverCode(raised),
        status,
        detail: text ?? code ?? refused.untold,
        message: refusalMessage(text ?? refused.untold, faultField(problem), { unmatched }),
        traceId,
        retryable,
        retryAfterMs: retryAfter,
        problem,
        docsUrl,
        cause,
      });
    }
    // A document with no code keeps what it says: whether to retry, its trace id, and its text.
    const lead = `HTTP ${status} with no refusal code`;
    return clientError("refusal_without_code", {
      status,
      detail: text === undefined ? `${lead}.` : `${lead}: ${text}`,
      message:
        text === undefined
          ? refusalMessage(`${lead}.`, undefined, { unmatched })
          : refusalMessage(text, undefined, { lead, unmatched }),
      traceId,
      retryable,
      retryAfterMs: retryAfter,
      problem,
      docsUrl,
      cause,
    });
  }

  /** The page a problem document's `type` names on the API's origin, under the rule a file URL
   *  follows; else null. */
  #docsUrl(type: unknown): string | null {
    if (typeof type !== "string") return null;
    const named = onOrigin(type, this.baseUrl);
    return named instanceof URL ? named.href : null;
  }

  /** Warns once per process for each distinct pair of `Deprecation` and `Sunset` values, on
   *  either header alone, and once per `x-dfo-warning` message, with the key sent, if any, read
   *  as `[redacted]`. */
  #warnFromHeaders(headers: Headers, url: URL, key: string | undefined): void {
    const deprecation = headers.get("deprecation");
    const sunset = headers.get("sunset");
    if (deprecation !== null || sunset !== null) {
      const marks = redactedText(
        [
          ...(deprecation === null ? [] : [`Deprecation: ${deprecation}`]),
          ...(sunset === null ? [] : [`Sunset: ${sunset}`]),
        ].join(", "),
        key,
      );
      warnOnce(
        `deprecation:${JSON.stringify([deprecation, sunset])}`,
        clientWarning(
          "route_deprecated",
          `The DFO API marked ${url.pathname} for removal (${marks}). Upgrade ` +
            "@developmentfinance/client.",
        ),
        this.#onWarning,
      );
    }
    const warning = headers.get("x-dfo-warning");
    if (warning !== null) {
      warnOnce(
        `x-dfo-warning:${warning}`,
        clientWarning("server_warning", redactedText(warning, key)),
        this.#onWarning,
      );
    }
  }
}
