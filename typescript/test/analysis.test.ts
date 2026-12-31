/** The recipes of `analysis`: the body each sends, which `tests/rules/derive.json` fixes for both
 *  clients, the refusals before any request, and `client.fetch(recipe)`. */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

import { parquetWriteBuffer } from "hyparquet-writer";

import { clientOver } from "../src/client.ts";
import { envFrom } from "../src/config/env.ts";
import { DfoError, InvalidRequestError } from "../src/core/errors.ts";
import { Match, Node, NodeMember } from "../src/core/lookup-results.ts";
import { DatasetRef, memberVersion } from "../src/core/ref.ts";
import { DataWarning } from "../src/core/warnings.ts";
import type { DfoWarning } from "../src/core/warnings.ts";
import type { FetchOptions } from "../src/datasets/fetch.ts";
import { Share } from "../src/datasets/publication.ts";
import type { Recipe, RecipeInput } from "../src/datasets/recipe.ts";
import { Transport } from "../src/http/transport.ts";
import { analysis, Dataset, latestYear } from "../src/index.ts";
import { oldDataset } from "./datasets.ts";
import { strictContract } from "./served.ts";
import { json, mockFetch } from "./support.ts";
import type { Seen } from "./support.ts";
import { v2Problem } from "./v2-bodies.ts";

const A = `spec_${"a".repeat(32)}` as const;
const B = `spec_${"b".repeat(32)}` as const;
const C = `spec_${"c".repeat(32)}` as const;
const CV = `cv_${"1".repeat(32)}`;
const fixed = new DatasetRef([{ dataset: A, version: CV }]);

const aid = analysis.aggregate(A, { by: ["recipient", "period"] });
const byProvider = analysis.aggregate(A, { by: ["provider", "period"] });

