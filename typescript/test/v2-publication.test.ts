import { strict as assert } from "node:assert";
import { test } from "node:test";

import { DatasetRef } from "../src/core/ref.ts";
import { latestYear } from "../src/core/periods.ts";
import { contractJson } from "./support.ts";
import { Client } from "../src/client.ts";
import { forgetEmittedWarnings } from "../src/core/warnings.ts";
import { ContractError, DfoDeprecationWarning, DfoError } from "../src/errors.ts";
import type { DfoWarning } from "../src/errors.ts";
import { offContract } from "./served.ts";
import { componentReply, etag, v2Problem } from "./v2-bodies.ts";

const base = "https://developmentfinance.org";
const page = `comp_${"0".repeat(25)}1`;
const card = `comp_${"0".repeat(25)}2`;
const dataset = `spec_${"1".repeat(32)}`;
const earlier = `cv_${"2".repeat(32)}`;
const latest = `cv_${"3".repeat(32)}`;
const old = `${base}/s/lBm1RKBw` as const;
const tag = etag("editable-revision");
const notStrong = (response: Response): Response =>
  offContract("an ETag other than the strong validator, which the client refuses", response);

/** A create's body as the component's read shows it: the source's dataset as a reference where
 *  the request named it by id. */
function created(sent: Record<string, unknown>): Record<string, unknown> {
  const source = sent["source"] as Record<string, unknown> | undefined;
  const dataset = source?.["dataset"];
  if (typeof dataset !== "string") return sent;
  return {
    ...sent,
    source: { ...source, dataset: { id: dataset, href: `/v2/datasets/${dataset}` } },
  };
}

function gateway(fetch: (request: Request) => Promise<Response> | Response, options = {}) {
  return new Client({
    apiKey: "fixture-key",
    maxRetries: 0,
    baseUrl: `${base}/api/v1`,
    fetch: async (target, init) => fetch(new Request(target, init)),
    ...options,
  });
}

for (const validator of [tag, "", 'W/"weak"']) {
  test(`v2 snapshot follows an old alias and requires a strong validator (${validator || "empty"})`, async () => {
    const methods: string[] = [];
    const note = `comp_${"0".repeat(25)}3`;
    const sdk = gateway(
      async (request) => {
        methods.push(request.method);
        const url = new URL(request.url);
        if (url.pathname.endsWith("/lBm1RKBw"))
          return new Response(null, {
            status: 308,
            headers: { location: `/v2/components/${page}` },
          });
        assert.equal(url.pathname, `/v2/components/${page}`);
        if (request.method === "PATCH") {
          assert.equal(request.headers.get("if-match"), tag);
          assert.equal(request.headers.get("content-type"), "application/merge-patch+json");
          assert.deepEqual(await request.json(), { fix: true, require_snapshot: true });
          return componentReply({
            id: page,
            kind: "page",
            revision: 2,
            items: [note, card],
            live: false,
          });
        }
        if (!url.searchParams.has("expand"))
          assert.equal(request.headers.get("accept-encoding"), "identity");
        const read = componentReply(
          {
            id: page,
            kind: "page",
            revision: url.searchParams.has("expand") ? 2 : 1,
            live: !url.searchParams.has("expand"),
            items: url.searchParams.has("expand")
              ? [
                  { id: note, kind: "note", revision: 1 },
                  {
                    id: card,
                    kind: "line",
                    revision: 1,
                    source: { dataset: { id: dataset }, version: earlier },
                    drawn_on: { version: latest },
                  },
                ]
              : [note, card],
          },
          { tag: validator },
        );
        return validator === tag ? read : notStrong(read);
      },
      { componentApi: "v2" },
    );
    if (validator === tag) {
      const share = await sdk.snapshot(old);
      assert.equal(share.url, `${base}/s/${page}`);
      assert.equal(share.latest, false);
      assert.deepEqual(share.dataUrls, [
        `${base}/s/${page}/data.csv?page_revision=2&component_id=${card}&revision=1&content_version=${latest}&slot=2`,
      ]);
      assert.deepEqual(methods, ["GET", "GET", "PATCH", "GET"]);
    } else {
      await assert.rejects(() => sdk.snapshot(old), ContractError);
      assert.deepEqual(methods, ["GET", "GET"]);
    }
  });
}

/** A PATCH that stores its change and answers 204 with an ETag and no body. */
const stored = (newTag: string): Response =>
  new Response(null, { status: 204, headers: { etag: newTag } });

