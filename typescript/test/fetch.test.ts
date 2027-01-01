// What a fetch refuses before any request, the warnings a version's facts raise, and the files
// its download cannot read. `v2.test.ts` checks the requests themselves.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { describe, test } from "node:test";

import { parquetWriteBuffer } from "hyparquet-writer";

import { envFrom } from "../src/config/env.ts";
import { DatasetRef } from "../src/core/ref.ts";
import type { Spec } from "../src/core/ref.ts";
import { specRoles } from "../src/core/roles.ts";
import type { DfoWarning } from "../src/core/warnings.ts";
import type { FetchOptions } from "../src/datasets/fetch.ts";
import { fetchDataset } from "../src/datasets/resolve.ts";
import { Transport } from "../src/http/transport.ts";
import { FLOWS, parquetOf } from "./datasets.ts";
import { json, mockFetch } from "./support.ts";
import { versionFacts } from "./v2-bodies.ts";

const DATASET = `spec_${"0".repeat(32)}`;
const VERSION = `cv_${"0".repeat(32)}`;
const REF = new DatasetRef([{ dataset: DATASET, version: VERSION }]);
const SIGNED = "https://storage.googleapis.com/bucket/object?X-Goog-Signature=redacted";

const transportOf = (fetch: typeof globalThis.fetch, warnings: DfoWarning[] = []): Transport =>
  new Transport({
    baseUrl: "https://api.example.org",
    apiKey: false,
    env: envFrom({}),
    readCredentialsFile: () => null,
    onWarning: (warning) => warnings.push(warning),
    fetch,
  });

/** A fetch of `DATASET`'s latest version, whose file is `data` and whose facts hold `members`. */
function fetchServing(
  data: Uint8Array,
  members: Record<string, unknown> = {},
  options: FetchOptions = {},
) {
  const href = `/v2/datasets/${DATASET}/versions/${VERSION}/data?format=parquet`;
  const sha256 = createHash("sha256").update(data).digest("hex");
  const parquet = { href, bytes: data.byteLength, sha256, state: "stored" };
  const { fetch } = mockFetch(
    json(versionFacts(DATASET, VERSION, { sentence: "Aid.", files: { parquet }, ...members }), 201),
    () => new Response(null, { status: 302, headers: { location: SIGNED } }),
    () => new Response(data.slice()),
  );
  const warnings: DfoWarning[] = [];
  return { fetched: fetchDataset(transportOf(fetch, warnings), DATASET, options), warnings };
}

/** Coverage of `rows` rows. */
const covering = (rows: number) => ({
  coverage: { places: 1, from: 2020, to: 2020, series: 1, rows },
});

describe("a fetch refuses before any request", () => {
  const { fetch, seen } = mockFetch();
  const transport = transportOf(fetch);

  async function refused(target: unknown, options: unknown, message: RegExp): Promise<void> {
    await assert.rejects(fetchDataset(transport, target as Spec, options as FetchOptions), {
      name: "InvalidRequestError",
      code: "invalid_argument",
      message,
    });
    assert.equal(seen.length, 0);
  }

  // Each row gives a target that names no dataset and what the refusal says it got.
  for (const [name, target, message] of [
    ["words", "aid to Kenya", /not the string "aid to Kenya".*answer\.fetch\(\)/],
    ["a spec without its definition", { spec_id: DATASET }, /not an object.*answer\.fetch\(\)/],
    ["a spec whose definition is text", { spec_id: DATASET, definition: "x" }, /not an object/],
    ["a spec of another id", { spec_id: "spec_1", definition: {} }, /not "spec_1"/],
    ["null", null, /not null/],
    ["undefined", undefined, /not undefined/],
  ] as const) {
    test(name, () => refused(target, {}, message));
  }

  for (const [name, target, options, message] of [
    ["a dataset given latest", DATASET, { latest: true }, /takes no latest/],
    ["a dataset given a slot", DATASET, { slot: 1 }, /takes no slot/],
    ["a dataset given another layout", DATASET, { layout: "wide" }, /takes no layout/],
    ["a ref given a window", REF, { window: "latest" }, /alone, not window/],
    ["a ref given entities", REF, { entities: { origin: ["country/FRA"] } }, /not entities/],
    ["a ref given partyTotals", REF, { partyTotals: true }, /not partyTotals/],
    ["a ref given a slot", REF, { slot: 1 }, /asOf and slot pick what a share showed/],
    [
      "a ref given latest that is text",
      REF,
      { latest: "yes" },
      /latest is true, false or "stored"/,
    ],
  ] as const) {
    test(name, () => refused(target, options, message));
  }

  for (const window of [2022, "2022", [2022], ["2022"]]) {
    test(`a one-year window ${JSON.stringify(window)}, naming the range of that year`, () =>
      refused(DATASET, { window }, /; for one year use \[2022, 2022\]\. \[invalid_argument\]$/));
  }

  for (const [name, options] of [
    ["a window of a fractional year", { window: [2020.5, 2021] }],
    ["a window of three years", { window: [2019, 2020, 2021] }],
    ["a window that ends before it starts", { window: [2021, 2019] }],
    ["a window that ends past the largest safe integer", { window: [2020, 2 ** 53] }],
    ["a window that starts before 1000", { window: [999, 2020] }],
    ["a window that ends after 2200", { window: [2020, 2201] }],
    ["entities as a list", { entities: [["origin", ["country/FRA"]]] }],
    ["a role bound to a string", { entities: { origin: "country/FRA" } }],
    ["a role with an empty name", { entities: { "": ["country/FRA"] } }],
    ["a role bound to an empty list", { entities: { origin: [] } }],
    ["a role bound to a list holding a number", { entities: { origin: [5] } }],
    ["a role bound to a list holding only white space", { entities: { origin: [" "] } }],
    ["a facet axis with an empty name", { facets: { "": "USDollar" } }],
    ["a facet bound to a number", { facets: { unit: 5 } }],
    ["a facet bound to an object", { facets: { unit: { ref: "USDollar" } } }],
    ["a partyTotals that is not a boolean", { partyTotals: "yes" }],
  ] as const) {
    test(name, () => refused(DATASET, options, /./));
  }
});

