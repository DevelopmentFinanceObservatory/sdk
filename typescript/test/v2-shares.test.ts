/**
 * What a share leaves behind on a server that keeps its pages, answers a repeated
 * `Idempotency-Key` with the component it made, and drops or refuses a request on cue.
 */

import { strict as assert } from "node:assert";
import { AsyncLocalStorage } from "node:async_hooks";
import { test } from "node:test";

import { Client, clientOver } from "../src/client.ts";
import { envFrom } from "../src/config/env.ts";
import { DatasetRef, isDatasetMember } from "../src/core/ref.ts";
import { Card as StoredCard } from "../src/datasets/publication.ts";
import {
  DfoError,
  DfoTimeoutError,
  InvalidRequestError,
  NotFoundError,
  PermissionDeniedError,
  VersionUnavailableError,
} from "../src/errors.ts";
import { Transport } from "../src/http/transport.ts";
import type { TransportOptions } from "../src/http/transport.ts";
import type { Card, Share } from "../src/types.ts";
import { offContract } from "./served.ts";
import {
  componentReply,
  etag,
  NEVER_RETRIED,
  problemEtag,
  v2Problem,
  versionFacts,
} from "./v2-bodies.ts";
import { contractJson } from "./support.ts";

const site = "https://developmentfinance.org";
const latest = `cv_${"3".repeat(32)}`;
const since = "2026-03-01T00:00:00Z";
const old = `${site}/s/lBm1RKBw` as const;

const stored = DatasetRef.fromJSON(
  (await contractJson<{ ref: unknown }>("refs/ref-one-member.json")).ref,
);
const computed = DatasetRef.fromJSON(
  (await contractJson<{ ref: unknown }>("refs/ref-derived-member.json")).ref,
);

type Body = {
  id: string;
  kind: string;
  revision: number;
  items?: string[];
  published?: boolean;
  title?: string;
  source?: { dataset: string; version?: string };
  revisions?: unknown[];
};
type Fault = "none" | "lost" | "garbled" | "shapeless" | "full" | "undrawn" | keyof typeof REFUSALS;

const REFUSALS = {
  busy: [503, "service_unavailable"],
  spent: [429, "allowance_exhausted"],
  inactive: [410, "subject_inactive"],
  forbidden: [403, "forbidden"],
  badKey: [401, "invalid_api_key"],
  missing: [404, "not_found"],
  broken: [500, "internal_error"],
  limited: [429, "rate_limited"],
} as const;

const unknown = "under an id the client does not know";
const ownership =
  /that takes the account's key\. One made without either has no owner and cannot be withdrawn\./g;
/** How many times a message states who can withdraw a component. */
const rules = (message: string): number => [...message.matchAll(ownership)].length;

const problem = (status: number, code: string): Response => v2Problem(code, { status });
const unreadable = (response: Response): Response =>
  offContract("a write answered with a body the client cannot read", response);

/**
 * The `/v2` component routes over components held in memory, and what each path in `versions`
 * answers.
 *
 * `faults` maps a request (`POST page`, `POST card`, `GET page`, `GET expand`, `GET card`,
 * `PATCH page`, `FIX page`, `DELETE page`, `DELETE card`) to what happens to the next ones: `none` answers,
 * `lost` does the work and drops the reply, `garbled` and `shapeless` do it and answer what the
 * client cannot read, `full` and `undrawn` do it and then refuse, and a refusal in `REFUSALS` does no work. A plain read of
 * a component in `undrawable` answers a problem whose `current` a withdrawal takes, and an
 * expanded page shows one in `oversized` as its id alone. A page create
 * that saves a card in `foreign`, another owner's, puts a copy of it at `copyRevision` on the page, of `copyDataset` when set, and the same copy at every place with `oneCopy`. Each request takes `delay` milliseconds.
 */
class PageServer {
  readonly bodies = new Map<string, Body>();
  readonly fixed = new Set<string>();
  readonly withdrawn = new Set<string>();
  readonly foreign = new Set<string>();
  copyRevision = 1;
  copyDataset: string | undefined;
  oneCopy = false;
  /** Whether each page states a `share_code`, whose component route redirects to the page. */
  coded = false;
  readonly undrawable = new Set<string>();
  readonly oversized = new Set<string>();
  readonly versions = new Map<string, () => Response>();
  readonly created = new Map<string, { sent: string; id: string }>();
  keys: [call: string, key: string][] = [];
  readonly faults: Record<string, Fault[]> = {};
  calls: string[] = [];
  now = 0;
  delay = 0;
  beforePatch: ((id: string) => void) | undefined;
  /** The request refused every time, and the code that refuses it. */
  refusal: { call: string; code: string } | undefined;

  client(options: Partial<TransportOptions> = {}): Client {
    return clientOver(
      new Transport({
        baseUrl: site,
        apiKey: "fixture-key",
        env: envFrom({}),
        maxRetries: 2,
        now: () => this.now,
        sleep: (ms) => {
          this.now += ms;
          return Promise.resolve();
        },
        fetch: async (target, init) => this.reply(new Request(target, init)),
        ...options,
      }),
    );
  }

  get pages(): string[] {
    return [...this.bodies.values()]
      .filter(({ id, kind }) => kind === "page" && !this.withdrawn.has(id))
      .map(({ id }) => id);
  }

  /** The published cards that follow new data. */
  get liveCards(): string[] {
    return [...this.bodies.values()]
      .filter(({ id, source }) => source && !source.version && !this.withdrawn.has(id))
      .map(({ id }) => id);
  }

  get writes(): string[] {
    return this.calls.filter((call) => !call.startsWith("GET"));
  }