test("a snapshot answered 204 reads the page it stored", async () => {
  const methods: string[] = [];
  const sdk = gateway(
    (request) => {
      methods.push(request.method);
      const url = new URL(request.url);
      if (request.method === "PATCH") return stored(etag("fixed"));
      if (url.searchParams.get("expand") === "items") {
        assert.equal(url.searchParams.get("revision"), "2");
        return componentReply({
          id: page,
          kind: "page",
          revision: 2,
          live: false,
          items: [{ id: card, kind: "line", revision: 1, drawn_on: { version: latest } }],
        });
      }
      const fixed = methods.length > 1;
      return componentReply(
        { id: page, kind: "page", revision: fixed ? 2 : 1, items: [card], live: !fixed },
        { tag: fixed ? etag("fixed") : tag },
      );
    },
    { componentApi: "v2" },
  );
  const saved = await sdk.snapshot(`${base}/s/${page}`);
  assert.deepEqual([saved.revision, saved.latest], [2, false]);
  assert.deepEqual(methods, ["GET", "PATCH", "GET", "GET"]);
});

test("a failed read after a 204 says the change is stored", async () => {
  const methods: string[] = [];
  const sdk = gateway(
    (request) => {
      methods.push(request.method);
      if (request.method === "PATCH") return stored(etag("fixed"));
      if (methods.length === 1)
        return componentReply(
          { id: page, kind: "page", revision: 1, items: [card], live: true },
          { tag },
        );
      return v2Problem("service_unavailable");
    },
    { componentApi: "v2" },
  );
  await assert.rejects(sdk.snapshot(`${base}/s/${page}`), (error: unknown) => {
    assert(error instanceof DfoError);
    assert.equal(error.code, "service_unavailable");
    assert(error.message.includes(`DFO stored the change to the page ${page}`), error.message);
    return true;
  });
  assert.deepEqual(methods, ["GET", "PATCH", "GET"]);
});

test("a replace answered 204 reads the page it stored", async () => {
  const replacement = `comp_${"0".repeat(25)}3`;
  const drafted = [card, replacement].values();
  const patched: unknown[] = [];
  const sdk = gateway(
    async (request) => {
      const path = new URL(request.url).pathname;
      if (request.method === "POST") {
        const body = (await request.json()) as { kind: string };
        if (body.kind === "page")
          return componentReply(
            { id: page, kind: "page", revision: 1, items: [card], live: true },
            { status: 201 },
          );
        return componentReply(
          { id: drafted.next().value, kind: "line", revision: 1 },
          { status: 201 },
        );
      }
      if (request.method === "PATCH") {
        patched.push(await request.json());
        return stored(etag("replaced"));
      }
      if (path.endsWith(page)) {
        const items = patched.length > 0 ? [replacement] : [card];
        return componentReply(
          { id: page, kind: "page", revision: patched.length + 1, items, live: true },
          { tag },
        );
      }
      return componentReply({
        id: path.split("/").at(-1),
        kind: "line",
        revision: 1,
        source: { dataset: { id: dataset } },
      });
    },
    { componentApi: "v2" },
  );
  const reading = await contractJson<{ ref: unknown }>("refs/ref-one-member.json");
  const ref = DatasetRef.fromJSON(reading.ref);
  const live = await sdk.share(await sdk.cards.line(ref), { latest: true });
  const changed = await sdk.share(await sdk.cards.line(ref), { latest: true, replace: live });
  assert.deepEqual(patched, [{ items: [replacement] }]);
  assert.equal(changed.revision, 2);
});

test("a live CSV link stays with the page slot when the card changes", async () => {
  const replacement = `comp_${"0".repeat(25)}3`;
  const drafted = [card, replacement].values();
  const sdk = gateway(
    async (request) => {
      const path = new URL(request.url).pathname;
      if (request.method === "POST") {
        const body = (await request.json()) as { kind: string; items?: string[] };
        if (body.kind === "page") {
          assert.deepEqual(body.items, [card]);
          return componentReply(
            { id: page, kind: "page", revision: 1, items: [card], live: true },
            { status: 201 },
          );
        }
        return componentReply(
          { id: drafted.next().value, kind: "line", revision: 1 },
          { status: 201 },
        );
      }
      if (request.method === "PATCH") {
        assert.equal(request.headers.get("if-match"), tag);
        assert.deepEqual(await request.json(), { items: [replacement] });
        return componentReply({
          id: page,
          kind: "page",
          revision: 2,
          items: [replacement],
          live: true,
        });
      }
      if (path.endsWith(page))
        return componentReply(
          { id: page, kind: "page", revision: 1, items: [card], live: true },
          { tag },
        );
      return componentReply({
        id: path.split("/").at(-1),
        kind: "line",
        revision: 1,
        source: { dataset: { id: dataset } },
      });
    },
    { componentApi: "v2" },
  );
  const reading = await contractJson<{ ref: unknown }>("refs/ref-one-member.json");
  const ref = DatasetRef.fromJSON(reading.ref);
  const live = await sdk.share(await sdk.cards.line(ref), { latest: true });
  const changed = await sdk.share(await sdk.cards.line(ref), { latest: true, replace: live });
  assert.deepEqual(changed.dataUrls, live.dataUrls);
  assert.deepEqual(live.dataUrls, [`${base}/s/${page}/data.csv?slot=1`]);
  assert.equal(changed.revision, 2);
});