/** The recipe of each case in the shared file, by its name. */
const RECIPES: Readonly<Record<string, Recipe>> = {
  "filter keep": analysis.filter(A, { keep: { recipient: ["country/KEN"] } }),
  "filter keep of two ids": analysis.filter(A, {
    keep: { recipient: ["country/KEN", "country/GHA"] },
  }),
  "filter where": analysis.filter(A, { where: ["period", ">=", 2015] }),
  "filter where of two comparisons": analysis.filter(A, {
    where: [
      ["period", ">=", 2015],
      ["value", "!=", 0.5],
    ],
  }),
  "filter where a text value": analysis.filter(A, { where: ["crsPurpose", "=", "11220"] }),
  "filter where latest_year(-4)": analysis.filter(A, { where: ["period", ">=", latestYear(-4)] }),
  "filter level": analysis.filter(A, { level: { place: "Country" } }),
  "filter keep, where and level": analysis.filter(A, {
    keep: { recipient: "country/KEN" },
    where: ["period", ">=", 2015],
    level: { recipient: "Country" },
  }),
  "aggregate defaults": analysis.aggregate(A, { by: "provider" }),
  "aggregate by a list": byProvider,
  "aggregate by a level": analysis.aggregate(A, {
    by: ["period", { role: "crsPurpose", level: 0 }],
  }),
  "aggregate over all years, by nothing": analysis.aggregate(A, {
    by: [],
    operation: "mean",
    period: "all",
  }),
  "aggregate allowing sparse groups": analysis.aggregate(A, {
    by: ["provider", "period"],
    allowSparse: true,
  }),
  "growth defaults": analysis.growth(A),
  "growth over a span": analysis.growth(A, { period: [2018, 2023] }),
  "growth from a year": analysis.growth(A, { period: [2018, null] }),
  "growth to latest_year(-1)": analysis.growth(A, { period: [null, latestYear(-1)] }),
  "growth as a difference": analysis.growth(A, { operation: "difference" }),
  "rank defaults": analysis.rank(A),
  "rank at a year": analysis.rank(A, { period: 2022 }),
  "rank at latest_year(0)": analysis.rank(A, { period: latestYear() }),
  "rank at latest_year(-4)": analysis.rank(A, { period: latestYear(-4) }),
  "rank the mean of a span": analysis.rank(A, { period: [2018, 2023], operation: "mean" }),
  "rank the last five years": analysis.rank(A, { period: [latestYear(-4), latestYear()] }),
  "rank all years": analysis.rank(A, { period: "all" }),
  "rank ascending, limit 3": analysis.rank(A, { order: "asc", limit: 3 }),
  "rank without a limit": analysis.rank(A, { limit: "all" }),
  "rank by one partition": analysis.rank(A, { partitionBy: "recipient" }),
  "rank by two partitions": analysis.rank(A, { partitionBy: ["recipient", "crsPurpose"] }),
  "quotient_of defaults": analysis.quotientOf(A, B),
  "quotient_of by a map": analysis.quotientOf(A, B, { by: { recipient: "place" } }),
  "share_of its own total": analysis.shareOf(A, { by: "provider" }),
  "share_of a total": analysis.shareOf(A, { total: B }),
  "share_of a total, by a list, keyed": analysis.shareOf(A, {
    total: B,
    by: ["provider", "recipient"],
    match: "keyed",
  }),
  "share_of a total, by a map": analysis.shareOf(A, { total: B, by: { provider: "recipient" } }),
  "sum_of defaults": analysis.sumOf(A, B),
  "sum_of by a list": analysis.sumOf(A, B, { by: ["recipient"] }),
  "compare defaults": analysis.compare(A, B),
  "compare by a name": analysis.compare(A, B, { by: "recipient" }),
  "join by a name": analysis.join(A, B, { by: "recipient" }),
  "join by a map": analysis.join(A, B, { by: { recipient: "place" } }),
  "origin and destination in keep and where": analysis.filter(A, {
    keep: { origin: ["country/DEU"] },
    where: ["destination", "!=", "country/KEN"],
  }),
  "origin and destination in level": analysis.filter(A, { level: { destination: "Country" } }),
  "origin and destination in aggregate": analysis.aggregate(A, { by: ["origin", "destination"] }),
  "origin in partition_by": analysis.rank(A, { partitionBy: "origin" }),
  "origin and destination in a pairing map": analysis.join(A, B, {
    by: { origin: "destination" },
  }),
  "a fixed input": analysis.rank(fixed),
  "a live and a fixed input of one dataset": analysis.compare(A, fixed),
  "the same input twice": analysis.quotientOf(A, { spec_id: A, definition: {} }),
  "a recipe as other": aid.quotientOf(analysis.aggregate(B, { by: ["place", "period"] }), {
    by: { recipient: "place" },
  }),
  "one recipe read twice": byProvider
    .rank({ limit: 5 })
    // An equal recipe, built apart, is the same step.
    .shareOf({ total: analysis.aggregate(A, { by: ["origin", "period"] }), by: "provider" }),
  "a recipe as a share of its own total": byProvider.shareOf({ by: "provider" }),
  "three inputs": analysis.sumOf(A, B).quotientOf(C),
  "a chain of five steps": analysis
    .filter(A, {
      keep: { recipient: ["country/KEN", "country/GHA"] },
      where: ["period", ">=", 2018],
    })
    .aggregate({ by: ["provider", "period"] })
    .growth({ period: [2018, 2023] })
    .rank({ limit: 5 }),
};

const { format_version, cases } = JSON.parse(
  readFileSync(new URL("../../tests/rules/derive.json", import.meta.url), "utf8"),
) as { format_version: number; cases: { name: string; derive: unknown }[] };

describe("derive() gives the body the shared file fixes", () => {
  test("the file and the table name the same cases", () => {
    assert.equal(format_version, 1);
    assert.deepEqual(cases.map(({ name }) => name).sort(), Object.keys(RECIPES).sort());
  });
  const contract = strictContract();
  const request = contract.validator({ $ref: "#/components/schemas/DatasetCreateRequest" });
  for (const { name, derive } of cases) {
    test(name, () => {
      assert.deepEqual(RECIPES[name]?.derive(), derive);
      assert.ok(request({ derive }), JSON.stringify(request.errors));
    });
  }
});

test("a reading many steps share is walked once", () => {
  let recipe = analysis.growth(A);
  for (let step = 0; step < 60; step += 1) recipe = recipe.sumOf(recipe);
  assert.equal(recipe.derive().steps.length, 61);
});

test("recipes of one calculation are equal, whatever the calls name it by", () => {
  const recipe = analysis.rank(A, { partitionBy: "recipient" });
  assert.ok(recipe.equals(analysis.rank(A, { partitionBy: ["destination"], limit: 10 })));
  assert.ok(!recipe.equals(analysis.rank(B, { partitionBy: "recipient" })));
  assert.ok(!recipe.equals(recipe.derive()));
});

