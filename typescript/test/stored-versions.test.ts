// `StoredVersions`, its saved form, and the ids a check names. `v2.test.ts` covers the requests.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { describe, test } from "node:test";

import { Ajv2020 } from "ajv/dist/2020.js";
import { parquetWriteBuffer } from "hyparquet-writer";

import { InvalidRequestError } from "../src/core/errors.ts";
import { DatasetRef, FormatError, memberVersion } from "../src/core/ref.ts";
import type { Spec } from "../src/core/ref.ts";
import { Dataset } from "../src/datasets/dataset.ts";
import { specIds, StoredVersions } from "../src/datasets/stored-versions.ts";
import { contractJson } from "./support.ts";

const A = `spec_${"a".repeat(32)}`;
const B = `spec_${"b".repeat(32)}`;
const C = `spec_${"c".repeat(32)}`;
const V1 = `cv_${"1".repeat(32)}`;
const V2 = `cv_${"2".repeat(32)}`;
const OPS = `ops_${"a".repeat(32)}`;

/** The text both clients write for `{A: V1, B: null}`, byte for byte; the Python test pins the
 *  same string. */
const SAVED_TEXT =
  '{"format_version":2,"heads":[' +
  '{"spec_id":"spec_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",' +
  '"content_version":"cv_11111111111111111111111111111111"},' +
  '{"spec_id":"spec_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","content_version":null}]}';

/** The 32-hex spec id of `index`. */
const numbered = (index: number): string => `spec_${index.toString(16).padStart(32, "0")}`;

const spec = (specId: string): Spec => ({
  spec_id: specId,
  definition: { schema_version: 1, spec_id: specId },
});

/** A check holding `heads`, as a saved one reads back. */
const check = (heads: Record<string, string | null>): StoredVersions =>
  StoredVersions.fromJSON({
    format_version: 2,
    heads: Object.entries(heads).map(([spec_id, content_version]) => ({
      spec_id,
      content_version,
    })),
  });

const exampleRef = async (name: string): Promise<DatasetRef> =>
  DatasetRef.fromJSON((await contractJson<{ ref: unknown }>(`refs/${name}.json`)).ref);

test("toJSON writes the saved form sorted, and fromJSON reads it back", async () => {
  const found = check({ [B]: null, [A]: V1 });
  const ajv = new Ajv2020({ strict: false });
  const validate = ajv.compile(await contractJson<object>("stored-versions.schema.json"));
  assert.ok(validate(found.toJSON()), JSON.stringify(validate.errors));
  assert.deepEqual(
    found.toJSON().heads.map((head) => head.spec_id),
    [A, B],
  );
  assert.ok(StoredVersions.fromJSON(JSON.stringify(found)).equals(found));
  assert.equal(String(found), "StoredVersions(2 specs, 1 with a stored version)");
});

test("JSON.stringify writes the text both clients write", () => {
  assert.equal(JSON.stringify(check({ [B]: null, [A]: V1 })), SAVED_TEXT);
});

describe("changedSince names each spec whose head differs", () => {
  const now = check({ [A]: V1, [B]: null });
  const cases: [string, Record<string, string | null>, string[]][] = [
    ["same", { [A]: V1, [B]: null }, []],
    ["other version", { [A]: V2, [B]: null }, [A]],
    ["was null", { [A]: null, [B]: null }, [A]],
    ["now null", { [A]: V1, [B]: V2 }, [B]],
    ["not listed", { [A]: V1 }, [B]],
    ["extra", { [A]: V1, [B]: null, [C]: V1 }, []],
  ];
  for (const [name, built, changed] of cases) {
    test(name, () => {
      assert.deepEqual(now.changedSince(check(built)), changed);
    });
  }
  test("saved text is refused", () => {
    assert.throws(
      () => now.changedSince(JSON.stringify(now) as unknown as StoredVersions),
      (error) =>
        error instanceof InvalidRequestError &&
        error.code === "invalid_argument" &&
        /fromJSON/.test(error.message),
    );
  });
});

test("a check names an ops_ id as it names a spec_ one", () => {
  const found = check({ [OPS]: null, [A]: V1 });
  assert.deepEqual(StoredVersions.fromJSON(JSON.stringify(found)).heads, {
    [OPS]: null,
    [A]: V1,
  });
});

test("a check of /api/v1 is refused, saying to ask again", () => {
  const record = { format_version: 1, heads: [{ spec_id: A, content_version: V1 }] };
  assert.throws(() => StoredVersions.fromJSON(record), {
    name: "FormatError",
    code: "format_invalid",
    pointer: "/format_version",
    message: /\/api\/v1.*client\.storedVersions/s,
  });
});

