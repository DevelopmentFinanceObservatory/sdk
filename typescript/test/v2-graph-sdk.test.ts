import { strict as assert } from "node:assert";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

import { Client } from "../src/client.ts";
import { ContractError } from "../src/errors.ts";

const base = "https://developmentfinance.org";

function gateway(fetch: (request: Request) => Promise<Response> | Response, options = {}) {
  return new Client({
    apiKey: "fixture-key",
    maxRetries: 0,
    baseUrl: `${base}/api/v1`,
    fetch: async (target, init) => fetch(new Request(target, init)),
    ...options,
  });
}

test("typed graph options reach v2 and the signed indicator request omits the API key", async () => {
  const bytes = await readFile(new URL("./data/stat-var-table.parquet", import.meta.url));
  const sdk = gateway(
    (request) => {
      const url = new URL(request.url);
      if (url.hostname === "storage.googleapis.com") {
        assert.equal(request.headers.get("authorization"), null);
        assert.equal(request.headers.get("x-api-key"), null);
        return new Response(bytes);
      }
      if (url.pathname.endsWith("/detail")) {
        assert.equal(url.searchParams.get("view"), "typed");
        assert.equal(url.searchParams.get("as_of"), "2026-01-01");
        return Response.json({
          detail: { ref: "country/KEN", label: "Kenya", kind: "country", types: ["Country"] },
        });
      }
      assert.equal(url.pathname, "/v2/graph/node");
      if (url.searchParams.get("format") === "parquet")
        return new Response(null, {
          status: 302,
          headers: { location: "https://storage.googleapis.com/fixture/indicators.parquet" },
        });
      assert.deepEqual(url.searchParams.getAll("kinds"), ["country", "group"]);
      assert.equal(url.searchParams.get("expand_members"), "true");
      return Response.json({
        items: [
          {
            name: "Kenya",
            resolution: {
              input: "Kenya",
              status: "resolved",
              entity: { ref: "country/KEN", label: "Kenya", kind: "country" },
            },
          },
        ],
      });
    },
    { graphApi: "v2" },
  );
  const matches = await sdk.lookup.resolve("Kenya", {
    kinds: ["country", "group"],
    expandMembers: true,
  });
  assert.equal(matches[0]?.entity?.dcid, "country/KEN");
  const node = await sdk.lookup.node("country/KEN", { asOf: "2026-01-01" });
  assert.deepEqual(node.types, ["Country"]);
  assert((await sdk.lookup.statVars()).items.length > 0);
});

for (const [original, normal] of [
  [" Kenya ", "Kenya"],
  ["\u0085Kenya\u2003", "Kenya"],
  ["\ufeffKenya\ufeff", "\ufeffKenya\ufeff"],
] as const) {
  test(`typed Graph checks the envelope and normalises its resolution (${JSON.stringify(original)})`, async () => {
    let echoed: string = original;
    let resolved: string = normal;
    const sdk = gateway(
      (request) => {
        assert.deepEqual(new URL(request.url).searchParams.getAll("name"), [original]);
        return Response.json({
          items: [{ name: echoed, resolution: { input: resolved, status: "not_found" } }],
        });
      },
      { graphApi: "v2" },
    );
    assert.equal((await sdk.lookup.resolve(original))[0]?.text, normal);
    echoed = "Another name";
    await assert.rejects(sdk.lookup.resolve(original), ContractError);
    echoed = original;
    resolved = "Another name";
    await assert.rejects(sdk.lookup.resolve(original), ContractError);
  });
}

test("a dropped indicator download is asked for again at a fresh signed URL", async () => {
  const bytes = await readFile(new URL("./data/stat-var-table.parquet", import.meta.url));
  let asked = 0;
  const downloads: string[] = [];
  const sdk = gateway(
    (request) => {
      const url = new URL(request.url);
      if (url.hostname !== "storage.googleapis.com") {
        asked += 1;
        const location = `https://storage.googleapis.com/fixture/${asked}`;
        return new Response(null, { status: 302, headers: { location } });
      }
      downloads.push(url.pathname);
      if (downloads.length === 1) throw new TypeError("the connection closed");
      return new Response(bytes);
    },
    { graphApi: "v2" },
  );
  assert((await sdk.lookup.statVars()).items.length > 0);
  assert.deepEqual(downloads, ["/fixture/1", "/fixture/2"]);
});