test("a change to an option after the call leaves the recipe as it was", () => {
  const by = ["provider"];
  const recipe = analysis.aggregate(A, { by });
  by.push("recipient");
  assert.deepEqual(recipe.derive(), RECIPES["aggregate defaults"]!.derive());
  assert.equal(String(recipe), `aggregate(${A}, { by: ["provider"] })`);
});

test("a recipe prints the calls that make it", () => {
  for (const [recipe, text] of [
    [analysis.growth(A), `growth(${A})`],
    [
      analysis.growth(A, { period: [2018, latestYear()] }).rank({ limit: 5, order: "desc" }),
      `growth(${A}, { period: [2018, latestYear()] }).rank({ limit: 5 })`,
    ],
    [
      analysis.quotientOf(fixed, aid, { by: { recipient: "place" } }),
      `quotientOf(${A} at ${CV}, aggregate(${A}, { by: ["recipient", "period"] }), ` +
        '{ by: { recipient: "place" } })',
    ],
    [
      analysis.shareOf(A, { total: B, by: "provider" }),
      `shareOf(${A}, { total: ${B}, by: "provider" })`,
    ],
    [analysis.shareOf(A, { by: "provider" }), `shareOf(${A}, { by: "provider" })`],
  ] as const) {
    assert.equal(String(recipe), text);
  }
});

const WIRE_NODE = { id: "country/KEN", kind: "place", label: "Kenya", origin: "base" } as const;
const found = new Match({ name: "Kenya", status: "found", node: WIRE_NODE });
const ambiguous = new Match({
  name: "Congo",
  status: "ambiguous",
  choices: [
    { ...WIRE_NODE, id: "country/COD" },
    { ...WIRE_NODE, id: "country/COG" },
  ],
});
const notHeld = new Match({ name: "Atlantis", status: "not_held", node: WIRE_NODE });
const MEMBER = { id: "country/KEN", label: "Kenya", code: null, parent: null };

test("keep takes what a lookup returned as its id", () => {
  for (const given of [found, new Node(WIRE_NODE), new NodeMember(MEMBER)]) {
    assert.deepEqual(
      analysis.filter(A, { keep: { recipient: given } }).derive(),
      RECIPES["filter keep"]!.derive(),
    );
  }
});

const SIGNED = "https://storage.googleapis.com/bucket/object?X-Goog-Signature=redacted";
const FILE = new Uint8Array(
  parquetWriteBuffer({
    columnData: [
      { name: "time_period", data: ["2022"] },
      { name: "value", data: [1.5] },
    ],
  }),
);

/** The facts of `CV` of the stored calculation `C`, with a warning at `severity` that a step left
 *  members out. */
const facts = (severity = "info") => ({
  id: CV,
  dataset: { id: C, href: `/v2/datasets/${C}` },
  built_at: "2026-12-12T11:30:00Z",
  release: "a".repeat(64),
  sentence: "The largest providers.",
  rows_sha256: "0".repeat(64),
  coverage: { places: 1, from: 2022, to: 2022, series: 1, rows: 1 },
  series: [],
  series_total: 1,
  citation: [],
  warnings: [
    {
      code: "members_left_out",
      severity,
      detail: "The rank left out 2 members with no value in its period.",
      params: PARAMS,
    },
  ],
  files: {
    parquet: {
      href: `/v2/datasets/${C}/versions/${CV}/data?format=parquet`,
      bytes: FILE.byteLength,
      sha256: createHash("sha256").update(FILE).digest("hex"),
      state: "stored",
    },
  },
  cite_as: `https://developmentfinance.org/v/${CV}`,
  retention: "kept",
});
const PARAMS = {
  kind: "no_figure_in_period",
  step: "step1",
  count: 2,
  members: [
    { id: "country/KEN", label: "Kenya" },
    { id: "country/GHA", label: "Ghana" },
  ],
};

const stored = {
  id: C,
  kind: "derived",
  latest_version: null,
  links: { versions: `/v2/datasets/${C}/versions` },
};
const redirect = () => new Response(null, { status: 302, headers: { location: SIGNED } });
const file = () => new Response(FILE.slice(), { status: 200 });

function clientOf(...handlers: Parameters<typeof mockFetch>) {
  const { fetch, seen } = mockFetch(...handlers);
  const warnings: DfoWarning[] = [];
  const client = clientOver(
    new Transport({
      baseUrl: "https://api.example.org/v2",
      apiKey: false,
      env: envFrom({}),
      onWarning: (warning) => warnings.push(warning),
      maxRetries: 0,
      fetch,
    }),
  );
  return { client, seen, warnings };
}

