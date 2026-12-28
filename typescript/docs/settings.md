# Settings

`new Client(options)` takes every setting the client has. The client reads environment variables when built on platforms with a process environment, such as Node, Deno with `--allow-env`, or Bun. An option given to the constructor always wins over a variable and leaves it unread, and an empty variable reads as unset.

| Option                    | Environment variable                     | Default                                                   |
| ------------------------- | ---------------------------------------- | --------------------------------------------------------- |
| `apiKey`                  | `DFO_API_KEY`, then the credentials file | No key: anonymous use                                     |
| `baseUrl`                 | `DFO_BASE_URL`                           | `https://developmentfinance.org/v2`                       |
| `timeout`                 | `DFO_TIMEOUT`, in seconds                | Each call's own: `search` 60 s, `fetch` and the rest none |
| `attemptTimeout`          | none                                     | 30 s                                                      |
| `maxRetries`              | `DFO_MAX_RETRIES`                        | 2                                                         |
| `headers`                 | none                                     | None beyond the client's `User-Agent` and `X-DFO-Client`  |
| `headerProvider`          | none                                     | None                                                      |
| `fetch`                   | none                                     | The platform's `fetch`                                    |
| `onWarning`               | none                                     | `process.emitWarning`, else `console.warn`                |
| `dangerouslyAllowBrowser` | none                                     | `false`                                                   |

## Key

The client takes the first key it finds:

1. The `apiKey` option: a string, an `ApiKey`, or a function that returns one, which the client calls again after a 401. `apiKey: false` sends no key and reads nothing else.
1. `DFO_API_KEY`.
1. The credentials file that the Python client's `dfo auth login` writes, read on Node only. `DFO_CREDENTIALS_FILE` names the file. When that is unset, it is `$XDG_CONFIG_HOME/dfo/credentials.toml` or `~/.config/dfo/credentials.toml`, and on Windows `%APPDATA%\dfo\credentials.toml`. `DFO_PROFILE` picks a profile in it, `default` when unset. A profile that `DFO_PROFILE` names and the file lacks raises `AuthenticationError` (`profile_not_found`).
1. No key, for anonymous use.

In a browser page or worker the client refuses a secret `dfo_k_` key unless `dangerouslyAllowBrowser` is true, because every visitor can read it. A key travels only over https, or plain http to a loopback host.

## Base URL

`baseUrl` wins over `DFO_BASE_URL`, which wins over the public API at `https://developmentfinance.org/v2`. In a page, a relative `baseUrl` such as `/v2` resolves against the page. `String(client)` shows the selected base URL and says `(from DFO_BASE_URL)` when that variable set it. While the legacy API is available, `dataApi: "v1"` or `DFO_DATA_API=v1` selects it. With v1 selected, a standard `/v2` base switches to `/api/v1` on the same origin. A root-mounted legacy proxy keeps its configured root.

`searchApi`, `graphApi`, and `componentApi` can override the version for their surfaces through `DFO_SEARCH_API`, `DFO_GRAPH_API`, and `DFO_COMPONENT_API`. By default they follow the dataset API, with an explicit legacy base retaining the legacy surface defaults. V2 Search requires v2 datasets. Use `v2BaseUrl` or `DFO_V2_BASE_URL` for a custom v2 mount on the same origin.

## Upgrade from 0.11

From 0.12 the client uses `/v2` unless you choose another version. To keep an existing script on `/api/v1` while DFO serves it, select v1 in one place, or set `DFO_DATA_API=v1`:

```ts
import { Client } from "@developmentfinance/client";

const client = new Client({ dataApi: "v1" });
```

To move a script to `/v2`, change these:

