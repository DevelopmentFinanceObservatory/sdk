import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { describe, test } from "node:test";

import { parquetWriteBuffer } from "hyparquet-writer";
import type { SchemaElement } from "hyparquet";

import { Client } from "../src/client.ts";
import { ContractError, InvalidRequestError, NotFoundError } from "../src/core/errors.ts";
import { mockFetch, problem } from "./support.ts";

const BASE = "https://api.example.org/api";
const TABLE_URL = `${BASE}/graph/variables/table`;

type Row = {
  stat_var: string;
  name: string | null;
  origins: string[];
  datasets: string[];
  sources: string[];
};

const ROWS: Row[] = [
  {
    stat_var: "Amount_Debt_Service",
    name: "Debt service",
    origins: ["dfo"],
    datasets: ["dataset/IDS"],
    sources: ["source/WB"],
  },
  {
    stat_var: "Count_Person",
    name: null,
    origins: ["data_commons", "dfo"],
    datasets: ["dataset/WDI", "dataset/IDS"],
    sources: ["source/WB"],
  },
  {
    stat_var: "Recipe_Only",
    name: "A conversion recipe",
    origins: ["dfo"],
    datasets: [],
    sources: [],
  },
  {
    stat_var: "un_Life_Expectancy",
    name: "Life expectancy",
    origins: ["un"],
    datasets: ["dataset/UNDATA"],
    sources: ["source/UN"],
  },
];

const METADATA = {
  built_from: JSON.stringify({
    code_index: "ci1",
    coverage_index: "cov1",
    origin_catalogue: "oc1",
  }),
  gaps: JSON.stringify(["labels_not_held"]),
  origins_served: JSON.stringify(["dfo", "data_commons", "un"]),
  complete: "true",
  sources_held: JSON.stringify(["source/OECD", "source/UN", "source/WB"]),
  datasets_held: JSON.stringify(["dataset/CRS", "dataset/IDS", "dataset/UNDATA", "dataset/WDI"]),
};

const stringList = (name: string): SchemaElement[] => [
  { name, repetition_type: "REQUIRED", converted_type: "LIST", num_children: 1 },
  { name: "list", repetition_type: "REPEATED", num_children: 1 },
  { name: "element", repetition_type: "REQUIRED", type: "BYTE_ARRAY", converted_type: "UTF8" },
];

/** A StatVar table of `rows` with `metadata`, in the layout pyarrow writes. */
function tableBytes(
  rows: readonly Row[] = ROWS,
  metadata: Record<string, string> = METADATA,
): Uint8Array<ArrayBuffer> {
  const schema: SchemaElement[] = [
    { name: "root", num_children: 5 },
    { name: "stat_var", repetition_type: "REQUIRED", type: "BYTE_ARRAY", converted_type: "UTF8" },
    { name: "name", repetition_type: "OPTIONAL", type: "BYTE_ARRAY", converted_type: "UTF8" },
    ...stringList("origins"),
    ...stringList("datasets"),
    ...stringList("sources"),
  ];
  const column = (name: keyof Row) => ({ name, data: rows.map((row) => row[name]) });
  return new Uint8Array(
    parquetWriteBuffer({
      columnData: [
        column("stat_var"),
        column("name"),
        column("origins"),
        column("datasets"),
        column("sources"),
      ],
      schema,
      kvMetadata: Object.entries(metadata).map(([key, value]) => ({ key, value })),
    }),
  );
}

const sha256 = (bytes: Uint8Array): string => createHash("sha256").update(bytes).digest("hex");

const BYTES = tableBytes();
const DIGEST = sha256(BYTES);

const redirect = (digest: string) => () =>
  new Response(null, {
    status: 303,
    headers: { location: `/api/graph/variables/table/${digest}` },
  });
const file = (bytes: Uint8Array<ArrayBuffer>) => () =>
  new Response(bytes, { headers: { "content-type": "application/vnd.apache.parquet" } });

const clientOf = (fetch: typeof globalThis.fetch): Client =>
  new Client({ baseUrl: BASE, apiKey: "dfo_k_test", fetch, maxRetries: 0 });