for (const phase of [
  "missing_version",
  "reordered",
  "page_revision",
  "item_revision",
  "version",
  "unfrozen",
  "unchanged",
] as const) {
  test(`atomic snapshot submits exact drawings and checks the readback (${phase})`, async () => {
    const second = `comp_${"0".repeat(25)}3`;
    const drafted = [card, second].values();
    const calls: string[] = [];
    const pageBody = (revision: number, items: unknown[]) => ({
      id: page,
      kind: "page",
      revision,
      items,
      live: phase === "unfrozen",
    });
    const firstItem = { id: card, kind: "line", revision: 1 };
    const secondItem = {
      id: second,
      kind: "line",
      revision: 1,
      source: { dataset: { id: dataset }, version: earlier },
    };
    const sdk = gateway(
      async (request) => {
        const url = new URL(request.url);
        if (request.method === "POST") {
          const body = (await request.json()) as { kind: string };
          if (body.kind !== "page")
            return componentReply({ ...firstItem, id: drafted.next().value }, { status: 201 });
          calls.push("POST");
          assert.deepEqual(body, {
            kind: "page",
            items: [card, second],
            snapshot: [
              { revision: 1, version: latest },
              { revision: 1, version: earlier },
            ],
          });
          return componentReply(
            pageBody(1, phase === "reordered" ? [second, card] : [card, second]),
            { status: 201 },
          );
        }
        assert.equal(request.method, "GET");
        if (!url.pathname.endsWith(page)) {
          if (url.pathname.endsWith(second)) return componentReply(secondItem);
          if (phase === "missing_version")
            return componentReply({ ...firstItem, source: { dataset: { id: dataset } } });
          return componentReply({
            ...firstItem,
            source: { dataset: { id: dataset }, version: earlier },
            drawn_on: { version: latest },
          });
        }
        calls.push("GET");
        assert.equal(url.searchParams.get("expand"), "items");
        assert.equal(url.searchParams.get("revision"), "1");
        return componentReply(
          pageBody(phase === "page_revision" ? 2 : 1, [
            {
              ...firstItem,
              revision: phase === "item_revision" ? 2 : 1,
              drawn_on: {
                version: phase === "version" ? earlier : latest,
                ...(phase === "unfrozen" ? { since: "2026-01-03T00:00:00Z" } : {}),
              },
            },
            secondItem,
          ]),
        );
      },
      { componentApi: "v2" },
    );
    const reading = await contractJson<{ ref: unknown }>("refs/ref-one-member.json");
    const ref = DatasetRef.fromJSON(reading.ref);
    const first = await sdk.cards.line(ref);
    const latter = await sdk.cards.line(ref);
    if (phase === "unchanged") {
      const saved = await sdk.share([first, latter], { latest: false });
      assert.equal(saved.revision, 1);
      assert.equal(saved.latest, false);
      assert.equal(new URL(saved.dataUrls[0]!).searchParams.get("content_version"), latest);
    } else
      await assert.rejects(
        () => sdk.share([first, latter], { latest: false }),
        (error) => {
          assert(error instanceof DfoError);
          assert.equal(error.code, "contract_violation");
          if (calls.length > 0) assert(error.message.includes(`${base}/s/${page}`));
          return true;
        },
      );
    assert.deepEqual(
      calls,
      phase === "missing_version" ? [] : phase === "reordered" ? ["POST"] : ["POST", "GET"],
    );
  });
}

