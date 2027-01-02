# Fetch and keep a dataset

`dfo.fetch` builds a table and returns a `Dataset`: the rows, a sentence that says what they show, their sources, and a ref that names the exact version you received.

The blocks on this page run in order, as cells of one notebook.

## Narrow or edit a dataset

`dfo.fetch` and `answer.fetch` take options that change a reading without a new search. DFO stores the changed reading as a dataset of its own and builds that one:

```python
import dfo

answer = dfo.search("ODA to Ethiopia from each donor, 2015 to 2022")
dataset = answer.datasets[0]

data = dfo.fetch(
    dataset,
    window=(2020, 2022),
    entities={"provider": ["country/DEU", "country/FRA"]},
)
```

`dfo.edit` stores the changed dataset and returns its id, and builds nothing. An id is short to keep, and any number of edits can start from one dataset:

```python
constant = dfo.edit(dataset, currency="EUR", price_basis="constant", base_year=2022)
with_totals = dfo.edit(dataset, party_totals=True)
```

An edit replaces what the call names and keeps the rest:

- `window` takes `"all"`, `"latest"`, or a `(start_year, end_year)` pair of years from 1000 to 2200. `(2020, 2020)` is one year.
- `entities` binds roles to place dcids, such as `country/KEN`. [Look up a name](#look-up-a-name) finds the code for a name. The roles are `provider`, `recipient` and `place`, and `origin` and `destination` name the first two as well. None drops a role. A dataset whose provider or recipient is dropped holds a row for each one, without group totals unless `party_totals=True` or the dataset keeps them. A dataset of one variable holds the totals.
- `facets` binds the `provenance`, `measurementMethod`, or `unit` axis to a ref. None picks the facets that declare no value on that axis.
- `currency`, `price_basis` and `base_year` convert amounts, as [Fetch in another currency](#fetch-in-another-currency) describes.
- `party_totals` keeps group totals (True) or leaves them out (False), as [Sum a column](#sum-a-column) describes. False opens each provider or recipient the dataset says nothing of, since only an open role can leave its totals out. The table then has a row for each one, so Kenya's external debt in one line a year becomes a row a year for each creditor. A dataset of one variable opens no role, so False raises `InvalidRequestError` where it says nothing of a provider or recipient. Fetch that one without `party_totals`, and drop the rows whose `_party_kind` column is `total`.

The client checks the form of each argument before any request. DFO checks the rest, such as a year with no exchange rate, and the error names the dataset. A role the dataset does not take is refused when the edited dataset is built. `answer.fetch` stores the edit of every reading before it builds any, so a refused edit builds nothing.

An edit that leaves no rows returns a dataset with zero rows and the usual columns, and issues a `DataWarning` with the code `empty_result`.

A question that leaves the donor open, such as "ODA to Ethiopia from each donor", comes back with Search's note that no provider was named, so the answer covers every provider. `answer.fetch()` repeats that note as a `SearchWarning`. `dfo.fetch(dataset)` fetches the same reading and issues no `SearchWarning`, so the examples below that leave the donor open fetch the dataset id.

## Look up a name

`dfo.lookup.resolve` turns names into the nodes of DFO's graph, one `Match` per name, in order. A name can mean a place, an organisation, a group or a code of any code list:

```python
kenya, congo, typo = dfo.lookup.resolve("Kenya", "Congo", "Germny")
for match in (kenya, congo, typo):
    print(match)
```

Read each match by its `status`:

- `found` has its `node`, with the `id`, `kind` and `label`. A found match goes into `entities` as it is, in `dfo.fetch`, `dfo.edit` and `answer.fetch`.
- `ambiguous` lists the nodes the name could mean in `choices`. Pass the one you mean.
- `not_held` says that DFO holds no data under the name. `near_matches` lists the nodes with a similar name, such as Germany for `Germny`. Pass the one you mean.

```python
(aid,) = dfo.search("ODA from Germany to Nigeria, 2015 to 2022").datasets
data = dfo.fetch(aid, entities={"recipient": [kenya, congo.choices[0]]})
```

`entities` with a match that is not `found` raises `InvalidRequestError` before any request, and the message lists the ids of its choices. A text in `entities` is always an id, so `"Kenya"` in place of `country/KEN` is refused rather than looked up.

`dfo.lookup.members` lists the members of a group, which go into `entities` too, and `dfo.lookup.node` reads one node by its id:

```python
union = dfo.lookup.members("EuropeanUnion")
print(len(union.items), union.gaps)
print(dfo.lookup.node("country/KEN"))
```

`gaps` is not empty when the list is incomplete. `relation="child"` lists the nodes below one, `"code"` the codes of a code list, `"variable"` its variables and `"dataset"` its datasets. `as_of` reads the members of a group on a date, for a group whose source states dates.

## Fetch in another currency

Amounts arrive in the unit Search read, usually current US dollars. `currency`, `price_basis` and `base_year` ask for another, on `dfo.fetch`, `answer.fetch` and `dfo.edit`, and `unit_label` states the unit of each row:

```python
answer = dfo.search("bilateral ODA from Germany to Kenya 2015 to 2022")
data = answer.fetch(currency="EUR", price_basis="constant", base_year=2022)
print(data.ref)
print(data.to_pandas()[["time_period", "value", "unit_label"]].head(3))
```

- `currency` takes an ISO 4217 code in capitals, such as `"EUR"`.
- `price_basis` takes `"current"`, each year at its own exchange rate, or `"constant"`, every year at the prices of one base year. Left out, it is `"current"`.
- `base_year` names that base year. `"constant"` needs one and `"current"` takes none. You name it each time.

A conversion is a dataset of its own, with its own id, so `data.ref` names the converted reading. `dfo.fetch(dataset, currency="EUR")` converts one dataset, and `answer.fetch` converts every reading of the answer. It applies to the reading as `window`, `entities` and `facets` narrow it. `facets={"unit": ...}` beside `currency` raises `InvalidRequestError` before any request, since both set the unit. A ref and a share hold their units already and refuse all three arguments.

An answer lists the units Search offers for a part among its alternatives, and `available` is False for one DFO has no rates for:

```python
for alternative in answer.parts[0].alternatives:
    if alternative.axis == "unit":
        print(alternative.label, alternative.active, alternative.available)
```

When the server cannot convert, the fetch raises with its code, even under `partial=True`:

- `rate_coverage_gap`, an `InvalidRequestError`, when the rate or price tables lack what the request needs. `error.problem["cause"]` says which: `rate_missing`, `deflator_missing`, `base_year_projected` or `currency_unmapped`.
- `recipe_not_declared`, an `InvalidRequestError`, for a series DFO does not convert, such as a debt stock.

A conversion that leaves some rows out, such as an entity the deflators do not cover, keeps the rest and issues a warning with the code `deflator_missing_omitted`. `strict=True` raises it.

## Sum a column

A provider or recipient column in DFO data can hold group totals beside their members. "DAC countries" sits in the same column as Germany. A dataset that splits a flow by a party leaves that party's totals out, so a sum over `value` counts each donor once. One that names only the other party, such as aid to Ethiopia with no word of the donor, can hold them, and `party_totals=False` leaves them out. Pass `party_totals=True` to keep the published group figures:

```python
(dataset,) = dfo.search("ODA to Ethiopia from each donor in 2022").datasets

donors = dfo.fetch(dataset).to_pandas()
with_totals = dfo.fetch(dataset, party_totals=True).to_pandas()

print(f"{len(donors)} rows, {donors['value'].sum() / 1e9:.2f} billion dollars")
print(
    f"{len(with_totals)} rows, {with_totals['value'].sum() / 1e9:.2f} billion dollars"
)

totals = with_totals[with_totals["financingProvider_party_kind"] == "total"]
print(totals.nlargest(3, "value")[["financingProvider_label", "value"]])
```

`financingProvider_party_kind` and `financingRecipient_party_kind` hold `party` for one provider or recipient, `total` for a group, and `residual` for an amount the source gives to no single one, such as "unallocated". A sum over a table fetched with `party_totals=True` counts a donor again in every group it belongs to, so filter to the kinds you want first. `answer.fetch(party_totals=True)` keeps the totals for every reading in an answer.

`data.party_totals_left_out` names the totals each table leaves out, one `dfo.types.PartyTotalsLeftOut` per member that leaves any out, with their ids in `entities` and names in `labels`.

## Read the columns

Every table leads with the columns a reader looks at, in this order:

1. `time_period`
1. the provider, as `financingProvider_label`
1. the recipient, as `financingRecipient_label`
1. the place a measure is about, as `observationAbout_label`
1. `value`
1. the unit, as `unit_label`
1. the source, as `provenance_label`

A table without a column skips its slot. Where a table has no label column, the code column takes its place. The columns whose values differ between rows come next, so you see what tells the rows apart, then the columns that hold one value in every row, with `stat_var` last. A dataset of several members adds a `part` column first, naming the part of the question each row answers, and judges which columns vary over all its rows.

The rows sort by the leading columns other than `value` and `time_period`, then by the columns that vary, then by `time_period`, so the years of each series read together. Each member of a dataset keeps its own rows, in the order of its members. Text sorts by Unicode code point and an empty cell sorts last. The ref and the digest name the file the server wrote, before the client reordered it.

The party, unit, method, source and variable names sit in `_label` columns, each beside the column of its codes:

```python
data = dfo.fetch(dataset)
print(data.to_arrow().schema.names)
```

A version made by an earlier release can lack the `_label` columns until DFO writes its named file, and its table then holds codes alone.

## Convert to pandas, polars, or Arrow

```text
['OECD Creditor Reporting System (CRS)']
32 32
```

```python
import pyarrow as pa

import dfo

data = dfo.search(
    "ODA disbursements from Germany to Nigeria for basic health care"
).fetch()

frame = data.to_pandas()  # needs development-finance[pandas]
print(frame.attrs["sources"])

lazy = data.to_polars().lazy()  # needs development-finance[polars]
table = pa.table(data)  # any library that reads the Arrow C stream
print(len(data), table.num_rows)
```

`to_pandas()` puts the provenance in `frame.attrs`: `sentence`, `citation`, `sources`, `attributions`, `licence`, `ref` as JSON, `complete`, and `missing`. A merge or a concat drops `attrs`, and the dataset keeps them. `to_arrow()` returns a `pyarrow.Table` with the provenance in its schema metadata. `pa.table(data)`, `polars.from_arrow(data)`, and DuckDB read the dataset through `__arrow_c_stream__`. `len(data)` is the row count. Iterating over `data` or indexing it, as in `for row in data` and `data["value"]`, raises a `TypeError` that names the conversions.

## Keep it, and check later for new data

`data.save(path)` writes one Parquet file that carries the provenance and the ref. `data.to_bytes()` returns the same file as bytes, for object storage or a database column. `dfo.load(path)` reads either back without the network, given a path or the bytes. `dfo.fetch(saved.ref, latest=True)` builds the newest version of the same readings, and comparing the two refs tells you whether anything changed:

```text
True
DatasetRef(1 member: spec_c14d454a126c9f4da0452d6fba7aa0b9 at cv_486647f9762600323bdcf6c3b81c62d4, exact)
```

```python
(dataset,) = dfo.search("ODA to Ethiopia from each donor in 2022").datasets
data = dfo.fetch(dataset)
data.save("ethiopia.parquet")

saved = dfo.load("ethiopia.parquet")
print(saved.ref == data.ref)

newest = dfo.fetch(saved.ref, latest=True)
if newest.ref != saved.ref:
    newest.save("ethiopia.parquet")
print(newest.ref)
```

Two refs are equal when they name the same datasets at the same versions, so `newest.ref == saved.ref` means the server holds no newer data. `dfo.fetch(saved.ref)` without `latest` returns the exact versions the ref names. A ref also travels on its own as JSON, through `data.ref.to_json()` and `dfo.DatasetRef.from_json(text)`, in a format the TypeScript client reads too.

`DatasetRef.from_json` and `dfo.load` read every format an earlier release wrote. `dfo.fetch` of a ref saved from `/api/v1` works where DFO kept the versions it names, which are those pinned or cited, and the ref of the result names the ids of `/v2`. For a version DFO did not keep it raises `NotFoundError`, and for a computed one `VersionUnavailableError`. `dfo.fetch(ref, latest=True)` reads the newest version of each dataset instead.

`latest="stored"` reads the newest version DFO has built, and builds one only for a dataset that has none. `data.stale` is then True when a check for newer data is due. It suits a page that must answer at once.

### Check for newer data

`dfo.stored_versions` asks which version of each dataset DFO holds as its latest. It reads the dataset's metadata and starts no build, so it suits a check that runs often. Save the check beside what you built, and compare it later:

```python
from pathlib import Path

Path("versions.json").write_text(dfo.stored_versions([data]).to_json())

built = dfo.StoredVersions.from_json(Path("versions.json").read_text())
changed = dfo.stored_versions([data]).changed_since(built)
print(changed)  # [] while DFO holds the same version
if changed:
    dfo.fetch(data.ref, latest=True).save("ethiopia.parquet")
```

`stored_versions` takes a list of specs, refs and Datasets, up to 64 datasets between them. `heads` maps each id to its latest version, or to None when the dataset has no version yet. `latest=True` has DFO check its sources before it answers, so use it in a step that must hold the newest data.

### When a version is gone

The server keeps a version's file for a limited time. `data.held_until` gives the earliest date any member can still be fetched without being pinned, and `data.pinned` is True when every member is kept without a limit. A member also carries `retention`, the server's value for its version: `temporary` (held until a date), `kept` (neither pinned nor dated) or `permanent`, which alone counts as pinned. A value the client does not list reads as `temporary` with no date, and a saved file does not keep it. A saved file keeps its rows whatever the server holds.

`dfo.fetch(ref)` reads an expired version from [the cache](settings.md#the-cache) when it holds a copy. Without one it rebuilds the version once, where DFO can make the same one again. When it cannot, it raises `VersionUnavailableError`. Fetch the newest version and keep that:

```python
import dfo
from dfo.errors import VersionUnavailableError

saved = dfo.load("ethiopia.parquet")
try:
    data = dfo.fetch(saved.ref)
except VersionUnavailableError:
    data = dfo.fetch(saved.ref, latest=True)
    data.save("ethiopia.parquet")
print(len(data))
```

## What a dataset holds

- `sentence`: what the data shows, as the version's title. It names the measure, and the years and the unit are in the `time_period` and `unit_label` columns.
- `members`: one per dataset, each with its `spec`, `content_version`, `cite_as`, `citation` and `parts`, the words of the question it answers. A computed member also has `inputs`, the version each input was read at, and `resolved_periods`, the periods its relative ones settled on.
- `ref`: the exact versions, to fetch the same rows again.
- `cite_as`: the permanent link to cite the version by, or None for a dataset of several members.
- `citation`, `sources` and `licence`: the sources to cite and their terms. `citation.text` cites the data in one line, and `citation.sources` holds each source's label, licence, URL and publisher, and its `attribution`, the text the publisher asks to be cited by. A version built before DFO recorded them has an empty text and no attribution. `dfo.cite` returns the same citation with a permanent URL.
- `warnings`, `departures`, `requested_operations`, and `assumptions`: how the data differs from the question and what Search assumed. The last three come from the parts `answer.fetch()` fetched, and are empty for any other fetch.
- `complete` and `missing`: whether every part of the question has a member, and the parts a partial fetch left out.
- `held_until` and `pinned`: how long the server keeps the versions.
- `fetched_at`: when the data left the server, as a UTC `datetime`, or None when a saved file holds no time.
- `stale`: whether a fetch with `latest="stored"` read a version due a check for newer data, or a file an earlier release saved came from its cache.
- `question`: the question the data answers, when it came from `answer.fetch()`, else None.
- `layout_version`: the column set, `frame` for a fetch. A file an earlier release saved can hold another.

The saved file keeps the provenance in the Parquet key-value metadata, under these keys. Each value is UTF-8 text, and a key marked optional is left out when the dataset has no value for it:

- `dfo.format_version`: the saved format, as plain text. A fetch writes `4`. Files from earlier releases hold `1` for a dataset of dataset versions, `2` for a derived dataset, and `3` for a derived dataset with a partitioned ranking.
- `dfo.sentence`: the dataset's sentence, as plain text.
- `dfo.citation`: the citation, as a JSON object.
- `dfo.sources`: the sources, as a JSON array of strings.
- `dfo.licence`: the licence, as plain text.
- `dfo.dataset`: a JSON object of the rest: each member's citation, the warnings, departures, requested operations and assumptions, `complete`, `missing`, `held_until`, `pinned`, `stale`, `layout_version`, and the row count of each member.
- `dfo.ref`: optional, the ref as `ref.to_json()` writes it. A bundle of `/api/v1` opened from a folder has none.
- `dfo.question`: optional, the question, as a JSON string. Added in 0.2.0.
- `dfo.fetched_at`: optional, when the data left the server, as a JSON string `YYYY-MM-DDTHH:MM:SSZ`. Added in 0.2.0.
- `dfo.retention`: written with `dfo.ref`, each member's retention, as a JSON array of `{"pinned", "held_until"}`, one per member in order. A file without it reads every member as pinned when `pinned` is true, and with both None otherwise. Added in 0.3.0.
- `dfo.version_parts`: optional, the words of the question each member answers, as a JSON array of one array of strings per member, in order. A file without it reads every member's `parts` as empty.
- `dfo.version_facts`: optional, what DFO states of each member's version, as a JSON array of one object per member with `cite_as`, `inputs`, `resolved_periods` and `party_totals_left_out` where they apply.
- `dfo.attributions`: optional, the `publisher` and `attribution` of each source, as a JSON object of `citation`, one object per source, and `member_citations`, one such array per member.
- `dfo.left_out`: a derived dataset only, the series its steps left out, as a JSON object of `series` and `complete`.
- `dfo.steps`: a derived dataset only, its steps, as a JSON array of `verb`, `by` and `limit`. A step of a ranking split by `per` also holds `per`, a list of columns, and only a format 3 file may hold it.
- `dfo.party_totals_left_out`: a file of `/api/v1` data only, the party totals the fetch left out, as a JSON array of entries with `spec_id`, `role`, `entities`, and `provenance` and `kept_in` where they apply. A derived dataset's entries name its readings' spec ids, in the order of its readings. Added in 0.2.0.

`dfo.load` reads each key back, `question` and `fetched_at` included, and writes a loaded file back in the format it had. A 0.1.0 client ignores the keys added in 0.2.0, and a 0.2.0 client the key added in 0.3.0.

`dfo.load` also opens a bundle downloaded from the website: the ZIP, the folder it extracts to, or its `datapackage.json`. It checks each file against its hash before it reads the data, and raises `dfo.errors.BundleError` when a file is missing or its bytes differ. `dfo.load(path, limits=dfo.types.BundleLimits(...))` changes the size bounds it enforces on a bundle.

## Next

- [Compute a figure](compute.md) covers rankings, shares and growth.
- [Wait for a large build](long-builds.md) covers deadlines and cancelling while a big table builds.
