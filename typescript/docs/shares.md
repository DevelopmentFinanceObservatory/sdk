# Cards and shares

`client.cards` stores a chart, a table, or a headline number that DFO draws from a dataset, and `client.share` publishes cards under one link that a page or an embed shows.

Cards and shares are public. Anyone with a share's link sees its page and can download the data behind each card from its data URLs, with no key. Share only data you would publish.

Publishing on `developmentfinance.org` needs an API key, so set `DFO_API_KEY` first. A card or share belongs to the account key that made it, and only that key can change it or take it down.

The examples on this page form one program. Each block after the first continues it.

## Make cards and publish a share

A card draws one version of one dataset, every series it holds unless `select` names some. Make a line chart and a headline number of German aid to Kenya, then publish both:

```text
Card(line comp_01KA1V6R0N8Y3T5W2Q9XHZ4M7D, "German aid to Kenya", draws spec_9228e0b343069b1ef9b7f8710c92b03f at cv_b92d94774702c7f05f2075d0b03dd756)
Card(stat comp_01KA1V6S4B7C1E9G5J2KMN8P3R, "Change since 2018", draws spec_9228e0b343069b1ef9b7f8710c92b03f at cv_b92d94774702c7f05f2075d0b03dd756)
Share(live https://developmentfinance.org/s/k3Qx8vTa, 2 slots, revision 1)
https://developmentfinance.org/s/k3Qx8vTa
https://developmentfinance.org/embed/k3Qx8vTa
```

<!-- docs-check: skip: needs an account key -->

```ts
import { Client, latestYear } from "@developmentfinance/client";

const client = new Client();
const aid = await (await client.search("ODA from Germany to Kenya, 2018 to 2023")).fetch();

const line = await client.cards.line(aid, { title: "German aid to Kenya" });
const stat = await client.cards.stat(aid, {
  year: 2023,
  compareTo: 2018,
  change: "percent",
  title: "Change since 2018",
});
console.log(String(line));
console.log(String(stat));

let share = await client.share([line, stat], { latest: true });
console.log(String(share));
console.log(share.url);
console.log(share.embedUrl);
```

Each card takes a slot, numbered from 1 in the order given. `share.url` is the page, `share.embedUrl` the same cards for an iframe, and `share.dataUrls` holds one CSV link per slot.

`latest` has no default, because it decides what the link shows over time:

- `latest: true` makes a live share. Each card draws the newest version of its dataset each time DFO publishes one, and a window of `latestYear(...)` moves with it. A live share also takes new cards under the same link.
- `latest: false` makes a snapshot. Each card keeps the version it draws today, for good.

Each caller has a daily allowance of cards. Once it is spent, `client.cards` raises `QuotaExceededError` (`allowance_exhausted`) with `retryAfterMs`, the milliseconds until it resets.

`client.cards` has five kinds:

| Method                                                        | Draws                                                           |
| ------------------------------------------------------------- | --------------------------------------------------------------- |
| `line(data, { window?, title?, select? })`                    | One line per series over time                                   |
| `bar(data, { window?, title?, select? })`                     | Bars that compare the series' members or the years              |
| `table(data, { window?, title?, select? })`                   | Every series over the years                                     |
| `stat(data, { year?, compareTo?, change?, title?, select? })` | One value of a single series, with its change since `compareTo` |
| `source(data)`                                                | The source, licence, dates, and citation of the data            |

`window` takes `[start, end]`, each a year or a `latestYear(offset)`. `select` maps frame columns to the values the card draws, such as `{ financingRecipient: ["country/KEN"] }`. A stat card's `change: "difference"`, the default, is the shown value minus the earlier one, in the data's unit. `change: "percent"` is that difference as a percentage of the earlier value: 25 is a 25% rise. Without a title, DFO writes one from the data. A title holds at most 120 characters.

