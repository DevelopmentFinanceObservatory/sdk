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

`baseUrl` wins over `DFO_BASE_URL`, which wins over the public API at `https://developmentfinance.org/v2`. It is the URL `/v2` paths resolve under. A URL with no path gets `/v2`, so `http://localhost:8000` reads `http://localhost:8000/v2`. Any other path is used as given for the client's own requests. The links the API returns, such as those to files and jobs, are paths under `/v2` on the origin of `baseUrl`, so a proxy has to serve the API at `/v2` of its host. In a page, a relative `baseUrl` such as `/v2` resolves against the page. `String(client)` shows the selected base URL and says `(from DFO_BASE_URL)` when that variable set it.

DFO does not serve `/api` or `/api/v1`. A base URL whose path ends in either throws `InvalidRequestError` with `base_url_invalid`, and the message names the `/v2` URL of the same host.

## Upgrade from 0.11

From 0.12 the client calls `/v2`, and has no form of the `/api/v1` calls that 0.11 made. Each row names what a script written for 0.11 uses, and what to change:

| The script uses                                                                                             | Change                                                                                                                                                                    |
| ----------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A base URL that ends in `/api` or `/api/v1`                                                                 | Use the `/v2` URL of the same host, or leave `baseUrl` and `DFO_BASE_URL` unset.                                                                                          |
| A path in `client.request` | Use the path `/v2` has for it, such as `/datasets/{id}`. Paths resolve under the base URL. |
| `time_period` as a number                                                                                   | Compare text, as in `row.time_period === "2022"`.                                                                                                                         |
| `financingProvider_kind` or `financingRecipient_kind`                                                       | Read `financingProvider_party_kind` or `financingRecipient_party_kind`: `party` for one provider or recipient, `total` for a group, `residual` for an unallocated amount. |
| `currency`, `price_basis` or `base_year` columns                                                            | Read `unit_label`.                                                                                                                                                        |
| A column split out of the variable, such as `dac2aAidType_label`                                            | Read `stat_var_label`.                                                                                                                                                    |
| `stat_var` with its `dcid:` prefix                                                                          | Drop the prefix.                                                                                                                                                          |
| `answer.specs`                                                                                              | Use `answer.datasets`, which holds a dataset id per reading. `client.fetch` and `client.edit` take the ids.                                                               |
| `specRoles(spec)` as the keys of `entities`                                                                 | Name the roles `provider`, `recipient` or `place`. `origin` and `destination` work too.                                                                                   |
| `unitConversion(spec)`                                                                                      | Read the alternatives of a part whose `axis` is `unit`, as [Show a reading in another currency](web-apps.md#show-a-reading-in-another-currency) shows.                    |
| `layout: "long"`                                                                                            | Drop the option. A table has one layout, with names in `_label` columns.                                                                                                  |
| The `ProgressEvent` that `onProgress` receives | Read `dataset`, `rowsWritten` and `rowsEstimated` of the `BuildProgress` it receives. |
| `data.freshness` | Read `data.stale` after a fetch with `latest: "stored"`. |
| `client.analysis.rank(...)` and the other operations as calls that return a Dataset, with `strict`, `timeout` or `signal` | Import `analysis` from the package and pass the call to fetch, as in `client.fetch(analysis.rank(...))`, with those options on `client.fetch`. [Compute a figure](compute.md) lists the operations. |
| `recipe(start)` | Start from the dataset, as in `analysis.filter(dataset, …).rank(…)`. `recipe.derive()` gives the request the client sends. |
| `by` on `rank` or `growth` | Sum first, as in `analysis.aggregate(data, { by: "provider" }).rank()`. Both read the lines their input has. |
| `how`, `change`, `window`, `per`, `on` or `allowSparseBreakdowns` on an operation | Use `operation` for `how` and `change`, `period` for `window`, `partitionBy` for `per`, `by` for `on`, and `allowSparse`. |
| `aggregate` without `by` | Pass `by: "period"` for one total a year. `by: []` with `period: "all"` gives one figure for all the years together. |
| `rank` with `limit: null` or no `limit` | Pass `limit: "all"` to keep every line. The default is 10. |
| `shareOf(data, total, …)`, `by` and `on` together on it, or `join` without `on` | Pass `total` as an option. `shareOf` takes one `by`, and `match: "keyed"` or `match: "pooled"`. `join` needs `by`. |
| `data.leftOut` or `data.statVarsSummed` | Read `data.warnings`, whose `params` name the members left out. `data.leftOut` holds series only for a file an earlier release saved. [Read what a step left out](compute.md#read-what-a-step-left-out) shows how. |
| `client.pin` refusing a computed Dataset | Pin it as any other Dataset. |
| `lookup.resolve` with one name as text, or with `kinds`, `codeSystem` or `expandMembers` | Pass an array of names alone. `client.lookup.members` lists the members of a group or the codes of a code list. |
| `match.text`, `match.entity`, `match.candidates` or the status `resolved` | Use `match.name`, `match.node`, `match.choices` and the status `found`. |
| The status `not_found`                         | Compare `match.status` with `not_held`.                              |
| `node.dcid`, `node.name` or `node.types` | Use `node.id` and `node.label`. `node.raw` holds the rest. |
| `asOf` on `lookup.node` | Pass it to `client.lookup.members(id, { asOf })`. |
| `lookup.catalogue`                                                                                          | Use `client.lookup.statVars()`, which lists every indicator.                                                                                                              |
| An answer whose `kind` is `catalogue`                                                                       | Check for `declined` with the reason `catalogue_question`.                                                                                                                |
| `answer.diagnostics`                                                                                        | Drop the read. `answer.raw` holds the response as Search sent it.                                                                                                         |
| The `request` of a row in `answer.facts[i].sources` | Name the row in `answer.follow`. |
| A ref saved from `/api/v1` | Nothing where DFO kept the version, which it did for those pinned or cited: `client.fetch(ref)` reads it. Any other throws `NotFoundError`, and a computed one `VersionUnavailableError`. `latest: true` reads the newest. Save the ref of what you fetch, which names the ids of `/v2`. |
| `ref.members[0].spec`, `contentVersion`, `digest`, `parts` or `rendering` | Read `dataset` and `version` on a member of a ref. A member of a Dataset, `data.members[0]`, keeps the old names. |
| A file `data.save` wrote, or a provenance record                                                            | Nothing. `load`, `Dataset.fromBytes` and `Provenance.fromJSON` read every earlier format.                                                                                 |
| Answer JSON saved from `/api/v1`                                                                            | Ask the question again. `Answer.fromJSON` throws `FormatError` for formats 1 to 3.                                                                                        |
| Stored versions saved from `/api/v1`                                                                        | Run `client.storedVersions` again. `StoredVersions.fromJSON` throws `FormatError` for format 1.                                                                           |
| `client.storedVersions` of a recipe | Fetch the recipe once, and pass the Dataset or its ref. |
| `client.pin` without a key, or `VersionNotPinnedError` from `client.fileUrl`                                | Sign in with an account key to pin. `fileUrl` links any version, and the link works for as long as DFO holds it.                                                          |
| `cmp_` cards, or `writeToken` on a card or share                                                            | Make the cards and the share again. They belong to the key or guest token that made them, so send the same key to change them.                                            |
| `share.dataUrls` read as JSON                                                                               | Read them as CSV.                                                                                                                                                         |
| `card.series`, `card.seriesCut`, `card.pinned`, `card.heldUntil`, or `pinned` and `heldUntil` of a `Served` | Read `served.fetchable`, or fetch the version and read `data.pinned` and `data.heldUntil`.                                                                                |
| `error.issues` or `error.alternatives`                                                                      | Read `error.problem`, the problem document as the server sent it.                                                                                                         |
| `AssumptionKind`, `DepartureCode`, `NoDataReason` or `DeclinedReason` from `@developmentfinance/client/types` | Annotate with `string`. `/v2` lists these codes as open strings. |
| A type from `@developmentfinance/client/types` or `/errors` that does not resolve                           | Drop the annotation. These types described the calls above.                                                                                                               |
| A type from `@developmentfinance/client/wire`                                                               | Use the schema of `/v2` with the same role, such as `Problem` for `ProblemDetails`. The entry point holds the schemas of `/v2` alone.                                     |

The `_label` columns of the parties, the unit, the measurement method and the source keep their names. A version made by an earlier release can lack them until DFO writes its named file, and its table then holds codes alone.

Ids that start `spec_` or `ops_` and share URLs keep working where `/v2` holds what they name. DFO moves an old id to its dataset, and the ref of what you fetch names the new one.

## Time limits and retries

`timeout` bounds a whole call, in milliseconds: every attempt, the waits between retries, the wait for a build, and the download. A call's own `timeout` option replaces the client's for that call. `Infinity` removes the bound. Left out of the constructor, the client's `timeout` comes from `DFO_TIMEOUT`, given in seconds, such as `300` or `2.5`, while the option is in milliseconds. `timeout: null` sets no client bound and leaves `DFO_TIMEOUT` unread. With neither the call nor the client setting a bound, each call keeps its own default: `search` and `answer.choose` stop after 60 seconds, `fetch` waits as long as the build takes, and every other call is bounded only by its attempts and retries. A call past its bound raises `DfoTimeoutError` with the code `deadline_exceeded`. A `fetch` stopped that way leaves its build running on the server, and the same fetch made again joins it.

`attemptTimeout` bounds one request attempt, 30 seconds by default. An attempt that runs past it fails, and the client retries it up to `maxRetries` times, from 0 to 10, else `DFO_MAX_RETRIES`, else 2. A refusal the server marks retryable is retried the same way, after its `Retry-After` or a backoff from 0.5 to 8 seconds. A spent daily allowance (`allowance_exhausted`) throws at once. Three waits keep their own bounds: a request that waits for a build gets up to 60 seconds on top, a Search request reads until the call's `timeout`, and a download fails after 30 seconds with no byte.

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

The Python client also reads `DFO_CACHE_DIR`, `DFO_OFFLINE` and `DFO_PROGRESS`, for the versions it keeps on disk, offline use and its search status line. This client keeps nothing on disk and ignores them.
