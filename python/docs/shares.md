# Cards and shares

`dfo.cards` stores a chart, a table, or a headline number that DFO draws from a Dataset, and `dfo.share` publishes cards under one link that a page or an embed shows.

Cards and shares are public. Anyone with a share's link sees its page and can download the data behind each card from its data URLs, with no key. Share only data you would publish.

Publishing on `developmentfinance.org` needs an API key, so store one with `dfo auth login` first, as [Keys and credentials](keys.md) shows. A card or share belongs to the account key that made it, and only that key can change it or take it down.

The blocks on this page run in order, as cells of one notebook.

## Make cards and publish a share

A card draws one version of one Dataset, every series it holds unless `select` names some. Make a line chart and a headline number of German aid to Kenya, then publish both:

```text
Card(line comp_01KA1V6R0N8Y3T5W2Q9XHZ4M7D, "German aid to Kenya", draws spec_9228e0b343069b1ef9b7f8710c92b03f at cv_b92d94774702c7f05f2075d0b03dd756)
Card(stat comp_01KA1V6S4B7C1E9G5J2KMN8P3R, "Change since 2018", draws spec_9228e0b343069b1ef9b7f8710c92b03f at cv_b92d94774702c7f05f2075d0b03dd756)
Share(live https://developmentfinance.org/s/k3Qx8vTa, 2 slots, revision 1)
https://developmentfinance.org/s/k3Qx8vTa
https://developmentfinance.org/embed/k3Qx8vTa
```

<!-- docs-check: skip: needs an account key -->

```python
import dfo

aid = dfo.search("ODA from Germany to Kenya, 2018 to 2023").fetch()

line = dfo.cards.line(aid, title="German aid to Kenya")
stat = dfo.cards.stat(
    aid, year=2023, compare_to=2018, change="percent", title="Change since 2018"
)
print(line)
print(stat)

share = dfo.share([line, stat], latest=True)
print(share)
print(share.url)
print(share.embed_url)
```

Each card takes a slot, numbered from 1 in the order given. `share.url` is the page, `share.embed_url` the same cards for an iframe, and `share.data_urls` holds one CSV link per slot.

`latest` has no default, because it decides what the link shows over time:

- `latest=True` makes a live share. Each card draws the newest version of its dataset each time DFO publishes one, and a window of `dfo.latest_year(...)` moves with it. A live share also takes new cards under the same link.
- `latest=False` makes a snapshot. Each card keeps the version it draws today, for good.

Each caller has a daily allowance of cards. Once it is spent, `dfo.cards` raises `QuotaExceededError` (`allowance_exhausted`) with `retry_after`, the seconds until it resets.

`dfo.cards` has five kinds:

| Function                                                                               | Draws                                                            |
| -------------------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| `line(data, window=None, title=None, select=None)`                                     | One line per series over time                                    |
| `bar(data, window=None, title=None, select=None)`                                      | Bars that compare the series' members or the years               |
| `table(data, window=None, title=None, select=None)`                                    | Every series over the years                                      |
| `stat(data, year=None, compare_to=None, change="difference", title=None, select=None)` | One value of a single series, with its change since `compare_to` |
| `source(data)`                                                                         | The source, licence, dates, and citation of the data             |

`window` takes `(start, end)`, each a year or a `dfo.latest_year(offset)`. `select` maps frame columns to the values the card draws, such as `{"financingRecipient": ["country/KEN"]}`. A stat card's `change="difference"`, the default, is the shown value minus the earlier one, in the data's unit. `change="percent"` is that difference as a percentage of the earlier value: 25.0 is a 25% rise. Without a title, DFO writes one from the data. A title holds at most 120 characters.