describe("fromJSON refuses a record that breaks the format", () => {
  const saved = (changes: Record<string, unknown>) => ({
    format_version: 2,
    heads: [
      { spec_id: A, content_version: V1 },
      { spec_id: B, content_version: null },
    ],
    ...changes,
  });
  const cases: [Record<string, unknown>, string][] = [
    [saved({ format_version: 3 }), "/format_version"],
    [saved({ heads: [] }), "/heads"],
    [saved({ extra: 1 }), "/extra"],
    [saved({ heads: [{ spec_id: A }] }), "/heads/0/content_version"],
    [saved({ heads: [{ spec_id: A, content_version: V1, x: 1 }] }), "/heads/0/x"],
    [saved({ heads: [{ spec_id: "spec_A", content_version: null }] }), "/heads/0/spec_id"],
    [
      saved({ heads: [{ spec_id: A, content_version: `ocv_${"1".repeat(32)}` }] }),
      "/heads/0/content_version",
    ],
    [
      saved({
        heads: [
          { spec_id: A, content_version: V1 },
          { spec_id: A, content_version: V2 },
        ],
      }),
      "/heads/1/spec_id",
    ],
  ];
  for (const [record, pointer] of cases) {
    test(pointer, () => {
      assert.throws(
        () => StoredVersions.fromJSON(JSON.stringify(record)),
        (error) =>
          error instanceof FormatError &&
          error.code === "format_invalid" &&
          error.pointer === pointer,
      );
    });
  }
});

test("specIds reads each spec once, sorted", async () => {
  const ref = await exampleRef("ref-derived-member");
  const [computed] = memberVersion(ref.members[0]!);
  assert.deepEqual(specIds([spec(B), ref, spec(OPS), spec(B)]), [computed, OPS, B].sort());
});

test("a Dataset names the specs its ref names", async () => {
  const bytes = await readFile(new URL("data/saved-typescript.parquet", import.meta.url));
  const data = await Dataset.fromBytes(new Uint8Array(bytes));
  const expected = [
    "spec_7a02b6facd2dc17b5d0d7c35c11bf5d2",
    "spec_b5673e60c045b10f8beeed2ce50dbd18",
  ];
  assert.deepEqual(specIds([data]), expected);
  assert.deepEqual(specIds([data.ref]), expected);
});

test("a Dataset that names no version is refused", async () => {
  const { metadata } = await contractJson<{ metadata: Record<string, string> }>(
    "saved-files/saved-minimal.json",
  );
  const bytes = parquetWriteBuffer({
    columnData: [{ name: "value", data: [] }],
    schema: [
      { name: "root", num_children: 1 },
      { name: "value", type: "INT64", repetition_type: "OPTIONAL" },
    ],
    kvMetadata: Object.entries(metadata).map(([key, value]) => ({ key, value })),
  });
  const data = await Dataset.fromBytes(new Uint8Array(bytes));
  assert.throws(
    () => specIds([data]),
    (error) => error instanceof InvalidRequestError && error.code === "ref_unavailable",
  );
});

test("a check names 64 specs and refuses 65", () => {
  const specs = Array.from({ length: 65 }, (_, index) => spec(numbered(index)));
  assert.equal(specIds(specs.slice(0, 64)).length, 64);
  assert.throws(
    () => specIds(specs),
    (error) => error instanceof InvalidRequestError && error.code === "invalid_argument",
  );
});

describe("a target that names no spec id is refused", () => {
  const cases: [string, unknown][] = [
    ["spec, bad id", spec("spec_A")],
    ["spec, null id", { spec_id: null, definition: {} }],
    ["spec, undefined id", { spec_id: undefined, definition: {} }],
  ];
  for (const [name, target] of cases) {
    test(name, () => {
      assert.throws(
        () => specIds([target]),
        (error) =>
          error instanceof InvalidRequestError &&
          error.code === "invalid_argument" &&
          !/undefined/.test(error.message),
      );
    });
  }
});

describe("specIds refuses what is not an array of targets", () => {
  const cases: [string, unknown][] = [
    ["one target", spec(A)],
    ["text", A],
    ["an id", [A]],
    ["null", [null]],
  ];
  for (const [name, targets] of cases) {
    test(name, () => {
      assert.throws(
        () => specIds(targets),
        (error) => error instanceof InvalidRequestError && error.code === "invalid_argument",
      );
    });
  }
});