To draw a ranking, a share or a growth rate, make a card of what `client.fetch` returns for an `analysis` recipe, as [Compute a figure](compute.md#run-a-calculation) shows.

## Replace the cards of a live share

`client.share(cards, { latest: true, replace: share })` puts new cards on a live share under the same URLs, and raises its revision:

```text
Share(live https://developmentfinance.org/s/k3Qx8vTa, 2 slots, revision 2)
```

<!-- docs-check: skip: needs the key that made the share -->

```ts
const recent = await client.cards.table(aid, {
  window: [latestYear(-2), latestYear()],
  title: "German aid to Kenya, last three years",
});
share = await client.share([recent, stat], { latest: true, replace: share });
console.log(String(share));
```

`replace` takes a `Share` or the URL of its page or embed, so a later request needs the URL and the same key. A snapshot cannot be replaced. `replace` with `latest: false` raises `InvalidRequestError` before any request, and a snapshot's URL raises `share_not_replaceable` before anything is written. A replace with fewer cards leaves the later slots empty. Their data URLs answer not found, and `client.fetch(share, { slot: n })` of an empty slot rejects with an error.

## Fix a live share as a snapshot

`client.snapshot(share)` turns a live share into a snapshot under the same URLs. Each slot keeps the version it shows now:

```text
Share(snapshot https://developmentfinance.org/s/k3Qx8vTa, 2 slots, revision 3)
```

<!-- docs-check: skip: needs the key that made the share -->

```ts
share = await client.snapshot(share);
console.log(String(share));
```

## Get what a share showed on a date

`client.fetch(share)` returns the dataset a slot shows now, `client.history(share)` lists what each slot has served, and `client.fetch(share, { asOf })` returns what a slot showed on a past date. Pass `slot` when the share has more than one:

```ts
const shown = await client.fetch(share, { slot: 1 });
console.log(String(shown));

for (const served of await client.history(share)) console.log(String(served));

const today = await client.fetch(share.url, { slot: 1, asOf: new Date() });
```

`asOf` takes a `Date` or an ISO string. A date string such as `"2026-10-28"` reads as the last millisecond of that day in UTC. The fetch returns the version the slot first served on or before that moment, and raises `InvalidRequestError` when the slot served nothing by then. Without `asOf`, it returns the version the slot shows now. The text form's `Shown by` line names the share, the slot, the card's title, and the day. `client.shownFrame(share, { slot: 1 })` returns the dataset id and version alone, as a `ShownFrame`, and downloads nothing.

`client.history(share)` lists every version each slot served, newest first, as `Served` entries, and needs no key. An entry marked `fetchable` can still be fetched. When a replace leaves a slot without a card, `history` adds an entry for that slot with `cardId`, `cardRevision`, `specId`, and `contentVersion` all `null`, until a later replace fills the slot.

A share fetch refuses the options that narrow a dataset, `partyTotals`, and `latest: true` before any request.

## Take a share down

`client.unshare(share)` takes the link down, and withdraws the copies of cards the share made for its page when it is given the `Share`:

<!-- docs-check: skip: needs the key that made the share -->

```ts
await client.unshare(share);
```

A URL takes down the page alone. Taking a share down again succeeds, so a retry after a lost reply is safe. After that, `client.history` and `client.fetch` of the share raise `NotFoundError`. [How cards and shares are stored](../README.md#how-cards-and-shares-are-stored) covers the copies.

A share made with release 0.11 or earlier came with a `shw_` write token. Without an account that owns the share, that token takes it down, and can do nothing else:

<!-- docs-check: skip: needs a write token from an earlier release -->

```ts
await client.unshare("https://developmentfinance.org/s/k3Qx8vTa", { writeToken });
```

## Keep or cite a version

`client.cite(data)` stores a citation of the exact version, which makes the version permanent, and returns its text, permanent URL and sources. It needs an account key. `client.keep(data)` stores the version in an unpublished source card and returns the card:

<!-- docs-check: skip: needs an account key -->

```ts
const citation = await client.cite(aid);
console.log(citation.text);
console.log(citation.url);
```

## Shares from CI

A site that shows DFO cards can refresh them from a CI job. Make the share once by hand, as above, and give the job its URL and the key that made it. The job then replaces the cards on each data refresh, and every link the page has published keeps working.

- Store the key as a CI secret. Anyone with it can change the share or take it down.
- Run the replace in its own job, triggered by a data refresh or a schedule. A site build runs on every push, and each run would otherwise publish to DFO.
- Pass `replace` with the stored URL, so the job puts new cards on the live share under the same URLs.

<!-- docs-check: skip: needs a key and a live share -->

```ts
import { Client } from "@developmentfinance/client";

// Reads DFO_API_KEY, the key that made the share.
const client = new Client();
const aid = await (await client.search("ODA from Germany to Kenya, 2018 to 2023")).fetch();
const line = await client.cards.line(aid, { title: "German aid to Kenya" });

const share = await client.share([line], {
  latest: true,
  replace: process.env["SHARE_URL"] as `${string}/s/${string}`,
});
console.log(String(share));
```

A replace makes no new share, and each card it makes counts against the card allowance, so a job that rebuilds many cards can reach it. `QuotaExceededError` (`allowance_exhausted`) carries `retryAfterMs`, the milliseconds until it resets.

A pipeline that reads data needs no share. [Use DFO in a data pipeline](pipelines.md) covers refs, links, and offline tests.

## Reference

### `client.cards`

Each method returns a `Promise<Card>`.

| Method   | Signature                                                     |
| -------- | ------------------------------------------------------------- |
| `line`   | `line(data, { window?, title?, select? })`                    |
| `bar`    | `bar(data, { window?, title?, select? })`                     |
| `table`  | `table(data, { window?, title?, select? })`                   |
| `stat`   | `stat(data, { year?, compareTo?, change?, title?, select? })` |
| `source` | `source(data)`                                                |

`data` takes a `Dataset` or a `DatasetRef` of one version. These raise `InvalidRequestError` (`invalid_argument`) before any request: a spec or a string, which you fetch first; a dataset of several members; a dataset with no rows; `compareTo` without `year`; and `change` without `compareTo`. `change` takes `"difference"` or `"percent"` (`StatChange`).

### `Card`

`id` (`comp_…`), `revision`, `kind` (`line`, `bar`, `table`, `stat`, or `source`), `ref`, the version it draws, and `title`, null for a source card.

### `client.share`

`client.share(cards, { latest, replace? })` returns `Promise<Share>`. `cards` takes a `Card` or an array of 1 to 24. `replace` takes a live `Share` or its URL, and needs `latest: true`.

### `client.snapshot`, `client.unshare`, `client.history`, `client.shownFrame`

- `client.snapshot(share)` returns `Promise<Share>`.
- `client.unshare(share, { writeToken? })` returns `Promise<void>`.
- `client.history(share)` returns `Promise<readonly Served[]>`.
- `client.shownFrame(share, { slot?, asOf? })` returns `Promise<ShownFrame>`.

Each takes a `Share` or the URL of its page or embed, as `https://developmentfinance.org/s/k3Qx8vTa`.

### `client.keep`, `client.cite`

- `client.keep(data)` returns `Promise<Card>`.
- `client.cite(data)` returns `Promise<ComponentCitation>`, with `text`, `url` and `sources`.

### `Share`

`id` (`comp_…`), `url`, `embedUrl`, `dataUrls`, a CSV link per slot that shows a card, `revision`, and `latest`, true for a live share.

### `Served`

An entry of `client.history`: `slot`, `cardId`, `cardRevision`, `specId`, `contentVersion`, all `null` for a slot left without a card, `firstServed`, a `Date`, and `fetchable`.

### Fetching a share

`client.fetch(share, { asOf?, slot?, strict?, timeout?, signal? })` with a `Share` or its URL. `slot` counts from 1 and may be left out for a share of one slot.

### Errors

| Code                    | Class                 | Raised when                                                      |
| ----------------------- | --------------------- | ---------------------------------------------------------------- |
| `share_not_replaceable` | `InvalidRequestError` | `replace` names a snapshot                                       |
| `allowance_exhausted`   | `QuotaExceededError`  | The day's allowance is spent; `retryAfterMs` says when it resets |
| `not_found`             | `NotFoundError`       | No share has that id                                             |
| `component_withdrawn`   | `NotFoundError`       | The share was taken down                                         |

A change to a share another key made raises `PermissionDeniedError`.

## Next

- [Compute a figure](compute.md) makes the rankings, shares and growth rates a card can draw.
- [Use it in a web app](web-apps.md) keeps the key on your server.