describe("the warnings of a version's facts", () => {
  const warned = (warning: Record<string, unknown>, options?: FetchOptions) =>
    fetchServing(FLOWS, { ...covering(3), warnings: [{ severity: "warn", ...warning }] }, options);

  test("reach the handler, or raise the first under strict", async () => {
    const warning = { code: "coverage_below_scope", detail: "The coverage falls short." };
    const { fetched, warnings } = warned(warning);
    await fetched;
    assert.deepEqual(
      warnings.map(({ name, code }) => [name, code]),
      [["DataWarning", "coverage_below_scope"]],
    );
    await assert.rejects(warned(warning, { strict: true }).fetched, {
      name: "DataWarning",
      code: "coverage_below_scope",
      severity: "warn",
    });
  });

  test("lose their controls, which would reach a terminal as escapes", async () => {
    const detail = "\u001b[2Jclear\u202eflip";
    await assert.rejects(warned({ code: "odd", detail }, { strict: true }).fetched, {
      name: "DataWarning",
      message: "[2Jclearflip [odd]",
    });
  });
});

describe("a downloaded file", () => {
  const year = { time_period: ["2020"] };
  const scrambled = FLOWS.slice();
  for (let index = 8; index < 300; index += 7) scrambled[index]! ^= 0x5a;
  const files: [string, Uint8Array][] = [
    ["bytes that are not Parquet", new TextEncoder().encode("not parquet PAR1")],
    ["no bytes", new Uint8Array()],
    ["a truncated file", FLOWS.slice(0, 300)],
    ["pages that do not decode", scrambled],
  ];
  for (const [name, data] of files) {
    test(`with ${name} raises ContractError unexpected_response`, async () => {
      await assert.rejects(fetchServing(data, covering(1)).fetched, {
        name: "ContractError",
        code: "unexpected_response",
      });
    });
  }

  const nulls = new Uint8Array(
    parquetWriteBuffer({
      columnData: [
        { name: "time_period", data: ["2020"] },
        { name: "value", data: [null] },
      ],
      schema: [
        { name: "root", num_children: 2 },
        { name: "time_period", type: "BYTE_ARRAY", converted_type: "UTF8" },
        {
          name: "value",
          type: "INT32",
          repetition_type: "OPTIONAL",
          logical_type: { type: "NULL" },
        },
      ],
    }),
  );
  // A value column of any numeric or null type passes.
  for (const [name, data] of [
    ["an integer", parquetOf({ ...year, value: [1] })],
    ["null-typed", nulls],
  ] as const) {
    test(`with rows whose value is ${name} reads`, async () => {
      assert.equal((await fetchServing(data, covering(1)).fetched).rowCount, 1);
    });
  }

  test("with no rows reads as an empty dataset under the version's sentence", async () => {
    // The file dev answered for a window before the data starts, each column a string.
    const empty = await readFile(new URL("data/empty-build.parquet", import.meta.url));
    const warning = { code: "empty_result", severity: "warn", detail: "No observations." };
    const { fetched, warnings } = fetchServing(new Uint8Array(empty), {
      ...covering(0),
      sentence: "No data for this window.",
      warnings: [warning],
    });
    const dataset = await fetched;
    assert.equal(dataset.rowCount, 0);
    assert.equal(dataset.sentence, "No data for this window.");
    assert.deepEqual(await dataset.toRows(), []);
    assert.deepEqual(
      warnings.map(({ code }) => code),
      ["empty_result"],
    );
  });
});

test("specRoles refuses a spec with no definition", () => {
  assert.deepEqual(specRoles({ spec_id: DATASET, definition: {} }), {});
  assert.throws(() => specRoles(DATASET as unknown as Spec), {
    name: "InvalidRequestError",
    code: "invalid_argument",
  });
});
