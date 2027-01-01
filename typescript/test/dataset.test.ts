import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, test } from "node:test";

import { parquetMetadata } from "hyparquet";
import { parquetWriteBuffer } from "hyparquet-writer";

import { toArrow } from "../src/datasets/arrow.ts";
import { Dataset, datasetTable, pinnedDataset } from "../src/datasets/dataset.ts";
import { decodeRows, decodeStored, readParquet, widen } from "../src/datasets/parquet.ts";
import type { ColumnType, Row, StoredColumn, Table } from "../src/datasets/parquet.ts";
import { DatasetRef, isDerived } from "../src/core/ref.ts";
import type { Gap } from "../src/search/answer.ts";
import { InvalidRequestError } from "../src/core/errors.ts";
import { installFileWriter } from "../src/datasets/save.ts";
import { writeDatasetFile } from "../src/datasets/save-node.ts";
import {
  dataFile,
  FLOWS,
  INDICATOR,
  member,
  metadataOf,
  oldDataset,
  savedMetadata,
  withKeys,
} from "./datasets.ts";

/** A file `toBytes()` wrote, read as it stands: its columns and rows in file order, and the
 *  member row counts its `dfo.dataset` records, which Python's `dfo.load` splits it by. */
function readSaved(bytes: Uint8Array): {
  rows: () => Promise<Row[]>;
  stored: () => Promise<StoredColumn[]>;
  memberRows: unknown;
} {
  const file = readParquet(bytes);
  const table: Table = {
    parts: [{ file, label: "" }],
    order: {
      columns: file.columns.map(({ name }) => name),
      rows: Uint32Array.from({ length: file.rows }, (_, index) => index),
    },
  };
  const saved = file.metadata.key_value_metadata?.find(({ key }) => key === "dfo.dataset");
  const memberRows = (JSON.parse(saved?.value ?? "{}") as Record<string, unknown>)["member_rows"];
  return { rows: () => decodeRows(table), stored: () => decodeStored(table), memberRows };
}

test("a version's Parquet file reads to rows and to Arrow alike", async () => {
  const dataset = await Dataset.create([member(await dataFile("v2-dataset-zstd.parquet"))]);
  const rows = await dataset.toRows();
  assert.equal(rows.length, dataset.rowCount);
  assert.ok(dataset.rowCount > 0);
  assert.deepEqual(Object.keys(rows[0]!), dataset.columns);
  assert.deepEqual(JSON.parse(JSON.stringify(rows)), rows);

  const table = await toArrow(dataset);
  assert.equal(table.numRows, dataset.rowCount);
  assert.deepEqual(
    table.schema.fields.map((field) => field.name),
    dataset.columns,
  );
  for (const name of ["time_period", "value", "stat_var"]) {
    assert.equal(table.getChild(name)?.get(0), rows[0]![name], name);
  }
});

describe("Parquet types", () => {
  // Written by pyarrow 26: year int64, big int64 holding 2**60, small uint8, share float64,
  // flag bool, label string, stamp timestamp[us, UTC], day date32, amount decimal128(10, 2),
  // blob binary, nothing null; three rows with a null in the second, which sorts last by year.
  const types = async () =>
    await Dataset.create([
      member(new Uint8Array(await readFile(new URL("data/types.parquet", import.meta.url)))),
    ]);

  test("toArrow keeps each type, every int64 bit and the timestamp's microseconds", async () => {
    const table = await toArrow(await types());
    const type = (name: string) => String(table.getChild(name)?.type);
    assert.equal(type("year"), "Int64");
    assert.equal(type("big"), "Int64");
    assert.equal(type("small"), "Uint8");
    assert.equal(type("share"), "Float64");
    assert.equal(type("flag"), "Bool");
    assert.equal(type("label"), "Utf8");
    assert.equal(type("stamp"), "Timestamp<MICROSECOND, UTC>");
    assert.equal(type("day"), "Date32<DAY>");
    assert.equal(type("amount"), "Float64");
    assert.equal(type("blob"), "Binary");
    assert.equal(type("nothing"), "Null");
    assert.equal(table.getChild("big")?.get(2), 2n ** 60n);
    assert.equal(table.getChild("year")?.get(2), null);
    assert.equal(table.getChild("year")?.nullCount, 1);
    const stamps: unknown = table.getChild("stamp")?.toArray();
    assert.ok(stamps instanceof BigInt64Array);
    assert.equal(stamps[0], BigInt(Date.UTC(2026, 9, 20, 12)) * 1000n + 123_456n);
    assert.equal(table.getChild("amount")?.get(0), 12.34);
    assert.deepEqual(table.getChild("blob")?.get(0), new Uint8Array([0, 1]));
  });

  test("toRows refuses an int64 beyond a number's exact range", async () => {
    await assert.rejects((await types()).toRows(), {
      name: "InvalidRequestError",
      code: "invalid_argument",
    });
  });

  test("a column named __proto__ reads as any other", async () => {
    const name = "__proto__";
    const data = new Uint8Array(
      parquetWriteBuffer({
        columnData: [
          { name, data: ["a", "b"] },
          { name: "value", data: [1, 2] },
        ],
      }),
    );
    const dataset = await Dataset.create([member(data)]);
    // The reading-order rule puts the reading column `value` first.
    assert.deepEqual(dataset.columns, ["value", name]);
    const rows = await dataset.toRows();
    assert.deepEqual(
      rows.map((row) => [
        Object.getPrototypeOf(row) === Object.prototype,
        Object.keys(row),
        row[name],
        row["value"],
      ]),
      [
        [true, ["value", name], "a", 1],
        [true, ["value", name], "b", 2],
      ],
    );
    const table = await toArrow(dataset);
    assert.deepEqual(
      table.schema.fields.map((field) => field.name),
      ["value", name],
    );
    assert.equal(table.getChild(name)?.get(1), "b");
    const saved = parquetMetadata((await dataset.toBytes()).buffer as ArrayBuffer);
    assert.deepEqual(
      saved.schema.slice(1).map((element) => element.name),
      ["value", name],
    );
  });

  test("a file with two columns of one name raises ContractError", async () => {
    const data = new Uint8Array(
      parquetWriteBuffer({
        columnData: [
          { name: "a", data: [1] },
          { name: "a", data: [2] },
        ],
      }),
    );
    await assert.rejects(() => Dataset.create([member(data)]), {
      name: "ContractError",
      code: "contract_violation",
    });
  });
});

