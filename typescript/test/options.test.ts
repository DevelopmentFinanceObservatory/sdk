import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { Client, clientOver } from "../src/client.ts";
import type { ClientOptions } from "../src/client.ts";
import { declareOptions } from "../src/core/options.ts";
import type { FetchOptions } from "../src/datasets/fetch.ts";
import { Transport } from "../src/http/transport.ts";
import { answerFromV2Body } from "../src/search/answer-v2.ts";
import { mockFetch, recordedV2 } from "./support.ts";

// Each options type's key literal is held to the type by the compiler: a key the type has and
// the literal lacks, or one the literal names and the type lacks, fails the typecheck.
export const typeChecks = (): unknown[] => [
  // @ts-expect-error -- the literal lacks `kinds`, `codeSystem` and `expandMembers`.
  declareOptions<{ kinds?: string; codeSystem?: string; expandMembers?: boolean }>("x", {}),
  declareOptions<Pick<ClientOptions, "timeout">>("x", {
    timeout: true,
    // @ts-expect-error -- `retries` is not a key of the type.
    retries: true,
  }),
  declareOptions<Pick<FetchOptions, "window">>("x", { window: true }),
];

const transport = new Transport({
  baseUrl: "https://api.example.org/v2",
  apiKey: false,
  fetch: mockFetch().fetch,
});
const answerOf = async (name: string) =>
  answerFromV2Body(await recordedV2(name), { transport }, null);

const spec = "spec_00000000000000000000000000000000";

describe("an options key a call does not take", async () => {
  const client = clientOver(transport);
  const definite = await answerOf("search-1.json");
  const choosing = await answerOf("search-2.json");
  // Each row calls with one key the call does not take, and the key the refusal suggests.
  const rows: [string, () => unknown, string][] = [
    ["client.fetch", () => client.fetch(spec, { windw: [2020, 2021] } as FetchOptions), "window"],
    [
      "client.fetch, in the Python spelling",
      () => client.fetch(spec, { party_totals: true } as FetchOptions),
      "partyTotals",
    ],
    ["answer.fetch", () => definite.fetch({ partal: true } as never), "partial"],
    ["answer.choose", () => choosing.choose(0, { prat: 0 } as never), "part"],
    ["client.search", () => client.search("aid", { timout: 5 } as never), "timeout"],
    ["new Client", () => new Client({ base_url: "https://a.example" } as never), "baseUrl"],
    ["client.withOptions", () => client.withOptions({ max_retries: 1 } as never), "maxRetries"],
    ["client.request", () => client.request("GET", "/x", { param: {} } as never), "params"],
    [
      "client.lookup.errorCode",
      () => client.lookup.errorCode("not_found", { singal: 1 } as never),
      "signal",
    ],
    [
      "client.lookup.resolve",
      () => client.lookup.resolve(["Kenya"], { tiemout: 5 } as never),
      "timeout",
    ],
    [
      "client.lookup.node",
      () => client.lookup.node("country/KEN", { singal: 1 } as never),
      "signal",
    ],
    [
      "client.lookup.members",
      () => client.lookup.members("country/KEN", { as_of: "2020-01-01" } as never),
      "asOf",
    ],
    ["client.lookup.statVars", () => client.lookup.statVars({ orgin: "dfo" } as never), "origin"],
  ];
  for (const [call, run, suggested] of rows) {
    test(`is refused by ${call}, naming ${suggested}, with no request`, async () => {
      // `new Client` throws; the other calls reject.
      await assert.rejects(Promise.resolve().then(run), {
        name: "InvalidRequestError",
        code: "invalid_argument",
        message: new RegExp(`did you mean "${suggested}"\\?`),
      });
    });
  }

  test("that resembles no key is refused with the keys the call takes", async () => {
    await assert.rejects(client.fetch(spec, { year: 2022 } as FetchOptions), {
      code: "invalid_argument",
      message: /its options are .*\bwindow\b.*\blatest\b/,
    });
  });

  test("is not read from options that are not an object", async () => {
    await assert.rejects(client.fetch(spec, 5 as FetchOptions), { code: "invalid_argument" });
  });
});