describe("lookup.statVars", () => {
  test("reads the table in two requests cold, one warm, and asks for no page", async () => {
    const { fetch, seen } = mockFetch(redirect(DIGEST), file(BYTES), redirect(DIGEST));
    const lookup = clientOf(fetch).lookup;
    const cold = await lookup.statVars();
    assert.deepEqual(
      seen.map(({ url }) => url),
      [TABLE_URL, `${TABLE_URL}/${DIGEST}`],
    );
    const warm = await lookup.statVars({ origin: "un" });
    assert.equal(seen.length, 3);
    assert.equal(seen[2]!.url, TABLE_URL);
    assert.ok(seen.every(({ url }) => !url.includes("?")));

    assert.deepEqual(
      cold.items.map((item) => [item.dcid, item.name, item.origins, item.datasets, item.sources]),
      ROWS.map((row) => [row.stat_var, row.name, row.origins, row.datasets, row.sources]),
    );
    assert.deepEqual(
      [cold.complete, cold.total, cold.gaps, cold.builtFrom, cold.originsServed],
      [
        true,
        4,
        ["labels_not_held"],
        { code_index: "ci1", coverage_index: "cov1", origin_catalogue: "oc1" },
        ["dfo", "data_commons", "un"],
      ],
    );
    // The warm call shares the StatVars the cold one decoded.
    assert.equal(warm.items[0], cold.items[3]);
    for (const value of [cold, cold.items, cold.items[0], cold.items[0]!.origins, cold.gaps]) {
      assert.ok(Object.isFrozen(value));
    }
  });

  test("downloads a table whose digest changed, and keeps the newer one", async () => {
    const newer = tableBytes(ROWS.slice(0, 1));
    const { fetch, seen } = mockFetch(
      redirect(DIGEST),
      file(BYTES),
      redirect(sha256(newer)),
      file(newer),
      redirect(sha256(newer)),
    );
    const lookup = clientOf(fetch).lookup;
    await lookup.statVars();
    assert.equal((await lookup.statVars()).total, 1);
    assert.equal((await lookup.statVars()).total, 1);
    assert.equal(seen.length, 5);
  });

  test("in a browser, follows the hidden redirect and decodes a table it holds only once", async () => {
    const opaque = () => {
      const response = new Response(null, { status: 200 });
      Object.defineProperties(response, {
        type: { value: "opaqueredirect" },
        status: { value: 0 },
      });
      return response;
    };
    const { fetch, seen } = mockFetch(opaque, file(BYTES), opaque, file(BYTES));
    const lookup = clientOf(fetch).lookup;
    const cold = await lookup.statVars();
    const warm = await lookup.statVars();
    assert.deepEqual(
      seen.map(({ url }) => url),
      [TABLE_URL, TABLE_URL, TABLE_URL, TABLE_URL],
    );
    assert.equal(cold.total, 4);
    assert.equal(warm.items, cold.items);
  });

  test("follows the redirect again once when the digest is gone, then raises", async () => {
    const gone = problem({ code: "not_found", status: 404 });
    const { fetch, seen } = mockFetch(
      redirect("0".repeat(64)),
      gone,
      redirect(DIGEST),
      file(BYTES),
    );
    assert.equal((await clientOf(fetch).lookup.statVars()).total, 4);
    assert.equal(seen.length, 4);

    const twice = mockFetch(redirect(DIGEST), gone, redirect(DIGEST), gone);
    await assert.rejects(clientOf(twice.fetch).lookup.statVars(), {
      name: "NotFoundError",
      code: "not_found",
    });
    assert.equal(twice.seen.length, 4);
  });

  test("refuses bytes that do not hash to the digest their URL names", async () => {
    const { fetch } = mockFetch(redirect("a".repeat(64)), file(BYTES));
    await assert.rejects(clientOf(fetch).lookup.statVars(), {
      name: "ContractError",
      code: "contract_violation",
    });
  });

  test("refuses a redirect to another origin or to no digest", async () => {
    for (const location of [
      `https://elsewhere.example/api/graph/variables/table/${DIGEST}`,
      "/api/graph/variables/table/latest",
    ]) {
      const { fetch, seen } = mockFetch(
        () => new Response(null, { status: 303, headers: { location } }),
      );
      await assert.rejects(clientOf(fetch).lookup.statVars(), ContractError);
      assert.equal(seen.length, 1);
    }
  });

  // Each row gives the filters and the StatVars, complete flag and gaps they give.
  const FILTERS: [string, Record<string, string>, string[], boolean, string[]][] = [
    [
      "an origin",
      { origin: "dfo" },
      ["Amount_Debt_Service", "Count_Person", "Recipe_Only"],
      true,
      ["labels_not_held"],
    ],
    [
      "a source",
      { source: "source/WB" },
      ["Amount_Debt_Service", "Count_Person"],
      true,
      ["labels_not_held"],
    ],
    ["a dataset", { dataset: "dataset/UNDATA" }, ["un_Life_Expectancy"], true, []],
    [
      "filters together",
      { origin: "data_commons", dataset: "dataset/IDS" },
      ["Count_Person"],
      true,
      ["labels_not_held"],
    ],
    ["a held dataset with no StatVar", { dataset: "dataset/CRS" }, [], true, []],
    ["a held source with no StatVar", { source: "source/OECD" }, [], true, []],
  ];
  for (const [name, filters, dcids, complete, gaps] of FILTERS) {
    test(`filters by ${name}`, async () => {
      const { fetch } = mockFetch(redirect(DIGEST), file(BYTES));
      const listed = await clientOf(fetch).lookup.statVars(filters);
      assert.deepEqual(
        [listed.items.map((item) => item.dcid), listed.complete, listed.total, listed.gaps],
        [dcids, complete, dcids.length, gaps],
      );
    });
  }

  test("gives no StatVars, incomplete, for an origin the deployment does not serve", async () => {
    const bytes = tableBytes(ROWS.slice(0, 3), {
      ...METADATA,
      origins_served: JSON.stringify(["dfo", "data_commons"]),
    });
    const { fetch } = mockFetch(redirect(sha256(bytes)), file(bytes));
    const listed = await clientOf(fetch).lookup.statVars({ origin: "un" });
    assert.deepEqual(
      [listed.items, listed.complete, listed.total, listed.gaps],
      [[], false, null, ["origin_not_served"]],
    );
  });

  test("raises node_not_held for a source or dataset DFO does not hold, naming the nearest", async () => {
    const { fetch } = mockFetch(redirect(DIGEST), file(BYTES), redirect(DIGEST));
    const lookup = clientOf(fetch).lookup;
    await assert.rejects(lookup.statVars({ source: "source/WBB" }), (error: unknown) => {
      assert.ok(error instanceof NotFoundError);
      assert.equal(error.code, "node_not_held");
      assert.match(error.message, /"source\/WB"/);
      return true;
    });
    await assert.rejects(lookup.statVars({ dataset: "dataset/NOTHING_LIKE_IT" }), {
      name: "NotFoundError",
      code: "node_not_held",
    });
  });

  test("refuses an invalid filter before any request", async () => {
    const { fetch, seen } = mockFetch();
    const lookup = clientOf(fetch).lookup;
    for (const options of [
      { origin: "DFO" },
      { origin: 1 },
      { source: "" },
      { dataset: 3 },
      { origins: "dfo" },
    ]) {
      // @ts-expect-error -- each row breaks the options type, as plain JavaScript can
      await assert.rejects(lookup.statVars(options), InvalidRequestError);
    }
    assert.equal(seen.length, 0);
  });

  test("refuses a table without the metadata the contract names", async () => {
    const without = (key: string) =>
      Object.fromEntries(Object.entries(METADATA).filter(([held]) => held !== key));
    for (const bytes of [
      tableBytes(ROWS, without("origins_served")),
      tableBytes(ROWS, without("built_from")),
      tableBytes(ROWS, { ...METADATA, gaps: "labels_not_held" }),
      tableBytes(ROWS, { ...METADATA, sources_held: "[1]" }),
    ]) {
      const { fetch } = mockFetch(redirect(sha256(bytes)), file(bytes));
      await assert.rejects(clientOf(fetch).lookup.statVars(), {
        name: "ContractError",
        code: "contract_violation",
      });
    }
  });

  test("lists a table without sources_held or datasets_held, and refuses that filter on it", async () => {
    const without = (key: string) =>
      Object.fromEntries(Object.entries(METADATA).filter(([held]) => held !== key));
    for (const [key, filters] of [
      ["sources_held", { source: "source/WB" }],
      ["datasets_held", { dataset: "dataset/IDS" }],
    ] as const) {
      const bytes = tableBytes(ROWS, without(key));
      const { fetch } = mockFetch(redirect(sha256(bytes)), file(bytes), redirect(sha256(bytes)));
      const lookup = clientOf(fetch).lookup;
      assert.equal((await lookup.statVars({ origin: "un" })).total, 1);
      await assert.rejects(lookup.statVars(filters), {
        name: "ContractError",
        code: "contract_violation",
      });
    }
  });
});