| The script uses                                                                                                                  | Change                                                                                                                                                                    |
| -------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `time_period` as a number                                                                                                        | Compare text, as in `row.time_period === "2022"`.                                                                                                                         |
| `financingProvider_kind` or `financingRecipient_kind`                                                                            | Read `financingProvider_party_kind` or `financingRecipient_party_kind`: `party` for one provider or recipient, `total` for a group, `residual` for an unallocated amount. |
| `currency`, `price_basis` or `base_year` columns                                                                                 | Read `unit_label`.                                                                                                                                                        |
| A column split out of the variable, such as `dac2aAidType_label`                                                                 | Read `stat_var_label`.                                                                                                                                                    |
| `stat_var` with its `dcid:` prefix                                                                                               | Drop the prefix.                                                                                                                                                          |
| `layout: "long"` or `onProgress` on a fetch                                                                                      | Drop the option. A `/v2` table has one layout, with names in `_label` columns, and the client reports no progress for its builds.                                                         |
| `specRoles(spec)` as the keys of `entities`                                                                                      | Name the roles `provider`, `recipient` or `place`. `origin` and `destination` work too.                                                                                   |
| `client.analysis` or a recipe, or fetches a ref saved from `/api/v1`                                                             | Keep `dataApi: "v1"`.                                                                                                                                                     |
| `lookup.resolve` or `lookup.node`                                                                                                | Pass `graphApi: "v1"`.                                                                                                                                                    |
| `lookup.catalogue`                                                                                                               | Pass `searchApi: "v1"`.                                                                                                                                                   |
| `client.pin`, `cmp_` cards or write tokens                                                                                       | Sign in with an account key to pin, or pass `componentApi: "v1"`.                                                                                                         |

The `_label` columns of the parties, the unit, the measurement method and the source keep their names. A version kept from `/api/v1` can lack them until DFO writes its named file, and its table then holds codes alone.

## Time limits and retries

`timeout` bounds a whole call, in milliseconds: every attempt, the waits between retries, the wait for a build, and the download. A call's own `timeout` option replaces the client's for that call. `Infinity` removes the bound. Left out of the constructor, the client's `timeout` comes from `DFO_TIMEOUT`, given in seconds, such as `300` or `2.5`, while the option is in milliseconds. `timeout: null` sets no client bound and leaves `DFO_TIMEOUT` unread. With neither the call nor the client setting a bound, each call keeps its own default: `search` and `answer.choose` stop after 60 seconds, `fetch` and the `client.analysis` methods wait as long as the build takes, and every other call is bounded only by its attempts and retries. A call past its bound raises `DfoTimeoutError` with the code `deadline_exceeded`. A `fetch` stopped that way leaves its build running on the server, and the same fetch made again joins it.

`attemptTimeout` bounds one request attempt, 30 seconds by default. An attempt that runs past it fails, and the client retries it up to `maxRetries` times, from 0 to 10, else `DFO_MAX_RETRIES`, else 2. A refusal the server marks retryable is retried the same way, after its `Retry-After` or a backoff from 0.5 to 8 seconds. A spent daily allowance (`allowance_exhausted`) throws at once. Three waits keep their own bounds: a build's POST reads for up to 150 seconds, a Search request reads until the call's `timeout`, and a download fails after 30 seconds with no byte.

`client.withOptions({ timeout, attemptTimeout, maxRetries })` returns a copy with other limits that shares the client's key, headers and `fetch`. A limit left out keeps the client's, the copy reads no variable, and `timeout: null` clears the client's `timeout`, so each call keeps its own default.

`DFO_TIMEOUT` is ASCII digits with an optional fraction naming seconds above 0, and `DFO_MAX_RETRIES` ASCII digits naming a count from 0 to 10. A sign, an exponent, a leading or trailing point, an underscore, a space or `Infinity` is refused. An invalid value in a variable the client reads throws `InvalidRequestError` (`invalid_argument`) when the client is built, and the message names the variable.

```ts
import { Client } from "@developmentfinance/client";

// Every call gets five minutes, a slow build included, and each attempt 45 seconds.
const client = new Client({ apiKey: false, timeout: 300_000, attemptTimeout: 45_000 });
// A copy that fails fast, for a page that cannot wait.
const quick = client.withOptions({ timeout: 10_000, maxRetries: 0 });
console.log(String(client), String(quick));
```

## Headers

`headers` go with every request to the API. A signed storage URL receives none of them. A `User-Agent` in `headers` replaces the client's own. `headerProvider` is called before each request for more headers, such as an identity token, and its headers replace those of `headers`. While the client has a key, the key's `Authorization` replaces any from either. The client names itself in `X-DFO-Client`, and a header of that name from either raises `InvalidRequestError` (`header_invalid`).

## Settings of the Python client

The Python client also reads `DFO_CACHE_DIR`, `DFO_OFFLINE` and `DFO_PROGRESS`, for its file cache, offline reads and progress bars. This client has no file cache or progress bar and ignores them. A fetch reports progress to its `onProgress` option.
