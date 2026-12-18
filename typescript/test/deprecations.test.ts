import { strict as assert } from "node:assert";
import { test } from "node:test";

import { Client } from "../src/client.ts";
import { forgetEmittedWarnings } from "../src/core/warnings.ts";
import { DfoDeprecationWarning } from "../src/errors.ts";
import type { DfoWarning } from "../src/errors.ts";

const share = "https://developmentfinance.org/s/lBm1RKBw";
const writeToken = "shw_iGYq8-qYahz4BaNQ1NC1Dg";

const methods = [
  ["lookup.resolve", "graphApi", (client: Client) => client.lookup.resolve(["Kenya"])],
  ["lookup.node", "graphApi", (client: Client) => client.lookup.node("country/KEN")],
  ["lookup.statVars", "graphApi", (client: Client) => client.lookup.statVars()],
  ["snapshot", "componentApi", (client: Client) => client.snapshot(share, { writeToken })],
  ["unshare", "componentApi", (client: Client) => client.unshare(share, { writeToken })],
  ["history", "componentApi", (client: Client) => client.history(share)],
  ["shownFrame", "componentApi", (client: Client) => client.fetch(share)],
] as const;

for (const [method, option, invoke] of methods) {
  test(`${method} sends its v1 request and reports the migration option once`, async () => {
    forgetEmittedWarnings();
    const warnings: DfoWarning[] = [];
    const paths: string[] = [];
    const client = new Client({
      apiKey: false,
      baseUrl: "https://developmentfinance.org/api/v1",
      onWarning: (warning) => warnings.push(warning),
      fetch: (target) => {
        paths.push(new URL(target instanceof Request ? target.url : target).pathname);
        return Promise.resolve(Response.json({ status: 404, code: "not_found" }, { status: 404 }));
      },
    });
    await assert.rejects(invoke(client));
    await assert.rejects(invoke(client));
    assert.equal(warnings.length, 1);
    assert(warnings[0] instanceof DfoDeprecationWarning);
    assert.equal(warnings[0].code, "name_deprecated");
    assert(warnings[0].message.includes(method));
    assert(warnings[0].message.includes(`${option}: "v2"`));
    assert.equal(paths.length, 2);
    assert(paths.every((path) => path.startsWith("/api/v1/")));
  });
}