describe("DECIMAL values", async () => {
  // Written by pyarrow 26 with store_decimal_as_integer: wide decimal128(22, 4) as a
  // FIXED_LEN_BYTE_ARRAY holding 12345678901234567.8912, -0.0001 and null; mid
  // decimal128(18, 3) as INT64 holding 123456789012345.678, -1.000 and null; narrow
  // decimal128(9, 2) as INT32 holding 1234567.89, null and -0.01.
  const data = new Uint8Array(await readFile(new URL("data/decimals.parquet", import.meta.url)));
  // In reading order, the rows sorted by `wide`: the file's second row, then its first.
  const unscaled = {
    wide: [-1n, 123456789012345678912n, null],
    mid: [-1000n, 123456789012345678n, null],
    narrow: [null, 123456789n, -1n],
  };
  const valuesOf = async (dataset: Dataset) =>
    Object.fromEntries(
      (await decodeStored(datasetTable(dataset))).map(({ name, values }) => [name, values]),
    );

  test("toBytes() writes each decimal exact, as the unscaled integer the file stores", async () => {
    const dataset = await Dataset.create([member(data)]);
    assert.deepEqual(await valuesOf(dataset), unscaled);
    const written = await Dataset.create([member(await dataset.toBytes())]);
    assert.deepEqual(await valuesOf(written), unscaled);
    assert.deepEqual(written.columns, dataset.columns);
  });

  test("toRows() and toArrow() give each decimal the nearest float", async () => {
    // Number() parses decimal text to the nearest float.
    const nearest = { wide: Number("12345678901234567.8912"), mid: Number("123456789012345.678") };
    const dataset = await Dataset.create([member(data)]);
    const rows = await dataset.toRows();
    assert.deepEqual(rows[1], {
      ...nearest,
      narrow: 1234567.89,
    });
    assert.deepEqual(rows[0], { wide: -0.0001, mid: -1, narrow: null });
    const table = await toArrow(dataset);
    assert.equal(table.getChild("wide")?.get(1), nearest.wide);
    assert.equal(table.getChild("narrow")?.get(2), -0.01);
  });

  test("members that answer the same words are told apart by their sentences", async () => {
    const data = FLOWS;
    const spec = { spec_id: "s2", definition: {} };
    const dataset = await Dataset.create([
      member(data, { parts: ["aid"], sentence: "Aid to Kenya." }),
      member(data, { parts: ["aid"], sentence: "Aid to Ghana.", spec }),
    ]);
    const parts = (await dataset.toRows()).map((row) => row["part"]);
    assert.deepEqual([...new Set(parts)], ["Aid to Kenya.", "Aid to Ghana."]);
  });

  test("a stacked decimal rescales each member's unscaled integers to the stacked scale", async () => {
    const other = new Uint8Array(
      parquetWriteBuffer({
        columnData: [
          { name: "wide", data: [150n] },
          { name: "narrow", data: [7] },
        ],
        schema: [
          { name: "root", num_children: 2 },
          {
            name: "wide",
            repetition_type: "OPTIONAL",
            type: "INT32",
            converted_type: "DECIMAL",
            precision: 10,
            scale: 2,
          },
          { name: "narrow", repetition_type: "OPTIONAL", type: "INT32", converted_type: "INT_8" },
        ],
      }),
    );
    const dataset = await Dataset.create([
      member(data, { parts: ["one"] }),
      member(other, { parts: ["two"], spec: { spec_id: "s2", definition: {} } }),
    ]);
    const expected = {
      part: ["one", "one", "one", "two"],
      wide: [...unscaled.wide, 15000n],
      mid: [...unscaled.mid, null],
      narrow: [...unscaled.narrow, 700n],
    };
    assert.deepEqual(await valuesOf(dataset), expected);
    const written = readSaved(await dataset.toBytes());
    assert.deepEqual(
      Object.fromEntries((await written.stored()).map(({ name, values }) => [name, values])),
      expected,
    );
    assert.deepEqual(written.memberRows, [3, 1]);
    assert.deepEqual((await written.rows()).at(-1), {
      part: "two",
      wide: 1.5,
      mid: null,
      narrow: 7,
    });
  });
});

describe("a dataset of several members", async () => {
  const [health, gdp] = [FLOWS, INDICATOR];
  const gdpSpec = `spec_${"2".repeat(32)}`;
  const dataset = await Dataset.create([
    member(health, { parts: ["health ODA", "education ODA"], sentence: "Health." }),
    member(gdp, { sentence: "GDP.", spec: { spec_id: gdpSpec, definition: {} } }),
  ]);

  test("stacks into one table with the part column first", async () => {
    const rows = await dataset.toRows();
    assert.equal(rows.length, dataset.rowCount);
    assert.equal(dataset.columns[0], "part");
    assert.equal(rows[0]!["part"], "health ODA; education ODA");
    // A member that answers no part is labelled with its sentence.
    assert.equal(rows.at(-1)!["part"], "GDP.");
    // A column only the second member has is null in the first member's rows.
    assert.equal(rows[0]!["observationAbout"], null);
    assert.notEqual(rows.at(-1)!["observationAbout"], null);

    const table = await toArrow(dataset);
    assert.equal(table.numRows, dataset.rowCount);
    assert.deepEqual(
      table.schema.fields.map((field) => field.name),
      dataset.columns,
    );
    assert.equal(table.getChild("part")?.get(table.numRows - 1), "GDP.");
  });

  test("joins the members' sentences and gives each member's file on its own", () => {
    assert.equal(dataset.sentence, "Health. GDP.");
    assert.deepEqual(dataset.memberBytes(1), gdp);
  });

  test("toBytes() writes one Parquet file of the stacked table, with the provenance", async () => {
    const stacked = await dataset.toBytes();
    // The file holds the table's columns in reading order, `part` first, and reads back so.
    assert.deepEqual(
      parquetMetadata(stacked.slice().buffer)
        .schema.slice(1)
        .map((element) => element.name),
      dataset.columns,
    );
    const reread = readSaved(stacked);
    assert.deepEqual(await reread.rows(), await dataset.toRows());
    assert.deepEqual(reread.memberRows, [readParquet(health).rows, readParquet(gdp).rows]);

    const metadata = Object.fromEntries(
      (parquetMetadata(stacked.slice().buffer).key_value_metadata ?? []).map(({ key, value }) => [
        key,
        value,
      ]),
    );
    // A dataset fetched outside an answer saves no `dfo.question`.
    assert.deepEqual(Object.keys(metadata).toSorted(), [
      "dfo.citation",
      "dfo.dataset",
      "dfo.fetched_at",
      "dfo.format_version",
      "dfo.licence",
      "dfo.ref",
      "dfo.retention",
      "dfo.sentence",
      "dfo.sources",
      "dfo.version_files",
      "dfo.version_parts",
    ]);
    assert.equal(metadata["dfo.format_version"], "4");
    assert.equal(metadata["dfo.sentence"], "Health. GDP.");
    const ref = DatasetRef.fromJSON(JSON.parse(metadata["dfo.ref"]!));
    assert.deepEqual(ref.toJSON(), dataset.ref.toJSON());
    const saved = JSON.parse(metadata["dfo.dataset"]!) as Record<string, unknown>;
    assert.deepEqual(Object.keys(saved).toSorted(), [
      "assumptions",
      "complete",
      "departures",
      "held_until",
      "layout_version",
      "member_citations",
      "member_rows",
      "missing",
      "pinned",
      "requested_operations",
      "stale",
      "warnings",
    ]);
    assert.equal(saved["complete"], true);
    assert.equal(saved["layout_version"], "frame");
  });
});

