// A dataset fetched in another currency and price basis: the arguments refused before
// any request. `v2.test.ts` checks the edit a conversion posts.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { clientOver } from "../src/client.ts";
import { envFrom } from "../src/config/env.ts";
import { InvalidRequestError } from "../src/core/errors.ts";
import { DatasetRef } from "../src/core/ref.ts";
import type { DatasetId } from "../src/search/answer.ts";
import { Transport } from "../src/http/transport.ts";
import { answerFromV2Body } from "../src/search/answer-v2.ts";
import { mockFetch, recordedV2 } from "./support.ts";

type Body = Record<string, unknown>;

const DATASET: DatasetId = "spec_00000000000000000000000000000000";
const EUR_2022 = { currency: "EUR", priceBasis: "constant", baseYear: 2022 } as const;

describe("conversion arguments", async () => {
  const { fetch, seen } = mockFetch();
  const transport = new Transport({
    apiKey: false,
    env: envFrom({}),
    readCredentialsFile: () => null,
    fetch,
  });
  const client = clientOver(transport);
  const answer = answerFromV2Body(await recordedV2("search-1.json"), { transport }, null);

  /** The detail of the refusal `call` rejects with, having sent nothing. */
  async function refusal(call: () => Promise<unknown>): Promise<string> {
    let detail = "";
    await assert.rejects(Promise.resolve().then(call), (error: unknown) => {
      assert.ok(error instanceof InvalidRequestError, String(error));
      assert.equal(error.code, "invalid_argument");
      detail = error.detail;
      return true;
    });
    assert.equal(seen.length, 0);
    return detail;
  }

  const rows: [string, Body, RegExp][] = [
    ["priceBasis without currency", { priceBasis: "constant" }, /go with currency/],
    ["baseYear without currency", { baseYear: 2022 }, /go with currency/],
    ["a currency in lower case", { currency: "eur" }, /ISO 4217 code in capitals/],
    ["a currency of four letters", { currency: "EURO" }, /ISO 4217 code in capitals/],
    ["a currency that is a number", { currency: 978 }, /ISO 4217 code in capitals/],
    ["an unknown price basis", { currency: "EUR", priceBasis: "real" }, /"current" or "constant"/],
    [
      "constant prices without a base year",
      { currency: "EUR", priceBasis: "constant" },
      /baseYear/,
    ],
    [
      "current prices with a base year",
      { currency: "EUR", priceBasis: "current", baseYear: 2022 },
      /current prices are each year's own/,
    ],
    ["a base year with no price basis", { currency: "EUR", baseYear: 2022 }, /each year's own/],
    ["a base year that is not an integer", { ...EUR_2022, baseYear: 2022.5 }, /baseYear is a year/],
    ["a base year that is a boolean", { ...EUR_2022, baseYear: true }, /baseYear is a year/],
    ["a base year in a string", { ...EUR_2022, baseYear: "2022" }, /baseYear is a year/],
    [
      "facets binding the unit beside currency",
      { currency: "EUR", facets: { unit: "USDollar" } },
      /facets\.unit and currency both set the unit/,
    ],
    ["a malformed window, beside currency", { currency: "EUR", window: [2020] }, /\[2020, 2020\]/],
  ];
  for (const [name, options, pattern] of rows) {
    test(`refuse ${name}, from client.fetch and answer.fetch`, async () => {
      assert.match(await refusal(() => client.fetch(DATASET, options)), pattern);
      assert.match(await refusal(() => answer.fetch(options)), pattern);
    });
  }

  const ref = new DatasetRef([{ dataset: DATASET, version: `cv_${"0".repeat(32)}` }]);
  for (const [name, target, pattern] of [
    ["a ref", ref, /alone, not currency, priceBasis, baseYear/],
    ["a share", "https://site.example/s/lBm1RKBw", /takes no currency/],
  ] as const) {
    test(`refuse a conversion of ${name}`, async () => {
      assert.match(await refusal(() => client.fetch(target as never, EUR_2022)), pattern);
    });
  }
});