for (const projection of ["placeholder", "wrong ID", "malformed", "live"]) {
  test(`explicit snapshot checks and preserves saved slots (${projection})`, async () => {
    const methods: string[] = [];
    const missing = projection === "malformed" ? "not-a-component" : `comp_${"0".repeat(25)}3`;
    const sdk = gateway(
      async (request) => {
        methods.push(request.method);
        const url = new URL(request.url);
        const saved = {
          id: page,
          kind: "page",
          revision: 2,
          items: [missing, card],
          live: projection === "live",
        };
        const malformed = (response: Response): Response =>
          projection === "malformed"
            ? offContract("a page item that is not a component id", response)
            : response;
        if (request.method === "PATCH") {
          assert.equal(request.headers.get("if-match"), tag);
          assert.deepEqual(await request.json(), { fix: true, require_snapshot: true });
          return malformed(componentReply(saved));
        }
        if (url.searchParams.get("expand") === "items") {
          assert.equal(url.searchParams.get("revision"), "2");
          return malformed(
            componentReply({
              ...saved,
              items: [
                projection === "wrong ID" ? `comp_${"0".repeat(25)}4` : missing,
                {
                  id: card,
                  kind: "line",
                  revision: 1,
                  drawn_on: {
                    version: latest,
                    ...(projection === "live" ? { since: "2026-01-03T00:00:00Z" } : {}),
                  },
                },
              ],
            }),
          );
        }
        return malformed(
          componentReply(
            {
              ...saved,
              revision: 1,
            },
            { tag },
          ),
        );
      },
      { componentApi: "v2" },
    );
    const target = `${base}/s/${page}` as const;
    if (projection === "placeholder") {
      const saved = await sdk.snapshot(target);
      assert.equal(saved.revision, 2);
      assert.equal(saved.latest, false);
      assert.deepEqual(saved.dataUrls, [
        `${base}/s/${page}/data.csv?page_revision=2&component_id=${card}&revision=1&content_version=${latest}&slot=2`,
      ]);
    } else await assert.rejects(() => sdk.snapshot(target), ContractError);
    assert.deepEqual(methods, ["GET", "PATCH", "GET"]);
  });
}

test("explicit snapshot surfaces a rejected fix without readback", async () => {
  const methods: string[] = [];
  const sdk = gateway(
    async (request) => {
      methods.push(request.method);
      if (request.method === "GET") {
        assert.equal(new URL(request.url).search, "");
        return componentReply(
          { id: page, kind: "page", revision: 1, items: [card], live: true },
          { tag },
        );
      }
      assert.equal(request.method, "PATCH");
      assert.equal(request.headers.get("if-match"), tag);
      assert.deepEqual(await request.json(), { fix: true, require_snapshot: true });
      return v2Problem("request_invalid");
    },
    { componentApi: "v2" },
  );
  await assert.rejects(
    () => sdk.snapshot(`${base}/s/${page}`),
    (error) => {
      assert(error instanceof DfoError);
      assert.equal(error.status, 400);
      assert.equal(error.code, "request_invalid");
      return true;
    },
  );
  assert.deepEqual(methods, ["GET", "PATCH"]);
});

test("a stale v2 delete supplies the strong validator and surfaces the conflict", async () => {
  const methods: string[] = [];
  const sdk = gateway(
    (request) => {
      methods.push(request.method);
      if (request.method === "GET") {
        assert.equal(request.headers.get("accept-encoding"), "identity");
        return componentReply(
          { id: page, kind: "page", revision: 1, items: [], live: false },
          { tag },
        );
      }
      assert.equal(request.headers.get("if-match"), tag);
      return v2Problem("edit_conflict", {}, { etag: etag("moved on") });
    },
    { componentApi: "v2" },
  );
  await assert.rejects(
    () => sdk.unshare(`${base}/s/${page}`),
    (error) => {
      assert(error instanceof DfoError);
      assert.equal(error.code, "edit_conflict");
      return true;
    },
  );
  assert.deepEqual(methods, ["GET", "DELETE"]);
});

