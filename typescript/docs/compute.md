# Compute a figure

Search returns published figures and computes nothing on top. For a ranking, a sum, a share or a growth rate, `analysis` describes the calculation and `client.fetch` has DFO run it. The result is a dataset like any other, with an id, versions, a citation and a ref.

The examples on this page form one program.

## Run a calculation

Each function of `analysis` returns a `Recipe`, which holds no data and sends no request. `client.fetch` stores the calculation on DFO, waits for the result and returns it as a `Dataset`. Aid from Germany per person in Kenya divides one dataset by another:

```ts
import { analysis, Client, latestYear } from "@developmentfinance/client";

const client = new Client();

/** The first dataset Search reads in a question. */
async function datasetOf(question: string) {
  const answer = await client.search(question);
  const [dataset] = answer.datasets;
  if (dataset === undefined) throw new Error(`${answer}`);
  return dataset;
}

const aid = await datasetOf("ODA from Germany to Kenya, 2015 to 2022");
const people = await datasetOf("Kenya population, 2015 to 2022");

const perPerson = await client.fetch(
  analysis.quotientOf(aid, people, { by: { recipient: "place" } }),
);
console.log(`${perPerson}`);
```

A calculation starts from a dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or another recipe. A `Dataset` or a ref has to hold one dataset, so pass the ids of `answer.datasets` one by one.

## Pick the operation

| Function                                                     | Computes                                                           | Scale of `value`                                              |
| ------------------------------------------------------------ | ------------------------------------------------------------------ | ------------------------------------------------------------- |
| `filter(data, { keep?, where?, level? })`                    | The rows that meet every condition                                 | The unit of `data`                                            |
| `aggregate(data, { by, operation?, period?, allowSparse? })` | One value a year for each combination of the `by` columns          | The unit of `data`                                            |
| `rank(data, { period?, limit?, order?, partitionBy? })`      | The ten largest lines in the newest year by default                | The unit of `data`                                            |
| `growth(data, { period?, operation? })`                      | The change of each line between two years                          | A fraction, 0.25 for a 25% rise. `"difference"` gives amounts |
| `shareOf(data, { total?, by?, match? })`                     | Each value as a share of its year's sum, or of the rows of `total` | Per cent, 0 to 100                                            |
| `quotientOf(data, other, { by? })`                           | `data` divided by `other`                                          | A plain ratio                                                 |
| `compare(data, other, { by? })`                              | `data` minus `other`, over the years both have                     | The unit of `data`                                            |
| `sumOf(data, other, { by? })`                                | `data` plus `other`, over the years both have                      | The unit of `data`                                            |
| `join(data, other, { by })`                                  | The rows of both in one table, told apart by `stat_var`            | Each row in its own unit                                      |

Columns go by the words `provider`, `recipient`, `place`, `period` and `value`, and by the names of code columns such as `crsPurpose`. `origin` and `destination` name `provider` and `recipient` as well.

A share and a relative growth differ in scale: a share of a quarter is `25`, and growth of a quarter is `0.25`.

```ts
const donors = await datasetOf("ODA to Ethiopia from each donor, 2015 to 2022");

const shares = await client.fetch(analysis.shareOf(donors, { by: "provider" }));
const growth = await client.fetch(analysis.growth(donors, { period: [2015, 2022] }));
console.log(`${shares}\n${growth}`);
```

`time_period` of a growth row, or of a ranking over several years, names both ends, as in `"2015/2022"`.

`period` takes a year, `latestYear(offset)`, or a pair of them. `rank` also takes `"all"`. The latest year is the newest one that at least half the lines have, so it can be older than the newest year in the table. `rank` keeps every line tied at the last place, so a ranking can hold more than `limit` lines, and `limit: "all"` keeps them all.

### Match the rows of two datasets

`by` on a function of two datasets says which rows belong together. It takes a column, an array of columns, or a map from a column of the first dataset to the column of the second with the same members, such as `{ recipient: "place" }`. Without `by`, `quotientOf` and `shareOf` divide the total of one dataset by the total of the other, one line a year, and `compare` and `sumOf` match the columns both name alike.

