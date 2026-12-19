import { strict as assert } from "node:assert";
import { test } from "node:test";

import { Client } from "../src/client.ts";
import { DatasetRef } from "../src/core/ref.ts";
import { forgetEmittedWarnings, NO_V2_FORM, warnV1 } from "../src/core/warnings.ts";
import { ContractError, DfoDeprecationWarning, InvalidRequestError } from "../src/errors.ts";
import type { DfoWarning } from "../src/errors.ts";
import { contractJson } from "./support.ts";
import { served } from "./served.ts";
import { v2Problem } from "./v2-bodies.ts";

const share = "https://developmentfinance.org/s/lBm1RKBw";
const writeToken = "shw_iGYq8-qYahz4BaNQ1NC1Dg";

const methods = [
  ["lookup.resolve", "graphApi", (client: Client) => client.lookup.resolve(["Kenya"])],
  ["lookup.node", "graphApi", (client: Client) => client.lookup.node("country/KEN")],
  ["lookup.statVars", "graphApi", (client: Client) => client.lookup.statVars()],
  [
    "cards.source",
    "componentApi",
    async (client: Client) => {
      const stored = await contractJson<{ ref: unknown }>("refs/ref-one-member.json");
      return client.cards.source(DatasetRef.fromJSON(stored.ref));
    },
  ],
  ["snapshot", "componentApi", (client: Client, token = {}) => client.snapshot(share, token)],
  ["unshare", "componentApi", (client: Client, token = {}) => client.unshare(share, token)],
  ["history", "componentApi", (client: Client) => client.history(share)],
  ["shownFrame", "componentApi", (client: Client) => client.fetch(share)],
] as const;

for (const [method, option, invoke] of methods) {
  test(`${method} warns once for v1 and stays quiet after opting into v2`, async () => {
    forgetEmittedWarnings();
    const warnings: DfoWarning[] = [];
    const paths: string[] = [];
    const common = {
      apiKey: false,
      baseUrl: "https://developmentfinance.org/api/v1",
      onWarning: (warning: DfoWarning) => warnings.push(warning),
      fetch: served((target: Parameters<typeof fetch>[0]) => {
        const url = target instanceof Request ? target.url : target;
        const path = new URL(url).pathname;
        paths.push(path);
        if (path.startsWith("/v2/components/"))
          return Promise.resolve(v2Problem("unauthenticated"));
        if (path.startsWith("/v2/")) return Promise.resolve(v2Problem("not_found"));
        return Promise.resolve(Response.json({ status: 404, code: "not_found" }, { status: 404 }));
      }),
    } as const;
    const client = new Client(common);
    await assert.rejects(invoke(client, { writeToken }));
    await assert.rejects(invoke(client, { writeToken }));
    assert.equal(warnings.length, 1);
    assert(warnings[0] instanceof DfoDeprecationWarning);
    assert.equal(warnings[0].code, "name_deprecated");
    assert(warnings[0].message.includes(method));
    assert(warnings[0].message.includes(NO_V2_FORM.has(method) ? "no v2 form" : `${option}: "v2"`));
    assert.equal(paths.length, 2);
    assert(paths.every((path) => path.startsWith("/api/v1/")));

    forgetEmittedWarnings();
    warnings.length = 0;
    paths.length = 0;
    await assert.rejects(invoke(new Client({ ...common, [option]: "v2" })));
    if (method === "lookup.resolve" || method === "lookup.node") {
      // The v2 graph routes serve no typed lookups, so the call refuses unsent.
      assert.deepEqual(paths, []);
      return;
    }
    const family = option === "componentApi" ? "components" : "graph";
    assert.equal(paths.length, 1);
    assert(paths[0]?.startsWith(`/v2/${family}`));
    assert.deepEqual(warnings, []);
  });
}

for (const [method, api, text] of [
  [
    "lookup.resolve",
    "graph",
    "lookup.resolve uses a deprecated v1 route. The SDK has no v2 form of this method yet.",
  ],
  [
    "lookup.node",
    "graph",
    "lookup.node uses a deprecated v1 route. The SDK has no v2 form of this method yet.",
  ],
  [
    "lookup.statVars",
    "graph",
    'lookup.statVars uses a deprecated v1 route. Use graphApi: "v2" when available.',
  ],
  [
    "snapshot",
    "component",
    'snapshot uses a deprecated v1 route. Use componentApi: "v2" when available.',
  ],
] as const) {
  test(`the v1 notice of ${method} gives the advice the method has`, () => {
    forgetEmittedWarnings();
    const warnings: DfoWarning[] = [];
    warnV1(method, api, (warning) => warnings.push(warning));
    assert(warnings[0]?.message.startsWith(text), warnings[0]?.message);
  });
}

for (const method of NO_V2_FORM) {
  test(`${method}, which has no v2 form, refuses a v2 client and says so`, async () => {
    const client = new Client({
      apiKey: false,
      baseUrl: "https://developmentfinance.org/api/v1",
      graphApi: "v2",
      fetch: served(() => Promise.resolve(new Response(null, { status: 500 }))),
    });
    const calls: Record<string, () => Promise<unknown>> = {
      "lookup.resolve": () => client.lookup.resolve(["Kenya"]),
      "lookup.node": () => client.lookup.node("country/KEN"),
    };
    assert.deepEqual([...NO_V2_FORM].sort(), Object.keys(calls).sort());
    await assert.rejects(calls[method]!(), (error: unknown) => {
      assert(error instanceof InvalidRequestError);
      return true;
    });
    forgetEmittedWarnings();
    const warnings: DfoWarning[] = [];
    warnV1(method, "graph", (warning) => warnings.push(warning));
    assert(warnings[0]?.message.includes("no v2 form"));
  });
}

for (const [path, call] of [
  ["/api/graph/resolve", (client: Client) => client.lookup.resolve(["Kenya"])],
  ["/api/graph/node/{ref+}", (client: Client) => client.lookup.node("country/KEN")],
] as const) {
  test(`a retired ${path} gives its detail and next`, async () => {
    const { routes } = await contractJson<{
      routes: { path: string; detail: string; next: unknown[] }[];
    }>("route-tombstones.json");
    const row = routes.find((candidate) => candidate.path === path)!;
    const client = new Client({
      apiKey: false,
      baseUrl: "https://developmentfinance.org/api/v1",
      fetch: served(() =>
        Promise.resolve(
          new Response(
            JSON.stringify({
              status: 410,
              code: "route_removed",
              detail: row.detail,
              next: row.next,
            }),
            { status: 410, headers: { "content-type": "application/problem+json" } },
          ),
        ),
      ),
    });
    await assert.rejects(call(client), (error: unknown) => {
      assert(error instanceof ContractError);
      assert(error.message.includes(row.detail), error.message);
      assert.deepEqual(error.problem?.next, row.next);
      return true;
    });
  });
}
