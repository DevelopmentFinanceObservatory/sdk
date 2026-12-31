# Answers and choices

`dfo.search(question)` returns an `Answer`, which holds Search's reading of each part of the question. Print it to see Search's sentence and the line to type next. `answer.fetch()` builds the data when the answer has no gap, and raises `IncompleteAnswerError` before any build when it has one.

The code blocks on this page run in order, as cells of one notebook.

## Read an answer

A question can ask for several things. "GDP of Kenya and health spending per capita in Kenya" has two parts, and Search gives one sentence covering both:

```text
Kenya's GDP, 1960 to 2025. Current US dollars · World Development Indicators. Kenya's health expenditure per capita in international dollars, 2000 to 2023. World Development Indicators.
  Fetch: answer.fetch()
```

```python
import dfo

answer = dfo.search("GDP of Kenya and health spending per capita in Kenya")
print(answer)
print(answer.complete)  # True: `gaps` is empty
print(len(answer.datasets))  # 2: one dataset per distinct reading
```

`answer.fetch()` builds each reading once and stacks the members into one long table, with a `part` column that holds the words of the question each row answers, such as `GDP`. Where two readings answer the same words, as in "aid from Germany to Kenya and aid from France to Ghana", the column holds each reading's sentence. `member.parts` lists the same words for each of `data.members`. Readings that share a dataset share a member, whose `part` joins the words of both, and a table of one member gets no `part` column.

| Attribute   | Holds                                                                    |
| ----------- | ------------------------------------------------------------------------ |
| `sentence`  | Search's sentence for the whole answer (`None` for a declined answer)    |
| `parts`     | One part per variable asked, in the question's order                     |
| `datasets`  | The dataset ids of the parts with a reading, each once                   |
| `complete`  | Whether `gaps` is empty                                                  |
| `gaps`      | The parts that stop a complete dataset, each a `Gap`                     |
| `kind`      | `resolution` or `declined`                                               |
| `reason`    | Why Search declined, such as `requires_analysis` or `catalogue_question` |
| `warnings`  | Search's warnings for the whole answer                                   |
| `timed_out` | Whether Search stopped at its time limit                                 |
| `trace_id`  | The Search response's trace id. Quote it when you report a reading       |

In a notebook the answer renders as HTML with the same content.

## Choose a reading

When a part has several readings, the answer lists them, numbered from 0, and ends with the line that settles it. "GDP of Kenya and government education spending in Kenya" has one answered part and one with two readings:

```text
Answered 1 of 2 parts of your question.
  answered "GDP": Kenya's GDP, 1960 to 2025. Current US dollars · World Development Indicators.
  missing  "government education spending": 2 readings
    [0] Kenya's percent of total government expenditure on education, 1980 to 2025. World Development Indicators
    [1] Kenya's percent of nominal GDP spent on education, 1971 to 2025. World Development Indicators
  Choose: answer.choose(0).fetch()
  Or take the answered part: answer.fetch(partial=True)
```

`answer.choose(option)` picks in the only part that awaits a choice. `answer.choose(option, part=...)` names the part, by its index or its words in the question. The option is its index, its label, or its whole line as the list prints it, such as `"Kenya's percent of nominal GDP spent on education, 1971 to 2025. World Development Indicators"`. A closing full stop makes no difference, and a line copied from the TypeScript client's printout works too:

```python
answer = dfo.search("GDP of Kenya and government education spending in Kenya")
print(answer)

chosen = answer.choose(0, part="government education spending")
data = chosen.fetch()
print(data)
print(data.to_pandas()["part"].value_counts())
```

A choice makes one Search request, which runs no language model. The new answer, its sentence and its "Assumed: ..." clause are Search's. `choose` raises `InvalidRequestError` with the code `choice_invalid` when no part awaits a choice, several do and none is named, or the part or option is unknown. The message lists the valid choices.

The order of readings can change between searches. The run above lists the share of the budget first, and another run of the same question can list it second. In a script that runs again later, keep `data.ref` from the dataset you built and fetch that. [Datasets and versions](datasets.md) covers refs.

Each reading is also a dataset you can fetch on its own, without a new search:

```python
answer = dfo.search("government education spending Kenya")
candidate = answer.parts[0].candidates[1]
print(candidate.sentence)

data = dfo.fetch(candidate.spec)
print(len(data))
```

### A place that matches several

"Congo" names two countries. The part has one reading for each, and its sentence names the country in full:

```text
Answered 0 of 1 part of your question.
  missing  "GDP": 2 readings
    [0] Democratic Republic of the Congo's GDP, 1960 to 2025. Current US dollars · World Development Indicators
        Note: No years were given, so the answer covers every year with data.
    [1] Republic of the Congo's GDP, 1960 to 2025. Current US dollars · World Development Indicators
        Note: No years were given, so the answer covers every year with data.
  Choose: answer.choose(0).fetch()
```

```python
answer = dfo.search("GDP of Congo")
print(answer)

chosen = answer.choose(0)
print(chosen)
```

```text
Democratic Republic of the Congo's GDP, 1960 to 2025. Current US dollars · World Development Indicators.
  Fetch: answer.fetch()
```

Whether Search asks or picks a country for you depends on the wording, so a script that cannot stop to ask uses the full name, "GDP of the Democratic Republic of the Congo". [Look up a place code](../README.md#look-up-a-place-code) lists every place a name matches.

## Read a part from another source

A part's sources are the datasets that can answer that part. Each part lists them in `part.sources`, one `PartSource` each. "ODA to Kenya in 2022" reads OECD DAC2a, and the CRS publishes the same quantity:

```python
answer = dfo.search("ODA to Kenya in 2022")
for row in answer.parts[0].sources:
    state = "current" if row.current else row.reason or row.status
    print(row.key, row.label, state)
```

`answer.follow(source)` reads the part from another offered source, named by its `key` or its exact `label`, and returns Search's answer:

```python
offered = [
    row
    for row in answer.parts[0].sources
    if row.status == "offered" and not row.current
]
if offered:
    print(answer.follow(offered[0].key).sentence)
```

The other parts keep their answers. An index into `part.sources` also names a row, but it holds only within the answer it came from, since another search can list the rows in another order, so a script names the row by its key. Without `part`, `follow` reads the only part with a row to follow. In a question of several parts, name the part by its index or its words, as in `answer.follow(key, part="gross ODA")`. `caveats` holds codes for how a source's figures differ, such as `concept_narrower`, and `measure_label` names the measure of a source that shows another one than the part. `print(answer)` lists the sources to follow.

Following the current row or a greyed one raises `InvalidRequestError` with the code `choice_invalid` before any request, and a greyed row's `reason` says why its source cannot answer, such as `role_not_published`.

`part.alternatives` lists the other readings Search offers for a part, such as another measure or unit. Each `Alternative` has a `relation`, an `axis` and a `label`, and `answer.follow(alternative)` reads the part that way:

```python
answer = dfo.search("ODA from Germany to Kenya")
for alternative in answer.parts[0].alternatives:
    print(alternative.relation, alternative.axis, alternative.label)
```

## Take the answered parts

`fetch(partial=True)` builds the parts that have a reading and lists the rest in `data.missing`. In "debt service paid by Kenya and the price of tea in Kenya", Search finds no indicator for the price of tea:

```text
<Dataset External debt service of Kenya
  Source: World Bank International Debt Statistics (IDS)
  Version: cv_4997dc1ba6797973f8b96b0f303a0be3 (exact), held until 29 January 2027, not pinned
  Rows: 56, time_period as text, such as "2022" or "2021/2022"
  Incomplete: 1 part(s) left out
  Keep: data.save(path) · newest later: dfo.fetch(data.ref, latest=True)>
```

```python
answer = dfo.search("debt service paid by Kenya and the price of tea in Kenya")
data = answer.fetch(partial=True)
print(data)

for gap in data.missing:
    print(gap.kind, gap.message)
```

The file `data.save` writes keeps the gaps, and `dfo.load` reads them back. `to_pandas().attrs["missing"]` holds each gap's kind and message. `fetch(partial=True)` raises `IncompleteAnswerError` when no part has a reading.

Leave `partial` off in a scheduled job. A question that resolved in full this month can come back half-answered next month, and the job then stops with a message where it would have published half the data.

## Fetch in another currency

`answer.fetch(currency="EUR", price_basis="constant", base_year=2022)` converts every reading of the answer to constant 2022 euros, then builds them. The `unit_label` column states the unit of each row, such as "Constant 2022 euros, donor prices". The alternatives of a part whose `axis` is `unit` name the currencies its reading converts to. A reading the server cannot convert raises its code, such as `rate_coverage_gap`, whatever `partial` says, since the request asks for rates or prices the tables lack. [Fetch in another currency](datasets.md#fetch-in-another-currency) has the rules.

## When the reading differs from the question

Search fetches published figures and computes nothing on top. "top 5 donors to Ethiopia in 2022" returns the amounts for every donor, and the answer lists what it did not do under its sentence:

```text
Net disbursements (bilateral flows) to Ethiopia from 73 providers for official development assistance in 2022. Current US dollars · OECD DAC2a. You asked for a ranking. This shows the amounts behind it, because Search does not compute rankings. This lists the official donors OECD DAC2a reports, since ODA counts official finance. The 46 private donors that report to this table, such as foundations, are left out because their flows are private development finance. Assumed: official development assistance.
  Not done: rank ("top 5 donors")
  Note: The answer covers official development assistance of every aid type.
  Note: No provider was named, so the answer covers all 73 providers with data to Ethiopia.
  Fetch: answer.fetch()
```

`fetch` builds the data and issues one `SearchWarning` that repeats these lines, so a script's log shows what the table leaves undone:

```text
SearchWarning: Search's reading differs from your question:
  Not done: rank ("top 5 donors")
  You asked for a ranking. This shows the amounts behind it, because Search does not compute rankings.
  This lists the official donors OECD DAC2a reports, since ODA counts official finance. The 46 private donors that report to this table, such as foundations, are left out because their flows are private development finance.
  Note: The answer covers official development assistance of every aid type.
  Note: No provider was named, so the answer covers all 73 providers with data to Ethiopia.
```

The dataset keeps the differences in `departures`, what Search assumed in `assumptions`, and the skipped steps in `requested_operations`. `data.save` writes all three. The ranking is yours to compute:

```python
answer = dfo.search("top 5 donors to Ethiopia in 2022")
print(answer)

data = answer.fetch()

for operation in data.requested_operations:
    print(operation.verb, operation.phrase)  # rank top 5 donors

df = data.to_pandas()
top = df.groupby("financingProvider_label")["value"].sum().nlargest(5)
print(top)
```

```text
financingProvider_label
United States of America                 1.437013e+09
International Development Association    1.329939e+09
Germany                                  2.525215e+08
European Union institutions              2.377344e+08
Global Fund                              2.072162e+08
Name: value, dtype: float64
```

The table leaves out group and total rows, such as "DAC countries", so the ranking compares single donors. `fetch(party_totals=True)` keeps them, marked `total` in `financingProvider_party_kind`.

`fetch(strict=True)` raises the `SearchWarning` where `fetch` would issue it, and does the same for the dataset's own warnings. Use it where a reading that differs from the question should stop the run:

```python
try:
    answer.fetch(strict=True)
except dfo.errors.SearchWarning as warning:
    print(warning)
```

## Share an answer

`answer.to_json()` writes the question and Search's response as JSON. `dfo.Answer.from_json(text)` reads it back into an answer that chooses and fetches as the first one did, through the default client or the one you pass as `client=`:

```python
answer = dfo.search("government education spending Kenya")
text = answer.to_json()

restored = dfo.Answer.from_json(text)
print(restored == answer)  # True
data = restored.choose(1).fetch()
print(data.sentence)
```

An answer to a search by series codes keeps the codes, one per part, so the answer read back checks each reading against the code asked for. `to_json` writes `format_version` 4, and `from_json` reads that format alone. Formats 1 to 3 hold answers from `/api/v1`, which DFO does not serve, so they raise `FormatError`, which says to ask the question again. The answer reads its sources once, when it is built or read back: an edit to `answer.raw` changes neither `to_json()`, what the answer shows, nor what `follow` posts.

A web app uses this to show the readings on one request and build the reader's choice on the next. The JSON is plain data, and a browser can edit it before posting it back, so the answer can carry any reading and its builds run on your key. With a public-tier key that costs quota, so rate-limit the routes per visitor. With a key beyond the public tier, keep the JSON on the server under a random id the page sends back, or sign it before it leaves. The TypeScript client reads the same JSON with `Answer.fromJSON`.

## Declined answers

Search declines a question that asks for an argument and names no data. A declined answer has no parts, and `fetch` raises `DeclinedError` with the code `answer_declined`:

```python
answer = dfo.search("should donors give more aid to Kenya?")
print(answer.kind, answer.reason)  # declined requires_analysis

try:
    answer.fetch()
except dfo.errors.DeclinedError as error:
    print(error)
```

```text
Search declined the question: it asks for an argument and names no data to show.
  Next: ask for a figure DFO publishes; dfo.lookup.stat_vars() lists the indicators DFO holds.
[answer_declined trace=ebc1967a88fb4655a42b421f736a425e]
```

`print(answer)` shows the same two lines. "What data do you have?" is declined with the reason `catalogue_question`, and its next line names `dfo.lookup.stat_vars()` too.

## List what DFO holds

`dfo.lookup.stat_vars()` lists the StatVars DFO Search serves, one row per StatVar, with its name, origins, datasets and sources. `origin=`, `source=` and `dataset=` narrow it:

```python
dfo_own = dfo.lookup.stat_vars(origin="dfo")
print(dfo_own)
print(dfo_own.to_pandas()["name"].head(2).tolist())
```

```text
34,667 StatVars, complete
['Official development finance mobilising private finance (gross disbursements)', 'Official development finance mobilising private finance through guarantees (gross disbursements)']
```

A StatVars is a table. `to_pandas()`, `to_polars()` and `to_arrow()` convert it, and `for row in stat_vars` raises `TypeError` naming them. `len(stat_vars)` counts the StatVars, and `stat_vars.total` gives the same count, or None when the list is not complete. `complete` is False when the server marks the table incomplete, and when `origin=` names an origin the deployment does not serve, with the gap `origin_not_served` in `stat_vars.gaps`. Every list keeps the table's gaps, such as `labels_not_held`, filtered or not. `to_pandas()` puts `complete`, `gaps`, `built_from` and `origins_served` in the frame's `attrs`, and `to_arrow()` in the schema metadata. A `source` or `dataset` the table does not list raises `NotFoundError` with the code `node_not_held`, naming the nearest it lists. `stat_vars.built_from` names the catalogue, coverage and code index builds the table was read from. Each call downloads the file, and the client keeps the decoded table in memory while the file is unchanged.

## Gap kinds

`answer.gaps` and `IncompleteAnswerError.gaps` hold one `Gap` per part without a reading, with its `part_index`, `part`, `kind`, `message`, and `options`. A part with several readings offers its candidates as options, one per country where a place name matches several. A gap that lists choices of another kind offers an `Option` for each.

| `kind`           | What it means                                                     | What to do                              |
| ---------------- | ----------------------------------------------------------------- | --------------------------------------- |
| `choice`         | Several readings, such as one per country a place name matches    | `answer.choose(option, part=...)`       |
| `no_data`        | Understood, and DFO holds no data for it                          | Ask for other years, places or measures |
| `not_understood` | Search could not match a word to a measure, place, source or unit | Reword the part                         |
| `unsupported`    | Understood, and outside what DFO answers                          | Ask a different question                |
| `timed_out`      | Search reached its time limit before the part resolved            | Search again, or ask for less at once   |
| `unknown`        | A part status this client does not know                           | Upgrade `development-finance`           |

## Part classes

Each part is one of five classes in `dfo.types`, and each matches on its main field:

```python
from dfo import types

answer = dfo.search("government education spending Kenya")

for part in answer.parts:
    match part:
        case types.DefinitePart(spec):
            print("reading:", spec.sentence)
        case types.CandidatesPart(candidates):
            for index, candidate in enumerate(candidates):
                print(f"[{index}]", candidate.sentence)
        case types.NoDataPart(reason) | types.UnsupportedPart(reason):
            print(reason, part.message)
        case _:
            print("a status this client does not know:", part.status)
```

- `DefinitePart(spec)` has one reading.
- `CandidatesPart(candidates)` has several, in the server's order. Each `Candidate` has a `spec`, `sentence`, `label`, which is the sentence, `assumptions`, and `warnings`. A warning about one reading sits on that candidate, such as `observations_withdrawn` for a reading shown without its figures, and `print(answer)` shows it under the reading. `truncated` is True when the server left readings out.
- `NoDataPart(reason)` has no reading. `reason` is a code such as `variable_not_resolved` or `entity_ambiguous`, `message` is the server's explanation, and `options` holds the places or sources that would settle it.
- `UnsupportedPart(reason)` was understood and is outside what DFO answers.
- `UnknownPart(status, raw)` has a status newer than this client. Upgrade `development-finance` to read it.

Every part also carries `variable_text` (the question's words for it), `sentence`, `departures`, `operations`, `assumptions`, `warnings`, and `sources`, the sources its answer can read from. Each `Assumption` is a choice Search made that the question left open, such as the aid type, with its `kind`, `binding_ref`, `text`, and `refs`. The sentence states them in its "Assumed: ..." clause.

## Next

- [Datasets and versions](datasets.md) covers what `fetch` returns and how to get the same rows back later.
- [Errors](errors.md) lists `IncompleteAnswerError`, `DeclinedError`, and the rest by what you do next.
