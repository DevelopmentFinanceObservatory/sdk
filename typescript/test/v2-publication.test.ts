import { strict as assert } from "node:assert";
import { test } from "node:test";

import { Client } from "../src/client.ts";
import { ContractError } from "../src/errors.ts";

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
          assert.deepEqual(await request.json(), { fix: true });
          return Response.json({ id: page, kind: "page", revision: 2, items: [] });
        }
        if (!url.searchParams.has("expand"))
          assert.equal(request.headers.get("accept-encoding"), "identity");
        return Response.json(
          {
            id: page,
            kind: "page",
            revision: url.searchParams.has("expand") ? 2 : 1,
            items: [],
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
      assert.deepEqual(methods, ["GET", "GET", "PATCH", "GET"]);
    } else {
      await assert.rejects(() => sdk.snapshot(old), ContractError);
      assert.deepEqual(methods, ["GET", "GET"]);
    }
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
        revisions: [{ revision: 1, created_at: "2026-01-01T00:00:00Z" }],
        items: [
          {
            id: card,
            kind: "line",
            revision: 1,
            source: { dataset },
            title: "A drawing",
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
