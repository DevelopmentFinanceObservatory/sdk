# development-finance

Ask the Development Finance Observatory (DFO) a question about aid, debt, or development indicators in your own words, and get a versioned table back.

```bash
uv add "development-finance[pandas]"        # in a uv project
pip install "development-finance[pandas]"   # with pip
```

```python
import dfo

answer = dfo.search("ODA from Germany to Nigeria")
print(answer)
data = answer.fetch()
df = data.to_pandas()

share = dfo.share(dfo.cards.line(data, title="German ODA to Nigeria"), latest=True)
print(share.url)
```

```text
Germany's gross disbursements to Nigeria for official development assistance, 1960 to 2024. Current US dollars · OECD DAC2a.
  Fetch: answer.fetch()
https://developmentfinance.org/s/k3Qx8vTa
```

`dfo.share` publishes a line chart of the data at a public URL that anyone with the link can open, and follows new data.

The package imports as `dfo` and needs Python 3.12 or later. It works without a key, under a per-IP quota. The table arrives as Arrow. The `pandas` extra adds `to_pandas()`, `polars` adds `to_polars()`, and `xlsx` lets `dfo.load` open an XLSX bundle from the website.

The default API base is `https://developmentfinance.org/v2`. To use the legacy API while it is available, call `dfo.configure(data_api="v1")` or pass a base URL ending in `/api/v1`. Legacy recipe replay and old saved refs require the legacy data API. For v2 refs, fetch the exact versions with `dfo.fetch(data.ref)`. [Upgrade from 0.11](docs/settings.md#upgrade-from-011) lists what a script written for an earlier release has to change.

## Ask a question and read the answer

`dfo.search` returns an `Answer`, which says what DFO understood and holds no data yet. Printing it shows Search's sentence, naming the measure, places, years, unit, and source, and the line to type next. Read the sentence before you fetch. Search is model-driven, and a wrong reading gives a plausible table for the wrong question.

`answer.fetch()` builds the table on the server, downloads it, and checks the file against its digest. Printing the dataset shows what it is, how big, and how to keep it:

```text
<Dataset Germany's gross disbursements to Nigeria for official development assistance, 1960 to 2024. Current US dollars · OECD DAC2a.
  Source: OECD DAC2A
  Version: cv_1145ade0abb33920fefaf5daaeb8f3a9 (exact), held until 24 November 2026, not pinned
  Rows: 65
  Keep: data.save(path) · newest later: dfo.fetch(data.ref, latest=True)>
    time_period financingProvider_label financingRecipient_label        value
60         2020                 Germany                  Nigeria  123608639.0
61         2021                 Germany                  Nigeria  164254178.0
62         2022                 Germany                  Nigeria  122707200.0
63         2023                 Germany                  Nigeria  126863832.0
64         2024                 Germany                  Nigeria  100707102.0
```

```python
import dfo

answer = dfo.search("ODA from Germany to Nigeria")
data = answer.fetch()
print(data)

df = data.to_pandas()
print(df.iloc[:, :4].tail())
```

The `_label` columns of names come first, covering the year, the parties, the value, and its unit. The other columns follow, codes included, with those that tell the rows apart before those that hold one value throughout, and `stat_var` last. `time_period` holds text, such as `"2022"`. The years of each series read in order. `len(data)` is the row count, `data.to_polars()` gives a polars frame, and `pyarrow.table(data)` gives an Arrow table. While a build runs on the server, `fetch` shows its progress in a terminal or notebook. [Long builds](docs/long-builds.md) covers waiting, timeouts, and Ctrl-C.

## Choose a reading

Some questions have more than one reading. "government education spending Kenya" can mean a share of the budget or a share of GDP, and the answer lists both with the line that settles it:

```text
Answered 0 of 1 part of your question.
  missing  "government education spending": 2 readings
    [0] Kenya's percent of total government expenditure on education, 1980 to 2025 · World Development Indicators
    [1] Kenya's percent of nominal GDP spent on education, 1971 to 2024 · World Development Indicators
  Choose: answer.choose(0).fetch()
Kenya's percent of total government expenditure on education, 1980 to 2025. World Development Indicators.
```

```python
answer = dfo.search("government education spending Kenya")
print(answer)

data = answer.choose(0).fetch()
print(data.sentence)
```

`choose` takes the option's index or its full label, and makes one Search request. The new answer and its sentence are Search's. The order of readings can change between searches, so a script that runs again later keeps `data.ref` and fetches that. A place that matches several countries, such as "Congo", is settled the same way, with `answer.choose("Congo [DRC]")`. [Answers and choices](docs/answers.md) covers questions with several parts and answers that leave a part out.

## Fetch other years or places

The simplest way is to put the years and places in the question:

```text
Germany's gross disbursements to Ghana and Kenya for official development assistance, 2015 to 2022. Current US dollars · OECD DAC2a.
  Fetch: answer.fetch()
```

```python
answer = dfo.search("ODA from Germany to Kenya and Ghana, 2015 to 2022")
print(answer)
```

To vary a reading you already have without a new search, pass its dataset id to `dfo.fetch` with `window` and `entities`:

```python
answer = dfo.search("ODA from Germany to Nigeria")
dataset = answer.datasets[0]

data = dfo.fetch(
    dataset,
    window=(2015, 2022),
    entities={"recipient": ["country/KEN", "country/GHA"]},
)
print(data)
```

`window` takes `(start_year, end_year)` with years from 1000 to 2200, `"latest"`, or `"all"`. `entities` maps a role to place codes: `provider` and `recipient` for a flow, which `origin` and `destination` name as well, and `place` for the place a measure is about. The roles you leave out keep their places, and None drops a role. `answer.fetch` takes the same arguments, changes every reading in the answer, and stacks the readings in one table.

DFO stores the narrowed reading as a dataset of its own. `dfo.edit(dataset, window=(2015, 2022))` takes the same arguments and returns the id of that dataset without building it. [Look up a place code](#look-up-a-place-code) finds the code for a name. [Datasets and versions](docs/datasets.md) covers `facets` and conversions.

## Keep group and total rows

A donor column can hold rows for groups and totals, such as "DAC countries" or "official donors (DAC)", and a sum over them counts a donor more than once. A dataset that splits a flow by donor, as "ODA to Ethiopia by donor" does, leaves them out. On v2 a dataset that names the recipient and says nothing of the donor, as "aid to Ethiopia" can, holds the group rows its source publishes. Pass `party_totals=False` to `dfo.fetch`, `answer.fetch` or `dfo.edit` to leave them out, with a row for each donor, or `party_totals=True` to keep them. With the legacy data API, the default table of ODA to Ethiopia in 2022 has 95 rows, one per donor, and the full one has 110:

```python
legacy = dfo.Client(data_api="v1")
answer = legacy.search("ODA to Ethiopia in 2022 by donor")
print(
    answer
)  # Note: No provider was named, so the answer covers every provider with data.

spec = answer.specs[0]
by_donor = legacy.fetch(spec)
with_totals = legacy.fetch(spec, party_totals=True)

print(len(by_donor), len(with_totals))  # 95 110
print(with_totals.to_pandas()["financingProvider_kind"].value_counts())
```

```text
financingProvider_kind
official       72
private        23
total          13
whole total     2
Name: count, dtype: int64
```

On v2 the column that tells these rows apart is `financingProvider_party_kind`, with the values `party`, `total` and `residual`. Here `financingProvider_kind` tells the rows apart: `official` and `private` for one donor, `total` for a group, and `whole total` for the source's figure across every donor. The answer's note says no donor was named, so it covers every donor, which is the reading wanted here. `answer.fetch(party_totals=True)` returns the same table and repeats that note as a `SearchWarning`. `dfo.fetch(spec)` fetches the reading you have already read, and issues no `SearchWarning`.

## Save the data and load it later

`data.save(path)` writes one Parquet file that carries the table, the citation, and the ref. `dfo.load(path)` reads it back offline:

```python
data = dfo.search("Kenya's external debt service").fetch()
data.save("kenya-debt.parquet")

saved = dfo.load("kenya-debt.parquet")
print(saved.ref == data.ref, len(saved))  # True 55
print(saved.citation.text)
```

The file is the record of what you analysed. The Parquet file reads in any Arrow tool, and its provenance sits in the file's metadata under `dfo.*` keys.

## Refresh later and tell if the data changed

`data.ref` names the exact version a dataset holds. `dfo.fetch(ref)` returns those rows again, and `dfo.fetch(ref, latest=True)` builds the newest version of the same reading. Two refs are equal when they name the same versions:

```python
old = dfo.load("kenya-debt.parquet")
new = dfo.fetch(old.ref, latest=True)

if new.ref != old.ref:
    print("DFO's data has changed since you saved it")
    new.save("kenya-debt.parquet")
```

A version marked "held until" in the dataset's display can be fetched by its ref until that date, and one marked "pinned" is kept without a limit. The saved file keeps its rows either way. [Datasets and versions](docs/datasets.md) covers refs and retention.

## Share an answer

`answer.to_json()` writes the answer as JSON, and `dfo.Answer.from_json(text)` reads it back, ready to choose and fetch. A web app uses this to show the readings on one request and build the reader's choice on the next:

```python
answer = dfo.search("government education spending Kenya")
text = answer.to_json()

restored = dfo.Answer.from_json(text)
data = restored.choose(1).fetch()
print(data.sentence)
```

Answer JSON that comes back from a browser can carry any reading, and its build runs on your key. [Answers and choices](docs/answers.md) says how to keep a web app safe with it.

## Look up a place code

`lookup.stat_vars` uses v2 Graph by default and sends the SDK key only to the API's origin. Typed name and node lookups require `graph_api="v1"` while legacy Graph is available. The example uses a legacy client for those lookups and catalogue counts.

`dfo.lookup.resolve` turns names into the codes `entities` takes, and `entities` takes its matches too, as in `entities={"destination": dfo.lookup.resolve("Nigeria")}`. A match that did not resolve raises `InvalidRequestError` before any request. It returns one `Match` per name, which prints what the name resolved to. A name that matches several places lists them, and a misspelt name names the nearest:

```python
legacy = dfo.Client(data_api="v1")
for match in legacy.lookup.resolve("Nigeria", "Congo", "Germny"):
    print(match)
```

```text
Nigeria -> Nigeria  country/NGA  (country)
Congo -> ambiguous: Congo [DRC]  country/COD | Congo [Republic]  country/COG
Germny -> not found; nearest: Germany  country/DEU
```

`match.entity.dcid` holds the code of a resolved name, `match.candidates` the places an ambiguous one could mean, and `match.near_matches` the nearest spellings. `match.raw` keeps the server's result. `resolve` also takes `kinds`, such as `["country"]`, to limit the node kinds a name may match, `code_system` with `kinds=["code"]` to match one code system's codes, such as `CRSPurposeCodeEnum`, and `expand_members=True` to inline each group's members. `legacy.lookup.node("country/NGA")` returns one place, with the regions it belongs to in `node.raw`, and `as_of=` reads the graph on a past date. `dfo.lookup.error_code("spec_not_found")` explains one of DFO's own error or warning codes from an error, and `legacy.lookup.catalogue()` lists what Search holds data on, with example questions. The result types live in `dfo.types`.

## List every StatVar

`dfo.lookup.stat_vars()` lists every StatVar DFO Search serves, about 200,000, as a table with one row per StatVar. Convert it to pandas and search the names:

```python
stat_vars = dfo.lookup.stat_vars()
print(stat_vars)

df = stat_vars.to_pandas()
debt = df[df["name"].str.contains("debt service", case=False, na=False)]
print(len(debt))
```

```text
207,678 StatVars, complete
179
```

The columns are `stat_var` (the dcid a spec names), `name`, and the lists `origins` (`dfo`, `data_commons`, `un`), `datasets` and `sources`. `df.explode("datasets")` gives one row per StatVar and dataset, and `to_polars()` and `to_arrow()` convert the table too. `origin=`, `source=` and `dataset=` narrow the list and combine, so `dfo.lookup.stat_vars(origin="dfo")` keeps DFO's own variables. A source or dataset the table does not hold raises `NotFoundError` (`node_not_held`) naming the nearest it holds, and an origin the deployment does not serve gives no rows with `complete` False. Each call sends one request. The client keeps the table in its cache under its digest and names it in the request, so the server answers 304 with no body until a new build replaces the table. With `graph_api="v2"` each call downloads the file, calls made at once share one download, and the client keeps the decoded table in memory while the file is unchanged.

## Settings, keys, and errors

`dfo.search` and `dfo.fetch` use a default client that reads `DFO_BASE_URL` and your stored key. `dfo.Client` carries the same calls with its own settings, and closes its connections on exit:

```python
with dfo.Client(timeout=300.0, max_retries=3) as client:
    data = client.search("Kenya's external debt service").fetch()
    print(len(data))
```

`Client` takes `api_key`, `base_url`, `timeout` (the bound on each whole call that passes none of its own), `attempt_timeout` (one request attempt, 30 seconds by default), `max_retries` (0 to 10, default 2), `cache_dir`, `cache`, `headers`, and `header_provider`. `dfo.configure(...)` takes the same options and replaces the default client. `dfo.AsyncClient` has the same methods as coroutines. `client.lookup` holds the lookups. `client.with_options(timeout=..., attempt_timeout=..., max_retries=...)` returns a copy with other limits that shares the client's connections and cache. [Settings](docs/settings.md) lists every option and environment variable, with its default and which source wins.

Run `dfo auth login` to store a key, and `dfo auth status` to see which key the client sends. [Keys and credentials](docs/keys.md) covers the lookup order.

Every error derives from `dfo.errors.DfoError` and carries a `code`. On `FormatError` and `BundleError` the `code` equals their `reason`. The message ends with `[code]`, or `[code trace=id]` when a response carried one. The bracket text can change between releases. `error.code` and `error.trace_id` are the stable fields. A refusal names the fix, such as the call that settles an incomplete answer. [Errors](docs/errors.md) lists every class by what you do next. The types answers and datasets contain live in `dfo.types`.

## Limits the client enforces

The Python and TypeScript clients both apply these limits. The constant names are those in the Python source.

| Rule                | Value                                                                                                                                                                                                                                           |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Retry-After` parse | ASCII digits (seconds) or an IMF-fixdate such as `Sun, 06 Nov 1994 08:49:37 GMT`. Any other value is ignored, and the client's own backoff applies. A date in the past means 0                                                                  |
| `Retry-After` wait  | The client waits when the value is at most 60 s (`RETRY_AFTER_MAX_S`) and fits the time left before the call's deadline. Otherwise it raises the refusal's typed error at once with `retry_after` set                                           |
| Poll interval       | The server's value, or a refused poll's `Retry-After`, clamped to 1 s (`POLL_INTERVAL_MIN_S`) to 60 s (`POLL_INTERVAL_MAX_S`), then to the time left before the deadline, where the client polls once more                                      |
| Versions walk       | Pages of 100 versions, at most 20 pages (`VERSIONS_PAGE_BUDGET`). A page cursor seen before raises `contract_violation`. Over the budget, no newest version is reported                                                                         |
| Body size           | Decoded bytes are counted while the body streams, and the read stops at the limit with `response_too_large`. A file's limit is its manifest's `bytes`, else 2 GiB (`DOWNLOAD_MAX_BYTES`). A JSON body's limit is 16 MiB (`JSON_BODY_MAX_BYTES`) |
| Keys                | Visible ASCII only, 0x21 to 0x7E. The key-format check (prefix, base62, checksum) only warns                                                                                                                                                    |
| Header values       | Visible ASCII, space, and tab. A control character, DEL, or a non-ASCII character raises `header_invalid`                                                                                                                                       |
| `timeout`           | None or a finite number above 0. A call's own `timeout` overrides the client's. With neither, `search` stops after 60 seconds and `fetch` waits as long as the build takes                                                                      |
| `max_retries`       | An integer from 0 to 10. A bool is refused                                                                                                                                                                                                      |
| Error messages      | Name the source and the position of the offending character, and leave the key or header value out                                                                                                                                              |

A key travels only to an https base URL, or to a loopback one over http: `localhost`, a name under `.localhost`, an address in 127.0.0.0/8 written as four decimal numbers, or `[::1]`. Any other plain-http base URL with a key raises `insecure_transport`. In synchronous code, platform name resolution can run past a deadline, and the asynchronous client can cancel it.

A process forked from a threaded parent keeps the default client and the proxy settings the parent resolved. A client the child builds for itself reads the platform's proxy settings in the child, which can crash a macOS child forked from a process with running threads. Build the client in the parent, or start workers with `spawn`.

The TypeScript client follows the same contract. It spells "no limit" as `Infinity` where Python uses `None`, decodes a Parquet file's row values on first use where Python decodes them when `fetch` returns, and writes refs without spaces after separators. Each client reads the other's refs.

## Documentation

- [Answers and choices](docs/answers.md): parts, readings, `choose`, partial fetches, shared answers, and declined questions.
- [Datasets and versions](docs/datasets.md): narrowing a fetch, layouts, conversions, refs, retention, `save`, and `load`.
- [Use DFO in a data pipeline](docs/pipelines.md): search by series code, pin, refresh, link a reading, record provenance, and test offline.
- [Long builds](docs/long-builds.md): progress, deadlines, and what Ctrl-C leaves running.
- [Compute a figure on DFO](docs/compute.md): `dfo.analysis`, recipes, `latest_year`, recomputing on new data, and the series an operation leaves out.
- [Cards and shares](docs/shares.md): charts, tables and headline numbers, public share links, write tokens, snapshots, and what a share showed on a date.
- [Errors](docs/errors.md): every error class and code, by what you do next.
- [Keys and credentials](docs/keys.md): the key lookup order, `dfo auth login`, and the credentials file.
- [The cache](docs/cache.md): where downloads go, `DFO_OFFLINE`, and stale reads.
- [Settings](docs/settings.md): every option and environment variable, its default, and which source wins.

[llms.txt](llms.txt) summarises the package for language models.

## Development

The repository root holds the contract, the pre-commit configuration, and the CI workflows, and [`CONTRIBUTING.md`](../CONTRIBUTING.md) there explains them. From this directory:

```bash
uv sync
uv run pytest
uv run ruff check
uv run ruff format --check
uv run ty check
```

## Publish components through v2

Cards and shares use the v2 component routes by default. Cards and shares use the account API key. Existing page edits use the current strong validator, and stale edits raise the server's conflict. `shown_frame(share, as_of=...)` reads the exact version the selected slot drew. `keep(data)` creates an unpublished source and `cite(data)` returns its citation text and permanent version URL. `cite` needs an account key: a guest's call raises `AuthenticationError`. In this mode `pin` also creates a citation, which makes the version permanent. `file_url` links to the version's file and keeps nothing, so the link works for as long as DFO holds the version. `pin` or `cite` makes it last. Charts accept fixed and rolling windows. Use `select` to bind frame columns to values, and set the comparison period on a stat card to draw a change.

`snapshot(share)` requires a v2 gateway that supports `require_snapshot`. If any item would still have no fixed revision, the server returns `request_invalid` before saving a page revision. Every item counts: notes, withdrawn and unpublished items, and the items of an inner page held at a fixed revision.

V1 cards have `cmp_` IDs, and a share's `data_urls` point to JSON. V2 cards and pages have `comp_` IDs, and `data_urls` point to CSV. A page's URLs name it by an eight-character code, and `share.id` is its `comp_` ID. A live CSV URL follows its numbered page slot when cards are replaced. An empty slot returns not found, and a withdrawn page stops serving the file. A snapshot CSV URL names the saved drawing. The CSV and the Parquet file hold the same values in the columns they share, and only `stat_var` differs: the Parquet file writes it with `dcid:` in front. The CSV can also have `stat_var_label`, the variable's name, which the Parquet file never has.

Each call works within one `timeout`, which covers all its requests and the waits between retries. A `write_token` argument raises `InvalidRequestError` (`invalid_argument`) before any request, and the token a v1 `Share` carries is left unsent. `unshare` succeeds when the page is already withdrawn. `cards`, `keep`, and `cite` take a dataset version. Data DFO computed, whose version starts `ocv_`, raises `invalid_argument` before any request.

`share(cards, latest=True, replace=page)` reads the page first and raises `share_not_replaceable` when it is not live, as a snapshot or an empty page is, before it writes anything. The page itself says whether it is live, so its `Share`, URL and id all work. A snapshot of an unpublished card, such as one `keep` made, raises `invalid_argument` before the page is made. An error after the page is made names the page's id and URL. A `snapshot` whose page is fixed before a later read fails says `DFO fixed the page <id> at <url> as a snapshot before this error.`

Each `share` call without `replace` makes a new page, even for cards shared before. The client sends one random `Idempotency-Key` with each component it creates and repeats it on every retry of that create, so a reply lost in transit still leaves one page. When a create fails and DFO may have done the work on any of its attempts, the error says that a page may exist, and another `share` call sends a new key and makes a second one. `GET /v2/components?owner=me` lists the components the caller owns, the pages among them.

A live page shows a published copy of each card, which follows new data. A snapshot made with `latest=False` saves the cards you own as they are, and DFO saves any other card as a copy that you own. `unshare` withdraws both kinds of copy with the page when it takes the `Share` that `share` or `snapshot` returned, since the `Share` holds their ids. Pass it to `replace` too, and the copies of the cards replaced earlier are withdrawn with the rest. A copy you placed on another page is withdrawn there too, and a withdrawal is permanent. The ids stay with a copied or pickled `Share`, and a `Share` you build from its public fields has none. When a copy cannot be withdrawn, `unshare` tries the others, then raises one error that names every id left.

Given a URL or an id, `unshare` withdraws the page alone, and its copies stay published. To withdraw them too:

1. Before you take the page down, read `GET /v2/components/{id}`, then `GET /v2/components/{id}?revision=n` for each `revision` its `revisions` lists, and keep the ids in every `items`. Each `replace` makes new copies and leaves the earlier ones published, so the current `items` alone can miss some. A withdrawn page answers 410 for every revision, and `GET /v2/components?owner=me` does not say which page a copy was made for.
1. Call `unshare` with the URL.
1. For each id you kept, except cards you made yourself and cards another page shows, read `GET /v2/components/{id}` and send `DELETE` to the same URL with its `ETag` in `If-Match`.

When `share` fails after it has made copies, the error names the ids the client knows. If any attempt at a create got no reply, a reply the client could not read, or a server error, DFO may hold a copy or page whose id the client never saw, whatever the last attempt answered. The error then says so. When `replace` or `snapshot` may have changed its page, the error names the page, so read it before you withdraw a copy. A create refused with a problem that carries `current` means DFO stored the component but could not draw it, so the client counts that create as one that may have landed, and a `share` that then fails says DFO may hold a copy whose id the client never saw. A component made with a key or guest token is listed at `GET /v2/components?owner=me` and withdrawn with the same credential, or with the account's key once a guest's components have moved to an account. One made without either has no owner and cannot be withdrawn. When an async `share` is cancelled, the `CancelledError` carries the same text as a note. `asyncio.timeout` raises a `TimeoutError` with that exception as its `__cause__`. Before you withdraw copies, check that no page shows them, since DFO may have published the page before the error.

A sign-in changes the caller, and a key sent before it is new after it. When a guest signs in during a call, let the call finish with the guest's token, so its retries repeat the key as the same caller. The code `subject_inactive` (410) says that the guest's components are moving to the account, or that the account was deleted. Read `GET /v2/components?owner=me` with the account's token, and create the component again only once the move has finished and the component is not there.

`data_urls` has no URL for a slot that shows a note, nor for a snapshot's slot whose card is unavailable, so a position in it can differ from the slot's number. To address slot n, use `dfo.fetch(share, slot=n)`, match the `slot` value each URL carries, or on a live page read `<share.url>/data.csv?slot=n`.

A client configured with `component_api="v1"` rejects a `comp_` page before any request. It takes the code in a page's `url` for a v1 share id, and DFO answers not found. Use `component_api="v1"` for an unmapped legacy share while the old service is available.
