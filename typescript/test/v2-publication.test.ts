import { strict as assert } from "node:assert";
import { test } from "node:test";

import { DatasetRef } from "../src/core/ref.ts";
import { latestYear } from "../src/core/periods.ts";
import { contractJson } from "./support.ts";
import { Client } from "../src/client.ts";
import { forgetEmittedWarnings } from "../src/core/warnings.ts";
import { ContractError, DfoDeprecationWarning, DfoError } from "../src/errors.ts";
import type { DfoWarning } from "../src/errors.ts";

const base = "https://developmentfinance.org";
const page = `comp_${"0".repeat(25)}1`;
const card = `comp_${"0".repeat(25)}2`;
const dataset = `spec_${"1".repeat(32)}`;
const earlier = `cv_${"2".repeat(32)}`;
const latest = `cv_${"3".repeat(32)}`;
const old = `${base}/s/lBm1RKBw` as const;
const tag = '"editable-revision"';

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
          return Response.json({
            id: page,
            kind: "page",
            revision: 2,
            items: [note, card],
            live: false,
          });
        }
        if (!url.searchParams.has("expand"))
          assert.equal(request.headers.get("accept-encoding"), "identity");
        return Response.json(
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
          { headers: { etag: validator } },
        );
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
          return Response.json(
            { id: page, kind: "page", revision: 1, items: [card], live: true },
            { status: 201 },
          );
        }
        return Response.json(
          { id: drafted.next().value, kind: "line", revision: 1 },
          { status: 201 },
        );
      }
      if (request.method === "PATCH") {
        assert.equal(request.headers.get("if-match"), tag);
        assert.deepEqual(await request.json(), { items: [replacement] });
        return Response.json({
          id: page,
          kind: "page",
          revision: 2,
          items: [replacement],
          live: true,
        });
      }
      if (path.endsWith(page))
        return Response.json(
          { id: page, kind: "page", revision: 1, items: [card], live: true },
          { headers: { etag: tag } },
        );
      return Response.json({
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
            return Response.json({ ...firstItem, id: drafted.next().value }, { status: 201 });
          calls.push("POST");
          assert.deepEqual(body, {
            kind: "page",
            items: [card, second],
            snapshot: [
              { revision: 1, version: latest },
              { revision: 1, version: earlier },
            ],
          });
          return Response.json(
            pageBody(1, phase === "reordered" ? [second, card] : [card, second]),
            {
              status: 201,
            },
          );
        }
        assert.equal(request.method, "GET");
        if (!url.pathname.endsWith(page)) {
          if (url.pathname.endsWith(second)) return Response.json(secondItem);
          if (phase === "missing_version")
            return Response.json({ ...firstItem, source: { dataset: { id: dataset } } });
          return Response.json({
            ...firstItem,
            source: { dataset: { id: dataset }, version: earlier },
            drawn_on: { version: latest },
          });
        }
        calls.push("GET");
        assert.equal(url.searchParams.get("expand"), "items");
        assert.equal(url.searchParams.get("revision"), "1");
        return Response.json(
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
        if (request.method === "PATCH") {
          assert.equal(request.headers.get("if-match"), tag);
          assert.deepEqual(await request.json(), { fix: true, require_snapshot: true });
          return Response.json(saved);
        }
        if (url.searchParams.get("expand") === "items") {
          assert.equal(url.searchParams.get("revision"), "2");
          return Response.json({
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
          });
        }
        return Response.json(
          {
            ...saved,
            revision: 1,
          },
          { headers: { etag: tag } },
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
        return Response.json(
          { id: page, kind: "page", revision: 1, items: [card], live: true },
          { headers: { etag: tag } },
        );
      }
      assert.equal(request.method, "PATCH");
      assert.equal(request.headers.get("if-match"), tag);
      assert.deepEqual(await request.json(), { fix: true, require_snapshot: true });
      return Response.json({ status: 400, code: "request_invalid" }, { status: 400 });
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
        return Response.json(
          { id: page, kind: "page", revision: 1, items: [] },
          { headers: { etag: tag } },
        );
      }
      assert.equal(request.headers.get("if-match"), tag);
      return Response.json(
        { status: 412, code: "edit_conflict", action: "fix_request" },
        { status: 412 },
      );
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

test("an unmapped legacy share falls back only for reads", async () => {
  const paths: string[] = [];
  const warned: string[] = [];
  forgetEmittedWarnings();
  const sdk = gateway(
    (request) => {
      const path = new URL(request.url).pathname;
      paths.push(path);
      if (path.startsWith("/v2/"))
        return Response.json({ status: 404, code: "not_found" }, { status: 404 });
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
      componentApi: "v2",
      onWarning: (warning: DfoWarning) => {
        if (warning instanceof DfoDeprecationWarning) warned.push(warning.message);
      },
    },
  );

  assert.deepEqual(await sdk.history(old), []);
  assert.equal((await sdk.shownFrame(old)).contentVersion, earlier);
  assert.deepEqual(warned, []);
  await assert.rejects(
    () => sdk.unshare(old),
    (error) => error instanceof DfoError && error.code === "not_found",
  );
  const alias = "/v2/components/lBm1RKBw";
  const legacy = "/api/v1/presentation/shares/lBm1RKBw";
  assert.deepEqual(paths, [alias, `${legacy}/history`, alias, legacy, `${legacy}/slots/1`, alias]);
});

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
        return Response.json({ status, code }, { status });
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
      return Response.json({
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
        return Response.json({
          id: card,
          kind: "line",
          revision: 1,
          source: { dataset: { id: oldDataset } },
        });
      }
      assert.equal(url.searchParams.get("expand"), "items");
      return Response.json({
        id: page,
        kind: "page",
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
      return Response.json({
        id: page,
        kind: "page",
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
      return Response.json(
        {
          id: card,
          revision: 1,
          ...body,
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
  await sdk.cards.stat(ref, { year: 2020, compareTo: 2010, change: "percent" });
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
    },
  });
});

test("a card create refused with current says DFO stored it", async () => {
  const reading = await contractJson<{ ref: unknown }>("refs/ref-one-member.json");
  const ref = DatasetRef.fromJSON(reading.ref);
  const sdk = gateway(
    () =>
      Response.json(
        { status: 410, code: "version_withdrawn", action: "stop", current: '"abc"' },
        { status: 410, headers: { "content-type": "application/problem+json" } },
      ),
    { componentApi: "v2" },
  );
  await assert.rejects(sdk.cards.line(ref), (error: unknown) => {
    assert(error instanceof DfoError);
    assert(error.message.includes("DFO stored the card"), error.message);
    assert(error.message.includes("/components?owner=me"), error.message);
    return true;
  });
});
