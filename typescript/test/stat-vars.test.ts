import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

import { parquetMetadata } from "hyparquet";
import type { SchemaElement } from "hyparquet";
import { parquetWriteBuffer } from "hyparquet-writer";

import { Client, clientOver } from "../src/client.ts";
import { envFrom } from "../src/config/env.ts";
import {
  ContractError,
  DfoTimeoutError,
  InvalidRequestError,
  NotFoundError,
  ServerError,
} from "../src/core/errors.ts";
import { Transport } from "../src/http/transport.ts";
import { decodeStatVarTable } from "../src/search/stat-vars.ts";
import { mockFetch } from "./support.ts";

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
  { name: "element", repetition_type: "OPTIONAL", type: "BYTE_ARRAY", converted_type: "UTF8" },
];

/** A StatVar table of `rows` with `metadata`, in the layout pyarrow writes. */
function tableBytes(
  rows: readonly Row[] = ROWS,
  metadata: Record<string, string> = METADATA,
  repeated?: keyof Row,
): Uint8Array<ArrayBuffer> {
  const elements: Record<keyof Row, SchemaElement[]> = {
    stat_var: [
      { name: "stat_var", repetition_type: "REQUIRED", type: "BYTE_ARRAY", converted_type: "UTF8" },
    ],
    name: [
      { name: "name", repetition_type: "OPTIONAL", type: "BYTE_ARRAY", converted_type: "UTF8" },
    ],
    origins: stringList("origins"),
    datasets: stringList("datasets"),
    sources: stringList("sources"),
  };
  const names = Object.keys(elements) as (keyof Row)[];
  // `repeated` writes that column a second time, which the contract refuses.
  const written = repeated === undefined ? names : [...names, repeated];
  const schema: SchemaElement[] = [
    { name: "root", num_children: written.length },
    ...written.flatMap((name) => elements[name]),
  ];
  const column = (name: keyof Row) => ({ name, data: rows.map((row) => row[name]) });
  return new Uint8Array(
    parquetWriteBuffer({
      columnData: written.map(column),
      schema,
      kvMetadata: Object.entries(metadata).map(([key, value]) => ({ key, value })),
    }),
  );
}

const sha256 = (bytes: Uint8Array): string => createHash("sha256").update(bytes).digest("hex");

const BYTES = tableBytes();
const DIGEST = sha256(BYTES);
const NEWER = tableBytes(ROWS.slice(0, 1));

/** A 200 holding `bytes` under `etag`, by default the weak tag of their digest; null sends none. */
const file =
  (bytes: Uint8Array<ArrayBuffer>, etag: string | null = `W/"${sha256(bytes)}"`) =>
  () =>
    new Response(bytes, {
      headers: {
        "content-type": "application/vnd.apache.parquet",
        ...(etag === null ? {} : { etag }),
      },
    });
const notModified = (digest: string) => () =>
  new Response(null, { status: 304, headers: { etag: `W/"${digest}"` } });

const clientOf = (fetch: typeof globalThis.fetch): Client =>
  new Client({ baseUrl: BASE, apiKey: "dfo_k_test", fetch, maxRetries: 0 });

/** The `If-None-Match` each request carried, null where it carried none. */
const asked = (seen: readonly { headers: Headers }[]): (string | null)[] =>
  seen.map(({ headers }) => headers.get("if-none-match"));

/** A handler that answers `respond` once `release` is called. */
function held(respond: () => Response): { handler: () => Promise<Response>; release: () => void } {
  let release!: () => void;
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  return {
    handler: async () => {
      await released;
      return respond();
    },
    release,
  };
}

/** Resolves once `seen` holds `count` requests. */
const sent = async (seen: readonly unknown[], count = 1): Promise<void> => {
  while (seen.length < count) await new Promise((resolve) => setImmediate(resolve));
};

