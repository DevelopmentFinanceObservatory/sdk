# @developmentfinance/client

Ask the Development Finance Observatory a question in words and get the data that answers it, with its sentence, source and version.

```bash
npm install @developmentfinance/client
```

The package is ESM only. It runs on Node 22.18 and later, Bun, Deno, Workers, and browsers. [Use it in a web app](#use-it-in-a-web-app) covers the browser limits. `toArrow` needs the optional `apache-arrow` package (`npm install apache-arrow`).

### Imports

The package root holds what Python's `dfo` holds at its top level: `Client`, `Answer`, `Dataset`, `DatasetRef`, `Spec`, `recipe`, `latestYear`, `VERSION`, and `ClientOptions`. Five subpaths hold the rest:

- `@developmentfinance/client/errors`: every error and warning, with `isDfoError` and the types their fields carry, as Python's `dfo.errors` holds them.
- `@developmentfinance/client/types`: what answers, datasets, cards, shares and lookups contain, the options each call takes, and the helpers that read parts, members and specs, such as `specRoles`, `partFacts` and `isDerived`. Python keeps these in `dfo.types`.
- `@developmentfinance/client/wire`: the wire types generated from the served OpenAPI document at the apis revision recorded in the SDK’s `contract/SOURCE`. Search uses `DataCommonsRef` and `ResolveRequest`. Graph uses `GraphDataCommonsRef` and `GraphResolveRequest`.
- `@developmentfinance/client/arrow`: `toArrow`.
- `@developmentfinance/client/package.json`: the package manifest.

## Ask a question and get the data

```text
Germany's gross disbursements to Nigeria for official development assistance, 1960 to 2024. Current US dollars · OECD DAC2a.
  Fetch: answer.fetch()
65 time_period, financingProvider_label, financingRecipient_label, value
65
https://developmentfinance.org/s/k3Qx8vTa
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

const chart = await client.cards.line(data, { title: "German ODA to Nigeria" });
const share = await client.share(chart, { latest: true });
console.log(share.url);
```

`String(answer)` is Search's sentence and the next call to make. `answer.fetch()` builds the table and returns a `Dataset`: `rowCount`, `columns`, `toRows()` for plain objects, `toArrow(data)` for an Arrow table, `toBytes()` for one Parquet file that the Python client's `dfo.load` reads, and on Node `save(path)` to write that file. The file keeps the provenance: the sentence, the citation, the licence, the ref, the question when the data came from an answer, and the time the data left the server, which the dataset also holds as `question` and `fetchedAt`. `data.licence` joins the sources' licences, and each of `data.citation.sources` names its own `licence`. Every table comes in reading order. The columns start with the year, the provider, the recipient, the subject, the purpose, the value, the unit, the flow type, and the source, as the table holds them, then the columns whose values tell the rows apart, then those that hold one value throughout. `time_period` holds text, such as `"2022"`. `stat_var` comes last, and `part` comes first when several members stack; readings that narrow to one spec share a member. The rows sort by those columns, with each series' years together. Without a key the client calls the API anonymously. See [Keys and base URL](#keys-and-base-url) for keys and configuration, and [Upgrade from 0.11](docs/settings.md#upgrade-from-011) for what a program written for an earlier release has to change.

`client.share` publishes a line chart of the data at a public URL that anyone with the link can open, and follows new data. [Compute a figure on DFO](docs/compute.md) covers every operation and recipes, and [Cards and shares](docs/shares.md) covers cards, write tokens, snapshots, and what a share showed on a date.

## Choose a reading

A part of a question can have several readings. The answer then lists them, and `fetch` stops with an `IncompleteAnswerError` until you choose:

```text
Answered 1 of 2 parts of your question.
  answered "health spending": Kenya's health expenditure per capita in international dollars, 2000 to 2023. World Development Indicators.
  missing  "education spending": 2 readings
    [0] Kenya's percent of nominal GDP spent on education, 1971 to 2024 · World Development Indicators
    [1] Kenya's percent of total government expenditure on education, 1980 to 2025 · World Development Indicators
  Choose: (await answer.choose(0)).fetch()
  Or take the answered part: answer.fetch({ partial: true })
Kenya's health expenditure per capita in international dollars, 2000 to 2023. World Development Indicators. Kenya's percent of nominal GDP spent on education, 1971 to 2024. World Development Indicators.
```

```ts
import { Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("health spending and education spending in Kenya");
console.log(String(answer));

const chosen = await answer.choose(0);
const data = await chosen.fetch();
console.log(data.sentence);
```

`choose` takes the option's index, its label, or its line as `String(answer)` prints it, such as `"Kenya's percent of nominal GDP spent on education, 1971 to 2024 · World Development Indicators"`, and returns Search's answer for that reading. When several parts await a choice, name the part: `answer.choose(0, { part: "education spending" })`. A label or part that names nothing raises `InvalidRequestError` with the code `choice_invalid`, the nearest match and the valid choices. `answer.gaps` holds the same choices as data, for a page that draws its own buttons. Each gap's `options` carry a `label`.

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
  const state = row.current ? "current" : (row.reason ?? row.status);
  console.log(`${row.key} ${state}${row.measureLabel ? `, ${row.measureLabel}` : ""}`);
}

const crs = await oda.follow("provenance/OECDCreditorReportingSystem");
console.log(crs.sentence);
```

```text
provenance/OECDCreditorReportingSystem offered, net disbursements
provenance/OECDDAC1 role_not_published
provenance/OECDDAC2A current, net disbursements (bilateral flows)
provenance/OECDDAC2B no_counterpart
dataset/InternationalAidTransparencyInitiative offered, disbursements
Net ODA disbursements to Kenya from 74 providers in 2022. Current US dollars · OECD Creditor Reporting System (CRS). Assumed: every provider.
```

`follow` takes the row's `key` or its exact `label`, posts the row's `request` to Search as it stands, in one request with no model call, and returns Search's answer. The other parts keep their answers. An index into the part's `sources` also names a row, but it holds only within the answer it came from, since another search can list the rows in another order, so a script names the row by its key. `String(answer)` names the other sources a part offers and the call that follows the first, as `Other sources: OECD Creditor Reporting System (CRS), IATI · await answer.follow("provenance/OECDCreditorReportingSystem")`. Without `part`, `follow` reads the only part with a row to follow. In a question of several parts, name the part by its index or its words: `answer.follow("provenance/OECDCreditorReportingSystem", { part: "gross ODA" })`. The new answer lists the same sources with the followed one `current`, so `follow` on it reads from another again. A row's `measureLabel` names the measure that source shows, `measureDiffers` is true when it is not the measure of the part's first answer, and `caveats` holds codes for other differences, such as `overlapping_reporters`. The current row and a greyed row carry no request, and following one throws `InvalidRequestError` with the code `choice_invalid` before any request. A greyed row's `reason` says why its source cannot answer.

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

`client.edit(dataset, options)` takes the same `window`, `entities`, `facets`, `currency`, `priceBasis`, `baseYear` and `partyTotals`, stores the changed dataset, and returns its id without building it. On `/v2` the roles are `provider`, `recipient` and `place`; `origin` and `destination` name the first two as well. `null` drops a role, and a dataset whose provider or recipient is dropped holds a row for each one, without group totals unless `partyTotals` or the dataset keeps them. A dataset of one variable holds the totals. `answer.fetch` takes the same options, changes every reading, and stacks the readings in one table.

A `/v2` fetch takes neither `layout: "long"` nor `onProgress`. A `/v2` table has one layout, with a `_label` column of names beside each code column, and the client reports no progress for its builds.

With the legacy data API, `client.fetch` takes a spec, `answer.specs[0]` here:

```text
{ destination: [ 'country/NGA' ], origin: [ 'country/DEU' ] }
Germany's gross disbursements to Nigeria for official development assistance, 2015 to 2020. Current US dollars · OECD DAC2a.
6
Germany's gross disbursements to Ghana for official development assistance, 1960 to 2024. Current US dollars · OECD DAC2a.
65
```

```ts
import { Client } from "@developmentfinance/client";
import { specRoles } from "@developmentfinance/client/types";

const client = new Client({ dataApi: "v1" });
const answer = await client.search("ODA from Germany to Nigeria");
const [spec] = answer.specs;
if (spec === undefined) throw new Error(`Search found nothing to fetch:\n${answer}`);
console.log(specRoles(spec));

const recent = await client.fetch(spec, { window: [2015, 2020] });
const ghana = await client.fetch(spec, { entities: { destination: ["country/GHA"] } });
console.log(recent.sentence);
console.log(recent.rowCount);
console.log(ghana.sentence);
console.log(ghana.rowCount);
```

On the legacy API the options work as follows:

- `window` is `"all"`, `"latest"`, or `[startYear, endYear]`, with years from 1000 to 2200. One year is `[2020, 2020]`.
- `entities` rebinds a role by its key: `place` for the place a measure is about, `origin` and `destination` for a flow, as here. A GDP reading narrows to two countries with `{ entities: { place: ["country/NGA", "country/GHA"] } }`, which the client posts as the API's role `observationAbout`; typing `observationAbout` itself is refused. `specRoles(spec)` lists the keys, each with the dcids it binds, or `null` for a flow direction it binds none of. A role also takes what `client.lookup.resolve` returns, a resolved `Match` or an `Entity` such as one of a match's `candidates`, and posts its dcid with no request of its own. A match that did not resolve raises `InvalidRequestError` (`match_unresolved`). A role you leave out keeps its places, and `null` unbinds one. A key the spec does not take, such as the column name `financingRecipient`, raises `InvalidRequestError` with `invalid_argument` and the spec's roles, before any request.
- `facets` binds an axis, such as `{ provenance: "provenance/OECDCreditorReportingSystem" }`.
- `partyTotals: true` keeps the rows of totals such as "DAC countries" beside their members. They are left out by default, so a sum over `value` counts each flow once.

`layout: "frame"` returns the table the pipeline wrote for one reading, with code columns and no label columns. On an answer with several readings it raises `invalid_argument`. `data.memberBytes(index)` returns one member's Parquet file as the server wrote it.

`answer.fetch` takes the same `window`, `entities` and `facets` and narrows every reading, as `answer.fetch({ window: [2015, 2020] })`. A role that one reading does not take is refused before any request, with each reading's roles. On `/v2` the server refuses it when the edited dataset is built.

A narrowing that holds no data returns an empty `Dataset` under Search's no-data sentence, with an `empty_result` warning. An option the call does not take raises `InvalidRequestError` with `invalid_argument` and names the nearest one, so `party_totals` points you to `partyTotals`.

Party totals change the sum. A dataset that splits a flow by donor, as "ODA to Ethiopia by donor" does, leaves them out unless `partyTotals` is true. On `/v2` a dataset that names the recipient and says nothing of the donor can hold the group rows its source publishes. `partyTotals: false` leaves them out, with a row for each donor. With the legacy data API, for Ethiopia in 2022, 95 providers report, and the party totals add 15 rows to make 110:

```text
Gross disbursements to Ethiopia from 95 providers for official development assistance in 2022. Current US dollars · OECD DAC2a.
  Note: No provider was named, so the answer covers every provider with data.
  Fetch: answer.fetch()
95 110
```

```ts
import { Client } from "@developmentfinance/client";

const client = new Client({ dataApi: "v1" });
const answer = await client.search("ODA to Ethiopia in 2022 by donor");
console.log(String(answer));

const [spec] = answer.specs;
if (spec === undefined) throw new Error(`Search found nothing to fetch:\n${answer}`);
const members = await client.fetch(spec);
const withTotals = await client.fetch(spec, { partyTotals: true });
console.log(members.rowCount, withTotals.rowCount);
```

The answer's note says no donor was named, so it covers every donor, which is the reading wanted here. `answer.fetch({ partyTotals: true })` returns the same table and repeats that note as a `SearchWarning` with the code `role_scope_defaulted`. `client.fetch(spec)` fetches the reading you have already read, and issues no `SearchWarning`.

`data.partyTotalsLeftOut` names the totals a fetch left out. It holds one `PartyTotalsLeftOut` per member, party role, provenance and set of kept series, in the manifest's order, with the role's column name, such as `financingProvider`, its `roleKey`, the `origin` or `destination` you name it by in `entities` (null for a column the client does not know), and the dcids of the totals, such as `DACCountriesTotal`. Two entries can share a role and a provenance, so keep every entry and key none on the pair alone. `String(data)` counts them on its `Party totals left out` line, and `data.toBytes()` keeps them. The array is empty after `partyTotals: true` and when the cut found no totals to drop.

DFO applies the cut per series and period. A series is one set of cells in the frame's grain other than the role, `time_period` and `provenance`: the StatVar, the other role columns, `unit` and `measurementMethod`. A cell, one series in one period, that holds any party other than a total drops its totals. A cell that holds only totals keeps the whole ones, such as `DACOfficialDonors`. Where none of them is whole, the cell drops them if the series holds other parties in another period, and keeps them if it holds none, so a sum over that role can then count a total beside the totals nested in it. A role the spec binds keeps what it binds, so a total you name by its dcid comes back.

An entry's `keptIn` lists the series whose rows kept its totals, each a `KeptSeries` of `series`, the cell the series holds in each of those columns, and `timePeriods`, the periods where the totals stayed. The totals sit in those rows and in no others, and `keptIn` is empty when they left every series in every period. The client drops a trace entry with an empty role, entity or period, or a `kept_in` out of the contract's order, and reads the entries beside it.

A derived dataset, which `client.fetch(recipe)` returns, names what each root's read left out, under the root's spec id and in the order of the ref's roots, and `String(data)` prints them as `Party totals left out of the readings`. Its array is empty when the reads left nothing out, against a server older than this report, and when the server could not read a root, so an empty array there leaves open whether every total stayed.

## Stop a call

Every call that goes to the server takes a `signal` and a `timeout` in milliseconds. The `timeout` bounds the whole call, retries and downloads included, and replaces the client's `timeout` option for that call. With neither set, `search` stops after 60 seconds and `fetch` waits as long as the build takes, showing progress to `onProgress`. The client's `attemptTimeout` bounds each request attempt, which is retried up to `maxRetries` times. [Settings](docs/settings.md) lists every limit and its default.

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

An aborted signal rejects with its own `reason`, untouched. A `timeout` raises `DfoTimeoutError` with the code `deadline_exceeded`. A fetch stopped either way leaves its build running on the server, and the same fetch made again joins it:

```text
DfoTimeoutError: The build is still running on the server after 3 s. The same fetch joins it if one started. [deadline_exceeded]
```

A large build reports progress while it runs. A version the server has built before comes back at once, with none:

```text
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":0,"estimateRows":56061}
{"rowsWritten":56061,"estimateRows":56061}
56061
```

```ts
import { Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("CRS commitments for agriculture, 2011 to 2019");
const [spec] = answer.specs;
if (spec === undefined) throw new Error(`Search found nothing to fetch:\n${answer}`);
const data = await client.fetch(spec, {
  onProgress: ({ progress }) => console.log(JSON.stringify(progress)),
});
console.log(data.rowCount);
```

Search notes that the question named no donor and no recipient, so the answer covers every one with data, which is the reading wanted here. `answer.fetch()` repeats those notes as a `SearchWarning`, and `client.fetch(spec)` fetches the reading without it. Both report progress the same way.

## Keep a dataset and refresh it

`data.ref` names the exact versions a dataset holds. Save it as JSON, and `client.fetch(ref)` returns those versions again. `{ latest: true }` builds the newest version of the same reading, and `ref.equals` tells you whether the data changed. A `/v2` member also carries `retention`, the server's value for its version: `temporary` (held until `heldUntil`), `kept` (neither pinned nor dated) or `permanent`, which alone counts as `pinned`. A value the client does not list reads as `temporary` with no date, and a saved file does not keep it:

```text
<Dataset Kenya's GDP, 1960 to 2025. Current US dollars · World Development Indicators.
  Source: World Development Indicators
  Version: cv_00f3d36b33447b0675e100ebc84120ee (exact), pinned
  Rows: 66
  Keep: JSON.stringify(data.ref) · newest later: client.fetch(data.ref, { latest: true })>
DatasetRef(1 member: spec_b5673e60c045b10f8beeed2ce50dbd18 at cv_00f3d36b33447b0675e100ebc84120ee, exact)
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

`equals` compares specs, versions and renderings, and leaves out file digests, which change when the server renders the same version again. The ref format is shared with the Python client, so a ref saved by one reads in the other. A ref keeps the `partyTotals` choice it was fetched with, and refuses a narrowing. A version the server can no longer build raises `VersionUnavailableError`, and `{ latest: true }` fetches the current one. [Use DFO in a data pipeline](docs/pipelines.md) builds the whole loop: search by series code, pin, refresh, link a reading, record provenance, and test offline.

## Save the rows and read them back

`data.toBytes()` gives the dataset as one Parquet file, with its provenance and ref under `dfo.*` keys, and `Dataset.fromBytes(bytes)` reads it back, in Node or in a browser. On Node, `data.save(path)` writes the file and `load(path)` reads it. The Python client's `dfo.load` reads the same file, and this client reads a file Python's `data.save` wrote. The loaded dataset prints, converts and saves as the one that wrote it did, and its `provenance` and `ref` come back equal:

```text
true 66
<Dataset Kenya's GDP, 1960 to 2025. Current US dollars · World Development Indicators.
  Source: World Development Indicators
  Version: cv_00f3d36b33447b0675e100ebc84120ee (exact), pinned
  Rows: 66, time_period as integer years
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
    [0] Kenya's percent of total government expenditure on education, 1980 to 2025 · World Development Indicators
    [1] Kenya's percent of nominal GDP spent on education, 1971 to 2024 · World Development Indicators
  Choose: (await answer.choose(0)).fetch()
Kenya's percent of total government expenditure on education, 1980 to 2025. World Development Indicators.
```

```ts
import { Answer, Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("government education spending Kenya");
const saved = JSON.stringify(answer);

const revived = Answer.fromJSON(saved, client);
console.log(String(revived));
const data = await (await revived.choose(0)).fetch();
console.log(data.sentence);
```

An answer that carries series codes holds them, one per part. An answer to a search by codes, whose codes are distinct, is written at `format_version` 2. An answer whose codes hold a null, for a part checked against none such as a followed part, or one code for two parts is written at `format_version` 3, which `@developmentfinance/client` 0.10.0 and the Python client 0.10.0 refuse. An answer to a question in words that carries no codes stays at format 1. `fromJSON` reads all three, and holds a frozen copy of the value it reads, so an edit to that value afterwards changes neither the answer, `toJSON()` nor what `follow` posts.

`fromJSON` checks that the JSON is well formed. It cannot tell whether it came from Search. `choose` and `fetch` post what the answer holds, so a forged answer can send any spec or parsed question to the API under your key. With a public-tier key that costs quota, as a question route does, so rate-limit both per visitor. With a key scoped beyond the public tier, keep the answer on the server under a random id and send the page the id. See [Use it in a web app](docs/web-apps.md) for the server-side version.

## Look up names and codes

`lookup.statVars` uses v2 Graph by default and sends the SDK key only to the API's origin. Typed name and node lookups require `graphApi: "v1"` while legacy Graph is available. The first example uses a legacy client for those lookups and catalogue counts.

`client.lookup` resolves names to graph nodes, reads a node by its id, explains a server code, lists what Search holds data on, and lists the StatVars it serves. Each result prints as one line:

```text
Kenya -> Kenya  country/KEN  (country)
Congo -> ambiguous: Congo [DRC]  country/COD | Congo [Republic]  country/COG
Germny -> not found; nearest: Germany  country/DEU
not_found country/DEU
Nigeria  country/NGA  (country)  types: Country [ 'Sub-Saharan Africa', 'Western Africa', 'Africa' ]
role_incompatible: The role is a real property, but the resolved StatVar does not declare it.
7 publishers, 12,437 variables; 5 example questions, such as "ODA to Nigeria since 2015"
ODA to Nigeria since 2015
```

```ts
import { Client } from "@developmentfinance/client";

const client = new Client({ dataApi: "v1" });
for (const match of await client.lookup.resolve(["Kenya", "Congo", "Germny"])) {
  console.log(`${match}`);
}

const [germny] = await client.lookup.resolve("Germny");
console.log(germny?.status, germny?.nearMatches[0]?.dcid);

const nigeria = await client.lookup.node("country/NGA");
const regions = nigeria.raw.kind === "country" ? nigeria.raw.country.contained_in : [];
console.log(
  `${nigeria}`,
  regions.map((region) => region.label),
);

console.log(`${await client.lookup.errorCode("role_incompatible")}`);

const catalogue = await client.lookup.catalogue({ place: "country/NGA" });
console.log(`${catalogue}`);
console.log(catalogue.examples[0]);
```

`resolve` returns one `Match` per name, in order. A match holds the name as asked in `text`, its `status` (`resolved`, `ambiguous`, `not_found`, or `not_held`), the node it resolved to in `entity`, the nodes an ambiguous name may mean in `candidates`, and names close to one in `nearMatches`. Each node is an `Entity` with a `dcid`, a `name`, and a `kind`. `node` returns a `Node` with `dcid`, `name`, `kind`, and `types`, `code` a `Code` with `code` and `definition`, and `catalogue` a `Catalogue` with its `version`, `counts`, and example questions in `examples`. Every result keeps the server's payload in `raw`, which holds the country's regions in the example above.

`statVars` lists every StatVar DFO Search serves, about 208,000, the set the catalogue counts as `indicators`. It returns a `StatVars` whose `items` hold one `StatVar` each, in dcid order, with its `dcid`, `name`, the origin groups serving it in `origins` (`dfo`, `data_commons` or `un`), the Datasets holding it in `datasets`, and their sources in `sources`. `origin`, `source` and `dataset` narrow the list, and combine:

```ts
const statVars = await new Client().lookup.statVars();
console.log(`${statVars}`);
const debt = statVars.items.filter((statVar) => /debt service/i.test(statVar.name ?? ""));
console.log(debt.length, `${debt[0]}`);

const ours = await client.lookup.statVars({ origin: "dfo" });
console.log(ours.total, ours.builtFrom);
```

The client reads the whole list as one Parquet file of about 5 MB in one request, and keeps the newest one it read, keyed by the sha256 the response's `ETag` names. In Node a later call sends that digest in `If-None-Match`, and the server answers 304 with no body until the list changes. In a browser the browser's HTTP cache revalidates the file, and the client skips decoding a table whose `ETag` names the one it holds. With `graphApi: "v2"` no digest is sent and each call downloads the file, and the client skips decoding bytes whose sha256 it holds. Concurrent calls share one request, which an aborted or timed-out call leaves running for the others. The filters run on that list, so a filtered list never disagrees with the whole one. `complete` says whether `items` holds every StatVar the filters keep, and `total` counts them, or is null when the list is not complete. `complete` is false when the server marks the list incomplete. An `origin` the deployment does not serve gives no items, `complete` false and the gap `origin_not_served` in `gaps`. A filtered list carries the whole list's gaps, such as `labels_not_held`, which says some StatVar has no name. A `source` or `dataset` DFO does not hold throws `NotFoundError` with the code `node_not_held` and the nearest one it holds. One it holds with no StatVars gives an empty, complete list. `builtFrom` names the builds the list was read from.

## Publish components through v2

Cards and shares use the v2 component routes by default. Cards and shares use the account API key. Existing page edits use the current strong validator, and stale edits raise the server's conflict. `shownFrame(share, {asOf})` reads the exact version the selected slot drew. `keep(data)` creates an unpublished source and `cite(data)` returns its citation text and permanent version URL. `cite` needs an account key: a guest's call rejects with `AuthenticationError`. In this mode `pin` also creates a citation, which makes the version permanent. `fileUrl` links to the version's file and keeps nothing, so the link works for as long as DFO holds the version. `pin` or `cite` makes it last. Charts accept fixed and rolling windows. Use `select` to bind frame columns to values, and set the comparison period on a stat card to draw a change.

`snapshot(share)` requires a v2 gateway that supports `require_snapshot`. If any item would still have no fixed revision, the server returns `request_invalid` before saving a page revision. Every item counts: notes, withdrawn and unpublished items, and the items of an inner page held at a fixed revision.

V1 cards have `cmp_` IDs, and a share's `dataUrls` point to JSON. V2 cards and pages have `comp_` IDs, and `dataUrls` point to CSV. A page's URLs name it by an eight-character code, and `share.id` is its `comp_` ID. A live CSV URL follows its numbered page slot when cards are replaced. An empty slot returns not found, and a withdrawn page stops serving the file. A snapshot CSV URL names the saved drawing. The CSV and the Parquet file hold the same values in the columns they share, and only `stat_var` differs: the Parquet file writes it with `dcid:` in front. The CSV can also have `stat_var_label`, the variable's name, which the Parquet file never has.

Each call works within one `timeout`, which covers all its requests and the waits between retries. A `writeToken` argument rejects with `InvalidRequestError` (`invalid_argument`) before any request, and the token a v1 `Share` carries is left unsent. `unshare` succeeds when the page is already withdrawn. `cards`, `keep`, and `cite` take a dataset version. Data DFO computed, whose version starts `ocv_`, rejects with `invalid_argument` before any request.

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

A client configured with `componentApi: "v1"` rejects a `comp_` page before any request. It takes the code in a page's `url` for a v1 share id, and DFO answers not found. Use `componentApi: "v1"` for an unmapped legacy share while the old service is available.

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

| Class                     | Raised when                                                                                                                                                 |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `InvalidRequestError`     | An argument breaks a rule. `issues` and `alternatives` name the valid values                                                                                |
| `VersionNotPinnedError`   | `fileUrl` is asked for a version that is not pinned (`version_not_pinned`). `heldUntil` says when DFO stops guaranteeing it. It is an `InvalidRequestError` |
| `IncompleteAnswerError`   | You fetch an answer with a part that has no reading. `gaps` lists them                                                                                      |
| `DeclinedError`           | You fetch an answer Search declined or answered with the catalogue. `answer.reason` says why a decline happened                                             |
| `NotFoundError`           | A spec, place, code, or version is unknown                                                                                                                  |
| `VersionUnavailableError` | A ref's version can no longer be built. `newestVersion` names the current one                                                                               |
| `AuthenticationError`     | The key is malformed, unknown, revoked, or expired, or the credentials file is broken                                                                       |
| `PermissionDeniedError`   | The key lacks a scope, or a share's write token is wrong (`write_token_invalid`)                                                                            |
| `RateLimitError`          | Too many requests. `retryAfterMs` says how long to wait                                                                                                     |
| `QuotaExceededError`      | The day's allowance of pins, cards, or shares is spent (`allowance_exhausted`). `retryAfterMs` names the reset                                              |
| `DfoTimeoutError`         | A `timeout` passed (`deadline_exceeded`)                                                                                                                    |
| `NetworkError`            | The connection failed                                                                                                                                       |
| `ServerError`             | The server failed or a download did not verify. A retryable failure is retried before you see it                                                            |
| `ContractError`           | A response the client cannot act on. Upgrade the package                                                                                                    |
| `BundleError`             | `Dataset.fromBytes` or `load` read bytes that hold no saved dataset (`not_a_bundle`)                                                                        |

`client.lookup.errorCode(code)` explains one of DFO's own error or warning codes, such as one the server sends. The client raises these itself: `answer_declined`, `answer_incomplete`, `base_url_invalid`, `choice_invalid`, `contract_violation`, `credentials_file_invalid`, `credentials_file_unreadable`, `deadline_exceeded`, `digest_mismatch`, `download_failed`, `header_invalid`, `insecure_transport`, `invalid_argument`, `key_empty`, `key_invalid`, `match_unresolved`, `network_error`, `not_a_bundle`, `offline`, `profile_not_found`, `profile_without_key`, `ref_unavailable`, `refusal_without_code`, `response_too_large`, `unexpected_response`, `version_not_pinned`, and `version_unavailable`.

Some faults raise other errors. An aborted call rejects with its signal's `reason`. A `strict` fetch throws its first `SearchWarning`, `DataWarning`, or `SeriesLeftOutWarning` in place of passing it to `onWarning`. `SeriesLeftOutWarning` (`series_left_out`) says an operation dropped series for missing data, which `data.leftOut` lists.

`DatasetRef.fromJSON`, `Answer.fromJSON` and `Dataset.fromBytes` throw a `FormatError` for stored data in the wrong format. `FormatError` is a `DfoError` whose `code` equals its `reason`: `format_invalid`, `definition_spec_id_mismatch` or `repeated_spec_id`. Its `reason` and `pointer` name the fault. In a browser, `new Client()` throws an `InvalidRequestError` (`invalid_argument`) for a secret key from `apiKey`, as the first request does for one in `headers` or from `headerProvider`.

## Use it in a web app

A page shows data a data step built, with no server code, by reading a pinned ref with `client.fetch(ref)` or a live share's data URL with `fetch`. [Put data on a page](docs/web-apps.md#put-data-on-a-page) gives the calls, the routes a browser may call, and what each caches.

For questions a reader asks, run the client on your server and keep the key there. [Answer a question from a page](docs/web-apps.md#answer-a-question-from-a-page) builds a route that streams build progress as NDJSON, stops under the platform's time limit, and joins the build when the page posts again.

A page on any origin reads the StatVar table and share slot data directly. Pages on DFO origins, `localhost:3000` and `localhost:8787` also read dataset manifests and files, and pages on `developmentfinance.org` search and build. For a route its origin cannot call, a page calls your server route, or a proxy of the API on its own origin with `new Client({ baseUrl: "/v2" })`. [The routes a page may call](docs/web-apps.md#the-routes-a-page-may-call) lists which origins reach each route. The website issues secret `dfo_k_` keys only, and in a browser page or worker the client refuses one, which every visitor could read, with an `InvalidRequestError` (`invalid_argument`).

## Keys and base URL

`new Client()` takes the first key it finds: the `apiKey` option, the `DFO_API_KEY` environment variable, then the credentials file that the Python client's `dfo auth login` writes, read on Node only. It reads the base URL from the `baseUrl` option, then `DFO_BASE_URL`, and defaults to `https://developmentfinance.org/v2`. To use the legacy API while it is available, set `dataApi: "v1"` or pass a base URL ending in `/api/v1`. Legacy recipe replay and old saved refs require the legacy data API. For v2 refs, fetch the exact versions with `client.fetch(data.ref)`. [Settings](docs/settings.md) lists every option and environment variable, with its default and which wins.

Warnings go to `onWarning`, which by default passes each one to `process.emitWarning`, or to `console.warn` where the platform has no `process.emitWarning`. A `SearchWarning` says how the data differs from the question, a `DataWarning` that the data falls short of what was asked, such as an empty result, and a `SeriesLeftOutWarning` that an operation dropped series. The examples on this page issue none. `strict: true` on a fetch throws the first warning instead, and an `onWarning` of your own sends each one to your logs.

```ts
import { Client } from "@developmentfinance/client";

const client = new Client({
  apiKey: false,
  headers: { "User-Agent": "aid-dashboard/1.4" },
});
console.log(String(client));
```

Every request to the API carries `X-DFO-Client`, which names the client and its runtime, such as `dfo-ts/0.1.0 (Node 22.18)` or `dfo-ts/0.1.0 (browser)`, and `dfo-ts/0.1.0 (other)` in a runtime that is no browser and reports no Node, Deno or Bun version, such as Cloudflare Workers without the `nodejs_compat` flag. With that flag, Workers report Node. A browser's dataset download is the one exception. It is a request to the API's files route, which the browser redirects to the storage host, and it carries the key alone. A request straight to a signed storage URL carries none of the client's headers. A header named `X-DFO-Client` in `headers` or from `headerProvider`, in any letter case, raises `InvalidRequestError` with `header_invalid`.

The constructor also takes `fetch`, `timeout` (the default bound on a whole call), `attemptTimeout` (one request attempt, 30 seconds by default), `maxRetries` (2 by default), `headerProvider`, `onWarning` and `dangerouslyAllowBrowser`. A key travels only over https, or plain http to a loopback host. `client.withOptions({ timeout, attemptTimeout, maxRetries })` returns a copy with other limits, and `client.request(method, path, options)` reaches a route the client does not wrap, with the client's key and retries.

MIT licence, see [LICENSE](LICENSE).