  async reply(request: Request): Promise<Response> {
    this.now += this.delay;
    const url = new URL(request.url);
    if (url.pathname.startsWith("/v2/datasets/")) {
      this.calls.push(`${request.method} version`);
      return this.versions.get(url.pathname)!();
    }
    const [id = "", action] = url.pathname.replace(/^\/v2\/components\/?/, "").split("/");
    if (request.method === "GET" && id.startsWith("Page")) {
      const page = `/v2/components/comp_${id.slice(4).padStart(26, "0")}${url.search}`;
      return new Response(null, { status: 308, headers: { location: page } });
    }
    const method = action === "fix" ? "FIX" : request.method;
    const text = await request.text();
    const sent = (text === "" ? {} : JSON.parse(text)) as Body;
    const kind = method === "POST" ? sent.kind : this.bodies.get(id)?.kind;
    const expand = url.searchParams.has("expand");
    const call = `${method} ${expand ? "expand" : kind === "page" ? "page" : "card"}`;
    this.calls.push(call);
    const key = request.headers.get("idempotency-key") ?? "";
    if (method === "POST") this.keys.push([call, key]);
    if (this.refusal?.call === call) return v2Problem(this.refusal.code);
    const fault = this.faults[call]?.shift();
    if (fault !== undefined && fault in REFUSALS) {
      const [status, code] = REFUSALS[fault as keyof typeof REFUSALS];
      return problem(status, code);
    }
    const answer =
      method === "POST" ? this.#create(key, sent) : this.#answer(request, method, id, sent, expand);
    if (fault === "lost") throw new TypeError("the connection closed");
    if (fault === "full") return problem(503, "capacity_exhausted");
    if (fault === "undrawn")
      return v2Problem("version_withdrawn", { current: etag("withdraw-it") });
    if (fault === "garbled" || fault === "shapeless")
      // The write's own status, with a body the client cannot read.
      return unreadable(
        new Response(fault === "garbled" ? "<p>" : "{}", { status: answer.status }),
      );
    return answer;
  }