To draw a ranking, a share or a growth rate, make a card of what `dfo.fetch` returns for a `dfo.analysis` recipe, as [Compute a figure](compute.md#run-a-calculation) shows.

## Replace the cards of a live share

`dfo.share(cards, latest=True, replace=share)` puts new cards on a live share under the same URLs, and raises its revision:

```text
Share(live https://developmentfinance.org/s/k3Qx8vTa, 2 slots, revision 2)
```

<!-- docs-check: skip: needs the key that made the share -->

```python
recent = dfo.cards.table(
    aid,
    window=(dfo.latest_year(-2), dfo.latest_year()),
    title="German aid to Kenya, last three years",
)
share = dfo.share([recent, stat], latest=True, replace=share)
print(share)
```

`replace` takes a `Share` or the URL of its page or embed, so a later session needs the URL and the same key. A snapshot cannot be replaced. `replace` with `latest=False` raises `InvalidRequestError` before any request, and a snapshot's URL raises `share_not_replaceable` before anything is written. A replace with fewer cards leaves the later slots empty. Their data URLs answer not found, and `dfo.fetch(share, slot=n)` of an empty slot raises an error.

## Fix a live share as a snapshot

`dfo.snapshot(share)` turns a live share into a snapshot under the same URLs. Each slot keeps the version it shows now:

```text
Share(snapshot https://developmentfinance.org/s/k3Qx8vTa, 2 slots, revision 3)
```

<!-- docs-check: skip: needs the key that made the share -->

```python
share = dfo.snapshot(share)
print(share)
```

## Get what a share showed on a date

`dfo.fetch(share)` returns the Dataset a slot shows now, `dfo.history(share)` lists what each slot has served, and `dfo.fetch(share, as_of=...)` returns what a slot showed on a past date. Pass `slot=` when the share has more than one:

<!-- docs-check: skip: needs the key that made the share -->

```python
import datetime

shown = dfo.fetch(share, slot=1)
print(shown)

for served in dfo.history(share):
    print(served)

now = datetime.datetime.now(datetime.UTC)
today = dfo.fetch(share.url, slot=1, as_of=now)
```

`as_of` takes a `date`, read as the end of that day in UTC, a `datetime`, read as UTC when it has no time zone, or ISO text such as `"2026-10-28"`. The fetch returns the version the slot first served on or before that moment, and raises `InvalidRequestError` when the slot served nothing by then. Without `as_of`, it returns the version the slot shows now. The repr's `Shown by` line names the share, the slot, the card's title, and the day. `dfo.shown_frame(share, slot=1)` returns the dataset id and version alone, as a `ShownFrame`, and downloads nothing.

`dfo.history(share)` lists every version each slot served, newest first, as `Served` entries, and needs no key. An entry marked `fetchable` can still be fetched. When a replace leaves a slot without a card, `history` adds an entry for that slot with `card_id`, `card_revision`, `spec_id`, and `content_version` all `None`, until a later replace fills the slot.

A share fetch refuses `window`, `entities`, `facets`, `party_totals`, and `latest=True` before any request.

## Take a share down

`dfo.unshare(share)` takes the link down, and withdraws the copies of cards the share made for its page when it is given the `Share`:

<!-- docs-check: skip: needs the key that made the share -->

```python
dfo.unshare(share)
```

A URL takes down the page alone. Taking a share down again succeeds, so a retry after a lost reply is safe. After that, `dfo.history` and `dfo.fetch` of the share raise `NotFoundError`. [How cards and shares are stored](../README.md#how-cards-and-shares-are-stored) covers the copies.

A share made with release 0.11 or earlier came with a `shw_` write token. Without an account that owns the share, that token takes it down, and can do nothing else:

<!-- docs-check: skip: needs a write token from an earlier release -->

```python
dfo.unshare("https://developmentfinance.org/s/k3Qx8vTa", write_token=write_token)
```

## Keep or cite a version

`dfo.cite(data)` stores a citation of the exact version, which makes the version permanent, and returns its text, permanent URL and sources. It needs an account key. `dfo.keep(data)` stores the version in an unpublished source card and returns the card:

<!-- docs-check: skip: needs an account key -->

```python
citation = dfo.cite(aid)
print(citation.text)
print(citation.url)
```

## Shares from CI

A site that shows DFO cards can refresh them from a CI job. Make the share once by hand, as above, and give the job its URL and the key that made it. The job then replaces the cards on each data refresh, and every link the page has published keeps working.

- Store the key as a CI secret. Anyone with it can change the share or take it down.
- Run the replace in its own job, triggered by a data refresh or a schedule. A site build runs on every push, and each run would otherwise publish to DFO.
- Pass `replace` with the stored URL, so the job puts new cards on the live share under the same URLs.

<!-- docs-check: skip: needs a key and a live share -->

```python
import os

import dfo

# DFO_API_KEY holds the key that made the share.
aid = dfo.search("ODA from Germany to Kenya, 2018 to 2023").fetch()
line = dfo.cards.line(aid, title="German aid to Kenya")

share = dfo.share([line], latest=True, replace=os.environ["SHARE_URL"])
print(share)
```

A replace makes no new share, and each card it makes counts against the card allowance, so a job that rebuilds many cards can reach it. `QuotaExceededError` (`allowance_exhausted`) carries `retry_after`, the seconds until it resets.

A pipeline that reads data needs no share. [Use DFO in a data pipeline](pipelines.md) covers refs, links, and offline tests.

## Reference

### `dfo.cards`

`client.cards` on a `Client` or `AsyncClient` has the same methods. Each returns a `Card`.

| Name     | Signature                                                                                    |
| -------- | -------------------------------------------------------------------------------------------- |
| `line`   | `line(data, /, *, window=None, title=None, select=None)`                                     |
| `bar`    | `bar(data, /, *, window=None, title=None, select=None)`                                      |
| `table`  | `table(data, /, *, window=None, title=None, select=None)`                                    |
| `stat`   | `stat(data, /, *, year=None, compare_to=None, change="difference", title=None, select=None)` |
| `source` | `source(data, /)`                                                                            |

`data` takes a `Dataset` or a `DatasetRef` of one version. These raise `InvalidRequestError` (`invalid_argument`) before any request: a `Spec` or text, which you fetch first; a Dataset of several members; a Dataset with no rows; `compare_to` without `year`; and `change` without `compare_to`. `change` takes `"difference"` or `"percent"`.

### `Card`

`dfo.types.Card`: `id` (`comp_…`), `revision`, `kind` (`line`, `bar`, `table`, `stat`, or `source`), `ref`, the version it draws, and `title`, None for a source card.

### `dfo.share`

`dfo.share(cards, /, *, latest, replace=None) -> Share`, also `client.share`. `cards` takes a `Card` or a list of 1 to 24. `replace` takes a live `Share` or its URL, and needs `latest=True`.

### `dfo.snapshot`, `dfo.unshare`, `dfo.history`, `dfo.shown_frame`

- `dfo.snapshot(share, /) -> Share`
- `dfo.unshare(share, /, *, write_token=None) -> None`
- `dfo.history(share, /) -> tuple[Served, ...]`
- `dfo.shown_frame(share, /, *, slot=None, as_of=None) -> ShownFrame`

Each takes a `Share` or the URL of its page or embed, as `https://developmentfinance.org/s/k3Qx8vTa`.

### `dfo.keep`, `dfo.cite`

- `dfo.keep(data, /) -> Card`
- `dfo.cite(data, /) -> ComponentCitation`, with `text`, `url` and `sources`

### `Share`

`dfo.types.Share`: `id` (`comp_…`), `url`, `embed_url`, `data_urls`, a CSV link per slot that shows a card, `revision`, and `latest`, True for a live share.

### `Served`

`dfo.types.Served`, an entry of `dfo.history`: `slot`, `card_id`, `card_revision`, `spec_id`, `content_version`, all `None` for a slot left without a card, `first_served`, a UTC `datetime`, and `fetchable`.

### Fetching a share

`dfo.fetch(target, /, *, as_of=None, slot=None, strict=False, timeout=CLIENT_TIMEOUT)` with a `Share` or its URL. `slot` counts from 1 and may be left out for a share of one slot. `as_of` takes a `date`, a `datetime`, or ISO text.

### Errors

| Code                    | Class                 | Raised when                                                     |
| ----------------------- | --------------------- | --------------------------------------------------------------- |
| `share_not_replaceable` | `InvalidRequestError` | `replace` names a snapshot                                      |
| `allowance_exhausted`   | `QuotaExceededError`  | The day's allowance is spent; `retry_after` says when it resets |
| `not_found`             | `NotFoundError`       | No share has that id                                            |
| `component_withdrawn`   | `NotFoundError`       | The share was taken down                                        |

A change to a share another key made raises `PermissionDeniedError`.

## Next

- [Compute a figure](compute.md) makes the rankings, shares and growth rates a card can draw.
- [Errors](errors.md) lists every code a share call can raise.