`shareOf` with a `total` and a `by` can divide two ways. `match: "keyed"` divides each row by the row of `total` with the same members, and `match: "pooled"` divides every row by the year's sum of `total`. DFO chooses when one alone fits, and otherwise refuses with the cause `share_of_key_unknown` until you state one.

## Chain steps

Every function is a method of `Recipe` too, so one calculation can hold several steps. The three donors whose aid grew the most since 2015, and the three largest of those that gave more than 10 million dollars in 2022:

```ts
const fastest = analysis.growth(donors, { period: [2015, 2022] }).rank({ limit: 3 });
console.log(`${await client.fetch(fastest)}`);

const large = analysis.filter(donors, { where: ["value", ">", 10_000_000] });
const top = large.rank({ period: 2022, limit: 3 });
const result = await client.fetch(top);
console.log(`${result}`);
```

DFO runs the steps in one build. A recipe that reads another recipe sends its steps along, and a step two later steps read runs once. Fetch the whole recipe rather than each result in turn, since a step over a stored result settles the latest year from the rows that result kept.

`String(recipe)` shows the calls, `recipe.equals(other)` says whether two recipes describe the same calculation, and `recipe.derive()` gives the request the client sends. The dataset's id follows from that request, so the same recipe gets the same id each time.

## Follow new data, or fix the versions

A calculation over dataset ids or specs follows its inputs. `client.fetch(ref, { latest: true })`, or the same recipe again, returns a version computed from their latest versions:

```ts
const sameRows = await client.fetch(result.ref);
const newest = await client.fetch(result.ref, { latest: true });
console.log(newest.ref.sameData(sameRows.ref)); // true while DFO holds no newer data
```

A `Dataset` or a `DatasetRef` as an input fixes the version it holds, so the calculation reads those rows each time it runs:

```ts
const data = await client.fetch(donors);
const recent = { period: latestYear(-1), limit: 3 };
const fixed = await client.fetch(analysis.rank(data, recent));
```

A chart that should follow new data needs dataset ids as inputs, since a calculation over fixed versions never changes.

`data.save`, `client.pin`, `client.cite`, `client.cards` and `client.share` take a computed dataset as they take a fetched one.

## Read what a step left out

A step leaves out a member it has no figure for, such as a recipient without a population. `data.warnings` names each one, and the client's `onWarning` receives a `DataWarning` for every warning above `info`:

```ts
for (const { code, severity, message, params } of perPerson.warnings) {
  console.log(code, severity, message, params?.["members"] ?? "");
}
```

`members_left_out` has the step, the members and the reason in `params`. `stat_vars_summed`, an `info` warning, says that each value is the sum of several variables, which every step but `filter` makes of a dataset that holds more than one. `client.fetch(recipe, { strict: true })` rejects with a warning above `info`. A file `data.save` writes keeps the warnings without `params`.

A calculation DFO cannot run rejects with `InvalidRequestError` and the code `derive_step_invalid`. The message names the call at fault, and `error.problem.cause` holds the reason:

| Cause                                                    | What you do                                                                        |
| -------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `share_of_key_unknown`                                   | State `match: "keyed"` or `match: "pooled"`                                        |
| `role_ambiguous`                                         | Open the party the step reads, or put an `aggregate` step before it                |
| `period_ends_before_it_starts`                           | Choose an earlier start or a later end, counted from the years the data has         |
| `cross_frame_unit_mismatch`                              | Convert both datasets to one unit, with `currency` and `priceBasis` of `client.edit` |
| `comparison_periods_disjoint`, `share_of_grain_mismatch` | Use datasets that have years in common                                             |
| `share_part_outside`                                     | Divide by a `total` that holds every row of `data`                                 |
| `series_counted_twice`                                   | Add datasets that share no amounts                                                 |