  #create(key: string, sent: Body): Response {
    if (!/^[A-Za-z0-9_-]{16,128}$/.test(key)) return problem(400, "request_invalid");
    const held = this.created.get(key);
    if (held !== undefined && !this.withdrawn.has(held.id)) {
      if (held.sent !== JSON.stringify(sent)) return problem(422, "idempotency_key_reused");
      const replay = componentReply(this.#stored(held.id));
      replay.headers.set("location", `/v2/components/${held.id}`);
      return replay;
    }
    // A page holds ids, however its create stated each item.
    const stated: (string | { from: string })[] | undefined = sent.items;
    const placed = stated?.map((item) => this.#placed(item));
    const items = this.oneCopy ? placed?.map(() => placed[0]!) : placed;
    const id = `comp_${String(this.bodies.size + 1).padStart(26, "0")}`;
    this.created.set(key, { sent: JSON.stringify(sent), id });
    this.bodies.set(id, { ...sent, ...(items && { items }), id, revision: 1 });
    if (stated?.some((item) => typeof item !== "string")) this.fixed.add(id);
    return componentReply(this.#stored(id), { status: 201 });
  }

  /** The id a new page holds for `item`. */
  #placed(item: string | { from: string }): string {
    if (typeof item === "string") return item;
    if (!this.foreign.has(item.from)) return item.from;
    const id = `comp_${String(this.bodies.size + 1).padStart(26, "0")}`;
    const original = this.bodies.get(item.from)!;
    const dataset = this.copyDataset ?? original.source!.dataset;
    const source = { ...original.source!, dataset, version: latest };
    this.bodies.set(id, { ...original, id, revision: this.copyRevision, source });
    return id;
  }

  #answer(request: Request, method: string, id: string, sent: Body, expand: boolean): Response {
    if (this.withdrawn.has(id)) return problem(410, "component_withdrawn");
    if (request.method === "PATCH") this.beforePatch?.(id);
    const body = this.bodies.get(id)!;
    const undrawable = this.undrawable.has(id);
    const tag = undrawable ? problemEtag("withdraw", id) : etag(id, body.revision);
    if (undrawable && request.method === "GET")
      return v2Problem("version_withdrawn", { current: tag }, { etag: tag });
    if (request.method === "GET") {
      const items = expand ? { items: body.items!.map((item) => this.#drawn(item, id)) } : {};
      return componentReply({ ...this.#plain(id), ...items }, { tag });
    }
    if (request.headers.get("if-match") !== tag)
      return v2Problem("edit_conflict", { current: tag }, { etag: tag });
    if (request.method === "DELETE") {
      this.withdrawn.add(id);
      return componentReply({ ...this.#stored(id), withdrawn: true });
    }
    body.revision += 1;
    if (method === "FIX") this.fixed.add(id);
    if (sent.items) body.items = sent.items;
    return componentReply(this.#stored(id));
  }

  /** The component as a write answers it, without the members a read adds. */
  #stored(id: string): Record<string, unknown> {
    const shown = this.#plain(id);
    delete shown.links;
    return shown;
  }

  #plain(id: string): Record<string, unknown> {
    const body = this.bodies.get(id)!;
    const shown = { created_at: since, ...body };
    if (body.kind === "page")
      return {
        ...shown,
        live: body.items!.length > 0 && !this.fixed.has(id),
        ...(this.coded && { share_code: `Page${id.slice(-4)}` }),
      };
    const { dataset, version = latest } = body.source!;
    const links = { version: `/v2/datasets/${dataset}/versions/${version}` };
    // A response names the dataset as a reference, a request by its id.
    const source = { ...body.source!, dataset: { id: dataset, href: `/v2/datasets/${dataset}` } };
    return { ...shown, source, drawn_on: { version: latest }, links };
  }

  /** A card as an expanded page shows it: an unpublished one is its id alone. */
  #drawn(id: string, page: string): unknown {
    if (this.oversized.has(id) || this.withdrawn.has(id)) return id;
    if (this.bodies.get(id)!.published === false) return id;
    const drawn = this.fixed.has(page) ? {} : { since };
    return { ...this.#plain(id), drawn_on: { version: latest, ...drawn } };
  }
}

const refused =
  (code: string, ...named: string[]) =>
  (error: unknown): boolean => {
    assert(error instanceof InvalidRequestError);
    assert.equal(error.code, code);
    for (const text of named) assert(error.message.includes(text), error.message);
    return true;
  };

/** The DfoError `call` rejects with. */
async function failure(call: Promise<unknown>): Promise<DfoError> {
  const error: unknown = await call.then(
    () => undefined,
    (thrown: unknown) => thrown,
  );
  assert(error instanceof DfoError);
  return error;
}

test("a lost reply leaves one page and a second share makes another", async () => {
  const server = new PageServer();
  server.faults["POST page"] = ["lost", "busy"];
  const client = server.client();
  const card = await client.cards.line(stored);
  const first = await client.share(card, { latest: true });
  assert.deepEqual(server.pages, [first.id]);
  const second = await client.share(card, { latest: true });
  assert.deepEqual(server.pages, [first.id, second.id]);
});

/** A card another owner holds, at its second revision. */
async function theirCard(server: PageServer, client: Client): Promise<Card> {
  const card = await client.cards.line(stored);
  server.foreign.add(card.id);
  server.bodies.get(card.id)!.revision = 2;
  const { id, kind, ref, title } = card;
  return new StoredCard({ id, kind, ref, title, revision: 2 });
}

test("a snapshot of another's card saves a copy that unshare withdraws", async () => {
  const server = new PageServer();
  const client = server.client();
  const theirs = await theirCard(server, client);
  const mine = await client.cards.bar(stored);
  const saved = await client.share([theirs, mine, theirs], { latest: false });
  const [page = ""] = server.pages;
  const [first = "", kept, second = ""] = server.bodies.get(page)!.items!;
  assert.equal(kept, mine.id);
  assert.equal(new Set([first, second, theirs.id]).size, 3);
  assert.deepEqual(
    saved.dataUrls.map((url) => {
      const query = new URL(url).searchParams;
      return [query.get("component_id"), query.get("revision")];
    }),
    [
      [first, "1"],
      [mine.id, "1"],
      [second, "1"],
    ],
  );
  await client.unshare(saved);
  assert.deepEqual(server.withdrawn, new Set([page, first, second]));
});

for (const failing of ["read", "check"] as const) {
  test(`a failed snapshot names the copy it left (${failing})`, async () => {
    const server = new PageServer();
    const client = server.client();
    const theirs = await theirCard(server, client);
    if (failing === "read") server.faults["GET expand"] = ["busy", "busy", "busy"];
    else server.copyRevision = 2;
    const { message } = await failure(client.share(theirs, { latest: false }));
    const [page = ""] = server.pages;
    const [copy = ""] = server.bodies.get(page)!.items!;
    assert(message.includes(`may still be published: ${copy}.`), message);
    assert(!message.includes(theirs.id), message);
  });
}

for (const wrong of ["another dataset", "one copy at two places"] as const) {
  test(`a snapshot refuses a copy that is not the card (${wrong})`, async () => {
    const server = new PageServer();
    const client = server.client();
    const theirs = await theirCard(server, client);
    if (wrong === "another dataset") server.copyDataset = `spec_${"9".repeat(32)}`;
    else server.oneCopy = true;
    const error = await failure(client.share([theirs, theirs], { latest: false }));
    assert.equal(error.code, "contract_violation");
  });
}

test("a lost snapshot says that copies may be published", async () => {
  const server = new PageServer();
  const client = server.client();
  const theirs = await theirCard(server, client);
  server.faults["POST page"] = ["lost", "lost", "lost"];
  const { message } = await failure(client.share(theirs, { latest: false }));
  assert(message.includes("copies of cards you do not own"), message);
});

test("each component keeps its own key across retries", async () => {
  const server = new PageServer();
  const client = server.client();
  const line = await client.cards.line(stored);
  const bar = await client.cards.bar(stored);
  server.keys = [];
  server.faults["POST card"] = ["lost", "busy"];
  server.faults["POST page"] = ["busy", "lost"];
  await client.share([line, bar, bar], { latest: true });
  assert.deepEqual(
    server.keys.map(([call]) => call),
    [...Array<string>(5).fill("POST card"), ...Array<string>(3).fill("POST page")],
  );
  const keys = server.keys.map(([, key]) => key);
  assert.equal(new Set(keys.slice(0, 3)).size, 1);
  assert.equal(new Set(keys.slice(5)).size, 1);
  assert.equal(new Set(keys).size, 4);
});

for (const change of ["replaced", "fixed"] as const) {
  test(`a share of the cards of a page since ${change} makes a new page`, async () => {
    const server = new PageServer();
    const client = server.client();
    const card = await client.cards.line(stored);
    const other = await client.cards.bar(stored);
    const first = await client.share(card, { latest: true });
    if (change === "replaced") await client.share(other, { latest: true, replace: first });
    else await client.snapshot(first);
    const second = await client.share(card, { latest: true });
    assert.deepEqual(server.pages, [first.id, second.id]);
    assert.equal(second.revision, 1);
  });
}

for (const [name, status, code] of [
  ["missing", 400, "request_invalid"],
  ["reused", 422, "idempotency_key_reused"],
] as const) {
  test(`the page server refuses a ${name} key`, async () => {
    const server = new PageServer();
    await server.client().cards.line(stored);
    const [, key] = server.keys[0]!;
    const answer = await server.reply(
      new Request(`${site}/v2/components`, {
        method: "POST",
        headers: name === "reused" ? { "idempotency-key": key } : {},
        body: JSON.stringify({ kind: "page", items: [] }),
      }),
    );
    assert.deepEqual(
      [answer.status, ((await answer.json()) as Body & { code: string }).code],
      [status, code],
    );
    assert.deepEqual(server.pages, []);
  });
}

for (const made of ["share", "snapshot"] as const) {
  for (const given of ["value", "url"] as const) {
    test(`replacing a page ${made} froze, by its ${given}, is refused before any write`, async () => {
      const server = new PageServer();
      const client = server.client();
      const card = await client.cards.line(stored);
      let saved = await client.share(card, { latest: made === "snapshot" });
      if (made === "snapshot") saved = await client.snapshot(saved);
      server.calls = [];
      await assert.rejects(
        client.share(card, { latest: true, replace: given === "value" ? saved : saved.url }),
        refused("share_not_replaceable", saved.id),
      );
      assert.deepEqual(server.writes, []);
    });
  }
}

for (const given of ["value", "url"] as const) {
  test(`a live page that draws nothing is replaced by its ${given}`, async () => {
    const server = new PageServer();
    const client = server.client();
    const card = await client.cards.line(stored);
    const live = await client.share(card, { latest: true });
    server.bodies.get(server.bodies.get(live.id)!.items![0]!)!.published = false;
    const replace = given === "value" ? live : live.url;
    const changed = await client.share(card, { latest: true, replace });
    assert.deepEqual([changed.id, changed.revision], [live.id, 2]);
  });
}

test("a page reply without live is refused before the edit", async () => {
  const server = new PageServer();
  const card = await server.client().cards.line(stored);
  const page = await server.client().share(card, { latest: true });
  server.calls = [];
  const client = server.client({
    fetch: async (target, init) => {
      const answer = await server.reply(new Request(target, init));
      const body = (await answer.json()) as Record<string, unknown>;
      delete body.live;
      return offContract(
        "a page read without live, which the client refuses",
        Response.json(body, answer),
      );
    },
  });
  await assert.rejects(client.share(card, { latest: true, replace: page.url }), (error) => {
    assert(error instanceof DfoError);
    assert.equal(error.code, "contract_violation");
    return true;
  });
  assert.deepEqual(server.writes, []);
});

test("a live page is replaced by its URL", async () => {
  const server = new PageServer();
  const client = server.client();
  const live = await client.share(await client.cards.line(stored), { latest: true });
  const other = await client.cards.bar(stored);
  const changed = await client.share(other, { latest: true, replace: live.url });
  assert.deepEqual([changed.id, changed.revision], [live.id, 2]);
  assert.deepEqual(changed.dataUrls, live.dataUrls);
});

test("a page with a code is addressed and taken by it", async () => {
  const server = new PageServer();
  server.coded = true;
  const client = server.client();
  const card = await client.cards.line(stored);
  const live = await client.share(card, { latest: true });
  const page = `${site}/s/Page${live.id.slice(-4)}` as const;
  assert.equal(live.id, server.pages[0]);
  assert.deepEqual(
    [live.url, live.embedUrl, live.dataUrls],
    [page, page.replace("/s/", "/embed/"), [`${page}/data.csv?slot=1`]],
  );
  const replaced = await client.share(card, { latest: true, replace: page });
  assert.deepEqual([replaced.id, replaced.url, replaced.revision], [live.id, page, 2]);
  const fixed = await client.snapshot(page);
  assert.deepEqual([fixed.id, fixed.url], [live.id, page]);
  assert(fixed.dataUrls[0]?.startsWith(`${page}/data.csv?page_revision=3&`), fixed.dataUrls[0]);
  await client.unshare(page);
  assert(server.withdrawn.has(live.id));
});

test("a page fixed after the check keeps its cards", async () => {
  const server = new PageServer();
  const client = server.client();
  const card = await client.cards.line(stored);
  const live = await client.share(card, { latest: true });
  server.beforePatch = (id) => {
    server.bodies.get(id)!.revision = 2;
  };
  await assert.rejects(
    client.share(card, { latest: true, replace: live.url }),
    refused("edit_conflict"),
  );
});

test("an unpublished card is refused before the page is made", async () => {
  const server = new PageServer();
  const client = server.client();
  const open = await client.cards.line(stored);
  const kept = await client.keep(stored);
  server.calls = [];
  await assert.rejects(
    client.share([open, kept], { latest: false }),
    refused("invalid_argument", kept.id),
  );
  assert.deepEqual(server.writes, []);
  const live = await client.share(kept, { latest: true });
  assert.deepEqual(server.pages, [live.id]);
});

test("a snapshot links a card too large to expand", async () => {
  const server = new PageServer();
  const client = server.client();
  const cards = [await client.cards.line(stored), await client.cards.bar(stored)];
  const whole = await client.share(cards, { latest: false });
  server.oversized.add(cards[0]!.id);
  const saved = await client.share(cards, { latest: false });
  assert.deepEqual(
    saved.dataUrls.map((url) => url.replace(saved.id, whole.id)),
    whole.dataUrls,
  );
});

test("a title past the limit is refused before any write", async () => {
  const server = new PageServer();
  const client = server.client();
  const longest = await client.cards.line(stored, { title: "\u{1F30E}".repeat(120) });
  const mapped = await client.cards.line(stored, { title: "Aid" });
  server.bodies.get(mapped.id)!.title = "a".repeat(121); // as a card moved from v1 can have
  server.calls = [];
  await assert.rejects(
    client.cards.line(stored, { title: "a".repeat(121) }),
    refused("invalid_argument"),
  );
  assert.deepEqual(server.calls, []);
  await assert.rejects(
    client.share([longest, mapped], { latest: true }),
    refused("invalid_argument", mapped.id),
  );
  assert.deepEqual(server.writes, []);
  const saved = await client.share([longest, mapped], { latest: false });
  const live = await client.share(longest, { latest: true });
  assert.deepEqual(server.pages, [saved.id, live.id]);
});

test("an error after the page is made names the page", async () => {
  const server = new PageServer();
  server.faults["GET expand"] = ["busy", "busy", "busy"];
  const client = server.client();
  const card = await client.cards.line(stored);
  await assert.rejects(client.share(card, { latest: false }), (error) => {
    assert(error instanceof DfoError);
    assert.equal(error.code, "service_unavailable");
    assert.equal(server.pages.length, 1);
    assert(error.message.includes(`${site}/s/${server.pages[0]}`), error.message);
    return true;
  });
});

test("a create whose replies are all lost says a page may exist", async () => {
  const server = new PageServer();
  server.faults["POST page"] = ["lost", "lost", "lost"];
  const client = server.client();
  const card = await client.cards.line(stored);
  await assert.rejects(client.share(card, { latest: true }), /may have published the page/);
  const [lost] = server.pages;
  const again = await client.share(card, { latest: true });
  assert.deepEqual(server.pages, [lost, again.id]);
});

for (const kind of ["card", "page"]) {
  test(`a ${kind} create by a moved guest says where to look`, async () => {
    const server = new PageServer();
    const client = server.client();
    const card = await client.cards.line(stored);
    server.calls = [];
    server.faults[`POST ${kind}`] = ["lost", "inactive"];
    const create =
      kind === "card" ? client.cards.line(stored) : client.share(card, { latest: true });
    await assert.rejects(create, (error) => {
      assert(error instanceof DfoError);
      assert.equal(error.code, "subject_inactive");
      assert(error instanceof PermissionDeniedError);
      assert(error.message.includes(`${site}/v2/components?owner=me`), error.message);
      return true;
    });
    assert.equal(server.writes.filter((call) => call === `POST ${kind}`).length, 2);
  });
}

for (const lost of [false, true]) {
  test(`a repeated unshare succeeds (${lost ? "lost reply" : "second call"})`, async () => {
    const server = new PageServer();
    if (lost) server.faults["DELETE page"] = ["lost"];
    const client = server.client();
    const live = await client.share(await client.cards.line(stored), { latest: true });
    await client.unshare(live);
    await client.unshare(live.url);
    assert.deepEqual(server.pages, []);
  });
}

for (const held of ["first", "last", "snapshot"] as const) {
  test(`unshare withdraws the live copies made for the page (${held} Share)`, async () => {
    const server = new PageServer();
    const client = server.client();
    const line = await client.cards.line(stored);
    const bar = await client.cards.bar(stored);
    const other = await client.share(line, { latest: true });
    const kept = server.liveCards;
    const first = await client.share([line, bar], { latest: true });
    const last = await client.share(bar, { latest: true, replace: first });
    assert.equal(server.liveCards.length, 4);
    const target = { first, last, snapshot: await client.snapshot(last) }[held];
    server.faults["DELETE card"] = ["busy", "busy", "busy"];
    const { message } = await failure(client.unshare(target));
    const left = server.liveCards.filter((id) => !kept.includes(id));
    assert.equal(left.length, 1);
    assert.match(message, /unshare again/);
    assert(message.includes(left[0]!), message);
    for (const gone of server.withdrawn) assert(!message.includes(gone), message);
    server.calls = [];
    await client.unshare(target);
    assert.deepEqual(server.writes, ["DELETE card"]);
    server.calls = [];
    await client.unshare(target);
    assert.deepEqual(server.calls, ["GET page"]);
    assert.deepEqual(server.pages, [other.id]);
    assert.deepEqual(server.liveCards, kept);
    assert(!server.withdrawn.has(line.id) && !server.withdrawn.has(bar.id));
  });
}

test("unshare withdraws a copy DFO cannot draw", async () => {
  const server = new PageServer();
  const client = server.client();
  const line = await client.cards.line(stored);
  const share = await client.share([line, line], { latest: true });
  server.undrawable.add(server.liveCards[0]!);
  await client.unshare(share);
  assert.deepEqual([server.pages, server.liveCards], [[], []]);
});

for (const fault of ["inactive", "forbidden", "badKey", "missing"] as const) {
  const [, code] = REFUSALS[fault];
  test(`unshare asks for no repeat after ${code}`, async () => {
    const server = new PageServer();
    const client = server.client();
    const line = await client.cards.line(stored);
    const share = await client.share([line, line, line], { latest: true });
    const [first, second, third] = server.liveCards as [string, string, string];
    // Three tries of the first copy, then one each of the others.
    server.faults["DELETE card"] = ["busy", "busy", "busy", fault];
    const error = await failure(client.unshare(share));
    assert.equal(error.code, code);
    assert.deepEqual(server.liveCards, [first, second]);
    assert(error.message.includes(first) && error.message.includes(second), error.message);
    assert(!error.message.includes(third), error.message);
    assert.doesNotMatch(error.message, /unshare again/);
    assert.match(error.message, /on a client/);
  });
}

test("unshare returns when a concurrent call withdrew the rest", async () => {
  const server = new PageServer();
  const client = server.client();
  const share = await client.share(await client.cards.line(stored), { latest: true });
  server.faults["DELETE card"] = ["forbidden"];
  const late = server.client({
    fetch: async (target, init) => {
      const answer = await server.reply(new Request(target, init));
      if (answer.status === 403) await client.unshare(share);
      return answer;
    },
  });
  await late.unshare(share);
  assert.deepEqual(server.liveCards, []);
  assert.equal(server.calls.filter((call) => call === "DELETE card").length, 2);
});

const creates: ["POST card" | "POST page", Fault[], number, boolean][] = [
  ["POST card", ["lost", "lost", "lost"], 0, true],
  ["POST card", ["none", "lost", "spent"], 1, true],
  ["POST card", ["lost", "forbidden"], 0, true],
  ["POST card", ["broken", "broken", "broken"], 0, true],
  ["POST card", ["garbled"], 0, true],
  ["POST card", ["shapeless"], 0, true],
  ["POST page", ["lost", "spent"], 3, true],
  ["POST card", ["lost", "none", "spent"], 1, false],
  ["POST card", ["spent"], 0, false],
  ["POST card", ["lost", "inactive"], 0, true],
  ["POST card", ["full", "full", "full"], 0, true],
  ["POST card", ["undrawn"], 0, true],
  ["POST card", ["limited", "limited", "limited"], 0, false],
];
for (const [request, faults, made, warned] of creates) {
  for (const call of request === "POST page" ? ["share"] : ["share", "replace"]) {
    const told = warned ? "tells" : "does not tell";
    test(`a ${call} ${told} of an unknown copy after ${request} ${faults.join()}`, async () => {
      const server = new PageServer();
      const client = server.client();
      const line = await client.cards.line(stored);
      const live = await client.share(line, { latest: true });
      const before = server.liveCards;
      server.faults[request] = [...faults];
      const replace = call === "replace" ? { replace: live } : {};
      const { message } = await failure(
        client.share([line, line, line], { latest: true, ...replace }),
      );
      const copies = server.liveCards.filter((id) => !before.includes(id));
      for (const [at, id] of copies.entries())
        assert.equal(message.includes(id), at < made, message);
      assert.equal(message.includes(unknown), warned, message);
      assert.equal(rules(message), warned || made > 0 ? 1 : 0, message);
    });
  }
}

test("a create the deadline stopped is not called lost", async () => {
  const server = new PageServer();
  const client = server.client({ timeout: 10_000 });
  const line = await client.cards.line(stored);
  server.calls = [];
  server.delay = 11_000;
  const late = await failure(client.share(line, { latest: true }));
  assert.equal(late.code, "deadline_exceeded");
  assert(!server.calls.includes("POST card"));
  assert(!late.message.includes(unknown), late.message);
});

test("each concurrent share tells of its own create", async () => {
  const server = new PageServer();
  const caller = new AsyncLocalStorage<string>();
  const tries: string[] = [];
  let armed = false;
  let refuse = (): void => undefined;
  const refusal = new Promise<void>((resolve) => (refuse = resolve));
  const client = server.client({
    apiKey: false,
    headerProvider: () => {
      const name = caller.getStore();
      return name ? { authorization: `Bearer ${name}` } : {};
    },
    fetch: async (target, init) => {
      const request = new Request(target, init);
      if (!armed || request.method !== "POST") return server.reply(request);
      const name = request.headers.get("authorization") ?? "";
      tries.push(name);
      if (name !== "" && tries.filter((one) => one === name).length === 1) {
        // The guest's create is lost while the anonymous one is refused.
        await refusal;
        throw new TypeError("the connection closed");
      }
      refuse();
      const [status, code] = REFUSALS[name === "" ? "forbidden" : "spent"];
      return problem(status, code);
    },
  });
  const line = await client.cards.line(stored);
  armed = true;
  const share = (name: string): Promise<string> =>
    caller.run(name, async () => (await failure(client.share(line, { latest: true }))).message);
  const [guest, nobody] = await Promise.all([share("guest"), share("")]);
  assert.deepEqual(tries.toSorted(), ["", "Bearer guest", "Bearer guest"]);
  assert(guest.includes(unknown), guest);
  assert.equal(rules(guest), 1, guest);
  assert(!nobody.includes(unknown), nobody);
});

const failing: ["share" | "replace" | "snapshot" | "unshare", string, Fault[], number][] = [
  ["share", "POST card", ["none", "none", "spent"], 2],
  ["share", "POST page", ["lost", "lost", "lost"], 3],
  ["replace", "PATCH page", ["lost", "lost", "lost"], 3],
  ["replace", "PATCH page", ["shapeless"], 3],
  ["replace", "PATCH page", ["forbidden"], 3],
  ["snapshot", "FIX page", ["lost", "lost", "lost"], 1],
  ["snapshot", "GET expand", ["busy", "busy", "busy"], 1],
  ["unshare", "DELETE card", ["busy", "busy", "busy"], 1],
];
for (const [call, request, faults, left] of failing) {
  test(`${call} that fails at ${request} (${faults.join()}) names the copies it left`, async () => {
    const server = new PageServer();
    const client = server.client();
    const line = await client.cards.line(stored);
    const live = await client.share(line, { latest: true });
    const before = call === "snapshot" || call === "unshare" ? [] : server.liveCards;
    server.calls = [];
    server.faults[request] = [...faults];
    const replace = call === "replace" ? { replace: live.url } : {};
    const { message } = await failure(
      call === "snapshot"
        ? client.snapshot(live)
        : call === "unshare"
          ? client.unshare(live)
          : client.share([line, line, line], { latest: true, ...replace }),
    );
    const copies = server.liveCards.filter((id) => !before.includes(id));
    assert.equal(copies.length, left);
    for (const id of copies) assert(message.includes(id), message);
    for (const id of before) assert(!message.includes(id), message);
    assert.equal(rules(message), 1, message);
    assert.equal(message.includes("unshare again"), call === "unshare", message);
    assert.equal(
      message.includes(`DFO may have changed the page ${live.id} at ${live.url}`),
      (request === "PATCH page" || request === "FIX page") && faults[0] !== "forbidden",
      message,
    );
    assert.equal(
      message.includes(`DFO fixed the page ${live.id} at ${live.url} as a snapshot`),
      call === "snapshot" && request === "GET expand",
      message,
    );
    assert.equal(
      server.writes.some((write) => write.startsWith("DELETE")),
      call === "unshare",
    );
  });
}

for (const code of NEVER_RETRIED) {
  for (const [call, request] of [
    ["share", "POST card"],
    ["share", "POST page"],
    ["replace", "PATCH page"],
    ["snapshot", "FIX page"],
    ["snapshot", "GET expand"],
  ] as const) {
    test(`${call} sends a ${request} once when its code ${code} forbids a retry`, async () => {
      const server = new PageServer();
      const client = server.client();
      const line = await client.cards.line(stored);
      const live = await client.share(line, { latest: true });
      server.calls = [];
      server.refusal = { call: request, code };
      const replace = call === "replace" ? { replace: live.url } : {};
      const error = await failure(
        call === "snapshot"
          ? client.snapshot(live)
          : client.share(line, { latest: true, ...replace }),
      );
      assert.deepEqual([error.code, error.retryable], [code, false]);
      assert.equal(server.calls.filter((sent) => sent === request).length, 1);
    });
  }
}

test("a share that fails after its page names the page", async () => {
  const server = new PageServer();
  const client = server.client();
  const card = await client.cards.line(stored);
  server.faults["GET expand"] = ["busy", "busy", "busy"];
  const { message } = await failure(client.share(card, { latest: false }));
  assert(message.includes(server.pages[0]!), message);
  assert(message.includes("client.unshare("), message);
  assert.equal(rules(message), 1, message);
});

test("unshare by URL withdraws the page alone", async () => {
  const server = new PageServer();
  const client = server.client();
  const share = await client.share(await client.cards.line(stored), { latest: true });
  await client.unshare(share.url);
  assert.deepEqual(server.pages, []);
  assert(!server.writes.includes("DELETE card"));
});

const member = stored.members[0]!;
assert(isDatasetMember(member));
const versionsPath = `/v2/datasets/${member.spec.spec_id}/versions`;
const memberPath = `${versionsPath}/${member.contentVersion}`;
const files = {
  csv: { href: "c", state: "pending" },
  parquet: { href: "p", state: "pending" },
};
test("a share fetch reads the exact drawn v2 version", async () => {
  const server = new PageServer();
  const client = server.client();
  const page = await client.share(await client.cards.line(stored), { latest: false });
  const drawn = await client.shownFrame(page);
  const path = `/v2/datasets/${drawn.specId}/versions/${drawn.contentVersion}`;
  server.versions.set(path, () => v2Problem("version_withdrawn"));
  server.calls = [];
  const refusal = await failure(client.fetch(page));
  assert.equal(refusal.code, "version_withdrawn");
  assert.deepEqual(server.calls, ["GET expand", "GET version"]);
});

for (const live of [false, true])
  test(`a fetch of a ${live ? "live page" : "snapshot"} whose card was withdrawn says so`, async () => {
    const server = new PageServer();
    const client = server.client();
    const page = await client.share(await client.cards.line(stored), { latest: live });
    for (const item of server.bodies.get(page.id)!.items!) server.withdrawn.add(item);
    server.calls = [];
    const refusal = await failure(client.fetch(page));
    assert(refusal instanceof NotFoundError);
    assert.equal(refusal.code, "component_withdrawn");
    assert.deepEqual(server.calls, ["GET expand", "GET card"]);
  });

for (const live of [false, true])
  test(`a card too large for its ${live ? "live page" : "snapshot"} is read by itself`, async () => {
    const server = new PageServer();
    const client = server.client();
    const page = await client.share(await client.cards.line(stored), { latest: live });
    const whole = await client.shownFrame(page);
    for (const item of server.bodies.get(page.id)!.items!) server.oversized.add(item);
    assert.deepEqual(await client.shownFrame(page), whole);
  });

const moves = (location: string) => () =>
  new Response(null, { status: 308, headers: { location } });

for (const { format, layout, listed, linked } of [
  { format: "parquet", layout: "frame", listed: false, linked: "parquet" },
  { format: "csv", layout: "frame", listed: false, linked: "csv" },
  { format: "parquet", layout: "frame", listed: true, linked: "frame" },
  { format: "parquet", layout: undefined, listed: true, linked: "parquet" },
  { format: "csv", layout: "frame", listed: true, linked: "csv" },
] as const) {
  for (const moved of [false, true]) {
    test(`fileUrl links the ${linked} file of a ${moved ? "moved" : "held"} version for a ${layout ?? "long"} ${format} member${listed ? " when frame is listed" : ""}`, async () => {
      const server = new PageServer();
      const dataset = moved ? `spec_${"9".repeat(32)}` : member.spec.spec_id;
      const id = moved ? latest : member.contentVersion;
      const path = `/v2/datasets/${dataset}/versions/${id}`;
      const held = listed ? { ...files, frame: { href: "f", state: "pending" } } : files;
      const reply = () => Response.json(versionFacts(dataset, id, { files: held }));
      server.versions.set(memberPath, moves(path));
      server.versions.set(
        path,
        listed ? () => offContract("the pinned contract lists no `frame` file", reply()) : reply,
      );
      const rendering = { format, bundle: false, ...(layout === undefined ? {} : { layout }) };
      const url = await server.client().fileUrl({ ...member, rendering });
      assert.equal(url, `${site}${path}/data?format=${linked}`);
      assert.deepEqual(server.writes, []);
      assert.equal(server.bodies.size, 0);
    });
  }
}

for (const linked of ["parquet", "frame"]) {
  test(`fileUrl links the ${linked} file of a ref's version member`, async () => {
    const server = new PageServer();
    const held = linked === "frame" ? { frame: { href: "f", state: "pending" } } : files;
    const { spec_id: dataset } = member.spec;
    const reply = () =>
      Response.json(versionFacts(dataset, member.contentVersion, { files: held }));
    server.versions.set(
      memberPath,
      linked === "frame"
        ? () => offContract("the pinned contract lists no `frame` file", reply())
        : reply,
    );
    const [named] = new DatasetRef([{ dataset, version: member.contentVersion }]).members;
    const url = await server.client().fileUrl(named!);
    assert.equal(url, `${site}${memberPath}/data?format=${linked}`);
  });
}

test("fileUrl refuses a version member whose ids are malformed before any request", async () => {
  const server = new PageServer();
  for (const ids of [
    { dataset: member.spec.spec_id, version: "../x" },
    { dataset: "spec_x/..", version: member.contentVersion },
    {},
  ]) {
    await assert.rejects(server.client().fileUrl(ids as never), refused("invalid_argument"));
  }
  assert.deepEqual(server.calls, []);
});

test("fileUrl refuses a format the version does not hold", async () => {
  const server = new PageServer();
  const facts = versionFacts(member.spec.spec_id, member.contentVersion, { files });
  server.versions.set(memberPath, () => Response.json(facts));
  const reading = { ...member, rendering: { ...member.rendering, bundle: true } };
  const error = await failure(server.client().fileUrl(reading));
  assert(error instanceof NotFoundError);
  assert.equal(error.code, "not_found");
  assert.match(error.message, /csv, parquet/);
  assert.deepEqual(server.calls, ["GET version"]);
});

test("fileUrl of an expired version throws and rebuilds nothing", async () => {
  const server = new PageServer();
  const next = [{ method: "POST", href: versionsPath, body: { rebuild: member.contentVersion } }];
  server.versions.set(memberPath, () => v2Problem("version_expired", { next }));
  await assert.rejects(server.client().fileUrl(member), VersionUnavailableError);
  assert.deepEqual(server.calls, ["GET version"]);
});

const cited: [string, { title?: string; sentence: string }, string][] = [
  [
    "title",
    { title: "Population of Kenya", sentence: "Population of Kenya, 2018 to 2023, from WDI." },
    "Population of Kenya",
  ],
  [
    "sentence where it has no title",
    { sentence: "Population of Kenya, 2018 to 2023, from WDI." },
    "Population of Kenya, 2018 to 2023, from WDI",
  ],
];
for (const [opening, names, name] of cited)
  test(`a citation opens with the dataset's ${opening}`, async () => {
    const server = new PageServer();
    server.versions.set(memberPath, () =>
      Response.json(
        versionFacts(member.spec.spec_id, member.contentVersion, {
          ...names,
          citation: [{ source: "World Bank" }],
        }),
      ),
    );
    const citation = await server.client().cite(stored);
    assert.deepEqual(
      [...server.bodies.values()].map(({ kind, source, published }) => [kind, source, published]),
      [["citation", { dataset: member.spec.spec_id, version: member.contentVersion }, undefined]],
    );
    assert.equal(citation.url, `${site}/v/${member.contentVersion}`);
    assert.equal(
      citation.text,
      `${name} (${member.contentVersion}). ` +
        `Development Finance Observatory. World Bank. ${citation.url}`,
    );
    assert.deepEqual(
      citation.sources.map(({ ref, label }) => [ref, label]),
      [["", "World Bank"]],
    );
  });

test("a citation is the one the facts state", async () => {
  const server = new PageServer();
  const text = "World Bank WDI (2026), via the Development Finance Observatory";
  const attribution = "World Bank, World Development Indicators.";
  server.versions.set(memberPath, () =>
    Response.json(
      versionFacts(member.spec.spec_id, member.contentVersion, {
        cite_text: text,
        citation: [{ source: "World Bank", ref: "dc/WDI", attribution }],
      }),
    ),
  );
  const citation = await server.client().cite(stored);
  assert.equal(citation.text, text);
  assert.deepEqual(citation.sources, [
    { ref: "dc/WDI", label: "World Bank", licence: null, licenceUrl: null, url: null, attribution },
  ]);
});

const calls: [
  string,
  number,
  number,
  (client: Client, card: Card, live: Share) => Promise<unknown>,
][] = [
  ["share", 6, 2, (client, card) => client.share(card, { latest: false })],
  ["replace", 6, 2, (client, card, live) => client.share(card, { latest: true, replace: live })],
  ["snapshot", 6, 2, (client, _card, live) => client.snapshot(live)],
  ["unshare", 11, 1, (client, _card, live) => client.unshare(live)],
  ["cite", 11, 1, (client) => client.cite(stored)],
  ["fileUrl", 11, 1, (client) => client.fileUrl(member)],
];
for (const [name, seconds, sent, call] of calls) {
  test(`one timeout bounds every request of ${name}`, async () => {
    const server = new PageServer();
    server.versions.set(memberPath, moves(memberPath));
    const client = server.client({ timeout: 10_000 });
    const card = await client.cards.line(stored);
    const live = await client.share(card, { latest: true });
    server.calls = [];
    server.delay = seconds * 1000;
    await assert.rejects(call(client, card, live), (error) => {
      assert(error instanceof DfoTimeoutError);
      assert.equal(error.code, "deadline_exceeded");
      return true;
    });
    assert.equal(server.calls.length, sent);
  });
}

test("computed data is refused before any request", async () => {
  const server = new PageServer();
  const client = server.client();
  for (const call of [
    () => client.cards.line(computed),
    () => client.keep(computed),
    () => client.cite(computed),
  ])
    await assert.rejects(call, refused("invalid_argument"));
  assert.deepEqual(server.calls, []);
});

for (const fixed of [false, true]) {
  test(`a dated read of a ${fixed ? "snapshot" : "live page"} says whether it can change`, async () => {
    const server = new PageServer();
    const client = server.client();
    const page = await client.share(await client.cards.line(stored), { latest: !fixed });
    server.bodies.get(page.id)!.revisions = [{ revision: 1, created_at: since }];
    assert.equal((await client.shownFrame(page, { asOf: "2026-04-01" })).newerNow, !fixed);
    assert.equal((await client.shownFrame(page)).newerNow, false);
  });
}

test("shownFrame refuses an unknown option", async () => {
  const server = new PageServer();
  const options = { as_of: "2026-04-01" } as object;
  await assert.rejects(
    server.client().shownFrame(old, options),
    refused("invalid_argument", "as_of"),
  );
  assert.deepEqual(server.calls, []);
});
