# Compute a figure

Search returns published figures and computes nothing on top. For a ranking, a sum, a share or a growth rate, fetch the figures behind it and compute on the rows, or have DFO store the calculation as a dataset of its own.

The examples on this page form one program.

## Compute on the rows

Fetch the amounts with `partyTotals: false`, so a sum counts each provider and recipient once. A provider column can hold group totals, such as "DAC countries", beside their members:

```ts
import { Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("ODA to Ethiopia from each donor, 2015 to 2022");
const data = await answer.fetch({ partyTotals: false });
const rows = (await data.toRows()).map((row) => ({
  donor: String(row["financingProvider_label"]),
  year: String(row["time_period"]),
  value: Number(row["value"]),
}));

const in2022 = rows.filter((row) => row.year === "2022").sort((a, b) => b.value - a.value);
console.log(in2022.slice(0, 5));
```

`time_period` holds text, so compare it with `"2022"`. A dataset names its columns by the codes DFO uses, with names in the `_label` column beside each.

A share divides each row by its year's total, and growth compares two years of one donor:

```ts
const total = in2022.reduce((sum, row) => sum + row.value, 0);
const shares = in2022.map((row) => ({ donor: row.donor, share: row.value / total }));
console.log(shares.slice(0, 5));

const in2015 = new Map(
  rows.filter((row) => row.year === "2015").map((row) => [row.donor, row.value]),
);
const growth = in2022.flatMap((row) => {
  const before = in2015.get(row.donor);
  return before ? [{ donor: row.donor, growth: row.value / before - 1 }] : [];
});
console.log(growth.sort((a, b) => b.growth - a.growth).slice(0, 5));
```

Check the `unit_label` column before you divide or add amounts from two datasets. `answer.fetch({ currency: "EUR", priceBasis: "constant", baseYear: 2022 })` puts amounts in one unit.

## Store the calculation on DFO

A calculation DFO stores has an id, versions and a citation like any dataset, so you can fetch it again, compare its versions, and draw it on a card. The client has no method for it. Send the calculation to `POST /datasets` with `client.request`, and fetch the id that comes back:

```ts
const reply = await client.request("POST", "/datasets", {
  json: {
    derive: {
      inputs: { aid: answer.datasets[0] },
      steps: [{ as: "top", input: "aid", op: "rank", by: "value", limit: 5, period: 2022 }],
    },
  },
});
const { id } = reply.json() as { id: `spec_${string}` };
const top = await client.fetch(id);
console.log(String(top));
```

`inputs` names up to 8 datasets, each by its `spec_` id, which reads the dataset's latest version, or as `{ dataset: "spec_…", version: "cv_…" }`, which reads that version alone. `steps` holds 1 to 20 steps. Each step names its result in `as`, and reads an input or an earlier step in `input`. The last step's result is the dataset. `DatasetCreateRequest` in `@developmentfinance/client/wire` types the body.

| `op`        | Computes                                             | Members beside `as` and `input`                                                                                          |
| ----------- | ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| `filter`    | The rows that match a condition                      | `where`, such as `{ column: "period", comparison: ">=", value: 2020 }` or `{ column: "recipient", in: ["country/KEN"] }` |
| `aggregate` | One row per combination of the `by` columns and year | `by`, a column or an array; `operation` (`sum`, `mean`, `max`, `min`); `period: "all"` for one row over all years        |
| `rank`      | The largest or smallest rows                         | `by: "value"`; `order` (`asc`, `desc`); `limit`, 10 by default; `period`, the latest year by default; `partition_by`     |
| `growth`    | The change between two years                         | `period`, such as `{ from: 2015, to: 2022 }`; `operation` (`relative`, `difference`)                                     |
| `share`     | Each row of `input` divided by a row of `of`         | `of`; `by`; `operation` (`share`, `quotient`)                                                                            |
| `compare`   | `input` minus `of`, or their sum                     | `of`; `by`; `operation` (`difference`, `sum`)                                                                            |
| `join`      | The rows of `input` beside the matching rows of `of` | `of`; `by`                                                                                                               |

Steps call the columns `provider`, `recipient`, `place` and `period`. `by` on a step of two sides takes a column, an array, or a map from a column of `input` to the column of `of` with the same members, such as `{ recipient: "place" }`. Aid per person in one request:

```ts
const aid = await client.search("ODA from Germany to Kenya, 2015 to 2022");
const people = await client.search("Kenya population, 2015 to 2022");
const stored = await client.request("POST", "/datasets", {
  json: {
    derive: {
      inputs: { aid: aid.datasets[0], people: people.datasets[0] },
      steps: [
        {
          as: "per_person",
          input: "aid",
          op: "share",
          operation: "quotient",
          of: "people",
          by: { recipient: "place" },
        },
      ],
    },
  },
});
const perPerson = await client.fetch((stored.json() as { id: `spec_${string}` }).id);
console.log(String(perPerson));
```

The id follows from the inputs and the steps, so the same calculation gets the same id each time. `client.fetch(top.ref)` reads the version you received, and `client.fetch(top.ref, { latest: true })` its latest version. A step DFO cannot run rejects with `InvalidRequestError` and the code `derive_step_invalid`, whose message names the step, and `error.problem.cause` holds the reason. A member left out for missing data is named in a warning of the dataset.

## Next

- [The README](../README.md) covers narrowing a fetch, party totals, and refs.
- [Cards and shares](shares.md) publishes a figure as a chart or a table.