const calls = (seen: readonly Seen[]): string[] =>
  seen.map(({ method, url }) => `${method} ${new URL(url).pathname}`);

const version = new DatasetRef([{ dataset: A, version: CV }]).members[0]!;
const twoMembers = new DatasetRef([version, { dataset: B, version: CV }]);
const v1 = await oldDataset("partial-answer");
const share = new Share({
  id: "k3Qx8vTa",
  url: "https://developmentfinance.org/s/k3Qx8vTa",
  embedUrl: "https://developmentfinance.org/embed/k3Qx8vTa",
  dataUrls: [],
  revision: 1,
  latest: true,
});

describe("refusals before any request", () => {
  const { client, seen } = clientOf();
  const step = RECIPES["rank defaults"]!;
  const as = (value: unknown) => value as never;
  // Each call, and what the message names.
  const rows: [string, () => unknown, RegExp][] = [
    ["filter with no entry", () => analysis.filter(A, {}), /keep, where or level/],
    ["filter with empty entries", () => step.filter({ keep: {}, where: [] }), /keep, where/],
    ["a condition of two items", () => step.filter({ where: as([["period", 2015]]) }), /where/],
    ["a condition on no value", () => step.filter({ where: ["value", ">", NaN] }), /where/],
    ["keep of no id", () => step.filter({ keep: { recipient: [] } }), /keep\.recipient/],
    ["shareOf with neither total nor by", () => analysis.shareOf(A, {}), /total/],
    [
      "shareOf keyed to no total",
      () => analysis.shareOf(A, { by: "provider", match: "keyed" }),
      /keyed/,
    ],
    ["a period of one year in a list", () => step.growth({ period: as([2020]) }), /period/],
    ["a year as text", () => step.rank({ period: as("2020") }), /period/],
    ["a pairing by two names", () => step.join(B, { by: { origin: "x", provider: "y" } }), /two/],
    ["no columns", () => step.aggregate(as({})), /by is a column/],
    ["an option in the Python spelling", () => step.rank(as({ partition_by: "x" })), /partitionBy/],
    ["a ref of two members", () => analysis.rank(twoMembers), /names 2/],
    ["a ref of none", () => analysis.rank(new DatasetRef([])), /names none/],
    ["a share", () => analysis.rank(share as unknown as RecipeInput), /a share/],
    ["a share's URL as the other", () => step.sumOf(as(share.url)), /a share/],
    ["a name", () => analysis.rank(as("ODA to Kenya")), /ODA to Kenya/],
    [
      "an ambiguous Match in keep",
      () => step.filter({ keep: { recipient: [ambiguous] } }),
      /keep\.recipient.*"Congo".*country\/COD, country\/COG/,
    ],
    ["a name not held in keep", () => step.filter({ keep: { recipient: notHeld } }), /"Atlantis"/],
    ...[ambiguous, notHeld].map((match): [string, () => unknown, RegExp] => [
      `entities of a ${match.status} Match`,
      () => client.fetch(A, { entities: { recipient: [match] } }),
      new RegExp(`entities\\.recipient.*"${match.name}"`),
    ]),
    ...(
      [
        { window: [2015, 2020] },
        { entities: { recipient: ["country/KEN"] } },
        { facets: { unit: "USDollar" } },
        { currency: "EUR" },
        { partyTotals: false },
        { latest: true },
        { asOf: "2026-01-01" },
        { slot: 1 },
      ] satisfies FetchOptions[]
    ).map((options): [string, () => unknown, RegExp] => {
      const [name] = Object.keys(options) as [string];
      return [
        `fetch(recipe) with ${name}`,
        () => client.fetch(step, options as never),
        new RegExp(`recipe takes.*${name}`),
      ];
    }),
  ];
  for (const [name, call, message] of rows) {
    test(name, async () => {
      await assert.rejects(
        async () => {
          await call();
        },
        (error) => {
          assert.ok(error instanceof InvalidRequestError, String(error));
          assert.equal(error.code, "invalid_argument");
          assert.match(error.message, message);
          return true;
        },
      );
      assert.deepEqual(seen, []);
    });
  }
});