test("a stacked file keeps every column type the members store", async () => {
  const data = new Uint8Array(await readFile(new URL("data/types.parquet", import.meta.url)));
  const dataset = await Dataset.create([
    member(data, { parts: ["one"] }),
    member(data, { parts: ["two"], spec: { spec_id: "s2", definition: {} } }),
  ]);
  const stacked = await dataset.toBytes();
  const original = await decodeStored(datasetTable(dataset));
  const written = await readSaved(stacked).stored();
  assert.deepEqual(written, original);
  assert.equal(written.find((column) => column.name === "big")?.values[2], 2n ** 60n);
  // hyparquet-writer writes the INTEGER logical type in a form pyarrow cannot read, so
  // integers carry the legacy converted type alone.
  const schema = parquetMetadata(stacked.slice().buffer).schema;
  assert.ok(schema.every((element) => element.logical_type?.type !== "INTEGER"));
  assert.equal(schema.find((element) => element.name === "small")?.converted_type, "UINT_8");
});

describe("an empty member beside a member with rows", async () => {
  // The file dev builds for a window before the data starts, every column typed as a string.
  const empty = new Uint8Array(
    await readFile(new URL("data/empty-build.parquet", import.meta.url)),
  );
  const filled = FLOWS;
  const emptySpec = `spec_${"3".repeat(32)}`;
  const dataset = await Dataset.create([
    member(filled, { sentence: "Health." }),
    member(empty, {
      sentence: "No data.",
      spec: {
        spec_id: emptySpec,
        definition: { schema_version: 1, spec_id: emptySpec, identity: {} },
      },
    }),
  ]);
  const alone = await Dataset.create([member(filled)]);

  test("stacks, keeping the empty member and the other member's column types", async () => {
    assert.deepEqual(
      dataset.members.map((entry) => entry.spec.spec_id),
      [`spec_${"0".repeat(32)}`, emptySpec],
    );
    assert.equal(dataset.rowCount, alone.rowCount);
    assert.deepEqual(dataset.columns, ["part", ...alone.columns]);
    const types = (columns: { name: string; type: ColumnType }[]) =>
      columns.filter(({ name }) => name !== "part");
    assert.deepEqual(
      types(await decodeStored(datasetTable(dataset))).map(({ name, type }) => [name, type]),
      types(await decodeStored(datasetTable(alone))).map(({ name, type }) => [name, type]),
    );
  });

  test("an empty member alone keeps its own columns", async () => {
    assert.ok((await Dataset.create([member(empty)])).columns.includes("value"));
  });
});