for (const legacyMode of [false, true]) {
  test(`an unmapped old share uses only its selected API (legacy: ${legacyMode})`, async () => {
    const paths: string[] = [];
    const warned: string[] = [];
    forgetEmittedWarnings();
    const sdk = gateway(
      (request) => {
        const path = new URL(request.url).pathname;
        paths.push(path);
        if (path.startsWith("/v2/")) return v2Problem("not_found");
        if (path.endsWith("/history")) return Response.json({ served: [] });
        if (path.endsWith("/slots/1"))
          return Response.json({
            resolved_payload: {
              provenance: { inputs: [{ spec_id: dataset, content_version: earlier }] },
            },
          });
        return Response.json({ mode: "snapshot", slots: [{}] });
      },
      {
        componentApi: legacyMode ? "v1" : undefined,
        baseUrl: legacyMode ? `${base}/api/v1` : base,
        onWarning: (warning: DfoWarning) => {
          if (warning instanceof DfoDeprecationWarning) warned.push(warning.message);
        },
      },
    );

    const alias = "/v2/components/lBm1RKBw";
    const legacy = "/api/v1/presentation/shares/lBm1RKBw";
    if (legacyMode) {
      assert.deepEqual(await sdk.history(old), []);
      assert.equal((await sdk.shownFrame(old)).contentVersion, earlier);
      assert.deepEqual(paths, [`${legacy}/history`, legacy, `${legacy}/slots/1`]);
    } else {
      for (const call of [
        () => sdk.history(old),
        () => sdk.shownFrame(old),
        () => sdk.unshare(old),
      ]) {
        await assert.rejects(
          call,
          (error) => error instanceof DfoError && error.code === "not_found",
        );
      }
      assert.deepEqual(paths, [alias, alias, alias]);
      assert.deepEqual(warned, []);
    }
  });
}

for (const redirected of [false, true]) {
  test(`legacy reads preserve ${redirected ? "a missing canonical target" : "withdrawal"}`, async () => {
    const paths: string[] = [];
    const status = redirected ? 404 : 410;
    const code = redirected ? "not_found" : "component_withdrawn";
    const sdk = gateway(
      (request) => {
        const path = new URL(request.url).pathname;
        paths.push(path);
        if (redirected && path.endsWith("/lBm1RKBw"))
          return new Response(null, {
            status: 308,
            headers: { location: `/v2/components/${page}` },
          });
        return v2Problem(code, { status });
      },
      { componentApi: "v2" },
    );
    await assert.rejects(
      () => sdk.history(old),
      (error) => error instanceof DfoError && error.code === code,
    );
    assert.deepEqual(paths, [
      "/v2/components/lBm1RKBw",
      ...(redirected ? [`/v2/components/${page}`] : []),
    ]);
  });
}

test("shownFrame uses the draw history as of the selected date", async () => {
  const sdk = gateway(
    (request) => {
      assert.equal(new URL(request.url).searchParams.get("expand"), "items");
      return componentReply({
        id: page,
        kind: "page",
        revision: 1,
        live: true,
        revisions: [{ revision: 1, created_at: "2026-01-01T00:00:00Z" }],
        items: [
          {
            id: card,
            kind: "line",
            revision: 1,
            source: { dataset: { id: dataset } },
            title: "A drawing",
            drawn_on: { version: latest, since: "2026-03-01T00:00:00Z" },
            history: [
              { version: latest, since: "2026-03-01T00:00:00Z", revision: 1 },
              { version: earlier, since: "2026-01-01T00:00:00Z", revision: 1 },
            ],
          },
        ],
      });
    },
    { componentApi: "v2" },
  );
  const saved = await sdk.shownFrame(`${base}/s/${page}`, { asOf: "2026-02-01" });
  assert.equal(saved.contentVersion, earlier);
  assert.equal(saved.title, "A drawing");
  assert.equal(saved.newerNow, true);
});

test("history uses the source of each saved card revision and reads it only once", async () => {
  const oldDataset = `spec_${"7".repeat(32)}`;
  const oldest = `cv_${"8".repeat(32)}`;
  const archivedReads: (string | null)[] = [];
  const sdk = gateway(
    (request) => {
      const url = new URL(request.url);
      if (url.pathname.endsWith(card)) {
        archivedReads.push(url.searchParams.get("revision"));
        return componentReply({
          id: card,
          kind: "line",
          revision: 1,
          source: { dataset: { id: oldDataset } },
        });
      }
      assert.equal(url.searchParams.get("expand"), "items");
      return componentReply({
        id: page,
        kind: "page",
        live: true,
        revision: 1,
        created_at: "2026-01-01T00:00:00Z",
        items: [
          {
            id: card,
            kind: "line",
            revision: 2,
            source: { dataset: { id: dataset } },
            history: [
              { version: latest, since: "2026-03-01T00:00:00Z", revision: 2 },
              { version: earlier, since: "2026-02-01T00:00:00Z", revision: 1 },
              { version: oldest, since: "2026-01-01T00:00:00Z", revision: 1 },
            ],
          },
        ],
      });
    },
    { componentApi: "v2" },
  );
  const draws = await sdk.history(`${base}/s/${page}`);
  assert.deepEqual(
    draws.map(({ specId, contentVersion }) => [specId, contentVersion]),
    [
      [dataset, latest],
      [oldDataset, earlier],
      [oldDataset, oldest],
    ],
  );
  assert.deepEqual(archivedReads, ["1"]);
});

