# Compute a figure

Search returns published figures and computes nothing on top. For a ranking, a sum, a share or a growth rate, fetch the figures behind it and compute in pandas or polars, or have DFO store the calculation as a dataset of its own.

The blocks on this page run in order, as cells of one notebook.

## Compute in pandas

Fetch the amounts with `party_totals=False`, so a sum counts each provider and recipient once. A provider column can hold group totals, such as "DAC countries", beside their members:

```python
import dfo

answer = dfo.search("ODA to Ethiopia from each donor, 2015 to 2022")
data = answer.fetch(party_totals=False)
df = data.to_pandas()

in_2022 = df[df["time_period"] == "2022"]
print(in_2022.nlargest(5, "value")[["financingProvider_label", "value"]])
```

`time_period` holds text, so compare it with `"2022"`. A dataset names its columns by the codes DFO uses, with names in the `_label` column beside each, as [Read the columns](datasets.md#read-the-columns) lists them.

A share divides each row by its year's total, and growth compares two columns of a pivot:

```python
df["share"] = df["value"] / df.groupby("time_period")["value"].transform("sum")

by_year = df.pivot_table(
    index="financingProvider_label",
    columns="time_period",
    values="value",
    aggfunc="sum",
)
growth = by_year["2022"] / by_year["2015"] - 1
print(growth.nlargest(5))
```

Two datasets merge on a role and the year. Aid from Germany per person in Kenya divides one by the other:

```python
aid = dfo.search("ODA from Germany to Kenya, 2015 to 2022").fetch().to_pandas()
people = dfo.search("Kenya population, 2015 to 2022").fetch().to_pandas()

both = aid.merge(
    people,
    left_on=["financingRecipient", "time_period"],
    right_on=["observationAbout", "time_period"],
    suffixes=("", "_people"),
)
both["per_person"] = both["value"] / both["value_people"]
print(both[["time_period", "per_person"]])
```

Check `unit_label` before you divide or add amounts from two datasets. `fetch(currency="EUR", price_basis="constant", base_year=2022)` puts amounts in one unit, as [Fetch in another currency](datasets.md#fetch-in-another-currency) describes.

The same ranking in polars:

```python
import polars as pl

frame = data.to_polars()
print(
    frame.filter(pl.col("time_period") == "2022")
    .top_k(5, by="value")
    .select("financingProvider_label", "value")
)
```

## Store the calculation on DFO

A calculation DFO stores has an id, versions and a citation like any dataset, so you can fetch it again, compare its versions, and draw it on a card. The client has no method for it. Send the calculation to `POST /datasets` with `client.request`, and fetch the id that comes back:

```python
with dfo.Client() as client:
    reply = client.request(
        "POST",
        "/datasets",
        json={
            "derive": {
                "inputs": {"aid": answer.datasets[0]},
                "steps": [
                    {
                        "as": "top",
                        "input": "aid",
                        "op": "rank",
                        "by": "value",
                        "limit": 5,
                        "period": 2022,
                    }
                ],
            }
        },
    )
    top = client.fetch(reply.json()["id"])

print(top)
```

`inputs` names up to 8 datasets, each by its `spec_` id, which reads the dataset's latest version, or as `{"dataset": "spec_…", "version": "cv_…"}`, which reads that version alone. `steps` holds 1 to 20 steps. Each step names its result in `as`, and reads an input or an earlier step in `input`. The last step's result is the dataset.

| `op`        | Computes                                             | Members beside `as` and `input`                                                                                                |
| ----------- | ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `filter`    | The rows that match a condition                      | `where`, such as `{"column": "period", "comparison": ">=", "value": 2020}` or `{"column": "recipient", "in": ["country/KEN"]}` |
| `aggregate` | One row per combination of the `by` columns and year | `by`, a column or a list; `operation` (`sum`, `mean`, `max`, `min`); `period: "all"` for one row over all years                |
| `rank`      | The largest or smallest rows                         | `by: "value"`; `order` (`asc`, `desc`); `limit`, 10 by default; `period`, the latest year by default; `partition_by`           |
| `growth`    | The change between two years                         | `period`, such as `{"from": 2015, "to": 2022}`; `operation` (`relative`, `difference`)                                         |
| `share`     | Each row of `input` divided by a row of `of`         | `of`; `by`; `operation` (`share`, `quotient`)                                                                                  |
| `compare`   | `input` minus `of`, or their sum                     | `of`; `by`; `operation` (`difference`, `sum`)                                                                                  |
| `join`      | The rows of `input` beside the matching rows of `of` | `of`; `by`                                                                                                                     |

Steps call the columns `provider`, `recipient`, `place` and `period`. `by` on a step of two sides takes a column, a list, or a map from a column of `input` to the column of `of` with the same members, such as `{"recipient": "place"}`. Aid per person in one request:

```python
with dfo.Client() as client:
    (aid_id,) = client.search("ODA from Germany to Kenya, 2015 to 2022").datasets
    (people_id,) = client.search("Kenya population, 2015 to 2022").datasets
    reply = client.request(
        "POST",
        "/datasets",
        json={
            "derive": {
                "inputs": {"aid": aid_id, "people": people_id},
                "steps": [
                    {
                        "as": "per_person",
                        "input": "aid",
                        "op": "share",
                        "operation": "quotient",
                        "of": "people",
                        "by": {"recipient": "place"},
                    }
                ],
            }
        },
    )
    per_person = client.fetch(reply.json()["id"])

print(per_person)
```

The id follows from the inputs and the steps, so the same calculation gets the same id each time. `dfo.fetch(top.ref)` reads the version you received, and `dfo.fetch(top.ref, latest=True)` its latest version. A step DFO cannot run raises `InvalidRequestError` with the code `derive_step_invalid`, whose message names the step, and `error.problem["cause"]` holds the reason. A member left out for missing data is named in a warning of the dataset.

## Next

- [Datasets and versions](datasets.md) covers what a fetch returns and how to read the same rows again.
- [Cards and shares](shares.md) publishes a figure as a chart or a table.
