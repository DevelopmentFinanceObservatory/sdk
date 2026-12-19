import { strict as assert } from "node:assert";
import { test } from "node:test";

import { Client } from "../src/client.ts";
import { DatasetRef } from "../src/core/ref.ts";
import { forgetEmittedWarnings } from "../src/core/warnings.ts";
import { DfoDeprecationWarning } from "../src/errors.ts";
import type { DfoWarning } from "../src/errors.ts";
import { contractJson } from "./support.ts";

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
      fetch: (target: Parameters<typeof fetch>[0]) => {
        const url = target instanceof Request ? target.url : target;
        const path = new URL(url).pathname;
        paths.push(path);
        if (path.startsWith("/v2/components/"))
          return Promise.resolve(
            Response.json({ status: 403, code: "forbidden" }, { status: 403 }),
          );
        return Promise.resolve(Response.json({ status: 404, code: "not_found" }, { status: 404 }));
      },
    } as const;
    const client = new Client(common);
    await assert.rejects(invoke(client, { writeToken }));
    await assert.rejects(invoke(client, { writeToken }));
    assert.equal(warnings.length, 1);
    assert(warnings[0] instanceof DfoDeprecationWarning);
    assert.equal(warnings[0].code, "name_deprecated");
    assert(warnings[0].message.includes(method));
    assert(warnings[0].message.includes(`${option}: "v2"`));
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