describe("client.fetch(recipe)", () => {
  const recipe = analysis.growth(A).rank({ period: 2023, limit: 5 });

  for (const status of [200, 201]) {
    test(`stores the calculation (${status}) and fetches the id that comes back`, async () => {
      const { client, seen, warnings } = clientOf(
        json(stored, status),
        json(facts("warn")),
        redirect,
        file,
        json(facts()),
        redirect,
        file,
      );
      const data = await client.fetch(recipe);
      assert.deepEqual(calls(seen).slice(0, 2), [
        "POST /v2/datasets",
        `POST /v2/datasets/${C}/versions`,
      ]);
      assert.deepEqual(JSON.parse(seen[0]!.body!), { derive: recipe.derive() });
      assert.deepEqual(await data.toRows(), [{ time_period: "2022", value: 1.5 }]);
      assert.deepEqual(
        warnings.map((warning) => [warning.name, warning.code]),
        [["DataWarning", "members_left_out"]],
      );
      assert.deepEqual(data.warnings[0]?.params, PARAMS);
      // A saved file keeps the warning without its params, in the format every client reads.
      const [kept] = (await Dataset.fromBytes(await data.toBytes())).warnings;
      assert.deepEqual([kept?.code, kept?.params], ["members_left_out", undefined]);

      const start = seen.length;
      await client.fetch(data.ref);
      assert.equal(calls(seen)[start], `GET /v2/datasets/${C}/versions/${CV}`);
      assert.deepEqual(analysis.rank(data).derive().inputs, {
        in0: { dataset: C, version: CV },
      });
    });
  }

  test("a version an earlier client saved is read at the one kept for it", async () => {
    const [dataset, version] = memberVersion(v1.ref.members[0]!);
    const kept = { dataset: B, version: `cv_${"7".repeat(32)}` };
    const location = `/v2/datasets/${kept.dataset}/versions/${kept.version}`;
    const { client, seen } = clientOf(
      () => new Response(null, { status: 308, headers: { location } }),
      json({ ...facts(), id: kept.version, dataset: { id: B, href: `/v2/datasets/${B}` } }),
      json(stored, 201),
      json(facts()),
      redirect,
      file,
    );
    await client.fetch(analysis.rank(v1).shareOf({ total: v1.ref }));
    assert.deepEqual(calls(seen).slice(0, 3), [
      `GET /v2/datasets/${dataset}/versions/${version}`,
      `GET ${location}`,
      "POST /v2/datasets",
    ]);
    const { derive } = JSON.parse(seen[2]!.body!) as { derive: { inputs: unknown } };
    assert.deepEqual(derive.inputs, { in0: kept });
  });

  test("strict raises what a step left out", async () => {
    const { client } = clientOf(json(stored, 201), json(facts("warn")));
    await assert.rejects(client.fetch(recipe, { strict: true }), DataWarning);
  });

  test("entities takes a found Match as its id", async () => {
    const { client, seen } = clientOf(json(stored, 201), json(facts()), redirect, file);
    await client.fetch(A, { entities: { place: [found] } });
    const { set } = JSON.parse(seen[0]!.body!) as { set: { roles: unknown } };
    assert.deepEqual(set.roles, { place: ["country/KEN"] });
  });

  test("an error no step is named in keeps its cause", async () => {
    const reset = new TypeError("connection reset");
    const { client } = clientOf(() => {
      throw reset;
    });
    await assert.rejects(client.fetch(recipe), (error) => {
      assert.ok(error instanceof DfoError, String(error));
      assert.equal(error.cause, reset);
      return true;
    });
  });

  // Where the server points, whether it refuses to store or to build, and what the message names.
  for (const [pointer, stores, named] of [
    ["/derive/steps/1/period", true, /step1 is rank\(\{ period: 2023, limit: 5 \}\)\./],
    ["/derive/steps/0", false, /step0 is growth\(\)\./],
    ["/derive/inputs/in0", true, new RegExp(`in0 is ${A}\\.`)],
    ["/derive/steps/7", true, null],
    ["/derive/inputs/aid", true, null],
  ] as const) {
    test(`a refusal at ${pointer} names the call`, async () => {
      const refusal = () =>
        v2Problem("derive_step_invalid", { pointer, cause: "derived_input_unusable" });
      const { client } = clientOf(...(stores ? [refusal] : [json(stored, 201), refusal]));
      await assert.rejects(client.fetch(recipe), (error) => {
        assert.ok(error instanceof InvalidRequestError, String(error));
        assert.equal(error.code, "derive_step_invalid");
        assert.equal(error.problem?.["cause"], "derived_input_unusable");
        if (named === null) assert.doesNotMatch(error.message, / is /);
        else assert.match(error.message, named);
        return true;
      });
    });
  }
});
