# Settings

Every setting the Python client reads, where it comes from, and what it falls back to. An argument wins over its environment variable, and the variable wins over the default. A variable set to the empty string counts as unset.

The client arguments go to `dfo.Client`, `dfo.AsyncClient`, and `dfo.configure`, which replaces the client behind `dfo.search` and `dfo.fetch`. `client.with_options(timeout=..., attempt_timeout=..., max_retries=...)` returns a copy with other limits that shares the client's connections.

| Setting          | Argument                                   | Environment variable      | Default                                                                          |
| ---------------- | ------------------------------------------ | ------------------------- | -------------------------------------------------------------------------------- |
| API key          | `api_key=`                                 | `DFO_API_KEY`             | The credentials file, then a Colab secret named `DFO_API_KEY`, else anonymous    |
| Credentials file | none                                       | `DFO_CREDENTIALS_FILE`    | `~/.config/dfo/credentials.toml`, or `%APPDATA%\dfo\credentials.toml` on Windows |
| Profile          | none                                       | `DFO_PROFILE`             | `default`                                                                        |
| Base URL         | `base_url=`                                | `DFO_BASE_URL`            | `https://developmentfinance.org/v2`                                              |
| Headers          | `headers=`                                 | none                      | None                                                                             |
| Header provider  | `header_provider=`                         | none                      | None                                                                             |
| Call timeout     | `timeout=` on the client, and on each call | `DFO_TIMEOUT`, in seconds | None, so `search` waits 60 s and every other call as long as the server takes    |
| Attempt timeout  | `attempt_timeout=`                         | none                      | 30 s                                                                             |
| Retries          | `max_retries=`                             | `DFO_MAX_RETRIES`         | 2                                                                                |
| Cache            | `cache=`                                   | none                      | True                                                                             |
| Cache directory  | none                                       | `DFO_CACHE_DIR`, then `BBLOCKS_CACHE_DIR` | The platform's cache directory                                   |
| Offline          | none                                       | `DFO_OFFLINE=1`           | Off                                                                              |
| Search status    | none                                       | `DFO_PROGRESS=0`          | One line in a notebook while Search runs, and nothing anywhere else              |

The client reads `DFO_API_KEY`, `DFO_CREDENTIALS_FILE`, `DFO_PROFILE`, `DFO_BASE_URL`, `DFO_TIMEOUT`, `DFO_MAX_RETRIES`, and the cache directory when it is built, and `DFO_OFFLINE` and `DFO_PROGRESS` on each call. A client reads a variable only for an argument left out, so `dfo.Client(timeout=60)` leaves `DFO_TIMEOUT` unread, and an invalid value in a variable it reads raises when it is built. `dfo.configure` builds a client at once, and the client behind `dfo.search` and `dfo.fetch` is built at the first call, so `import dfo` reads no variable. `with_options` reads none.

## Base URL

The base URL is the URL `/v2` paths resolve under, such as `https://developmentfinance.org/v2`. A URL with no path gets `/v2`, so `http://localhost:8000` reads `http://localhost:8000/v2`. Any other path is used as given for the client's own requests. The links the API returns, such as those to files and jobs, are paths under `/v2` on the origin of `base_url`, so a proxy has to serve the API at `/v2` of its host.

DFO does not serve `/api` or `/api/v1`. A base URL whose path ends in either raises `InvalidRequestError` with `base_url_invalid`, and the message names the `/v2` URL of the same host.

## Upgrade from 0.11

From 0.12 the client calls `/v2`, and has no form of the `/api/v1` calls that 0.11 made. Each row names what a script written for 0.11 uses, and what to change:

| The script uses                                                                                                | Change                                                                                                                                                                                |
| -------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A base URL that ends in `/api` or `/api/v1`                                                                    | Use the `/v2` URL of the same host, or leave `base_url` and `DFO_BASE_URL` unset.                                                                                                     |
| A path in `client.request` | Use the path `/v2` has for it, such as `/datasets/{id}`. Paths resolve under the base URL. |
| `time_period` as a number                                                                                      | Compare text, as in `df["time_period"] == "2022"`.                                                                                                                                    |
| `financingProvider_kind` or `financingRecipient_kind`                                                          | Read `financingProvider_party_kind` or `financingRecipient_party_kind`: `party` for one provider or recipient, `total` for a group, `residual` for an unallocated amount.             |
| `currency`, `price_basis` or `base_year` columns                                                               | Read `unit_label`.                                                                                                                                                                    |
| A column split out of the variable, such as `dac2aAidType_label`                                               | Read `stat_var_label`.                                                                                                                                                                |
| `stat_var` with its `dcid:` prefix                                                                             | Drop the prefix.                                                                                                                                                                      |
| `answer.specs`                                                                                                 | Use `answer.datasets`, which holds a dataset id per reading. `dfo.fetch` and `dfo.edit` take the ids.                                                                                 |
| `spec.roles` as the keys of `entities`                                                                         | Name the roles `provider`, `recipient` or `place`. `origin` and `destination` work too.                                                                                               |
| `spec.unit_conversion`                                                                                         | Read the options of a part whose `axis` is `unit`, as [Fetch in another currency](datasets.md#fetch-in-another-currency) shows.                                                       |
| `spec.entity_groups` | Drop it. The dataset id carries the places Search chose. |
| `layout="long"`                                                                                                | Drop the option. A table has one layout, with names in `_label` columns.                                                                                                              |
| `progress=`, or the progress bar of a build | Pass a function as `on_progress=`. The client draws no bar. [Report the progress](long-builds.md#report-the-progress) shows how. |
| `data.freshness` | Read `data.stale` after a fetch with `latest="stored"`. |
| `cache_dir` | Set `DFO_CACHE_DIR`. `cache=False` turns the cache off. |
| `data.from_cache`, or an offline fetch of a spec | Fetch `data.ref`. The cache holds exact versions, and serves no other fetch. [The cache](#the-cache) has the rules. Entries 0.11 wrote are not read, and `dfo cache clear` removes them. |
| `dfo.analysis.rank(...)` and the other operations as calls that return a Dataset, or `client.analysis`         | Pass the call to fetch, as in `dfo.fetch(dfo.analysis.rank(...))`, with `strict` and `timeout` on `dfo.fetch`. [Compute a figure](compute.md) lists the operations.                   |
| `dfo.analysis.recipe(start)` or `Recipe.tree()`                                                                | Start from the dataset, as in `dfo.analysis.filter(dataset, ...).rank(...)`. `recipe.derive()` gives the request the client sends.                                                    |
| `by` on `rank` or `growth`                                                                                     | Sum first, as in `dfo.analysis.aggregate(data, by="provider").rank()`. Both read the lines their input has.                                                                           |
| `how`, `change`, `window`, `per`, `on` or `allow_sparse_breakdowns` on an operation                            | Use `operation` for `how` and `change`, `period` for `window`, `partition_by` for `per`, `by` for `on`, and `allow_sparse`.                                                           |
| `aggregate` without `by` | Pass `by="period"` for one total a year. `by=[]` with `period="all"` gives one figure for all the years together. |
| `rank(limit=None)`, or `rank` with no `limit`                                                                  | Pass `limit="all"` to keep every line. The default is 10.                                                                                                                             |
| `by` and `on` together on `share_of`, or `join` without `on`                                                   | `share_of` takes one `by`, and `match="keyed"` or `match="pooled"`. `join` needs `by`.                                                                                                |
| `data.left_out`, `SeriesLeftOutWarning` or `data.stat_vars_summed`                                             | Read `data.warnings`, whose `params` name the members left out. [Read what a step left out](compute.md#read-what-a-step-left-out) shows how.                                          |
| `dfo.pin` refusing a computed Dataset                                                                          | Pin it as any other Dataset.                                                                                                                                                          |
| `kinds`, `code_system` or `expand_members` on `lookup.resolve`                                                 | Drop them. `dfo.lookup.members` lists the members of a group or the codes of a code list.                                                                                             |
| `match.text`, `match.entity`, `match.candidates` or the status `resolved`                                      | Use `match.name`, `match.node`, `match.choices` and the status `found`.                                                                                                               |
| `match.near_matches`, or the status `not_found`                                                                | Compare `match.status` with `not_held`. DFO suggests no other names.                                                                                                                  |
| `node.dcid`, `node.name` or `node.types`                                                                       | Use `node.id` and `node.label`. `node.raw` holds the rest.                                                                                                                            |
| `as_of` on `lookup.node`                                                                                       | Pass it to `dfo.lookup.members(id, as_of=...)`.                                                                                                                                       |
| `lookup.catalogue`                                                                                             | Use `dfo.lookup.stat_vars()`, which lists every indicator.                                                                                                                            |
| An answer whose `kind` is `catalogue`                                                                          | Check for `declined` with the reason `catalogue_question`.                                                                                                                            |
| A ref saved from `/api/v1` | Nothing where DFO kept the version, which it did for those pinned or cited: `dfo.fetch(ref)` reads it. Any other raises `NotFoundError`, and a computed one `VersionUnavailableError`. `latest=True` reads the newest. Save the ref of what you fetch, which names the ids of `/v2`. |
| `ref.members[0].spec`, `content_version`, `digest`, `parts` or `rendering` | Read `dataset` and `version` on a member of a ref. A member of a Dataset, `data.members[0]`, keeps the old names. |
| A file `data.save` wrote, or a provenance record                                                               | Nothing. `dfo.load` and `Provenance.from_json` read every earlier format.                                                                                                             |
| Answer JSON saved from `/api/v1`                                                                               | Ask the question again. `Answer.from_json` raises `FormatError` for formats 1 to 3.                                                                                                   |
| Stored versions saved from `/api/v1`                                                                           | Run `dfo.stored_versions` again. `StoredVersions.from_json` raises `FormatError` for format 1.                                                                                        |
| `dfo.stored_versions` of a recipe | Fetch the recipe once, and pass the Dataset or its ref. |
| `dfo.pin` without a key, or `VersionNotPinnedError` from `dfo.file_url`                                        | Sign in with an account key to pin. `file_url` links any version, and the link works for as long as DFO holds it.                                                                     |
| `cmp_` cards, or `write_token` on a card or share                                                              | Make the cards and the share again. They belong to the key or guest token that made them, so send the same key to change them.                                                        |
| `card.series`, `card.series_cut`, `card.pinned`, `card.held_until`, or `pinned` and `held_until` of a `Served` | Read `served.fetchable`, or fetch the version and read `data.pinned` and `data.held_until`.                                                                                           |
| `error.issues` or `error.alternatives`                                                                         | Read `error.problem`, the problem document as the server sent it.                                                                                                                     |
| `AssumptionKind`, `DepartureCode`, `NoDataReason` or `DeclinedReason` from `dfo.types`                         | Annotate with `str`. `/v2` lists these codes as open strings.                                                                                                                         |
| A type in `dfo.types` or `dfo.errors` that the import refuses                                                  | Drop the annotation. These types described the calls above.                                                                                                                           |

The `_label` columns of the parties, the unit, the measurement method and the source keep their names. A version made by an earlier release can lack them until DFO writes its named file, and its table then holds codes alone.

Ids that start `spec_` or `ops_` and share URLs keep working where `/v2` holds what they name. DFO moves an old id to its dataset, and the ref of what you fetch names the new one.

## Timeouts

Two options bound how long the client waits:

- `timeout` bounds a whole call, in seconds: its retries, the waits between them, a build's waits, and the downloads. Set on the client, it applies to every call that passes no `timeout` of its own. A call's own `timeout` overrides it, and `timeout=None` on a call waits without a bound. A client built without `timeout` takes `DFO_TIMEOUT`, such as `DFO_TIMEOUT=300`.
- `attempt_timeout` bounds one request attempt, 30 seconds by default. A search attempt and a download read until the call's timeout instead, and a request that waits for a build gets up to 60 seconds on top.

With `timeout=None` on the client, each call keeps its own bound whatever `DFO_TIMEOUT` holds, and so does a client built without `timeout` while `DFO_TIMEOUT` is unset: `dfo.search` and `answer.choose` stop after 60 seconds, and `fetch` and `answer.fetch` wait as long as the build takes. A client built for slow builds can set one bound for all of them:

<!-- docs-check: skip: waits on the network for up to five minutes -->

```python
import dfo

with dfo.Client(timeout=300) as client:
    data = client.search("ODA to Kenya").fetch()  # gives up after 300 s
    quick = client.fetch(data.ref, timeout=30)  # this call alone gives up after 30 s
```

A call that runs out of its timeout raises `DfoTimeoutError` with the code `deadline_exceeded`, and the message names the bound that passed: the call's `timeout`, or the client's when the call gave none. An attempt that runs out of `attempt_timeout` is retried, and the last one raises the same class with a message naming `attempt_timeout`. [Long builds](long-builds.md) covers what a timed-out build leaves running on the server.

A call's `timeout` defaults to `CLIENT_TIMEOUT` from `dfo.types`, which stands for the client's `timeout`, and `CallTimeout` types the argument. A function that wraps a call takes both, so leaving its `timeout` out still applies the client's:

```python
import dfo
from dfo.types import CLIENT_TIMEOUT, CallTimeout


def fetch_strictly(
    target: dfo.Spec | dfo.DatasetRef, timeout: CallTimeout = CLIENT_TIMEOUT
) -> dfo.Dataset:
    return dfo.fetch(target, strict=True, timeout=timeout)
```

`client.with_options(timeout=None)` returns a copy whose calls have no client bound, so each call keeps its own default. Leave `timeout` out of `with_options` to keep the client's.

## API key

The client looks for its key when it is built, and the first source that has one wins:

1. the `api_key=` argument
1. the `DFO_API_KEY` environment variable
1. the credentials file, profile `DFO_PROFILE`, else `default`
1. inside Google Colab, a notebook secret named `DFO_API_KEY`
1. otherwise, anonymous

`api_key=False` calls the API anonymously whatever the environment holds. [Keys and credentials](keys.md) covers `dfo auth login` and the file's format.

## Credentials file

The file lives at the first of:

- `$DFO_CREDENTIALS_FILE`
- on Linux and macOS, `$XDG_CONFIG_HOME/dfo/credentials.toml`, else `~/.config/dfo/credentials.toml`
- on Windows, `%APPDATA%\dfo\credentials.toml`, else `<home>\AppData\Roaming\dfo\credentials.toml`. Windows ignores `XDG_CONFIG_HOME`.

## The cache

A stored version never changes, so the client keeps each version it fetches on disk: its facts and its Parquet file. A later fetch of the same version reads the file from there.

- Online, `dfo.fetch(ref)` asks DFO for the version's facts, one small request, and downloads nothing. When DFO has withdrawn or replaced the version, the fetch raises `VersionUnavailableError` and removes the copy.
- With no connection, or when DFO does not answer, `dfo.fetch(ref)` reads the copy. It tries to reach DFO once, for at most 5 seconds, and then reads the copies of the whole ref. It also reads the copy of a version that expired at DFO.
- A search, a dataset id, a recipe, a share and `latest=` always ask DFO, and raise when they cannot. The version they fetch is kept, so `dfo.fetch(data.ref)` reads it later.

The cache sits in `$DFO_CACHE_DIR`, else `$BBLOCKS_CACHE_DIR`, else `~/.cache/dfo` on Linux (or `$XDG_CACHE_HOME/dfo`), `~/Library/Caches/dfo` on macOS, and `%LOCALAPPDATA%\dfo\Cache` on Windows. It is readable by your user alone, holds no key, and keeps the copies of each base URL apart. It keeps up to 2 GiB and removes the least recently used first. A copy that fails its checksum is downloaded again, and a disk that is full or read-only leaves the fetch to download.

A copy kept while a source's licence allowed it stays usable if the licence later changes, as a saved file does.

```bash
dfo cache status
dfo cache clear
```

`dfo.Client(cache=False)` and `dfo.configure(cache=False)` read and write no copies.

## Work offline

`DFO_OFFLINE=1` refuses every request. `dfo.fetch(ref)` reads the versions in the cache. Any other call that needs the API raises `NetworkError` with the code `offline` before anything is sent, and the message says what works in its place. The client reads the variable on each call.

To run a notebook again offline, keep the ref of what it fetched, as `data.ref.to_json()` or in a saved file, and fetch the ref. `dfo.load`, `DatasetRef.from_json`, `Answer.from_json` and `Provenance.from_json` send no request:

```text
True
DFO_OFFLINE=1 is set, and POST https://developmentfinance.org/v2/search/resolve needs the network. Offline, use dfo.fetch(data.ref) of data fetched before, or dfo.load(path) of a saved file [offline]
```

```python
import os

import dfo
from dfo.errors import NetworkError

data = dfo.search("GDP of Kenya").fetch()
data.save("kenya.parquet")

os.environ["DFO_OFFLINE"] = "1"
try:
    saved = dfo.load("kenya.parquet")
    print(dfo.fetch(saved.ref).ref == data.ref)
    dfo.search("GDP of Nigeria")
except NetworkError as error:
    print(error)
finally:
    del os.environ["DFO_OFFLINE"]
```

## Limits on the values

| Setting           | Accepted values                                                                                                                     |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `timeout`         | None, or a finite number of seconds above 0                                                                                         |
| `attempt_timeout` | A finite number of seconds above 0                                                                                                  |
| `max_retries`     | An integer from 0 to 10. A bool is refused                                                                                          |
| `DFO_TIMEOUT`     | ASCII digits with an optional fraction, such as `300` or `2.5`, above 0                                                             |
| `DFO_MAX_RETRIES` | ASCII digits naming an integer from 0 to 10, such as `5`                                                                            |
| `base_url`        | An absolute http or https URL whose path does not end in `/api` or `/api/v1`. A key travels over plain http to a loopback host only |
| Header values     | Visible ASCII, space, and tab                                                                                                       |
| `DFO_OFFLINE`     | `1` turns offline mode on, and any other value leaves it off                                                                        |
| `DFO_PROGRESS`    | `0` hides the notebook search status, and any other value shows it                                                                  |

A value outside these raises `InvalidRequestError` with `invalid_argument`, `base_url_invalid`, `insecure_transport`, or `header_invalid` before any request, and the message names the argument or variable that held it. A sign, an exponent, a leading or trailing point, an underscore, a space, or `inf` in `DFO_TIMEOUT` or `DFO_MAX_RETRIES` is refused.
