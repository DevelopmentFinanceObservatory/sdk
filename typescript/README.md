# @developmentfinance/client

Ask the Development Finance Observatory a question in words and get the data that answers it, with its sentence, source and version.

```bash
npm install @developmentfinance/client
```

The package is ESM only. It runs on Node 22.18 and later, Bun, Deno, Workers, and browsers. [Use it in a web app](#use-it-in-a-web-app) covers the browser limits. `toArrow` needs the optional `apache-arrow` package (`npm install apache-arrow`).

### Imports

The package root holds what Python's `dfo` holds at its top level: `Client`, `Answer`, `Dataset`, `DatasetRef`, `Provenance`, `StoredVersions`, `Spec`, `analysis`, `load`, `latestYear`, `VERSION`, and `ClientOptions`. Five subpaths hold the rest:

- `@developmentfinance/client/errors`: every error and warning, with `isDfoError` and the types their fields carry, as Python's `dfo.errors` holds them.
- `@developmentfinance/client/types`: what answers, datasets, cards, shares and lookups contain, the options each call takes, and the helpers that read parts, members and specs, such as `specRoles`, `partFacts` and `isDerived`. Python keeps these in `dfo.types`.
- `@developmentfinance/client/wire`: the wire types generated from the OpenAPI document of `/v2` at the apis revision recorded in the SDK’s `contract/SOURCE`, such as `DatasetCreateRequest` and `NameLookup`.
- `@developmentfinance/client/arrow`: `toArrow`.
- `@developmentfinance/client/package.json`: the package manifest.

## Ask a question and get the data

```text
Germany's net disbursements (bilateral flows) to Nigeria for official development assistance, 1960 to 2025. Current US dollars · OECD DAC2a.
  Fetch: answer.fetch()
66 time_period, financingProvider_label, financingRecipient_label, value
66
```

```ts
import { Client } from "@developmentfinance/client";
import { toArrow } from "@developmentfinance/client/arrow";

const client = new Client();
const answer = await client.search("ODA from Germany to Nigeria");
console.log(String(answer));

const data = await answer.fetch();
console.log(data.rowCount, data.columns.slice(0, 4).join(", "));
const table = await toArrow(data);
console.log(table.numRows);
```

`String(answer)` is Search's sentence and the next call to make. `answer.fetch()` builds the table and returns a `Dataset`: `rowCount`, `columns`, `toRows()` for plain objects, `toArrow(data)` for an Arrow table, `toBytes()` for one Parquet file that the Python client's `dfo.load` reads, and on Node `save(path)` to write that file. The file keeps the provenance: the sentence, the citation, the licence, the ref, the question when the data came from an answer, and the time the data left the server, which the dataset also holds as `question` and `fetchedAt`. `data.licence` joins the sources' licences, and each of `data.citation.sources` names its own `licence`. Every table comes in reading order. The columns start with the year, the provider, the recipient, the subject, the purpose, the value, the unit, the flow type, and the source, as the table holds them, then the columns whose values tell the rows apart, then those that hold one value throughout. `time_period` holds text, such as `"2022"`. `stat_var` comes last, and `part` comes first when several members stack, and holds the words of the question each row answers, as `member.parts` does, or each member's sentence where two members answer the same words; readings of one dataset share a member. The rows sort by those columns, with each series' years together. Without a key the client calls the API anonymously. See [Keys and base URL](#keys-and-base-url) for keys and configuration, and [Upgrade from 0.11](docs/settings.md#upgrade-from-011) for what a program written for an earlier release has to change.

`client.share` publishes a line chart of the data at a public URL that anyone with the link can open, and follows new data. Publishing on `developmentfinance.org` needs an API key:

<!-- docs-check: skip: needs an account key -->

```ts
const chart = await client.cards.line(data, { title: "German ODA to Nigeria" });
const share = await client.share(chart, { latest: true });
console.log(share.url); // https://developmentfinance.org/s/k3Qx8vTa
```

[Compute a figure](docs/compute.md) covers rankings, shares and growth, and [Cards and shares](docs/shares.md) covers cards, snapshots, and what a share showed on a date.

## Choose a reading

A part of a question can have several readings. The answer then lists them, and `fetch` stops with an `IncompleteAnswerError` until you choose:

```text
Answered 1 of 2 parts of your question.
  answered "health spending": Kenya's health expenditure per capita in international dollars, 2000 to 2023. World Development Indicators.
  missing  "education spending": 2 readings
    [0] Kenya's percent of nominal GDP spent on education, 1971 to 2025. World Development Indicators
    [1] Kenya's percent of total government expenditure on education, 1980 to 2025. World Development Indicators
  Choose: (await answer.choose(0)).fetch()
  Or take the answered part: answer.fetch({ partial: true })
Kenya's health expenditure per capita in international dollars, 2000 to 2023. World Development Indicators. Kenya's percent of nominal GDP spent on education, 1971 to 2025. World Development Indicators.
  Fetch: answer.fetch()
2 [ 'health spending' ] [ 'education spending' ]
```

```ts
import { Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("health spending and education spending in Kenya");
console.log(String(answer));

const chosen = await answer.choose(0);
console.log(String(chosen));

const data = await chosen.fetch();
console.log(data.members.length, ...data.members.map((member) => member.parts));
```

`choose` takes the option's index, its label, or its line as `String(answer)` prints it, such as `"Kenya's percent of nominal GDP spent on education, 1971 to 2025. World Development Indicators"`, and returns Search's answer for that reading. When several parts await a choice, name the part: `answer.choose(0, { part: "education spending" })`. A label or part that names nothing raises `InvalidRequestError` with the code `choice_invalid`, the nearest match and the valid choices. `answer.gaps` holds the same choices as data, for a page that draws its own buttons. Each gap's `options` carry a `label`.

Search states more about each part than its reading. `answer.facts` holds one entry per part, in the order of `answer.parts`, and each has typed fields:

```ts
const [facts] = answer.facts;
console.log(facts.assumptions?.map((item) => item.text));
console.log(facts.departures.map((item) => item.code));
console.log(facts.operations.map((item) => item.phrase));
console.log(facts.warnings.map((item) => item.message));
```

`assumptions` lists what Search assumed to read the part, and is undefined when the part holds no list. `departures` lists how the reading differs from the question, `operations` the computations the question asked for that Search does not run, and `warnings` the part's own. A candidates part also has `readingAssumptions`, a map from each reading's `spec_id` to its assumptions. Every part's facts also hold `sources`, the sources its answer can read from, as the next section shows. An item that lacks a required member is dropped. `partFacts(part)` reads a single part and gives the same result. A part in `answer.parts` types only the members the client checks, its `status` and the reading or refusal it names, and every other member as `unknown`. The schema types are in `@developmentfinance/client/wire`.

## Read a part from another source

A part's sources are the datasets that can answer that part. Each part lists the sources its answer can read from in `answer.facts[i].sources`, one `PartSource` each. "ODA to Kenya in 2022" reads OECD DAC2a, and the CRS and IATI publish the same quantity:

```ts
const oda = await client.search("ODA to Kenya in 2022");
for (const row of oda.facts[0]!.sources) {
  console.log(row.key, row.current ? "current" : (row.reason ?? row.status));
}

const crs = await oda.follow("provenance/OECDCreditorReportingSystem");
console.log(crs.sentence);
```

```text
provenance/OECDDAC2A current
provenance/OECDCreditorReportingSystem offered
provenance/OECDDAC1 role_not_published
provenance/OECDDAC2B no_counterpart
dataset/InternationalAidTransparencyInitiative offered
Net ODA disbursements to Kenya from 74 providers in 2022. Current US dollars · OECD Creditor Reporting System (CRS). Assumed: every provider.
```

`follow` takes the row's `key` or its exact `label` and returns Search's answer, with no model call. The other parts keep their answers. An index into the part's `sources` also names a row, but it holds only within the answer it came from, since another search can list the rows in another order, so a script names the row by its key. Without `part`, `follow` reads the only part with a row to follow. In a question of several parts, name the part by its index or its words: `answer.follow("provenance/OECDCreditorReportingSystem", { part: "gross ODA" })`. A row's `caveats` holds codes for how that source's figures differ, such as `overlapping_reporters`, and `measureLabel` names the measure of a row that shows another one than the part. `String(answer)` lists the rows to follow. Following the current row or a greyed one throws `InvalidRequestError` with the code `choice_invalid` before any request. A greyed row's `reason` says why its source cannot answer.

`answer.facts[i].alternatives` lists every other reading Search offers for a part, such as another measure or unit. Each `Alternative` has a `relation`, an `axis` and a `label`, and `answer.follow(alternative)` reads the part that way.

## Narrow a fetch

`client.fetch(dataset, options)` builds one of the answer's readings with a narrower window, other places, a fixed facet, or another currency. DFO stores the changed reading as a dataset of its own and builds that one:

```ts
import { Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("ODA from Germany to Nigeria");
const [dataset] = answer.datasets;
if (dataset === undefined) throw new Error(`Search found nothing to fetch:\n${answer}`);

const recent = await client.fetch(dataset, { window: [2015, 2020] });
const ghana = await client.fetch(dataset, { entities: { recipient: ["country/GHA"] } });
```

`client.edit(dataset, options)` takes the same `window`, `entities`, `facets`, `currency`, `priceBasis`, `baseYear` and `partyTotals`, stores the changed dataset, and returns its id without building it. The roles are `provider`, `recipient` and `place`; `origin` and `destination` name the first two as well. `null` drops a role, and a dataset whose provider or recipient is dropped holds a row for each one, without group totals unless `partyTotals` or the dataset keeps them. A dataset of one variable holds the totals. `answer.fetch` takes the same options, changes every reading, and stacks the readings in one table.

The options work as follows:

- `window` is `"all"`, `"latest"`, or `[startYear, endYear]`, with years from 1000 to 2200. One year is `[2020, 2020]`.
- `entities` rebinds a role to the dcids it names: `place` for the place a measure is about, `provider` and `recipient` for a flow, as here. A GDP reading narrows to two countries with `{ entities: { place: ["country/NGA", "country/GHA"] } }`. A role you leave out keeps its places. It also takes a node, a member or a found `Match` from `client.lookup`, as [Look up names and codes](#look-up-names-and-codes) shows.
- `facets` binds an axis, such as `{ provenance: "provenance/OECDCreditorReportingSystem" }`.
- `currency`, `priceBasis` and `baseYear` convert amounts, as in `{ currency: "EUR", priceBasis: "constant", baseYear: 2022 }`. The `unit_label` column states the unit of each row, and an answer lists the units Search offers for a part among its alternatives on the axis `unit`.
- `partyTotals: true` keeps the rows of totals such as "DAC countries" beside their members, and `false` leaves them out.

The client checks the form of each option before any request, and DFO checks the rest. A role the dataset does not take is refused when the edited dataset is built. An option the call does not take raises `InvalidRequestError` with `invalid_argument` and names the nearest one, so `party_totals` points you to `partyTotals`. A narrowing that holds no data returns an empty `Dataset` with an `empty_result` warning.

A table has a `_label` column of names beside each code column. `data.memberBytes(index)` returns one member's Parquet file as the server wrote it.

Party totals change the sum. A dataset that splits a flow by donor, as "ODA to Ethiopia by donor" does, leaves them out unless `partyTotals` is true. A dataset that names the recipient and says nothing of the donor can hold the group rows its source publishes, and `partyTotals: false` leaves them out, with a row for each donor:

```ts
import { Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("ODA to Ethiopia in 2022 by donor");
console.log(String(answer));

const [dataset] = answer.datasets;
if (dataset === undefined) throw new Error(`Search found nothing to fetch:\n${answer}`);
const members = await client.fetch(dataset);
const withTotals = await client.fetch(dataset, { partyTotals: true });
console.log(members.rowCount, withTotals.rowCount);

const kinds = (await withTotals.toRows()).map((row) => row["financingProvider_party_kind"]);
console.log(kinds.filter((kind) => kind === "total").length);
```

`financingProvider_party_kind` tells the rows apart: `party` for one donor, `total` for a group, and `residual` for an amount the source gives to no single donor. The answer's note says no donor was named, so it covers every donor, which is the reading wanted here. `answer.fetch({ partyTotals: true })` returns the same table and repeats that note as a `SearchWarning`. `client.fetch(dataset)` fetches the reading you have already read, and issues no `SearchWarning`.

`data.partyTotalsLeftOut` names the totals each table leaves out, one `PartyTotalsLeftOut` per member that leaves any out, with their ids in `entities` and names in `labels`. `String(data)` counts the totals on its `Party totals left out` line, and `data.toBytes()` keeps them.

## Stop a call

Every call that goes to the server takes a `signal` and a `timeout` in milliseconds. The `timeout` bounds the whole call, retries and downloads included, and replaces the client's `timeout` option for that call. With neither set, `search` stops after 60 seconds and `fetch` waits as long as the build takes. The client's `attemptTimeout` bounds each request attempt, which is retried up to `maxRetries` times. [Settings](docs/settings.md) lists every limit and its default.

```text
TimeoutError
DfoTimeoutError deadline_exceeded
```

```ts
import { Client } from "@developmentfinance/client";
import { DfoTimeoutError } from "@developmentfinance/client/errors";

const client = new Client();

try {
  await client.search("GDP of Kenya", { signal: AbortSignal.timeout(50) });
} catch (error) {
  if (error instanceof DOMException) console.log(error.name);
}

try {
  await client.search("GDP of Kenya", { timeout: 50 });
} catch (error) {
  if (error instanceof DfoTimeoutError) console.log(error.name, error.code);
}
```

An aborted signal rejects with its own `reason`, untouched. A `timeout` raises `DfoTimeoutError` with the code `deadline_exceeded`. A fetch stopped either way leaves its build running on the server, and the same fetch made again joins it.

`onProgress` takes a function that receives a `BuildProgress` each time the server reports on a build, at least every 5 seconds: `dataset`, `rowsWritten`, and `rowsEstimated`, null until the server has an estimate. A version DFO has built already reports nothing:

```ts
const [gdp] = (await client.search("GDP of Kenya")).datasets;
if (gdp !== undefined) {
  await client.fetch(gdp, {
    onProgress: ({ rowsWritten, rowsEstimated }) => console.log(rowsWritten, rowsEstimated),
  });
}
```

## Keep a dataset and refresh it

`data.ref` names the exact versions a dataset holds. Save it as JSON, and `client.fetch(ref)` returns those versions again. `{ latest: true }` builds the newest version of the same reading, and `ref.equals` tells you whether the data changed. A member also carries `retention`, the server's value for its version: `temporary` (held until `heldUntil`), `kept` (neither pinned nor dated) or `permanent`, which alone counts as `pinned`. A value the client does not list reads as `temporary` with no date, and a saved file does not keep it:

```text
<Dataset GDP in Kenya
  Source: World Development Indicators
  Version: cv_bb1557f184578d0d43eec1686a3ccd68 (exact), held until 29 January 2027, not pinned
  Rows: 66, time_period as text, such as "2022" or "2021/2022"
  Keep: JSON.stringify(data.ref) · newest later: client.fetch(data.ref, { latest: true })>
DatasetRef(1 member: spec_db09a5353a8c94c8c97cb9a02f4aac81 at cv_bb1557f184578d0d43eec1686a3ccd68, exact)
unchanged
```

```ts
import { Client, DatasetRef } from "@developmentfinance/client";

const client = new Client();
const data = await (await client.search("GDP of Kenya")).fetch();
console.log(String(data));
const saved = JSON.stringify(data.ref);

const ref = DatasetRef.fromJSON(saved);
console.log(String(ref));
const newest = await client.fetch(ref, { latest: true });
console.log(newest.ref.equals(ref) ? "unchanged" : "new data");
```

`equals` compares the ids and versions as written. `sameData` also follows a version DFO moved to another id. The ref format is shared with the Python client, so a ref saved by one reads in the other. A ref holds its reading whole, so a fetch of one refuses `window`, `entities`, `facets`, a conversion and `partyTotals`. A version the server can no longer build raises `VersionUnavailableError`, and `{ latest: true }` fetches the current one. `{ latest: "stored" }` reads the newest version DFO has built without starting a build, and `data.stale` is true when a check for newer data is due. A ref saved from `/api/v1` fetches the version DFO kept for each one it names. `data.citeAs` is the permanent link to cite a version by, and a computed member lists the version of each input in `inputs` and the periods it settled on in `resolvedPeriods`. [Use DFO in a data pipeline](docs/pipelines.md) builds the whole loop: search by series code, pin, refresh, link a reading, record provenance, and test offline.

## Save the rows and read them back

`data.toBytes()` gives the dataset as one Parquet file, with its provenance and ref under `dfo.*` keys, and `Dataset.fromBytes(bytes)` reads it back, in Node or in a browser. On Node, `data.save(path)` writes the file and `load(path)` reads it. The Python client's `dfo.load` reads the same file, and this client reads a file Python's `data.save` wrote. The loaded dataset prints, converts and saves as the one that wrote it did, and its `provenance` and `ref` come back equal:

```text
true 66
<Dataset GDP in Kenya
  Source: World Development Indicators
  Version: cv_bb1557f184578d0d43eec1686a3ccd68 (exact), held until 29 January 2027, not pinned
  Rows: 66, time_period as text, such as "2022" or "2021/2022"
  Keep: JSON.stringify(data.ref) · newest later: client.fetch(data.ref, { latest: true })>
```

```ts
import { Client, Dataset, load } from "@developmentfinance/client";

const client = new Client();
const data = await (await client.search("GDP of Kenya")).fetch();
const again = await Dataset.fromBytes(await data.toBytes());
console.log(again.ref.equals(data.ref), again.rowCount);

await data.save("kenya-gdp.parquet");
console.log(String(await load("kenya-gdp.parquet")));
```

A file of several members holds them in one table, `part` first, so `memberBytes` throws `InvalidRequestError` (`invalid_argument`) on a loaded dataset, and `client.fetch(data.ref)` fetches each member's own file. Bytes that hold no saved dataset throw `BundleError` (`not_a_bundle`). This client reads the files `data.save` wrote. A bundle downloaded from the website opens with the Python client's `dfo.load`. A damaged or later-format provenance throws `FormatError`. A file Python saved from a website bundle's folder names no version, so its `fetchedAt` is null and `data.ref` throws `InvalidRequestError` (`ref_unavailable`). In a browser, `load(path)` throws `InvalidRequestError` (`invalid_argument`), so read the file's bytes with `Dataset.fromBytes`.

## Save an answer and revive it

`JSON.stringify(answer)` writes the answer, and `Answer.fromJSON(value, client)` reads it back, so a choice can arrive in a later request:

```text
Answered 0 of 1 part of your question.
  missing  "government education spending": 2 readings
    [0] Kenya's percent of total government expenditure on education, 1980 to 2025. World Development Indicators
    [1] Kenya's percent of nominal GDP spent on education, 1971 to 2025. World Development Indicators
  Choose: (await answer.choose(0)).fetch()
Kenya's percent of total government expenditure on education, 1980 to 2025. World Development Indicators.
  Fetch: answer.fetch()
```

```ts
import { Answer, Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("government education spending Kenya");
const saved = JSON.stringify(answer);

const revived = Answer.fromJSON(saved, client);
console.log(String(revived));
const chosen = await revived.choose(0);
console.log(String(chosen));
const data = await chosen.fetch();
```

An answer to a search by series codes holds them, one per part. `toJSON()` writes `format_version` 4, which the Python client reads too. `fromJSON` holds a frozen copy of the value it reads, so an edit to that value afterwards changes neither the answer, `toJSON()` nor what `follow` posts. Formats 1 to 3 hold answers of `/api/v1`, and `fromJSON` refuses them with `FormatError`. Ask the question again.

`fromJSON` checks that the JSON is well formed. It cannot tell whether it came from Search. `choose` and `fetch` post what the answer holds, so a forged answer can send any dataset id or question to the API under your key. With a public-tier key that costs quota, as a question route does, so rate-limit both per visitor. With a key scoped beyond the public tier, keep the answer on the server under a random id and send the page the id. See [Use it in a web app](docs/web-apps.md) for the server-side version.

## Compute a ranking, a share or a growth rate

`analysis` describes a calculation, and `client.fetch` has DFO run it. The result is a dataset with its own id, citation and ref:

```ts
import { analysis, Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("ODA to Ethiopia from each donor, 2015 to 2022");
const [donors] = answer.datasets;
if (donors === undefined) throw new Error(`${answer}`);

console.log(`${await client.fetch(analysis.rank(donors, { period: 2022, limit: 5 }))}`);
console.log(`${await client.fetch(analysis.shareOf(donors, { by: "provider" }))}`); // per cent
```

[Compute a figure](docs/compute.md) covers the nine operations, chained steps, and what a step leaves out.

## Look up names and codes

`client.lookup.resolve` turns names into the nodes of DFO's graph, up to 25 names in one call. It returns one `Match` per name, in the order given:

```ts
import { Client } from "@developmentfinance/client";

const client = new Client();
const [nigeria, congo, germny] = await client.lookup.resolve(["Nigeria", "Congo", "Germny"]);
console.log(`${nigeria}\n${congo}\n${germny}`);
```

A name that fits one node is `found`, and `match.node` holds its `id`, `kind` and `label`. A name that fits several is `ambiguous` and lists them in `match.choices`. One DFO does not know is `not_held`, with the nodes of a similar name in `match.nearMatches`. A name can mean a place, an organisation, a group or a code of a code list, so check `node.kind` when the name is a common word.

`entities` and the `keep` of a filter step take a found `Match` in place of its id, and refuse any other before any request:

```ts
if (nigeria?.status !== "found") throw new Error(`${nigeria}`);
const answer = await client.search("ODA from Germany by recipient, 2015 to 2022");
const data = await answer.fetch({ entities: { recipient: [nigeria] } });
```

For an ambiguous name, pick one of `choices` and pass it: `congo.choices[0]` is a node, which `entities` takes too.

`client.lookup.node(id)` describes one node. `client.lookup.members(id)` lists the members of a group, from every page of the listing:

```ts
const members = await client.lookup.members("EuropeanUnion");
console.log(`${members}`);
const union = await answer.fetch({ entities: { recipient: members.items } });
```

`gaps` names what the listing lacks, and is empty when it is complete. `relation: "child"` lists the nodes below one, `"code"` the codes of a code list, `"variable"` its variables and `"dataset"` its datasets. `asOf` reads the members of a group on a date, for a group whose source states dates.

`client.lookup.errorCode` explains one of DFO's own error or warning codes, as a `Code` with its `code` and `definition`:

```ts
console.log(`${await client.lookup.errorCode("role_incompatible")}`);
```

`statVars` lists every StatVar DFO Search serves, about 213,000. It returns a `StatVars` whose `items` hold one `StatVar` each, in dcid order, with its `dcid`, `name`, the origin groups serving it in `origins` (`dfo`, `data_commons` or `un`), the Datasets holding it in `datasets`, and their sources in `sources`. `origin`, `source` and `dataset` narrow the list, and combine:

```ts
const statVars = await client.lookup.statVars();
console.log(`${statVars}`);
const debt = statVars.items.filter((statVar) => /debt service/i.test(statVar.name ?? ""));
console.log(debt.length, `${debt[0]}`);

const ours = await client.lookup.statVars({ origin: "dfo" });
console.log(ours.total, ours.builtFrom);
```

The client reads the whole list as one Parquet file of about 5 MB. Each call downloads the file, and the client keeps the newest one it read and skips decoding bytes whose sha256 it holds. Concurrent calls share one request, which an aborted or timed-out call leaves running for the others. The filters run on that list, so a filtered list never disagrees with the whole one. `complete` says whether `items` holds every StatVar the filters keep, and `total` counts them, or is null when the list is not complete. `complete` is false when the server marks the list incomplete. An `origin` the deployment does not serve gives no items, `complete` false and the gap `origin_not_served` in `gaps`. A filtered list carries the whole list's gaps, such as `labels_not_held`, which says some StatVar has no name. A `source` or `dataset` DFO does not hold throws `NotFoundError` with the code `node_not_held` and the nearest one it holds. One it holds with no StatVars gives an empty, complete list. `builtFrom` names the builds the list was read from.

## How cards and shares are stored

Cards and shares are components of the `/v2` API, and an edit needs the key or guest token that made them. An edit of a page sends the page's current version, and DFO refuses one that a later change overtook. `shownFrame(share, { asOf })` reads the exact version a slot drew. `keep(data)` creates an unpublished source card, and `cite(data)` returns the citation text and the version's permanent URL. `cite` needs an account key: a guest's call rejects with `AuthenticationError`. `pin` creates a citation too, which makes the version permanent. `fileUrl` links to the version's file and keeps nothing, so the link works for as long as DFO holds the version. Charts accept fixed and rolling windows. Use `select` to bind frame columns to values, and set the comparison period on a stat card to draw a change.

If an item of the page would still have no fixed revision after `snapshot(share)`, the server returns `request_invalid` before saving a page revision. Every item counts: notes, withdrawn and unpublished items, and the items of an inner page held at a fixed revision.

Cards and pages have `comp_` ids, and `dataUrls` point to CSV. A page's URLs name it by an eight-character code, and `share.id` is its `comp_` id. A live CSV URL follows its numbered page slot when cards are replaced. An empty slot returns not found, and a withdrawn page stops serving the file. A snapshot CSV URL names the saved drawing. The CSV and the Parquet file hold the same values in the columns they share, and only `stat_var` differs: the Parquet file writes it with `dcid:` in front. The CSV can also have `stat_var_label`, the variable's name, which the Parquet file never has.

Each call works within one `timeout`, which covers all its requests and the waits between retries. `unshare` succeeds when the page is already withdrawn. `cards`, `keep`, and `cite` take a dataset version. A frame DFO computed for an analysis, as a file saved by an earlier release can hold, rejects with `invalid_argument` before any request.

`share(cards, { latest: true, replace: page })` reads the page first and rejects with `share_not_replaceable` when it is not live, as a snapshot or an empty page is, before it writes anything. The page itself says whether it is live, so its `Share`, URL and id all work. A snapshot of an unpublished card, such as one `keep` made, rejects with `invalid_argument` before the page is made. An error after the page is made names the page's id and URL. A `snapshot` whose page is fixed before a later read fails says `DFO fixed the page <id> at <url> as a snapshot before this error.`

Each `share` call without `replace` makes a new page, even for cards shared before. The client sends one random `Idempotency-Key` with each component it creates and repeats it on every retry of that create, so a reply lost in transit still leaves one page. When a create fails and DFO may have done the work on any of its attempts, the error says that a page may exist, and another `share` call sends a new key and makes a second one. `GET /v2/components?owner=me` lists the components the caller owns, the pages among them.

A live page shows a published copy of each card, which follows new data. A snapshot made with `latest: false` saves the cards you own as they are, and DFO saves any other card as a copy that you own. `unshare` withdraws both kinds of copy with the page when it takes the `Share` that `share` or `snapshot` returned, since the `Share` holds their ids. Pass it to `replace` too, and the copies of the cards replaced earlier are withdrawn with the rest. A copy you placed on another page is withdrawn there too, and a withdrawal is permanent. The ids last as long as the `Share` object. A `Share` saved as JSON or cloned loses them, and `unshare` then withdraws the page alone. When a copy cannot be withdrawn, `unshare` tries the others, then rejects with one error that names every id left.

Given a URL or an id, `unshare` withdraws the page alone, and its copies stay published. To withdraw them too:

1. Before you take the page down, read `GET /v2/components/{id}`, then `GET /v2/components/{id}?revision=n` for each `revision` its `revisions` lists, and keep the ids in every `items`. Each `replace` makes new copies and leaves the earlier ones published, so the current `items` alone can miss some. A withdrawn page answers 410 for every revision, and `GET /v2/components?owner=me` does not say which page a copy was made for.
1. Call `unshare` with the URL.
1. For each id you kept, except cards you made yourself and cards another page shows, read `GET /v2/components/{id}` and send `DELETE` to the same URL with its `ETag` in `If-Match`.

When `share` fails after it has made copies, the error names the ids the client knows. If any attempt at a create got no reply, a reply the client could not read, or a server error, DFO may hold a copy or page whose id the client never saw, whatever the last attempt answered. The error then says so. When `replace` or `snapshot` may have changed its page, the error names the page, so read it before you withdraw a copy. A create refused with a problem that carries `current` means DFO stored the component but could not draw it, so the client counts that create as one that may have landed, and a `share` that then fails says DFO may hold a copy whose id the client never saw. A component made with a key or guest token is listed at `GET /v2/components?owner=me` and withdrawn with the same credential, or with the account's key once a guest's components have moved to an account. One made without either has no owner and cannot be withdrawn. Before you withdraw copies, check that no page shows them, since DFO may have published the page before the error.

A sign-in changes the caller, and a key sent before it is new after it. When a guest signs in during a call, let the call finish with the guest's token, so its retries repeat the key as the same caller. The code `subject_inactive` (410) says that the guest's components are moving to the account, or that the account was deleted. Read `GET /v2/components?owner=me` with the account's token, and create the component again only once the move has finished and the component is not there.

`dataUrls` has no URL for a slot that shows a note, nor for a snapshot's slot whose card is unavailable, so a position in it can differ from the slot's number. To address slot n, use `client.fetch(share, { slot: n })`, match the `slot` value each URL carries, or on a live page read `<share.url>/data.csv?slot=n`.

## Errors

A refusal, a failed connection, a passed deadline, or a response the client cannot read raises a `DfoError`. Its message ends with the code, and with the trace id when there is one, `[code trace=id]`. Quote both when you report a fault:

```text
NotFoundError code_not_found
No registry entry exists for code 'no_such_code'. [code_not_found trace=a44dc8b1e0624e1aab2e7e3b9739492a]
```

```ts
import { Client } from "@developmentfinance/client";
import { NotFoundError } from "@developmentfinance/client/errors";

const client = new Client();
try {
  await client.lookup.errorCode("no_such_code");
} catch (error) {
  if (!(error instanceof NotFoundError)) throw error;
  console.log(error.name, error.code);
  console.log(error.message);
}
```

Branch on the class, or on `error.code` for one case. The bracket's text may change between releases, so read `error.code` and `error.traceId` in code. Each error also carries `status`, `detail`, `traceId`, `retryable` and `retryAfterMs`. `isDfoError(error)` recognises one from any copy of the package.

| Class                     | Raised when                                                                                                    |
| ------------------------- | -------------------------------------------------------------------------------------------------------------- |
| `InvalidRequestError`     | An argument breaks a rule, or DFO refused the request. The message names the valid values                      |
| `IncompleteAnswerError`   | You fetch an answer with a part that has no reading. `gaps` lists them                                         |
| `DeclinedError`           | You fetch an answer Search declined. `answer.reason` says why                                                  |
| `NotFoundError`           | A dataset, place, code, version or share is unknown                                                            |
| `VersionUnavailableError` | A ref's version can no longer be built. `newestVersion` names the current one                                  |
| `AuthenticationError`     | The key is malformed, unknown, revoked, or expired, or the credentials file is broken                          |
| `PermissionDeniedError`   | The key lacks a scope, or did not make the card or share                                                       |
| `RateLimitError`          | Too many requests. `retryAfterMs` says how long to wait                                                        |
| `QuotaExceededError`      | The day's allowance of pins, cards, or shares is spent, or the hour's or day's model spend for new questions (`allowance_exhausted`). `retryAfterMs` names the reset |
| `DfoTimeoutError`         | A `timeout` passed (`deadline_exceeded`)                                                                       |
| `NetworkError`            | The connection failed                                                                                          |
| `ServerError`             | The server failed or a download did not verify. A retryable failure is retried before you see it               |
| `ContractError`           | A response the client cannot act on. Upgrade the package                                                       |
| `BundleError`             | `Dataset.fromBytes` or `load` read bytes that hold no saved dataset (`not_a_bundle`)                           |

`client.lookup.errorCode(code)` explains one of DFO's own error or warning codes, and rejects with `NotFoundError` (`code_not_found`) for a code its registry does not hold, such as `dataset_unknown`. The client raises these itself: `answer_declined`, `answer_incomplete`, `base_url_invalid`, `choice_invalid`, `contract_violation`, `credentials_file_invalid`, `credentials_file_unreadable`, `deadline_exceeded`, `digest_mismatch`, `download_failed`, `header_invalid`, `insecure_transport`, `invalid_argument`, `key_empty`, `key_invalid`, `network_error`, `not_a_bundle`, `profile_not_found`, `profile_without_key`, `ref_unavailable`, `refusal_without_code`, `response_too_large`, and `unexpected_response`. Every DFO client shares its client codes, so some codes appear in the types of a client that never raises them.

Some faults raise other errors. An aborted call rejects with its signal's `reason`. A `strict` fetch throws its first `SearchWarning` or `DataWarning` in place of passing it to `onWarning`.

`DatasetRef.fromJSON`, `Answer.fromJSON` and `Dataset.fromBytes` throw a `FormatError` for stored data in the wrong format. `FormatError` is a `DfoError` whose `code` equals its `reason`: `format_invalid`, `definition_spec_id_mismatch` or `repeated_spec_id`. Its `reason` and `pointer` name the fault. In a browser, `new Client()` throws an `InvalidRequestError` (`invalid_argument`) for a secret key from `apiKey`, as the first request does for one in `headers` or from `headerProvider`.

## Use it in a web app

A page shows data a data step built, with no server code, by reading a pinned ref with `client.fetch(ref)` or a live share's data URL with `fetch`. [Put data on a page](docs/web-apps.md#put-data-on-a-page) gives the calls, the routes a browser may call, and what each caches.

For questions a reader asks, run the client on your server and keep the key there. [Answer a question from a page](docs/web-apps.md#answer-a-question-from-a-page) builds a route that stops under the platform's time limit and joins the build when the page posts again.

The API answers the cross-origin check of a page's `GET` itself, and takes a `POST`, such as a search or a build, from pages on DFO's own origins alone. For a route its origin cannot call, a page calls your server route, or a proxy of the API on its own origin with `new Client({ baseUrl: "/v2" })`. [The routes a page may call](docs/web-apps.md#the-routes-a-page-may-call) lists what a page can call. The website issues secret `dfo_k_` keys only, and in a browser page or worker the client refuses one, which every visitor could read, with an `InvalidRequestError` (`invalid_argument`).

## Keys and base URL

`new Client()` takes the first key it finds: the `apiKey` option, the `DFO_API_KEY` environment variable, then the credentials file that the Python client's `dfo auth login` writes, read on Node only. It reads the base URL from the `baseUrl` option, then `DFO_BASE_URL`, and defaults to `https://developmentfinance.org/v2`. The base URL is the URL `/v2` paths resolve under. One that ends in `/api` or `/api/v1` throws `InvalidRequestError` (`base_url_invalid`), and the message names the `/v2` URL of the same host. [Settings](docs/settings.md) lists every option and environment variable, with its default and which wins.

Warnings go to `onWarning`, which by default passes each one to `process.emitWarning`, or to `console.warn` where the platform has no `process.emitWarning`. A `SearchWarning` says how the data differs from the question, and a `DataWarning` that the data falls short of what was asked, such as an empty result. The examples on this page issue none. `strict: true` on a fetch throws the first warning instead, and an `onWarning` of your own sends each one to your logs.

```ts
import { Client } from "@developmentfinance/client";

const client = new Client({
  apiKey: false,
  headers: { "User-Agent": "aid-dashboard/1.4" },
});
console.log(String(client));
```

Every request to the API carries `X-DFO-Client`, which names the client and its runtime, such as `dfo-ts/0.1.0 (Node 22.18)` or `dfo-ts/0.1.0 (browser)`, and `dfo-ts/0.1.0 (other)` in a runtime that is no browser and reports no Node, Deno or Bun version, such as Cloudflare Workers without the `nodejs_compat` flag. With that flag, Workers report Node. A browser's dataset download is the one exception. It is a request to the API, which the browser follows to the storage host, and it carries the key alone. A request straight to a signed storage URL carries none of the client's headers. A header named `X-DFO-Client` in `headers` or from `headerProvider`, in any letter case, raises `InvalidRequestError` with `header_invalid`.

The constructor also takes `fetch`, `timeout` (the default bound on a whole call), `attemptTimeout` (one request attempt, 30 seconds by default), `maxRetries` (2 by default), `headerProvider`, `onWarning` and `dangerouslyAllowBrowser`. A key travels only over https, or plain http to a loopback host. `client.withOptions({ timeout, attemptTimeout, maxRetries })` returns a copy with other limits, and `client.request(method, path, options)` reaches a route the client does not wrap, with the client's key and retries.

MIT licence, see [LICENSE](LICENSE).
