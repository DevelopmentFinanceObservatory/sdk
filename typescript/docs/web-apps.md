# Use it in a web app

A page gets DFO data in one of two ways. It reads data a data step built earlier, frozen at a pinned version or following a live share, with no key and no server code of its own. Or it asks a question through your server, which searches and builds for the reader and keeps the key there. This page covers both, reading built data first.

Every example on this page runs in Node as written, apart from the lines that need a page.

## Put data on a page

Build the data once, in a data step you run by hand or on a schedule, and commit what the page reads. The choice follows what the page shows:

- A page that opens on numbers frozen when the site was built commits an exact ref and reads it with `client.fetch(ref)`. Pin the version with an account key if it must remain available indefinitely.
- A page that shows newer data can [check the dataset's latest version](#check-for-newer-data-than-the-build), or read a live share's data URL.
- A page that must make no DFO request at all ships the saved file in its own assets.

### The routes a page may call

Every call goes to a path under `https://developmentfinance.org/v2`, apart from a share's data, which sits beside the share's page. What a page may call depends on the method:

- Reads are `GET` requests, and the API answers the browser's cross-origin check on each. They are `client.fetch(ref)`, `client.storedVersions`, the methods of `client.lookup`, `client.history`, `client.shownFrame`, and any `GET` you send with `client.request`.
- Searches, builds and writes are `POST` requests, which the API takes from pages on DFO's own origins and refuses with 403 from any other. They are `client.search`, `answer.choose`, `answer.follow`, `client.edit`, a fetch that narrows, a fetch of a dataset id or with `latest: true`, and every call that makes or changes a card or a share.

For a file, the API answers with a redirect to a signed storage address, and the browser follows it. For a call its origin cannot make, a page calls your own server route, as in [Answer a question from a page](#answer-a-question-from-a-page), or a proxy of the API on the page's own origin.

### Open on a frozen snapshot

The data step searches, builds, and writes the exact ref as JSON beside the page's code. It can run anonymously.

```ts
// fetch-data.mts, run with node
import { Client } from "@developmentfinance/client";
import { mkdir, writeFile } from "node:fs/promises";

const client = new Client();
const answer = await client.search("ODA from Germany to Kenya, 2015 to 2024");
const data = await answer.fetch();

await mkdir("data", { recursive: true });
await writeFile("data/kenya-oda.ref.json", JSON.stringify(data.ref));
```

The ref names the dataset and its exact version, which DFO keeps for a limited time. To keep it available permanently, set `DFO_API_KEY` to an account key on the server and run this optional step. A pin creates a citation, which needs an account key.

<!-- docs-check: skip: needs an account key -->

```ts
import { Client, DatasetRef } from "@developmentfinance/client";
import { readFile } from "node:fs/promises";

const client = new Client();
const ref = DatasetRef.fromJSON(await readFile("data/kenya-oda.ref.json", "utf8"));
await client.pin(await client.fetch(ref));
```

A site can also [ship the Parquet file](#ship-the-file-with-the-site) and keep the rows independently of API retention.

The page reads the ref and gets the dataset with its provenance:

```text
Net disbursements from Germany to Kenya for official development assistance
OECD DAC2A
10 rows, held
```

```ts
// In the page
import { Client, DatasetRef } from "@developmentfinance/client";
import committed from "./data/kenya-oda.ref.json" with { type: "json" };

const client = new Client({ apiKey: false });
const data = await client.fetch(DatasetRef.fromJSON(committed));
const rows = await data.toRows();

console.log(data.sentence);
console.log(data.citation.sources.map((source) => source.label).join("; "));
console.log(`${rows.length} rows, ${data.pinned ? "pinned" : "held"}`);
```

`client.fetch(ref)` reads the named version and checks its Parquet file against the digest from the API. It makes no Search call. `data.sentence`, `data.citation`, and `data.provenance` describe the data, so the page's source line comes from `data.citation.sources`, each with its `label`, `licence` and `url`, and its `attribution` where the publisher asks for a text. `data.citation.text` cites the data in one line, and is empty for a version built before DFO recorded it.

With a bundler that splits dynamic imports, a page that fetches a ref and calls `toRows` loads about 87 KB gzip of the client, and the Parquet writer's 19 KB gzip only when it calls `toBytes`. Those figures are for `esbuild --bundle --splitting --format=esm --minify --platform=browser`.

To move the page to newer data, run the data step again with `client.fetch(DatasetRef.fromJSON(committed), { latest: true })`, and commit the new ref when `sameData` says the numbers moved. Pin it with an account key if it needs permanent retention. [Refresh](pipelines.md#refresh) covers the loop.

### Show the latest data on view

A live share shows the newest data of a card. Create one on the server, then publish its CSV URL.

<!-- docs-check: skip: publishes a live share and spends the daily share allowance -->

```ts
import { Client } from "@developmentfinance/client";

const client = new Client();
const answer = await client.search("ODA from Germany to Kenya, 2015 to 2024");
const card = await client.cards.table(await answer.fetch(), { title: "German aid to Kenya" });
const share = await client.share(card, { latest: true });

console.log(share.dataUrls[0]);
```

Paste the printed URL into the page. It names the slot under `/s/{component}/data.csv`.

<!-- docs-check: skip: needs the live share's CSV URL from the publishing step -->

```ts
const dataUrl = "<paste the CSV URL printed by the publishing step>";
const response = await fetch(dataUrl);
if (!response.ok) throw new Error(`DFO answered ${response.status}`);
const csv = await response.text();
console.log(csv);
```

A client can also read a share's exact drawn version into a `Dataset` with `client.fetch(share)`.

### Ship the file with the site

A page that must load with no DFO request saves the dataset into the site's assets. The saved file holds the rows and the provenance:

```ts
// fetch-data.mts
import { Client, DatasetRef } from "@developmentfinance/client";
import { mkdir, readFile } from "node:fs/promises";

const client = new Client();
const ref = DatasetRef.fromJSON(await readFile("data/kenya-oda.ref.json", "utf8"));
const data = await client.fetch(ref);

await mkdir("public/data", { recursive: true });
await data.save("public/data/kenya-oda.parquet");
```

The page reads the file from its own origin with `Dataset.fromBytes`, which loads about 46 KB gzip of the client with `esbuild --bundle --splitting --format=esm --minify --platform=browser`:

<!-- docs-check: skip: needs a page that serves the saved file -->

```ts
// In the page
import { Dataset } from "@developmentfinance/client";

const response = await fetch("/data/kenya-oda.parquet");
const data = await Dataset.fromBytes(await response.arrayBuffer());
const rows = await data.toRows();
```

Each reading is one binary file in the repository, and new data reaches the page when the data step runs again and the site redeploys.

### Check for newer data than the build

Save the dataset's exact ref alongside the build. `GET /v2/datasets/{id}` reports the version DFO stores as the newest in `latest_version`. Read that metadata first, then fetch the exact reported version only if it differs from the built ref. A null `latest_version` means DFO has no stored version to switch to. The check itself starts no build.

This example reads the ref saved for one dataset. Run it on the server if the page's origin cannot call the API directly.

<!-- docs-check: skip: reads the ref shipped by the site's build -->

```ts
import { Client, DatasetRef } from "@developmentfinance/client";
import { isVersionMember } from "@developmentfinance/client/types";
import committed from "./data/kenya-oda.ref.json" with { type: "json" };

const client = new Client({ apiKey: false });
const ref = DatasetRef.fromJSON(committed);
const [built] = ref.members;
if (ref.members.length !== 1 || built === undefined || !isVersionMember(built)) {
  throw new Error("This check reads a ref of one dataset version.");
}
const reply = await client.request("GET", `/datasets/${encodeURIComponent(built.dataset)}`, {
  signal: AbortSignal.timeout(5_000),
});
if (reply.status !== 200) throw new Error(`Dataset metadata answered ${reply.status}.`);
const { latest_version: latest } = reply.json() as { latest_version: { id: string } | null };
if (latest !== null && latest.id !== built.version) {
  const data = await client.fetch(new DatasetRef([{ dataset: built.dataset, version: latest.id }]));
  console.log((await data.toRows()).length);
}
```

For several datasets, `client.storedVersions([ref])` reads the latest version of each, and `changedSince` compares two checks. A published version can change after the check. Fetching the reported ID keeps the read tied to the version the check found.

## Answer a question from a page

A page asks a question, your server asks the API, and the page draws the table. The server route searches, lets the reader choose a reading, answers as NDJSON, stops before the platform's time limit, and joins the same build when the page posts again. The key stays on the server.

The route is one function from a web `Request` to a `Response`. Next.js App Router runs it as `app/api/data/route.ts`, and `Bun.serve` and `Deno.serve` take the same function.

### The route

The page posts `{ question }`, `{ answerId, option }` to settle a choice, or `{ answerId }` to fetch an answer again after a `retry`. The route answers with one JSON object per line:

```text
{"type":"choose","answerId":"60b35cdc-5e2b-42f5-b34a-2e4fd8ec5fe1","options":["Kenya's percent of nominal GDP spent on education, 1971 to 2025. World Development Indicators.","Kenya's percent of total government expenditure on education, 1980 to 2025. World Development Indicators."]}
data: 68 rows · Health expenditure in Kenya Percent of nominal GDP spent on education in Kenya for ExpenditureActivity for EducationExpenditure for Government
{"type":"error","code":"answer_declined","message":"Search declined the question: it asks for an argument and names no data to show.\n  Next: ask for a figure DFO publishes; client.lookup.statVars() lists the indicators DFO holds.\n[answer_declined trace=3261047291064622933591b87a7b39e2]"}
```

```ts
// app/api/data/route.ts
import { Answer, Client } from "@developmentfinance/client";
import { isDfoError } from "@developmentfinance/client/errors";
import type { Gap } from "@developmentfinance/client/types";

/** Next.js on Vercel ends the function after this many seconds. */
export const maxDuration = 60;
/** The route's own budget, under `maxDuration`, so it can tell the page to post again. */
const BUDGET_MS = 50_000;

/** One client per server process. It reads DFO_API_KEY from the server's environment. */
const client = new Client();

/** Answers as JSON, each under a random id the page sends back. */
const answers = new Map<string, string>();

type Ask = { question: string } | { answerId: string; option?: number };

export type Line =
  | { type: "choose"; answerId: string; options: string[] }
  | { type: "data"; sentence: string; rows: Record<string, unknown>[] }
  | { type: "retry"; answerId?: string }
  | { type: "error"; code: string | null; message: string };

export async function POST(request: Request): Promise<Response> {
  const ask = readAsk(await request.json().catch(() => null));
  if (ask === null) {
    return Response.json({ error: "Post { question } or { answerId }." }, { status: 400 });
  }
  const signal = AbortSignal.any([request.signal, AbortSignal.timeout(BUDGET_MS)]);
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    async start(controller) {
      const send = (line: Line) => controller.enqueue(encoder.encode(`${JSON.stringify(line)}\n`));
      try {
        await respond(ask, signal, send);
      } catch (error) {
        if (request.signal.aborted) return;
        if (signal.aborted) send({ type: "retry" });
        else if (isDfoError(error))
          send({ type: "error", code: error.code, message: error.message });
        else {
          controller.error(error);
          return;
        }
      }
      controller.close();
    },
  });
  return new Response(body, { headers: { "content-type": "application/x-ndjson" } });
}

async function respond(ask: Ask, signal: AbortSignal, send: (line: Line) => void): Promise<void> {
  const answer = await answerFor(ask, signal);
  if (answer === null) {
    send({ type: "error", code: "answer_expired", message: "Ask the question again." });
    return;
  }
  const answerId = () =>
    "answerId" in ask && ask.option === undefined ? ask.answerId : keep(answer);
  const choice = choiceOf(answer);
  if (choice !== undefined) {
    const options = choice.options.map((option) => option.label ?? "");
    send({ type: "choose", answerId: answerId(), options });
    return;
  }
  // A declined answer, or a part with nothing to pick, makes `fetch` raise.
  try {
    const data = await answer.fetch({ signal });
    send({ type: "data", sentence: data.sentence, rows: await data.toRows() });
  } catch (error) {
    if (!signal.aborted) throw error;
    send({ type: "retry", answerId: answerId() });
  }
}

/** The first part that awaits a pick among readings or places. */
function choiceOf(answer: Answer): Gap | undefined {
  return answer.gaps.find((gap) => gap.kind === "choice" && gap.options.length > 0);
}

/** Stores the answer and returns its id. */
function keep(answer: Answer): string {
  const answerId = crypto.randomUUID();
  answers.set(answerId, JSON.stringify(answer));
  return answerId;
}

async function answerFor(ask: Ask, signal: AbortSignal): Promise<Answer | null> {
  if ("question" in ask) return client.search(ask.question, { signal });
  const saved = answers.get(ask.answerId);
  if (saved === undefined) return null;
  const answer = Answer.fromJSON(saved, client);
  if (ask.option === undefined) return answer;
  const part = choiceOf(answer)?.partIndex;
  return answer.choose(ask.option, part === undefined ? { signal } : { part, signal });
}

function readAsk(body: unknown): Ask | null {
  if (typeof body !== "object" || body === null) return null;
  if ("question" in body && typeof body.question === "string") return { question: body.question };
  if (!("answerId" in body) || typeof body.answerId !== "string") return null;
  if (!("option" in body)) return { answerId: body.answerId };
  return typeof body.option === "number" ? { answerId: body.answerId, option: body.option } : null;
}
```

In that route:

- One `Client` serves every request. It holds no per-request state, and it resolves the key when it is built.
- The work runs inside the stream, so the page gets the response headers at once and shows that the question is under way.
- `AbortSignal.any` stops the search and the fetch when the request aborts or when `BUDGET_MS` passes. Keep the budget about ten seconds under the platform's limit, so the route still has time to send `retry` and close the stream. A budget that passes during the search sends `retry` with no answer id, and the page posts the question again.
- An error the client raises goes to the page as its `code` and `message`. The message ends with the code, and with the trace id when there is one, `[code trace=id]`, which is what the reader quotes to you. The client replaces its own key in any server text with `[redacted]`.

### Read the stream in the page

`readLines` turns the response into one object per line, and `ask` posts again after each `retry`, with the answer id the line carries. They use only web APIs, so the same file runs in the page and in Node. In your app, import `Line` from the route file:

```ts
async function* readLines(response: Response): AsyncGenerator<Line> {
  if (response.body === null) return;
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffered = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffered += value;
    const lines = buffered.split("\n");
    buffered = lines.pop() ?? "";
    for (const line of lines) yield JSON.parse(line) as Line;
  }
}

/** Posts `body`, then the answer id of each `retry`, until the route answers without one, and
 *  returns the last line. */
async function ask(
  post: (body: object) => Promise<Response>,
  body: object,
  onLine: (line: Line) => void,
): Promise<Line | undefined> {
  for (let attempt = 1; attempt <= 10; attempt += 1) {
    let last: Line | undefined;
    for await (const line of readLines(await post(body))) {
      last = line;
      if (line.type !== "retry") onLine(line);
    }
    if (last?.type !== "retry") return last;
    if (last.answerId !== undefined) body = { answerId: last.answerId };
  }
  return { type: "error", code: "deadline_exceeded", message: "The build is still running." };
}
```

In the page, `post` sends the body to the route:

<!-- docs-check: skip: needs a page served beside the route; the next block runs the same calls in Node -->

```ts
const toRoute = (body: object) =>
  fetch("/api/data", { method: "POST", body: JSON.stringify(body) });

await ask(toRoute, { question: "GDP of Kenya" }, (line) => console.log(line));
```

### Try it from Node

The same calls run in Node, with `post` handing a `Request` to the route function. This prints the output shown under [The route](#the-route):

```ts
const callRoute = (body: object) =>
  POST(new Request("http://localhost/api/data", { method: "POST", body: JSON.stringify(body) }));

const show = (line: Line) =>
  console.log(
    line.type === "data"
      ? `data: ${line.rows.length} rows · ${line.sentence}`
      : JSON.stringify(line),
  );

const first = await ask(
  callRoute,
  { question: "health spending and education spending in Kenya" },
  show,
);
if (first?.type === "choose") {
  await ask(callRoute, { answerId: first.answerId, option: 0 }, show);
}
await ask(callRoute, { question: "Is aid good for Africa? Argue both sides." }, show);
```

The route sends `choose` for a part that awaits a pick among readings or places, and the page shows `options` as buttons. A question Search declines, and a part with no reading to pick, make `fetch` raise, so the page gets an `error` line with the client's message.

### Join a build that outlived the request

A large build can run longer than one request. When `BUDGET_MS` passes, the fetch stops waiting and the build keeps running on the server. The route sends `retry` with the id it stored the answer under, and the page posts `{ answerId }`. The route revives the answer with `Answer.fromJSON` and calls `fetch` on it, which joins the running build without a second Search call. `ask` handles the retry.

### Share an answer between requests

The route keeps each answer as `JSON.stringify(answer)`, which writes `answer.toJSON()`, under a random id, and revives it with `Answer.fromJSON(saved, client)` when the page posts the id back, to settle a choice or to fetch again after `retry`. A `Map` holds them in one process and keeps every one, so give each entry a lifetime, such as 15 minutes, or use a store with a TTL. A deployment with several instances, which serverless platforms run, needs a store they share, such as Redis or Workers KV, since each instance has its own memory.

You can send the answer's JSON to the page and take it back, which needs no store. `Answer.fromJSON` checks that the JSON is well formed, and cannot tell whether it came from Search. `choose` and `fetch` post what the answer holds, so a forged answer can send any dataset id or question to the API under your key. With a public-tier key that costs quota, as the question route already does, so rate-limit the route per visitor. With a key scoped beyond the public tier, keep the answer on the server as this route does, or sign it before it leaves.

## Show a reading in another currency

A page can offer a reading in other units. An answer lists the units Search offers for a part among its alternatives, each with its `label`, `active` for the unit the part reads, and `available`, which is false for a unit DFO has no rates for. `answer.follow(alternative)` reads the part in that unit:

```ts
import { Client } from "@developmentfinance/client";

const client = new Client({ apiKey: false });
const answer = await client.search("bilateral ODA from Germany to Kenya 2015 to 2022");

const units = answer.facts[0]!.alternatives.filter(
  (alternative) => alternative.axis === "unit" && alternative.available !== false,
);
console.log(units.map((unit) => `${unit.label}${unit.active ? " (shown)" : ""}`));

const other = units.find((unit) => unit.active !== true);
if (other !== undefined) console.log((await answer.follow(other)).sentence);
```

`answer.fetch` takes any currency DFO converts to, as `currency`, `priceBasis` and `baseYear`:

```ts
const data = await answer.fetch({ currency: "EUR", priceBasis: "constant", baseYear: 2022 });
console.log((await data.toRows())[0]?.["unit_label"]);
```

```text
Constant 2022 euros, donor prices
```

`{ currency: "EUR" }` alone fetches current euros. A constant-price fetch names its `baseYear`. The `unit_label` column states the unit of each row. The converted reading is a dataset of its own, with its own id, so `data.ref` and `data.provenance` name what the reader saw. The conversion applies to the reading as `window`, `entities` and `facets` narrow it.

When DFO cannot convert, the fetch throws `InvalidRequestError`, under `partial: true` as well. The code `rate_coverage_gap` says the rate or price tables lack what the request needs, and `error.problem.cause` says which: `rate_missing`, `deflator_missing`, `base_year_projected` or `currency_unmapped`. The code `recipe_not_declared` names a series DFO does not convert, such as a debt stock. When constant prices leave some places' rows out, the warning `deflator_missing_omitted` reaches `onWarning`, and `strict: true` throws it.

## Keep the key on the server

The route's `new Client()` reads `DFO_API_KEY` from the server's environment. Set it as a server-side variable on your host. Do not put it under a prefix the framework copies into the page bundle, such as Next.js's `NEXT_PUBLIC_`, because every visitor can read the bundle.

Search, builds, and the other routes that spend a key answer browsers on `developmentfinance.org` alone. A page on another origin calls your own server route, such as the one above, or a proxy of the API on the page's origin with `new Client({ baseUrl: "/v2" })`. [The routes a page may call](#the-routes-a-page-may-call) lists the reads a page makes directly.

The website issues secret `dfo_k_` keys only, so a page sends no key. Pages on `developmentfinance.org` search and build directly, and a page on another origin searches and builds through your server route or a same-origin proxy. In a browser page or worker, `new Client()` throws an `InvalidRequestError` (`invalid_argument`) for a secret `dfo_k_` key from `apiKey`, and the first request rejects with it for one in `headers` or from `headerProvider`. No request leaves. `dangerouslyAllowBrowser: true` turns that check off, for a page only you can open.

## Next

- [Use DFO in a data pipeline](pipelines.md) builds the data step: search by series code, pin, refresh, and record provenance.
- [Cards and shares](shares.md) covers the live share a page reads, and replacing its cards.
- [The README](../README.md) covers the calls the server route builds on: choosing readings, narrowing a fetch, refs, and errors.
