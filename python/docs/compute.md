# Compute a figure

Search returns published figures and computes nothing on top. For a ranking, a sum, a share or a growth rate, `dfo.analysis` describes the calculation and `dfo.fetch` has DFO run it. The result is a dataset like any other, with an id, versions, a citation and a ref.

The blocks on this page run in order, as cells of one notebook.

## Run a calculation

Each function of `dfo.analysis` returns a `Recipe`, which holds no data and sends no request. `dfo.fetch` stores the calculation on DFO, waits for the result and returns it as a `Dataset`. Aid from Germany per person in Kenya divides one dataset by another:

```python
import dfo
from dfo import analysis

(aid,) = dfo.search("ODA from Germany to Kenya, 2015 to 2022").datasets
(people,) = dfo.search("Kenya population, 2015 to 2022").datasets

per_person = dfo.fetch(analysis.quotient_of(aid, people, by={"recipient": "place"}))
print(per_person)
```

A calculation starts from a dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or another recipe. A `Dataset` or a ref has to hold one dataset, so pass the ids of `answer.datasets` one by one.

## Pick the operation

| Function                                                    | Computes                                                           | Scale of `value`                                              |
| ----------------------------------------------------------- | ------------------------------------------------------------------ | ------------------------------------------------------------- |
| `filter(data, keep=, where=, level=)`                       | The rows that meet every condition                                 | The unit of `data`                                            |
| `aggregate(data, by=, operation="sum")`                     | One value a year for each combination of the `by` columns          | The unit of `data`                                            |
| `rank(data, period=, limit=10, order="desc")`               | The largest or smallest lines, in the newest year by default       | The unit of `data`                                            |
| `growth(data, period=, operation="relative")`               | The change of each line between two years                          | A fraction, 0.25 for a 25% rise. `"difference"` gives amounts |
| `share_of(data, by=)`, `share_of(data, total, by=, match=)` | Each value as a share of its year's sum, or of the rows of `total` | Per cent, 0 to 100                                            |
| `quotient_of(data, other, by=)`                             | `data` divided by `other`                                          | A plain ratio                                                 |
| `compare(data, other, by=)`                                 | `data` minus `other`, over the years both have                     | The unit of `data`                                            |
| `sum_of(data, other, by=)`                                  | `data` plus `other`, over the years both have                      | The unit of `data`                                            |
| `join(data, other, by=)`                                    | The rows of both in one table, told apart by `stat_var`            | Each row in its own unit                                      |

Columns go by the words `provider`, `recipient`, `place`, `period` and `value`, and by the names of code columns such as `crsPurpose`. `origin` and `destination` name `provider` and `recipient` as well.

A share and a relative growth differ in scale: a share of a quarter is `25.0`, and growth of a quarter is `0.25`.

```python
(donors,) = dfo.search("ODA to Ethiopia from each donor, 2015 to 2022").datasets

shares = dfo.fetch(analysis.share_of(donors, by="provider"))
growth = dfo.fetch(analysis.growth(donors, period=(2015, 2022)))
```

`time_period` of a growth row, or of a ranking over several years, names both ends, as in `"2015/2022"`.

`period` takes a year, `dfo.latest_year(offset)`, or a pair of them. `rank` also takes `"all"`. The latest year is the newest one that at least half the lines have, so it can be older than the newest year in the table. `rank` keeps every line tied at the last place, so a ranking can hold more than `limit` lines, and `limit="all"` keeps them all.

### Match the rows of two datasets

`by` on a function of two datasets says which rows belong together. It takes a column, a list of columns, or a map from a column of the first dataset to the column of the second with the same members, such as `{"recipient": "place"}`. Without `by`, `quotient_of` and `share_of` divide the total of one dataset by the total of the other, one line a year, and `compare` and `sum_of` match the columns both name alike.

`share_of` with a `total` and a `by` can divide two ways. `match="keyed"` divides each row by the row of `total` with the same members, and `match="pooled"` divides every row by the year's sum of `total`. DFO chooses when one alone fits, and otherwise refuses with the cause `share_of_key_unknown` until you state one.

## Chain steps

Every function is a method of `Recipe` too, so one calculation can hold several steps. The three donors whose aid grew the most since 2015, and the three largest of those that gave more than 10 million dollars in 2022:

```python
fastest = analysis.growth(donors, period=(2015, 2022)).rank(limit=3)
print(dfo.fetch(fastest))

large = analysis.filter(donors, where=("value", ">", 10_000_000))
top = large.rank(period=2022, limit=3)
print(dfo.fetch(top))
```

DFO runs the steps in one build. A recipe that reads another recipe sends its steps along, and a step two later steps read runs once. Fetch the whole recipe rather than each result in turn, since a step over a stored result settles the latest year from the rows that result kept.

`print(recipe)` shows the calls, two recipes that describe the same calculation are equal, and `recipe.derive()` gives the request the client sends. The dataset's id follows from that request, so the same recipe gets the same id each time.

## Follow new data, or fix the versions

A calculation over dataset ids or specs follows its inputs. `dfo.fetch(ref, latest=True)`, or the same recipe again, returns a version computed from their latest versions:

```python
result = dfo.fetch(top)
same_rows = dfo.fetch(result.ref)
newest = dfo.fetch(result.ref, latest=True)
print(newest.ref == result.ref)  # True while DFO holds no newer data
```

A `Dataset` or a `DatasetRef` as an input fixes the version it holds, so the calculation reads those rows each time it runs:

```python
data = dfo.fetch(donors)
fixed = dfo.fetch(analysis.rank(data, limit=3))
```

A chart that should follow new data needs dataset ids as inputs, since a calculation over fixed versions never changes.

`data.save`, `dfo.pin`, `dfo.cite`, `dfo.cards` and `dfo.share` take a computed dataset as they take a fetched one.

## Read what a step left out

A step leaves out a member it has no figure for, such as a recipient without a population. `data.warnings` names each one, and the fetch issues a `DataWarning` for every warning above `info`:

```python
for warning in per_person.warnings:
    print(warning.code, warning.severity, warning.message)
    for member in warning.params.get("members", ()):
        print(" ", member["id"], member["label"])
```

`members_left_out` has the step, the members and the reason in `params`. `stat_vars_summed`, an `info` warning, says that each value is the sum of several variables, which every step but `filter` makes of a dataset that holds more than one. `dfo.fetch(recipe, strict=True)` raises a warning above `info` in place of issuing it.

A calculation DFO cannot run raises `InvalidRequestError`, whose message names the call at fault. [Errors](errors.md#a-calculation-dfo-cannot-run) covers the causes.

## Open a party before grouping by it

A dataset that says nothing of a party cannot be grouped by it. "ODA for education from Germany" names the provider alone, and a step that reads `recipient` is then refused with `derive_step_invalid` and the cause `role_ambiguous`. `dfo.edit` with None for the role stores the dataset with a row for each recipient:

```python
(german,) = dfo.search("ODA for education from Germany, 2015 to 2022").datasets
by_recipient = dfo.edit(german, entities={"recipient": None})

print(dfo.fetch(analysis.rank(by_recipient, period=2022, limit=5)))
```

Only a party the source publishes can be opened. "ODA from Germany" reads OECD DAC1, which names no recipients, so a fetch of that edit raises `InvalidRequestError` with the code `role_signature_incompatible`. Name the recipients in the question, as in "ODA from Germany by recipient", to read a source that has them.

A calculation reads a flow without its group totals, such as "DAC countries", so a sum counts each provider and recipient once.

## Send a raw derive

The API takes a few options the functions leave out, such as `leave_out` on an aggregate and `per_period` on a ranking. `recipe.derive()` gives a body to start from. Change it, send it to `POST /datasets` with `client.request`, and fetch the id that comes back:

```python
body = analysis.rank(donors, period="all", limit=3).derive()
body["steps"][0]["per_period"] = True

with dfo.Client() as client:
    reply = client.request("POST", "/datasets", json={"derive": body})
    each_year = client.fetch(reply.json()["id"])

print(each_year)
```

The three largest donors of each year come back, where the recipe alone ranks the donors over all the years together. A derive holds up to 8 inputs and 20 steps.

## Compute in pandas

For anything else, compute on the rows. Fetch the amounts with `party_totals=False`, so a sum counts each provider and recipient once:

```python
df = dfo.fetch(donors, party_totals=False).to_pandas()

in_2022 = df[df["time_period"] == "2022"]
print(in_2022.nlargest(5, "value")[["financingProvider_label", "value"]])

df["share"] = df["value"] / df.groupby("time_period")["value"].transform("sum")
```

`time_period` holds text, so compare it with `"2022"`. Check `unit_label` before you divide or add amounts from two datasets. `fetch(currency="EUR", price_basis="constant", base_year=2022)` puts amounts in one unit, as [Fetch in another currency](datasets.md#fetch-in-another-currency) describes. [Read the columns](datasets.md#read-the-columns) lists the columns of a table.

## Reference

`filter` takes at least one of three conditions, and applies them in this order:

- `keep` binds columns to the ids to keep, such as `{"recipient": ["country/KEN"]}`. A value can be a found match, a node or a member from `dfo.lookup`, as [Look up a name](datasets.md#look-up-a-name) shows.
- `where` takes a comparison `(column, operator, value)`, or a list of them. The operators are `"="`, `"!="`, `"<"`, `"<="`, `">"` and `">="`.
- `level` binds a column to a level of place, such as `{"place": "Country"}`.

The other options:

- `aggregate`: `operation` is `"sum"`, `"mean"`, `"max"` or `"min"`. `period="all"` gives one value over all years, for which `by` can be `[]`. `allow_sparse=True` counts a group as present in a year when any part of it has a value. A mapping in `by`, such as `{"role": "crsPurpose", "level": 0}`, groups a code list by one of its levels.
- `growth`: `period=(None, 2022)` starts at the oldest year at least half the lines have, and `(2015, None)` ends at the newest.
- `rank`: `operation` says how several years become one value, `"sum"` by default. `partition_by` ranks each combination of its columns on its own, each with its own `limit`, and `order="asc"` puts the smallest first.

## Next

- [Datasets and versions](datasets.md) covers what a fetch returns and how to read the same rows again.
- [Cards and shares](shares.md) publishes a figure as a chart or a table.