describe("provenance", async () => {
  const data = FLOWS;
  const manifest = {
    citation: {
      text: "WDI; CRS.",
      sources: [
        {
          ref: "dc:WDI",
          label: "World Development Indicators",
          licence: "CC BY 4.0",
          licence_url: "https://creativecommons.org/licenses/by/4.0/",
          url: "https://data.worldbank.org",
        },
        { ref: "dc:CRS", label: "Creditor Reporting System" },
        { ref: "dc:WDI2", label: "WDI again", licence: "CC BY 4.0" },
      ],
    },
  };
  const fetchedAt = new Date("2026-11-13T09:15:42.678Z");
  const dataset = await Dataset.create([member(data, { manifest })], {
    question: "Aid to Nigeria",
    fetchedAt,
  });

  test("spells each source's licence as Python does, and joins the distinct licences", () => {
    assert.deepEqual(dataset.citation.sources[0], {
      ref: "dc:WDI",
      label: "World Development Indicators",
      licence: "CC BY 4.0",
      licenceUrl: "https://creativecommons.org/licenses/by/4.0/",
      url: "https://data.worldbank.org",
    });
    assert.deepEqual(dataset.citation.sources[1], {
      ref: "dc:CRS",
      label: "Creditor Reporting System",
      licence: null,
      licenceUrl: null,
      url: null,
    });
    assert.equal(dataset.licence, "CC BY 4.0");
  });

  test("keeps the question and the fetch time to the second, and saves both", async () => {
    assert.equal(dataset.question, "Aid to Nigeria");
    assert.equal(dataset.fetchedAt?.toISOString(), "2026-11-13T09:15:42.000Z");
    const metadata = Object.fromEntries(
      (parquetMetadata((await dataset.toBytes()).slice().buffer).key_value_metadata ?? []).map(
        ({ key, value }) => [key, value],
      ),
    );
    assert.equal(JSON.parse(metadata["dfo.question"]!), "Aid to Nigeria");
    assert.equal(JSON.parse(metadata["dfo.fetched_at"]!), "2026-11-13T09:15:42Z");
    assert.equal(metadata["dfo.licence"], "CC BY 4.0");
    const citation = JSON.parse(metadata["dfo.citation"]!) as { sources: unknown[] };
    assert.deepEqual(citation.sources[0], {
      ref: "dc:WDI",
      label: "World Development Indicators",
      licence: "CC BY 4.0",
      licence_url: "https://creativecommons.org/licenses/by/4.0/",
      url: "https://data.worldbank.org",
    });
  });

  test("a pinned copy keeps the question and the fetch time", () => {
    const pinned = pinnedDataset(dataset);
    assert.equal(pinned.question, "Aid to Nigeria");
    assert.deepEqual(pinned.fetchedAt, dataset.fetchedAt);
  });

  test("a dataset with no question has none, and is stamped when it was made", async () => {
    const before = Math.floor(Date.now() / 1000) * 1000;
    const plain = await Dataset.create([member(data)]);
    assert.equal(plain.question, null);
    const fetchedAt = plain.fetchedAt?.getTime() ?? NaN;
    assert.ok(fetchedAt >= before && fetchedAt <= Date.now());
    assert.equal(fetchedAt % 1000, 0);
  });

  test("save(path) writes the file toBytes() returns", async () => {
    installFileWriter(writeDatasetFile);
    const dir = await mkdtemp(join(tmpdir(), "dfo-save-"));
    try {
      const path = join(dir, "aid.parquet");
      await dataset.save(path);
      assert.deepEqual(new Uint8Array(await readFile(path)), await dataset.toBytes());
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });

  test("save(path) refuses where no file writer is installed, naming toBytes()", async () => {
    installFileWriter(undefined);
    try {
      await assert.rejects(dataset.save("aid.parquet"), (error: unknown) => {
        assert.ok(error instanceof InvalidRequestError);
        assert.equal(error.code, "invalid_argument");
        assert.match(error.message, /toBytes\(\)/);
        return true;
      });
    } finally {
      installFileWriter(writeDatasetFile);
    }
  });
});

describe("retention", () => {
  const retained = (...retentions: unknown[]) =>
    Dataset.create(
      retentions.map((retention, index) =>
        member(FLOWS, {
          spec: { spec_id: `spec_${index}`, definition: {} },
          manifest: retention === undefined ? {} : { retention },
        }),
      ),
    );

  test("is held until the earliest member's date, and pinned only when every member is", async () => {
    const dataset = await retained(
      { pinned: false, held_until: "2026-11-18T10:00:00Z" },
      { pinned: false, held_until: "2026-11-02T08:30:00Z" },
      { pinned: true },
    );
    assert.equal(dataset.heldUntil?.toISOString(), "2026-11-02T00:00:00.000Z");
    assert.equal(dataset.pinned, false);
    assert.deepEqual(
      dataset.members.map(({ pinned, heldUntil }) => [pinned, heldUntil?.toISOString() ?? null]),
      [
        [false, "2026-11-18T00:00:00.000Z"],
        [false, "2026-11-02T00:00:00.000Z"],
        [true, null],
      ],
    );
  });

  // The forms of `held_until` both clients read alike, and values both read as unknown; Python's
  // test_held_until_reads_the_date_the_text_writes holds the same rows.
  for (const [heldUntil, expected] of [
    ["2026-11-18", "2026-11-18"],
    ["2026-11-18T10:00:00Z", "2026-11-18"],
    ["2026-11-18T23:30:00-05:00", "2026-11-18"],
    ["2026-11-18T00:30:00+14:00", "2026-11-18"],
    ["2026-11-18T10:00:00.123456789Z", "2026-11-18"],
    ["2026-11-18T10:00:00", "2026-11-18"],
    ["2024-02-29", "2024-02-29"],
    ["2026-02-30", null],
    ["2026-02-30T10:00:00Z", null],
    ["2026-13-01", null],
    ["2026-11-18T25:00:00Z", null],
    ["2026-11-18T23:59:60Z", null],
    ["soon", null],
    [20261118, null],
    ["20261118", null],
    ["2026-11-18T24:00:00Z", null],
    ["2026-11-18T10:00Z", null],
    ["2026-11-18 10:00:00Z", null],
    ["2026-W47-3", null],
    ["2026-11-18T10:00:00+05:60", null],
    ["0050-01-01", "0050-01-01"],
    ["0000-01-01", null],
  ] as const) {
    test(`reads held_until ${JSON.stringify(heldUntil)} as ${String(expected)}`, async () => {
      const dataset = await retained({ pinned: false, held_until: heldUntil });
      const day = (date: Date | null) => date?.toISOString() ?? null;
      const midnight = expected === null ? null : `${expected}T00:00:00.000Z`;
      assert.equal(day(dataset.members[0]!.heldUntil), midnight);
      assert.equal(day(dataset.heldUntil), midnight);
    });
  }

  test("is pinned with no date when every member is pinned", async () => {
    const dataset = await retained({ pinned: true }, { pinned: true });
    assert.equal(dataset.heldUntil, null);
    assert.equal(dataset.pinned, true);
  });

  test("is unknown while the server sends no retention", async () => {
    const dataset = await retained(undefined);
    assert.equal(dataset.heldUntil, null);
    assert.equal(dataset.pinned, false);
    assert.deepEqual(
      dataset.members.map(({ pinned, heldUntil }) => [pinned, heldUntil]),
      [[null, null]],
    );
  });
});

describe("String(dataset)", () => {
  const data = FLOWS;
  const manifest = {
    retention: { pinned: false, held_until: "2026-11-11T09:00:00Z" },
    citation: { text: "WDI.", sources: [{ ref: "dc:WDI", label: "World Development Indicators" }] },
  };

  test("ends with the line that keeps the ref and fetches its newest version later", async () => {
    const dataset = await Dataset.create([member(data, { manifest })]);
    const lines = String(dataset).split("\n");
    assert.deepEqual(lines, [
      "<Dataset A sentence.",
      "  Source: World Development Indicators",
      "  Cite: WDI.",
      `  Version: cv_${"0".repeat(32)} (exact), held until 11 November 2026, not pinned`,
      '  Rows: 3, time_period as text, such as "2022" or "2021/2022"',
      "  Keep: JSON.stringify(data.ref) · newest later: client.fetch(data.ref, { latest: true })>",
    ]);
  });

  test("says when the data is pinned, and how many parts a partial fetch left out", async () => {
    const pinned = { ...manifest, retention: { pinned: true } };
    const gap = { partIndex: 1, part: "GDP", kind: "not_understood", message: "", options: [] };
    const dataset = await Dataset.create([member(data, { manifest: pinned })], {
      missing: [gap as unknown as Gap],
    });
    assert.match(String(dataset), /\(exact\), pinned\n/);
    assert.match(String(dataset), /\n {2}Incomplete: 1 part\(s\) left out\n/);
  });
});

describe("one member", async () => {
  const data = FLOWS;
  const dataset = await Dataset.create([member(data)]);

  test("memberBytes(0) returns a copy of the checked file, unchanged", () => {
    const copy = dataset.memberBytes(0);
    assert.deepEqual(copy, data);
    copy[0] = 0;
    assert.deepEqual(dataset.memberBytes(0), data);
  });

  test("copies input once at construction and keeps an exact input buffer while reading", async () => {
    const raw = data.slice();
    const dataset = await Dataset.create([member(raw)]);
    raw[0] = 0;
    assert.deepEqual(dataset.memberBytes(0), data);

    const exact = readParquet(data);
    assert.equal(exact.buffer, data.buffer);
    const backed = new Uint8Array(data.length + 2);
    backed.set(data, 1);
    const view = backed.subarray(1, data.length + 1);
    assert.notEqual(readParquet(view).buffer, backed.buffer);

    const nodeBuffer = Buffer.from(data);
    const fromBuffer = await Dataset.create([member(nodeBuffer)]);
    nodeBuffer.fill(0);
    assert.deepEqual(fromBuffer.memberBytes(0), data);
    const slicedBuffer = Buffer.from(backed).subarray(1, data.length + 1);
    const parsed = readParquet(slicedBuffer);
    assert.notEqual(parsed.buffer, slicedBuffer.buffer);
    assert.equal(parsed.buffer.byteLength, data.length);
  });

  test("toBytes() writes the member's table with the provenance and no part column", async () => {
    const written = await dataset.toBytes();
    const metadata = Object.fromEntries(
      (parquetMetadata(written.slice().buffer).key_value_metadata ?? []).map(({ key, value }) => [
        key,
        value,
      ]),
    );
    assert.equal(metadata["dfo.format_version"], "4");
    assert.equal(metadata["dfo.left_out"], undefined);
    const reread = await Dataset.create([member(written)]);
    assert.deepEqual(reread.columns, dataset.columns);
    assert.ok(!reread.columns.includes("part"));
    assert.deepEqual(await reread.toRows(), await dataset.toRows());
  });
});

describe("a frame DFO computed, from an old file", () => {
  const RANK = "saved-v1-rank.parquet";
  const linesOf = (data: Dataset): string[] => String(data).split("\n");

  test("prints its steps, left-out series and reading totals as Python's repr does", async () => {
    const data = await oldDataset("chain");
    assert.deepEqual(linesOf(data).slice(1), [
      "  Derived: quotient_of by financingRecipient, then growth by financingRecipient, from 2 " +
        "readings",
      "  Missing data: 3 series left out · data.leftOut",
      "  Party totals left out of the readings: 2 on financingProvider (origin), " +
        "1 on financingRecipient (destination) · data.partyTotalsLeftOut",
      "  Version: ocv_422e3d46d9e05f9ea8027c97c0c2f58b (exact), held until 27 November 2026, " +
        "not pinned",
      // A frame holds time_period as text, which a filter on 2022 would miss.
      '  Rows: 1, time_period as text, such as "2022" or "2021/2022"',
      "  Keep: await data.toBytes()>",
    ]);
    assert.deepEqual(linesOf(await oldDataset("rank")).slice(1, 3), [
      "  Derived: rank by financingRecipient, limit 2, from 1 reading",
      "  Period: 2022, the newest year at least half the series hold",
    ]);
  });

  test("gives each left-out series the file names, printed by its entity", async () => {
    const file = await dataFile("saved-v1-chain.parquet");
    const { series } = JSON.parse(metadataOf(file)["dfo.left_out"]!) as { series: unknown[] };
    const data = await Dataset.fromBytes(file);
    assert.deepEqual(
      data.leftOut.map(({ coordinates, step, side, reason, rows }) => ({
        coordinates: { ...coordinates },
        step: { ...step },
        side,
        reason,
        rows,
      })),
      series,
    );
    assert.equal(
      String(data.leftOut[0]),
      "LeftOutSeries(financingRecipient=country/NGA: growth dropped 1 row from data, " +
        "endpoint_missing)",
    );
    const partial = await Dataset.fromBytes(
      withKeys(file, { "dfo.left_out": { series, complete: false } }),
    );
    assert.ok(
      linesOf(partial).includes("  Missing data: at least 3 series left out · data.leftOut"),
    );
  });

  test("names the totals each reading left out, under the reading's spec id", async () => {
    const data = await oldDataset("chain");
    const [computed] = data.ref.members;
    assert.ok(computed !== undefined && isDerived(computed));
    const [first, second] = computed.roots.map(({ specId }) => specId);
    assert.deepEqual(
      data.partyTotalsLeftOut.map(({ specId, role, roleKey, entities, keptIn }) => [
        specId,
        role,
        roleKey,
        entities,
        keptIn.map(({ timePeriods }) => timePeriods),
      ]),
      [
        [first, "financingProvider", "origin", ["DACCountriesTotal"], []],
        [first, "financingProvider", "origin", ["DACOfficialDonors"], [["1968"]]],
        [second, "financingRecipient", "destination", ["DACCountriesTotal"], []],
      ],
    );
  });

  for (const [name, periods, line] of [
    ["latest", [[0, "2024"]], "Period: 2024, the newest year at least half the series hold"],
    [
      "window",
      [
        [-4, "2020"],
        [0, "2024"],
      ],
      "Period: 2020 to 2024, counted back from 2024, the newest year at least half the series " +
        "hold",
    ],
    [
      "before-latest",
      [[-1, "2023"]],
      "Period: 2023, counted back from 2024, the newest year at least half the series hold",
    ],
  ] as const) {
    test(`counts its period back from the newest year (${name})`, async () => {
      const file = await dataFile(RANK);
      const ref = JSON.parse(metadataOf(file)["dfo.ref"]!) as { members: [object] };
      const resolved = periods.map(([offset, period]) => ({
        anchor: "latest",
        offset,
        rule: "half1",
        period,
      }));
      const members = [{ ...ref.members[0], resolved_periods: resolved }];
      const data = await Dataset.fromBytes(withKeys(file, { "dfo.ref": { ...ref, members } }));
      assert.ok(linesOf(data).includes(`  ${line}`), String(data));
    });
  }
});

test("a dataset of versions leaves nothing out and writes no key that says so", async () => {
  const dataset = await Dataset.create([member(FLOWS)]);
  assert.deepEqual([dataset.leftOut, dataset.partyTotalsLeftOut], [[], []]);
  const metadata = await savedMetadata(dataset);
  assert.equal(metadata["dfo.format_version"], "4");
  for (const key of ["dfo.left_out", "dfo.steps", "dfo.party_totals_left_out"]) {
    assert.equal(metadata[key], undefined, key);
  }
  assert.doesNotMatch(String(dataset), /Derived:|Party totals/);
});

describe("party totals a saved file names as left out", async () => {
  const file = await dataFile("saved-v1-chain.parquet");
  const [{ spec_id: specId }] = JSON.parse(metadataOf(file)["dfo.party_totals_left_out"]!) as [
    { spec_id: string },
  ];
  const holding = (entries: unknown): Promise<Dataset> =>
    Dataset.fromBytes(withKeys(file, { "dfo.party_totals_left_out": entries }));

  const keptIn = [
    { series: { stat_var: "dfo/oda", unit: null }, time_periods: ["1968"] },
    { series: { stat_var: "dfo/oda", unit: "USD" }, time_periods: ["1968", "1969"] },
    { series: { stat_var: "dfo/oda", unit: { b: 1, a: 2 } }, time_periods: ["1968"] },
    { series: { stat_var: "dfo/oda", unit: { a: 3 } }, time_periods: ["\uffff", "\u{10000}"] },
  ];
  const timePeriods = keptIn.map(({ time_periods: periods }) => periods);
  for (const [name, kept, provenance, everyProvenance, keptPeriods] of [
    [
      "a named provenance",
      { provenance: "provenance/OECD_DAC2a" },
      "provenance/OECD_DAC2a",
      false,
      [],
    ],
    ["rows without provenance", { provenance: null }, null, false, []],
    ["every provenance", {}, null, true, []],
    // Units order by their JCS text, and periods by code point.
    [
      "the series that kept them",
      { provenance: "provenance/OECDCRS", kept_in: keptIn },
      "provenance/OECDCRS",
      false,
      timePeriods,
    ],
  ] as const) {
    test(`keep ${name} through toBytes()`, async () => {
      const entry = {
        spec_id: specId,
        role: "financingRecipient",
        entities: ["AfricaTotal"],
        ...kept,
      };
      const dataset = await holding([entry]);
      const [read] = dataset.partyTotalsLeftOut;
      assert.deepEqual(
        [
          read?.provenance,
          read?.everyProvenance,
          read?.keptIn.map(({ timePeriods: periods }) => periods),
        ],
        [provenance, everyProvenance, keptPeriods],
      );
      const metadata = await savedMetadata(dataset);
      assert.deepEqual(JSON.parse(metadata["dfo.party_totals_left_out"]!), [entry]);
    });
  }

  const good = { spec_id: specId, role: "financingProvider", entities: ["DACWorldBank"] };
  const kept = (unit: unknown, periods: readonly unknown[] = ["1968"]) => ({
    series: { stat_var: "dfo/oda", unit },
    time_periods: periods,
  });
  for (const [name, change] of [
    ["no role", { role: undefined }],
    ["no entities", { entities: undefined }],
    ["an entity that is no text", { entities: [1] }],
    ["a provenance that is no text", { provenance: 2 }],
    ["an empty role", { role: "" }],
    ["an empty entity", { entities: ["DACWorldBank", ""] }],
    ["kept_in that is no list", { kept_in: {} }],
    ["an empty kept_in", { kept_in: [] }],
    ["a kept series that is no object", { kept_in: [[]] }],
    ["a kept series with another key", { kept_in: [{ ...kept("USD"), rows: 1 }] }],
    ["a kept series without periods", { kept_in: [{ series: {} }] }],
    ["a series that is no object", { kept_in: [{ series: [], time_periods: ["1968"] }] }],
    ["a cell that is a number", { kept_in: [kept(1)] }],
    ["empty kept periods", { kept_in: [kept("USD", [])] }],
    ["an empty kept period", { kept_in: [kept("USD", [""])] }],
    ["a kept period that is no text", { kept_in: [kept("USD", [1968])] }],
    ["kept periods out of order", { kept_in: [kept("USD", ["1969", "1968"])] }],
    ["a kept period named twice", { kept_in: [kept("USD", ["1968", "1968"])] }],
    // UTF-16 code units put U+10000 before U+FFFF, and code points put it after.
    ["periods in UTF-16 order", { kept_in: [kept("USD", ["\u{10000}", "\uffff"])] }],
    ["a string cell before a null", { kept_in: [kept("USD"), kept(null)] }],
    ["an object cell before a string", { kept_in: [kept({ a: 1 }), kept("USD")] }],
    ["units out of JCS order", { kept_in: [kept({ a: 3 }), kept({ b: 1, a: 2 })] }],
    ["a series named twice", { kept_in: [kept("USD"), kept("USD", ["1969"])] }],
  ] as const) {
    test(`are refused with ${name}`, async () => {
      assert.equal((await holding([good])).partyTotalsLeftOut.length, 1);
      await assert.rejects(holding([{ ...good, ...change }]), {
        name: "FormatError",
        code: "format_invalid",
      });
    });
  }
});

describe("members whose column types differ", () => {
  type Spec = {
    type: string;
    logical?: Record<string, unknown>;
    converted?: "UINT_32" | "UINT_64";
    data: unknown[];
  };
  const file = (columns: Record<string, Spec>): Uint8Array =>
    new Uint8Array(
      parquetWriteBuffer({
        columnData: Object.entries(columns).map(([name, { data }]) => ({ name, data })),
        schema: [
          { name: "root", num_children: Object.keys(columns).length },
          ...Object.entries(columns).map(([name, { type, logical, converted }]) => ({
            name,
            repetition_type: "OPTIONAL" as const,
            type: type as "INT32",
            ...(logical === undefined ? {} : { logical_type: logical as { type: "NULL" } }),
            ...(converted === undefined ? {} : { converted_type: converted }),
          })),
        ],
      }),
    );
  const stamp = (unit: string) => ({ type: "TIMESTAMP", isAdjustedToUTC: true, unit });
  const stacked = () =>
    Dataset.create([
      member(
        file({
          year: { type: "INT32", data: [2020] },
          value: { type: "INT64", data: [7n] },
          at: { type: "INT64", logical: stamp("MILLIS"), data: [1_000n] },
        }),
        { parts: ["one"] },
      ),
      member(
        file({
          year: { type: "INT64", data: [2021n] },
          value: { type: "DOUBLE", data: [0.5] },
          at: { type: "INT64", logical: stamp("MICROS"), data: [2_000_000n] },
        }),
        { parts: ["two"], spec: { spec_id: "s2", definition: {} } },
      ),
    ]);

  test("stack widened as pyarrow widens them", async () => {
    const dataset = await stacked();
    const table = await toArrow(dataset);
    const type = (name: string) => String(table.getChild(name)?.type);
    assert.equal(type("year"), "Int64");
    assert.equal(type("value"), "Float64");
    assert.equal(type("at"), "Timestamp<MICROSECOND, UTC>");
    assert.deepEqual(
      (await dataset.toRows()).map(({ year, value, at }) => [year, value, at]),
      [
        [2020, 7, new Date(1_000)],
        [2021, 0.5, new Date(2_000)],
      ],
    );
    const reread = await Dataset.create([member(await dataset.toBytes())]);
    assert.deepEqual(await reread.toRows(), await dataset.toRows());
    const stored = await decodeStored(datasetTable(reread));
    const typed = (columns: readonly { name: string; type: unknown }[]) =>
      columns
        .map(({ name, type }) => ({ name, type }))
        .toSorted((a, b) => (a.name < b.name ? -1 : 1));
    assert.deepEqual(typed(stored), typed(await decodeStored(datasetTable(dataset))));
    assert.deepEqual(stored.find((column) => column.name === "at")?.values, [
      1_000_000n,
      2_000_000n,
    ]);
  });

  test("read, stack, convert and save list and struct columns, their items widened", async () => {
    const nested = (item: "INT32" | "INT64", tags: unknown[], meta: unknown[]) =>
      new Uint8Array(
        parquetWriteBuffer({
          columnData: [
            { name: "tags", data: tags },
            { name: "meta", data: meta },
          ],
          schema: [
            { name: "root", num_children: 2 },
            { name: "tags", repetition_type: "OPTIONAL", converted_type: "LIST", num_children: 1 },
            { name: "list", repetition_type: "REPEATED", num_children: 1 },
            { name: "element", repetition_type: "OPTIONAL", type: item },
            { name: "meta", repetition_type: "OPTIONAL", num_children: 2 },
            { name: "share", repetition_type: "OPTIONAL", type: "DOUBLE" },
            {
              name: "label",
              repetition_type: "OPTIONAL",
              type: "BYTE_ARRAY",
              converted_type: "UTF8",
            },
          ],
        }),
      );
    const dataset = await Dataset.create([
      member(nested("INT32", [[1, null], null], [{ share: 0.5, label: "a" }, null]), {
        parts: ["one"],
      }),
      member(nested("INT64", [[3n]], [{ share: null, label: "b" }]), {
        parts: ["two"],
        spec: { spec_id: "s2", definition: {} },
      }),
    ]);
    const rows = [
      { part: "one", tags: [1, null], meta: { share: 0.5, label: "a" } },
      { part: "one", tags: null, meta: null },
      { part: "two", tags: [3], meta: { share: null, label: "b" } },
    ];
    assert.deepEqual(await dataset.toRows(), rows);
    const table = await toArrow(dataset);
    assert.equal(String(table.getChild("tags")?.type), "List<Int64>");
    assert.equal(String(table.getChild("meta")?.type), "Struct<{share:Float64, label:Utf8}>");
    assert.deepEqual(
      table
        .toArray()
        .map((row): unknown =>
          JSON.parse(
            JSON.stringify(row, (_, value: unknown) =>
              typeof value === "bigint" ? Number(value) : value,
            ),
          ),
        ),
      rows,
    );
    const reread = await Dataset.create([member(await dataset.toBytes())]);
    assert.deepEqual(await reread.toRows(), rows);
  });

  test("stack struct columns by field name, a field one member lacks null", async () => {
    const struct = (
      fields: [string, "BYTE_ARRAY" | "DOUBLE" | "INT64" | "BOOLEAN"][],
      cell: unknown,
    ) =>
      new Uint8Array(
        parquetWriteBuffer({
          columnData: [{ name: "s", data: [cell] }],
          schema: [
            { name: "root", num_children: 1 },
            { name: "s", repetition_type: "OPTIONAL", num_children: fields.length },
            ...fields.map(([name, type]) => ({
              name,
              repetition_type: "OPTIONAL" as const,
              type,
              ...(type === "BYTE_ARRAY" ? { converted_type: "UTF8" as const } : {}),
            })),
          ],
        }),
      );
    // As Python's test_struct_columns_stack_by_field_name, through pyarrow's promotion.
    const dataset = await Dataset.create([
      member(
        struct(
          [
            ["b", "BYTE_ARRAY"],
            ["a", "INT64"],
          ],
          { b: "x", a: 1n },
        ),
        {
          parts: ["one"],
        },
      ),
      member(
        struct(
          [
            ["a", "DOUBLE"],
            ["c", "BOOLEAN"],
          ],
          { a: 2.5, c: true },
        ),
        {
          parts: ["two"],
          spec: { spec_id: "s2", definition: {} },
        },
      ),
    ]);
    const table = await toArrow(dataset);
    assert.equal(String(table.getChild("s")?.type), "Struct<{b:Utf8, a:Float64, c:Bool}>");
    assert.deepEqual(
      (await dataset.toRows()).map(({ s }) => s),
      [
        { b: "x", a: 1, c: null },
        { b: null, a: 2.5, c: true },
      ],
    );
  });

  test("convert a nested timestamp to Arrow in its stored unit", async () => {
    const data = new Uint8Array(
      parquetWriteBuffer({
        columnData: [{ name: "at", data: [[1_000_001n]] }],
        schema: [
          { name: "root", num_children: 1 },
          { name: "at", repetition_type: "OPTIONAL", converted_type: "LIST", num_children: 1 },
          { name: "list", repetition_type: "REPEATED", num_children: 1 },
          {
            name: "element",
            repetition_type: "OPTIONAL",
            type: "INT64",
            logical_type: { type: "TIMESTAMP", isAdjustedToUTC: true, unit: "MICROS" },
          },
        ],
      }),
    );
    const table = await toArrow(await Dataset.create([member(data)]));
    const at = table.getChild("at");
    assert.equal(String(at?.type), "List<Timestamp<MICROSECOND, UTC>>");
    assert.deepEqual(at?.data[0]?.children[0]?.values, BigInt64Array.from([1_000_001n]));
  });

  test("raise ContractError when a column's types do not widen to one", async () => {
    const flag = file({ year: { type: "BOOLEAN", data: [true] } });
    const year = file({ year: { type: "INT32", data: [2020] } });
    await assert.rejects(
      () =>
        Dataset.create([member(flag), member(year, { spec: { spec_id: "s2", definition: {} } })]),
      { name: "ContractError", code: "contract_violation" },
    );
  });

  for (const [name, data, schema] of [
    [
      "a BSON column",
      [new Uint8Array([0])],
      [{ name: "x", repetition_type: "OPTIONAL", type: "BYTE_ARRAY", converted_type: "BSON" }],
    ],
    [
      "a MAP column",
      [{ k: 1n }],
      [
        { name: "x", repetition_type: "OPTIONAL", converted_type: "MAP", num_children: 1 },
        { name: "key_value", repetition_type: "REPEATED", num_children: 2 },
        { name: "key", repetition_type: "REQUIRED", type: "BYTE_ARRAY", converted_type: "UTF8" },
        { name: "value", repetition_type: "OPTIONAL", type: "INT64" },
      ],
    ],
    [
      "a list of maps",
      [[{ k: 1n }]],
      [
        { name: "x", repetition_type: "OPTIONAL", converted_type: "LIST", num_children: 1 },
        { name: "list", repetition_type: "REPEATED", num_children: 1 },
        { name: "element", repetition_type: "OPTIONAL", converted_type: "MAP", num_children: 1 },
        { name: "key_value", repetition_type: "REPEATED", num_children: 2 },
        { name: "key", repetition_type: "REQUIRED", type: "BYTE_ARRAY", converted_type: "UTF8" },
        { name: "value", repetition_type: "OPTIONAL", type: "INT64" },
      ],
    ],
    [
      "a struct that names a field twice",
      [{ a: 1 }],
      [
        { name: "x", repetition_type: "OPTIONAL", num_children: 2 },
        { name: "a", repetition_type: "OPTIONAL", type: "INT32" },
        { name: "a", repetition_type: "OPTIONAL", type: "INT32" },
      ],
    ],
    // Parquet's backward-compatibility rules make each repeated group below the element, a
    // struct, where hyparquet assembles its one field's values.
    ...(["array", "x_tuple"] as const).map(
      (repeated) =>
        [
          `a legacy list whose repeated group is named ${repeated}`,
          [[1]],
          [
            { name: "x", repetition_type: "OPTIONAL", converted_type: "LIST", num_children: 1 },
            { name: repeated, repetition_type: "REPEATED", num_children: 1 },
            { name: "a", repetition_type: "OPTIONAL", type: "INT32" },
          ],
        ] as const,
    ),
  ] as const) {
    test(`raise ContractError for ${name}, which the client cannot read`, async () => {
      const unreadable = new Uint8Array(
        parquetWriteBuffer({
          columnData: [{ name: "x", data: [...data] }],
          schema: [{ name: "root", num_children: 1 }, ...schema],
        }),
      );
      await assert.rejects(() => Dataset.create([member(unreadable)]), {
        name: "ContractError",
        code: "contract_violation",
      });
    });
  }

  test("raise ContractError when a member's file holds its own part column", async () => {
    const own = file({ part: { type: "BYTE_ARRAY", logical: { type: "STRING" }, data: ["x"] } });
    const year = file({ year: { type: "INT32", data: [2020] } });
    await assert.rejects(
      () =>
        Dataset.create([member(year), member(own, { spec: { spec_id: "s2", definition: {} } })]),
      { name: "ContractError", code: "contract_violation" },
    );
    // One member is not stacked, so its own part column is its data, ordered as any column.
    assert.deepEqual((await Dataset.create([member(own)])).columns, ["part"]);
    const labelled = file({
      year: { type: "INT32", data: [2022, 2020, 2021] },
      part: { type: "BYTE_ARRAY", logical: { type: "STRING" }, data: ["b", "a", "b"] },
    });
    const alone = await Dataset.create([member(labelled)]);
    assert.deepEqual(alone.columns, ["year", "part"]);
    assert.deepEqual(await alone.toRows(), [
      { year: 2020, part: "a" },
      { year: 2021, part: "b" },
      { year: 2022, part: "b" },
    ]);
  });

  test("stacks UINT32 with INT64, converts it to INT64, and saves the widened table", async () => {
    const unsigned = file({ count: { type: "INT32", converted: "UINT_32", data: [2 ** 32 - 1] } });
    const signed = file({ count: { type: "INT64", data: [-1n] } });
    const dataset = await Dataset.create([
      member(unsigned, { parts: ["unsigned"] }),
      member(signed, { parts: ["signed"], spec: { spec_id: "s2", definition: {} } }),
    ]);
    assert.equal(String((await toArrow(dataset)).getChild("count")?.type), "Int64");
    assert.deepEqual(
      (await dataset.toRows()).map(({ count }) => count),
      [2 ** 32 - 1, -1],
    );
    const saved = readSaved(await dataset.toBytes());
    assert.deepEqual(await saved.rows(), await dataset.toRows());
  });

  test("members that share a label keep their own rows, also in the saved file", async () => {
    // Sorting across the two members, as reading them by label would, moves 2021 first.
    const first = file({ year: { type: "INT32", data: [2024, 2022] } });
    const second = file({ year: { type: "INT32", data: [2023, 2021] } });
    const dataset = await Dataset.create([
      member(first, { parts: ["aid"] }),
      member(second, { parts: ["aid"], spec: { spec_id: "s2", definition: {} } }),
    ]);
    const rows = [2022, 2024, 2021, 2023].map((year) => ({ part: "A sentence.", year }));
    assert.deepEqual(await dataset.toRows(), rows);
    const saved = readSaved(await dataset.toBytes());
    assert.deepEqual(await saved.rows(), rows);
    assert.deepEqual(saved.memberRows, [2, 2]);
  });

  test("refuses UINT64 with a signed member while accepting UINT64 alone", async () => {
    const unsigned = file({ count: { type: "INT64", converted: "UINT_64", data: [1n] } });
    const signed = file({ count: { type: "INT64", data: [-1n] } });
    assert.deepEqual((await Dataset.create([member(unsigned)])).columns, ["count"]);
    await assert.rejects(
      () =>
        Dataset.create([
          member(unsigned),
          member(signed, { spec: { spec_id: "s2", definition: {} } }),
        ]),
      { name: "ContractError", code: "contract_violation" },
    );
  });

  test("preserves the UINT64 maximum through Arrow conversion and save", async () => {
    const maximum = (1n << 64n) - 1n;
    const unsigned = file({ count: { type: "INT64", converted: "UINT_64", data: [maximum] } });
    const dataset = await Dataset.create([member(unsigned)]);
    assert.equal((await toArrow(dataset)).getChild("count")?.get(0), maximum);
    const saved = await Dataset.create([member(await dataset.toBytes())]);
    assert.equal((await toArrow(saved)).getChild("count")?.get(0), maximum);
  });
});

describe("widen", () => {
  const int = (bits: 8 | 16 | 32 | 64, signed = true): ColumnType => ({
    kind: "int",
    bits,
    signed,
  });
  const float = (bits: 32 | 64): ColumnType => ({ kind: "float", bits });
  const decimal = (precision: number, scale: number): ColumnType => ({
    kind: "decimal",
    precision,
    scale,
  });
  const stamp = (unit: "MILLIS" | "MICROS" | "NANOS", utc = false): ColumnType => ({
    kind: "timestamp",
    unit,
    utc,
  });
  // Each row is what pyarrow 26's concat_tables(promote_options="permissive") gives the pair.
  const rows: [ColumnType, ColumnType, ColumnType | undefined][] = [
    [{ kind: "null" }, { kind: "bool" }, { kind: "bool" }],
    [int(32), int(64), int(64)],
    [int(8), int(8, false), int(16)],
    [int(16), int(32, false), int(64)],
    [int(64), int(64, false), undefined],
    [int(8, false), int(32, false), int(32, false)],
    [int(16), float(32), float(32)],
    [int(32), float(32), float(64)],
    [int(64), float(64), float(64)],
    [float(32), float(64), float(64)],
    [stamp("MILLIS"), stamp("MICROS"), stamp("MICROS")],
    [stamp("NANOS", true), stamp("MILLIS", true), stamp("NANOS", true)],
    [stamp("MILLIS"), stamp("MILLIS", true), undefined],
    [{ kind: "string" }, { kind: "binary" }, { kind: "binary" }],
    [{ kind: "bool" }, int(8), undefined],
    [{ kind: "date" }, stamp("MILLIS"), undefined],
    [float(64), { kind: "string" }, undefined],
    [decimal(10, 2), decimal(12, 4), decimal(12, 4)],
    [decimal(38, 2), decimal(12, 4), decimal(40, 4)],
    [decimal(76, 0), decimal(10, 5), undefined],
    [decimal(10, 2), int(8), decimal(10, 2)],
    [decimal(10, 2), int(32), undefined],
    [decimal(12, 2), int(32), decimal(12, 2)],
    [decimal(21, 2), int(64), decimal(21, 2)],
    [decimal(21, 2), int(64, false), undefined],
    [decimal(10, 2), float(32), float(32)],
    [decimal(10, 2), float(64), float(64)],
    [decimal(10, 2), { kind: "null" }, decimal(10, 2)],
    [decimal(10, 2), { kind: "bool" }, undefined],
    [decimal(10, 2), { kind: "string" }, undefined],
    [decimal(10, 2), stamp("MILLIS"), undefined],
  ];
  for (const [left, right, expected] of rows) {
    test(`${JSON.stringify(left)} with ${JSON.stringify(right)}`, () => {
      assert.deepEqual(widen(left, right), expected);
      assert.deepEqual(widen(right, left), expected);
    });
  }
});