A `period` whose two years are written in the wrong order is refused before the calculation is stored, with the code `request_invalid`, and `error.problem.pointer` names the member at fault.

## Open a party before grouping by it

A dataset that says nothing of a party cannot be grouped by it. "ODA for education from Germany" names the provider alone, and a step that reads `recipient` is then refused with `derive_step_invalid` and the cause `role_ambiguous`. `client.edit` with null for the role stores the dataset with a row for each recipient:

```ts
const german = await datasetOf("ODA for education from Germany, 2015 to 2022");
const byRecipient = await client.edit(german, { entities: { recipient: null } });
console.log(`${await client.fetch(analysis.rank(byRecipient, { period: 2022, limit: 5 }))}`);
```

Only a party the source publishes can be opened. "ODA from Germany" reads OECD DAC1, which names no recipients, so a fetch of that edit rejects with `InvalidRequestError` and the code `role_signature_incompatible`. Name the recipients in the question, as in "ODA from Germany by recipient", to read a source that has them.

A calculation reads a flow without its group totals, such as "DAC countries", so a sum counts each provider and recipient once.

## Send a raw derive

The API takes a few options the functions leave out, such as `leave_out` on an aggregate and `per_period` on a ranking. `recipe.derive()` gives a body to start from. Change it, send it to `POST /datasets` with `client.request`, and fetch the id that comes back:

```ts
const { inputs, steps } = analysis.rank(donors, { period: "all", limit: 3 }).derive();
const derive = { inputs, steps: steps.map((step) => ({ ...step, per_period: true })) };

const reply = await client.request("POST", "/datasets", { json: { derive } });
const { id } = reply.json() as { id: `spec_${string}` };
console.log(`${await client.fetch(id)}`);
```

The three largest donors of each year come back, where the recipe alone ranks the donors over all the years together. A derive holds up to 8 inputs and 20 steps. `DatasetCreateRequest` in `@developmentfinance/client/wire` types the body.

## Compute on the rows

For anything else, compute on the rows. Fetch the amounts with `partyTotals: false`, so a sum counts each provider and recipient once:

```ts
const rows = await (await client.fetch(donors, { partyTotals: false })).toRows();
const in2022 = rows
  .filter((row) => row["time_period"] === "2022")
  .map((row) => ({ donor: row["financingProvider_label"], value: Number(row["value"]) }))
  .sort((a, b) => b.value - a.value);
console.log(in2022.slice(0, 5));
```

`time_period` holds text, so compare it with `"2022"`. Check `unit_label` before you divide or add amounts from two datasets. `client.fetch(id, { currency: "EUR", priceBasis: "constant", baseYear: 2022 })` puts amounts in one unit.

## Reference

`filter` takes at least one of three conditions, and applies them in this order:

- `keep` binds columns to the ids to keep, such as `{ recipient: ["country/KEN"] }`. A value can be a found match, a node or a member from `client.lookup`, as [Look up names and codes](../README.md#look-up-names-and-codes) shows.
- `where` takes a comparison `[column, operator, value]`, or an array of them. The operators are `"="`, `"!="`, `"<"`, `"<="`, `">"` and `">="`.
- `level` binds a column to a level of place, such as `{ place: "Country" }`.

The other options:

- `aggregate`: `operation` is `"sum"`, `"mean"`, `"max"` or `"min"`. `period: "all"` gives one value over all years, for which `by` can be `[]`. `allowSparse: true` serves groups that have a value in under half of their combinations. An object in `by`, such as `{ role: "crsPurpose", level: 0 }`, groups a code list by one of its levels.
- `growth`: `period: [null, 2022]` starts at the oldest year at least half the lines have, and `[2015, null]` ends at the newest.
- `rank`: `operation` says how several years become one value, `"sum"` by default. `partitionBy` ranks each combination of its columns on its own, each with its own `limit`, and `order: "asc"` puts the smallest first.

## Next

- [The README](../README.md) covers narrowing a fetch, party totals, and refs.
- [Cards and shares](shares.md) publishes a figure as a chart or a table.