test("history lists only draws active while the page slot held the card", async () => {
  const oldest = `cv_${"8".repeat(32)}`;
  const live = {
    id: card,
    kind: "line",
    revision: 1,
    source: { dataset: { id: dataset } },
    history: [
      { version: latest, since: "2026-05-01T00:00:00Z", revision: 1 },
      { version: earlier, since: "2026-02-01T00:00:00Z", revision: 1 },
      { version: oldest, since: "2026-01-01T00:00:00Z", revision: 1 },
    ],
  };
  const revisions = [
    { revision: 1, created_at: "2026-01-10T00:00:00Z" },
    { revision: 2, created_at: "2026-01-15T00:00:00Z" },
    { revision: 3, created_at: "2026-03-01T00:00:00Z" },
    { revision: 4, created_at: "2026-04-01T00:00:00Z" },
  ];
  const sdk = gateway(
    (request) => {
      const revision = Number(new URL(request.url).searchParams.get("revision") ?? 4);
      return componentReply({
        id: page,
        kind: "page",
        live: true,
        revision,
        revisions,
        items: revision === 2 || revision === 3 ? [live] : [],
      });
    },
    { componentApi: "v2" },
  );
  const draws = await sdk.history(`${base}/s/${page}`);
  assert.deepEqual(
    draws.map(({ contentVersion, firstServed }) => [
      contentVersion,
      firstServed.toISOString().slice(0, 10),
    ]),
    [
      [null, "2026-04-01"],
      [earlier, "2026-02-01"],
      [oldest, "2026-01-15"],
    ],
  );
  assert.equal(draws[0]?.cardId, null);
  assert.equal(draws[0].fetchable, false);
});

test("card windows, filters and comparisons use the baked intent, and the series count is unknown", async () => {
  const reading = await contractJson<{ ref: unknown }>("refs/ref-one-member.json");
  const ref = DatasetRef.fromJSON(reading.ref);
  const sent: Record<string, unknown>[] = [];
  const sdk = gateway(
    async (request) => {
      const body = (await request.json()) as Record<string, unknown>;
      sent.push(body);
      return componentReply(
        {
          id: card,
          revision: 1,
          ...created(body),
          payload: { rows: [] },
        },
        { status: 201 },
      );
    },
    { componentApi: "v2" },
  );
  const line = await sdk.cards.line(ref, {
    window: [latestYear(-9), latestYear()],
    select: { recipient: ["country/KEN"] },
  });
  await sdk.cards.stat(ref, {
    year: 2020,
    compareTo: 2010,
    change: "percent",
    select: { stat_var: ["Count_Person", "dcid:Count_Household"] },
  });
  assert.deepEqual([line.title, line.series, line.seriesCut], [null, undefined, undefined]);
  assert(!String(line).includes("series"));
  assert.deepEqual(sent[0]?.select, {
    intent: {
      window: { start: { anchor: "latest", offset: -9 }, end: { anchor: "latest", offset: 0 } },
      select: { recipient: ["country/KEN"] },
    },
  });
  const comparison = sent[1];
  assert(comparison);
  assert.equal(comparison.kind, "key_number");
  assert.deepEqual(comparison.select, {
    intent: {
      window: { start: "2010", end: "2020" },
      change: { basis: ["2010", "2020"], derivation: "percent_change" },
      select: { stat_var: ["dcid:Count_Person", "dcid:Count_Household"] },
    },
  });
});

test("a card create refused with current says DFO stored it", async () => {
  const reading = await contractJson<{ ref: unknown }>("refs/ref-one-member.json");
  const ref = DatasetRef.fromJSON(reading.ref);
  const sdk = gateway(() => v2Problem("version_withdrawn", { current: etag("abc") }), {
    componentApi: "v2",
  });
  await assert.rejects(sdk.cards.line(ref), (error: unknown) => {
    assert(error instanceof DfoError);
    assert(error.message.includes("DFO stored the card"), error.message);
    assert(error.message.includes("/components?owner=me"), error.message);
    return true;
  });
});