describe("lookup.statVars", () => {
  test("reads the table in one request cold, and gets a 304 warm for the digest it holds", async () => {
    const { fetch, seen } = mockFetch(file(BYTES), notModified(DIGEST));
    const lookup = clientOf(fetch).lookup;
    const cold = await lookup.statVars();
    const warm = await lookup.statVars({ origin: "un" });
    assert.deepEqual(
      seen.map(({ url }) => url),
      [TABLE_URL, TABLE_URL],
    );
    assert.deepEqual(asked(seen), [null, `W/"${DIGEST}"`]);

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

  test("reads a table whose ETag is strong", async () => {
    const { fetch } = mockFetch(file(BYTES, `"${DIGEST}"`));
    assert.equal((await clientOf(fetch).lookup.statVars()).total, 4);
  });

  test("holds a newer table the server sends, and names it on the next call", async () => {
    const { fetch, seen } = mockFetch(file(BYTES), file(NEWER), notModified(sha256(NEWER)));
    const lookup = clientOf(fetch).lookup;
    assert.equal((await lookup.statVars()).total, 4);
    assert.equal((await lookup.statVars()).total, 1);
    assert.equal((await lookup.statVars()).total, 1);
    assert.deepEqual(asked(seen), [null, `W/"${DIGEST}"`, `W/"${sha256(NEWER)}"`]);
  });

  test("in a browser, sends no If-None-Match and decodes no table whose ETag it holds", async () => {
    const global = globalThis as Record<string, unknown>;
    global["window"] = { document: {} };
    try {
      const { fetch, seen } = mockFetch(file(BYTES), file(BYTES));
      const lookup = new Client({
        baseUrl: BASE,
        apiKey: "dfo_k_test",
        dangerouslyAllowBrowser: true,
        fetch,
        maxRetries: 0,
      }).lookup;
      const cold = await lookup.statVars();
      const warm = await lookup.statVars();
      assert.deepEqual(asked(seen), [null, null]);
      assert.equal(warm.items, cold.items);
    } finally {
      delete global["window"];
    }
  });

  // Each row gives an answer from the table route the client refuses as unexpected_response.
  const REFUSED: [string, () => Response][] = [
    ["a 200 with no ETag", file(BYTES, null)],
    ["a 200 whose ETag names no digest", file(BYTES, 'W/"latest"')],
    ["a 200 whose ETag is upper-case hex", file(BYTES, `W/"${DIGEST.toUpperCase()}"`)],
    ["a 200 whose ETag is unquoted", file(BYTES, DIGEST)],
    ["a 203", () => new Response(BYTES, { status: 203, headers: { etag: `W/"${DIGEST}"` } })],
    [
      "a redirect",
      () => new Response(null, { status: 303, headers: { location: `${TABLE_URL}/${DIGEST}` } }),
    ],
  ];
  for (const [name, answer] of REFUSED) {
    test(`refuses ${name} as unexpected_response`, async () => {
      const { fetch, seen } = mockFetch(answer);
      await assert.rejects(clientOf(fetch).lookup.statVars(), (error: unknown) => {
        assert.ok(error instanceof ContractError);
        assert.equal(error.code, "unexpected_response");
        return true;
      });
      assert.equal(seen.length, 1);
    });
  }

  test("asks once more for bytes that miss their digest, then raises digest_mismatch", async () => {
    const truncated = file(BYTES.slice(0, 100), `W/"${DIGEST}"`);
    const once = mockFetch(truncated, file(BYTES));
    assert.equal((await clientOf(once.fetch).lookup.statVars()).total, 4);
    assert.equal(once.seen.length, 2);

    const wrong = file(BYTES, `W/"${"a".repeat(64)}"`);
    const twice = mockFetch(wrong, wrong);
    await assert.rejects(clientOf(twice.fetch).lookup.statVars(), (error: unknown) => {
      assert.ok(error instanceof ServerError);
      assert.equal(error.code, "digest_mismatch");
      return true;
    });
    assert.equal(twice.seen.length, 2);
  });

  test("hashes a 200 whose ETag names the held table, and asks again past the HTTP cache", async () => {
    const stale = file(NEWER, `W/"${DIGEST}"`);
    const caches: (RequestCache | undefined)[] = [];
    const noting =
      (answer: () => Response) =>
      (_request: unknown, init: RequestInit): Response => {
        caches.push(init.cache);
        return answer();
      };
    const failing = mockFetch(noting(file(BYTES)), noting(stale), noting(stale));
    const lookup = clientOf(failing.fetch).lookup;
    await lookup.statVars();
    await assert.rejects(lookup.statVars(), (error: unknown) => {
      assert.ok(error instanceof ServerError);
      assert.equal(error.code, "digest_mismatch");
      return true;
    });
    // Workers' fetch throws on cache: "reload", so only a browser sends it.
    assert.deepEqual(caches, [undefined, undefined, undefined]);

    const global = globalThis as Record<string, unknown>;
    global["window"] = { document: {} };
    try {
      caches.length = 0;
      const browser = mockFetch(noting(file(BYTES)), noting(stale), noting(stale));
      const inBrowser = new Client({
        baseUrl: BASE,
        apiKey: "dfo_k_test",
        dangerouslyAllowBrowser: true,
        fetch: browser.fetch,
        maxRetries: 0,
      }).lookup;
      await inBrowser.statVars();
      await assert.rejects(inBrowser.statVars(), { code: "digest_mismatch" });
      assert.deepEqual(caches, [undefined, undefined, "reload"]);
    } finally {
      delete global["window"];
    }

    const recovering = mockFetch(file(BYTES), stale, file(BYTES));
    const again = clientOf(recovering.fetch).lookup;
    const first = await again.statVars();
    assert.equal((await again.statVars()).items, first.items);
    assert.equal(recovering.seen.length, 3);
  });

  test("asks once more without If-None-Match after a 304 that names no table it holds", async () => {
    const other = mockFetch(file(BYTES), notModified(sha256(NEWER)), file(NEWER));
    const lookup = clientOf(other.fetch).lookup;
    await lookup.statVars();
    assert.equal((await lookup.statVars()).total, 1);
    assert.deepEqual(asked(other.seen), [null, `W/"${DIGEST}"`, null]);

    const twice = mockFetch(file(BYTES), notModified(sha256(NEWER)), notModified(DIGEST));
    const again = clientOf(twice.fetch).lookup;
    await again.statVars();
    await assert.rejects(again.statVars(), { name: "ContractError", code: "unexpected_response" });
    assert.equal(twice.seen.length, 3);
  });

  test("a 304 to a request that sent no If-None-Match is refused without a retry", async () => {
    const cold = mockFetch(notModified(DIGEST), file(BYTES));
    await assert.rejects(clientOf(cold.fetch).lookup.statVars(), {
      name: "ContractError",
      code: "unexpected_response",
    });
    assert.deepEqual(asked(cold.seen), [null]);
  });

  test("a call with an aborted signal sends no request", async () => {
    const { fetch, seen } = mockFetch(file(BYTES));
    const lookup = clientOf(fetch).lookup;
    const reason = new Error("stop");
    await assert.rejects(
      lookup.statVars({ signal: AbortSignal.abort(reason) }),
      (error: unknown) => error === reason,
    );
    // A later call starts the only load, so the aborted call left none running.
    assert.equal((await lookup.statVars()).total, 4);
    assert.equal(seen.length, 1);
  });

  test("an item that is null in a list whose twin holds an empty string is refused", async () => {
    const rows = [
      { ...ROWS[0]!, origins: [""] },
      { ...ROWS[1]!, origins: [null as unknown as string] },
    ];
    const { fetch } = mockFetch(file(tableBytes(rows)));
    await assert.rejects(clientOf(fetch).lookup.statVars(), {
      name: "ContractError",
      code: "contract_violation",
    });
  });

  test("concurrent calls share one request, which a caller that aborts leaves running", async () => {
    const slow = held(file(BYTES));
    const { fetch, seen } = mockFetch(slow.handler);
    const lookup = clientOf(fetch).lookup;
    const controller = new AbortController();
    const first = lookup.statVars({ signal: controller.signal });
    const second = lookup.statVars({ origin: "un" });
    await sent(seen);
    const reason = new Error("stop");
    controller.abort(reason);
    await assert.rejects(first, (error: unknown) => error === reason);
    slow.release();
    assert.equal((await second).total, 1);
    assert.equal(seen.length, 1);
  });

  test("a load every waiter left runs on, and a later call joins it and then finds its table", async () => {
    const slow = held(file(BYTES));
    const { fetch, seen } = mockFetch(slow.handler, notModified(DIGEST));
    const lookup = clientOf(fetch).lookup;
    const controller = new AbortController();
    const only = lookup.statVars({ signal: controller.signal });
    await sent(seen);
    controller.abort(new Error("stop"));
    await assert.rejects(only);
    // The fetch is still held open, so this call joins the load the aborted call left.
    const later = lookup.statVars();
    slow.release();
    assert.equal((await later).total, 4);
    assert.equal(seen.length, 1);
    // The load has settled and holds its table, so the next call names its digest.
    assert.equal((await lookup.statVars()).total, 4);
    assert.deepEqual(asked(seen), [null, `W/"${DIGEST}"`]);
  });

  test("a call during a load waits for it, and the next load's newer table replaces it", async () => {
    const slow = held(file(BYTES));
    const { fetch, seen } = mockFetch(slow.handler, file(NEWER), notModified(sha256(NEWER)));
    const lookup = clientOf(fetch).lookup;
    const older = lookup.statVars();
    await sent(seen);
    const joined = lookup.statVars();
    slow.release();
    assert.equal((await older).total, 4);
    assert.equal((await joined).total, 4);
    assert.equal(seen.length, 1);
    assert.equal((await lookup.statVars()).total, 1);
    assert.equal((await lookup.statVars()).total, 1);
    assert.deepEqual(asked(seen), [null, `W/"${DIGEST}"`, `W/"${sha256(NEWER)}"`]);
  });

  test("rejects with deadline_exceeded when the table is ready only after the call's timeout", async () => {
    let clock = 1_000_000;
    const { fetch } = mockFetch(() => {
      // The clock moves as a long decode would while the caller's timer waits for the thread.
      clock += 10_000;
      return file(BYTES)();
    }, notModified(DIGEST));
    const transport = new Transport({
      baseUrl: BASE,
      apiKey: "dfo_k_test",
      env: envFrom({}),
      readCredentialsFile: () => null,
      fetch,
      maxRetries: 0,
      now: () => clock,
    });
    const lookup = clientOver(transport).lookup;
    await assert.rejects(lookup.statVars({ timeout: 1_000 }), (error: unknown) => {
      assert.ok(error instanceof DfoTimeoutError);
      assert.equal(error.code, "deadline_exceeded");
      return true;
    });
    // The shared load ran under the client's own timeout, so it held its table.
    assert.equal((await lookup.statVars({ timeout: 1_000 })).total, 4);
  });

  test("a load whose hashing runs past the client's timeout fails and holds no table", async () => {
    let clock = 1_000_000;
    const { fetch, seen } = mockFetch(file(BYTES), file(BYTES), file(BYTES));
    const transport = new Transport({
      baseUrl: BASE,
      apiKey: "dfo_k_test",
      env: envFrom({}),
      readCredentialsFile: () => null,
      fetch,
      maxRetries: 0,
      timeout: 100,
      now: () => clock,
    });
    const lookup = clientOver(transport).lookup;
    const digest = crypto.subtle.digest.bind(crypto.subtle);
    // The clock moves as a slow hash would, while the call's own timeout stays far off.
    crypto.subtle.digest = async (...args: Parameters<typeof digest>) => {
      clock += 150;
      return digest(...args);
    };
    try {
      await assert.rejects(lookup.statVars({ timeout: 500 }), (error: unknown) => {
        assert.ok(error instanceof DfoTimeoutError);
        assert.equal(error.code, "deadline_exceeded");
        return true;
      });
      await assert.rejects(lookup.statVars({ timeout: 500 }), DfoTimeoutError);
    } finally {
      crypto.subtle.digest = digest;
    }
    // Nothing was stored, so the next call downloads again and names no held table.
    assert.equal((await lookup.statVars({ timeout: 500 })).total, 4);
    assert.deepEqual(asked(seen), [null, null, null]);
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
    ["a dataset", { dataset: "dataset/UNDATA" }, ["un_Life_Expectancy"], true, ["labels_not_held"]],
    [
      "filters together",
      { origin: "data_commons", dataset: "dataset/IDS" },
      ["Count_Person"],
      true,
      ["labels_not_held"],
    ],
    ["a held dataset with no StatVar", { dataset: "dataset/CRS" }, [], true, ["labels_not_held"]],
    ["a held source with no StatVar", { source: "source/OECD" }, [], true, ["labels_not_held"]],
  ];
  for (const [name, filters, dcids, complete, gaps] of FILTERS) {
    test(`filters by ${name}`, async () => {
      const { fetch } = mockFetch(file(BYTES));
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
    const { fetch } = mockFetch(file(bytes));
    const listed = await clientOf(fetch).lookup.statVars({ origin: "un" });
    assert.deepEqual(
      [listed.items, listed.complete, listed.total, listed.gaps],
      [[], false, null, ["labels_not_held", "origin_not_served"]],
    );
  });

  test("raises node_not_held for a source or dataset DFO does not hold, naming the nearest", async () => {
    const { fetch } = mockFetch(file(BYTES), notModified(DIGEST));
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
      tableBytes(ROWS, without("complete")),
      tableBytes(ROWS, { ...METADATA, complete: "True" }),
    ]) {
      const { fetch } = mockFetch(file(bytes));
      await assert.rejects(clientOf(fetch).lookup.statVars(), {
        name: "ContractError",
        code: "contract_violation",
      });
    }
  });

  test("refuses a table whose row names a dataset or source it does not hold", async () => {
    const stray = (column: "datasets" | "sources", ref: string): Row[] => [
      ...ROWS,
      { ...ROWS[0]!, stat_var: "Stray", [column]: [...ROWS[0]![column], ref] },
    ];
    for (const bytes of [
      tableBytes(stray("datasets", "dataset/STRAY")),
      tableBytes(stray("sources", "source/STRAY")),
    ]) {
      const { fetch } = mockFetch(file(bytes));
      await assert.rejects(clientOf(fetch).lookup.statVars(), {
        name: "ContractError",
        code: "contract_violation",
      });
    }
  });

  test("refuses a table that holds a required column twice", async () => {
    for (const name of ["stat_var", "name", "origins", "datasets", "sources"] as const) {
      const { fetch } = mockFetch(file(tableBytes(ROWS, METADATA, name)));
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
      const { fetch } = mockFetch(file(bytes), notModified(sha256(bytes)));
      const lookup = clientOf(fetch).lookup;
      assert.equal((await lookup.statVars({ origin: "un" })).total, 1);
      await assert.rejects(lookup.statVars(filters), {
        name: "ContractError",
        code: "contract_violation",
      });
    }
  });

  test("decodes the table the API's writer wrote, and filters it", async () => {
    // Written by the API's table writer, Snappy-compressed, which hyparquet decodes unaided.
    const bytes = new Uint8Array(
      readFileSync(new URL("data/stat-var-table.parquet", import.meta.url)),
    );
    const digest = sha256(bytes);
    assert.equal(digest, "dacd395a9025dd536cd0f194cbca6d2d75e84c52cc749f796b8461c48afd22c9");
    const codecs = parquetMetadata(bytes.buffer).row_groups.flatMap((group) =>
      group.columns.map((column) => column.meta_data?.codec),
    );
    assert.ok(codecs.length > 0 && codecs.every((codec) => codec === "SNAPPY"));

    const table = await decodeStatVarTable(bytes, digest);
    assert.deepEqual(
      table.items.map((item) => [item.dcid, item.name, item.origins, item.datasets, item.sources]),
      [
        ["Amount_Disbursed_ODA", "ODA disbursed", ["dfo"], ["dc/d/OECD_CRS"], ["dc/s/OECD"]],
        [
          "Count_Person",
          "Population",
          ["dfo", "data_commons", "un"],
          ["dc/d/UN_WPP", "dc/d/WorldBank_WDI"],
          ["dc/s/UnitedNations", "dc/s/WorldBank"],
        ],
        ["Debt_Service_Ratio", null, ["dfo"], ["ledger/LedgerDebt"], []],
        ["sdg/SI_POV_DAY1", "Poverty headcount at $2.15", ["un"], [], []],
      ],
    );
    assert.deepEqual(
      [table.complete, table.gaps, table.builtFrom, table.originsServed],
      [
        true,
        ["labels_not_held"],
        {
          origin_catalogue: "cat-fixture",
          coverage_index: "cov-fixture",
          code_index: "idx-fixture",
          graph_release: "rel-fixture",
        },
        ["dfo", "data_commons", "un"],
      ],
    );
    assert.deepEqual(
      [table.sourcesHeld, table.datasetsHeld],
      [
        new Set(["dc/s/OECD", "dc/s/UnitedNations", "dc/s/WorldBank", "dc/s/Empty"]),
        new Set([
          "dc/d/OECD_CRS",
          "dc/d/UN_WPP",
          "dc/d/WorldBank_WDI",
          "ledger/LedgerDebt",
          "dc/d/Empty",
        ]),
      ],
    );

    const { fetch } = mockFetch(
      file(bytes),
      ...Array.from({ length: 4 }, () => notModified(digest)),
    );
    const lookup = clientOf(fetch).lookup;
    assert.equal((await lookup.statVars()).total, 4);
    const dcids = async (filters: Record<string, string>) => {
      const listed = await lookup.statVars(filters);
      return [listed.items.map((item) => item.dcid), listed.complete];
    };
    assert.deepEqual(await dcids({ origin: "un" }), [["Count_Person", "sdg/SI_POV_DAY1"], true]);
    assert.deepEqual(await dcids({ dataset: "ledger/LedgerDebt" }), [["Debt_Service_Ratio"], true]);
    assert.deepEqual(await dcids({ source: "dc/s/Empty" }), [[], true]);
    await assert.rejects(lookup.statVars({ dataset: "dc/d/Nothing" }), {
      name: "NotFoundError",
      code: "node_not_held",
    });
  });
});
