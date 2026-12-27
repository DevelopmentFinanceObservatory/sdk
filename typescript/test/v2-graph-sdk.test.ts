import { strict as assert } from "node:assert";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

import { Client } from "../src/client.ts";
import { InvalidRequestError, ServerError } from "../src/errors.ts";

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

test("the signed indicator request omits the API key", async () => {
  const bytes = await readFile(new URL("./data/stat-var-table.parquet", import.meta.url));
  const sdk = gateway(
    (request) => {
      const url = new URL(request.url);
      if (url.hostname === "storage.googleapis.com") {
        assert.equal(request.headers.get("authorization"), null);
        assert.equal(request.headers.get("x-api-key"), null);
        return new Response(bytes);
      }
      assert.equal(url.pathname, "/v2/graph/node");
      assert.equal(url.searchParams.get("format"), "parquet");
      return new Response(null, {
        status: 302,
        headers: { location: "https://storage.googleapis.com/fixture/indicators.parquet" },
      });
    },
    { graphApi: "v2" },
  );
  assert((await sdk.lookup.statVars()).items.length > 0);
});

for (const [name, call] of [
  ["resolve", (sdk: Client) => sdk.lookup.resolve("Kenya", { kinds: ["country"] })],
  ["node", (sdk: Client) => sdk.lookup.node("country/KEN", { asOf: "2026-01-01" })],
] as const) {
  for (const options of [{ graphApi: "v2" }, { baseUrl: `${base}/v2` }]) {
    test(`lookup.${name} refuses ${JSON.stringify(options)} and names the setting that works`, async () => {
      const sent: string[] = [];
      const reply = (request: Request) => {
        sent.push(new URL(request.url).pathname);
        return new Response(null, { status: 500 });
      };
      await assert.rejects(call(gateway(reply, options)), (error: unknown) => {
        assert(error instanceof InvalidRequestError);
        assert.equal(error.code, "invalid_argument");
        assert.match(error.message, /graphApi: "v1"/);
        return true;
      });
      assert.deepEqual(sent, []);

      await assert.rejects(call(gateway(reply, { ...options, graphApi: "v1" })), ServerError);
      assert.equal(sent.length, 1);
      assert.match(sent[0]!, /^\/api\/v1\/graph\//);
    });
  }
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
