import assert from "node:assert/strict";
import { readdir } from "node:fs/promises";
import { describe, test } from "node:test";

import { Ajv2020 } from "ajv/dist/2020.js";

import { FormatError } from "../src/core/ref.ts";
import { Dataset, pinnedDataset, Provenance } from "../src/datasets/dataset.ts";
import type { ProvenanceJson } from "../src/datasets/dataset.ts";
import type { Gap } from "../src/search/answer.ts";
import { GAP_KINDS } from "../src/generated/actions.ts";
import { FLOWS, member, oldDataset, savedMetadata } from "./datasets.ts";
import { contractJson } from "./support.ts";

type ProvenanceRecord = {
  name: string;
  provenance: unknown;
  expect?: "accept";
  error?: { by: "schema" } | { by: "rule"; reason: string };
};

const records = async (): Promise<ProvenanceRecord[]> => {
  const names = (await readdir(new URL("../../contract/provenance/", import.meta.url))).filter(
    (name) => name.endsWith(".json"),
  );
  assert.ok(names.length > 0, "the contract holds no provenance records");
  return Promise.all(names.map((name) => contractJson<ProvenanceRecord>(`provenance/${name}`)));
};

/** The provenance schema, with the schemas it refers to by `$id`. Of the scenario schema it takes
 *  the gap kinds alone, given here as the client's own with `unknown`. */
async function validator(): Promise<(value: unknown) => boolean> {
  const ajv = new Ajv2020({ strict: false, allErrors: true });
  ajv.addSchema(await contractJson<object>("dataset-ref.schema.json"));
  const schema = await contractJson<{ $id: string }>("provenance.schema.json");
  ajv.addSchema(await contractJson<object>("actions.schema.json"));
  ajv.addSchema({
    $id: new URL("scenario.schema.json", schema.$id).href,
    $defs: { gap_kind: { enum: [...GAP_KINDS, "unknown"] } },
  });
  const validate = ajv.compile(schema);
  return (value) => {
    const valid = validate(value);
    assert.ok(valid, JSON.stringify(validate.errors));
    return valid;
  };
}

/** A node of the provenance schema, as far as `named` walks it. */
type SchemaNode = {
  $ref?: string;
  $defs?: Record<string, SchemaNode>;
  properties?: Record<string, SchemaNode>;
  items?: SchemaNode;
};

/** `record` with only the keys the schema names, in every object it holds but the ref, which
 *  follows its own schema, as a reader writes it back. */
async function named(record: unknown): Promise<unknown> {
  const root = await contractJson<SchemaNode>("provenance.schema.json");
  const walk = (value: unknown, node: SchemaNode): unknown => {
    const local = node.$ref?.startsWith("#/$defs/") ? root.$defs?.[node.$ref.slice(8)] : node;
    const schema = local ?? node;
    if (Array.isArray(value)) {
      const items = schema.items;
      return items === undefined ? value : value.map((item) => walk(item, items));
    }
    // The client names two more members of a source than the schema does.
    const properties =
      schema.properties !== undefined && "licence_url" in schema.properties
        ? { ...schema.properties, publisher: {}, attribution: {} }
        : schema.properties;
    if (value === null || typeof value !== "object" || properties === undefined) return value;
    return Object.fromEntries(
      Object.entries(value)
        .filter(([key]) => Object.hasOwn(properties, key))
        .map(([key, item]) => [key, walk(item, properties[key]!)]),
    );
  };
  return walk(record, root);
}

describe("the contract's provenance examples", async () => {
  for (const record of await records()) {
    test(record.name, async () => {
      if (record.expect === "accept") {
        const text = JSON.stringify(record.provenance);
        const read = Provenance.fromJSON(text);
        assert.deepEqual(read.toJSON(), await named(record.provenance));
        assert.ok(read.equals(Provenance.fromJSON(record.provenance)));
        return;
      }
      assert.throws(
        () => Provenance.fromJSON(JSON.stringify(record.provenance)),
        (error: unknown) => {
          assert.ok(error instanceof FormatError);
          if (record.error?.by === "rule") assert.equal(error.reason, record.error.reason);
          return true;
        },
      );
    });
  }
});

/** A dataset of two versions, with retention, warnings and a question, and the parts a partial
 *  fetch left out when `missing` names any. */
function twoMembers({ missing }: { missing?: readonly Gap[] } = {}): Promise<Dataset> {
  const version = (index: number, manifest: Record<string, unknown>) =>
    member(FLOWS, {
      spec: { spec_id: `spec_${String(index).repeat(32)}`, definition: {} },
      sentence: `Sentence ${index}.`,
      contentVersion: `cv_${String(index).repeat(32)}`,
      manifest,
    });
  const citation = (label: string) => ({
    text: `${label} (2026)`,
    sources: [{ ref: `dc:${label}`, label, licence: "CC BY 4.0" }],
  });
  return Dataset.create(
    [
      version(1, {
        citation: citation("WDI"),
        retention: { pinned: false, held_until: "2026-11-27T00:00:00Z" },
        warnings: [
          { code: "slot_defaulted", severity: "warn", message: "Every aid type." },
          {
            code: "date_coverage_partial",
            severity: "info",
            message: "Some years.",
            spec_id: `spec_${"1".repeat(32)}`,
          },
        ],
      }),
      version(2, { citation: citation("CRS"), retention: { pinned: true } }),
    ],
    {
      question: "Aid to Nigeria",
      fetchedAt: new Date("2026-11-13T09:15:42Z"),
      ...(missing === undefined ? {} : { missing }),
    },
  );
}

/** An old dataset of one member with a part left out, and one whose gap awaits a choice of place,
 *  whose options name the ambiguous wording they settle by `entityChoice`. */
const partialAnswer = () => oldDataset("partial-answer");
const placeChoice = () => oldDataset("place-choice");

/** The facts a saved file holds of a dataset, in the provenance record's shape. */
function provenanceOfFile(metadata: Record<string, string | undefined>): ProvenanceJson {
  const saved = JSON.parse(metadata["dfo.dataset"]!) as Record<string, unknown>;
  const ref = JSON.parse(metadata["dfo.ref"]!) as NonNullable<ProvenanceJson["ref"]>;
  // A version member's digest and sentence stand beside the ref.
  const files = JSON.parse(metadata["dfo.version_files"] ?? "[]") as {
    digest: string;
    sentence: string;
  }[];
  const parts = JSON.parse(metadata["dfo.version_parts"] ?? "[]") as string[][];
  const citations = saved["member_citations"] as ProvenanceJson["members"][number]["citation"][];
  const retention = JSON.parse(metadata["dfo.retention"]!) as Pick<
    ProvenanceJson["members"][number],
    "pinned" | "held_until"
  >[];
  return {
    format_version: 1,
    sentence: metadata["dfo.sentence"]!,
    citation: JSON.parse(metadata["dfo.citation"]!) as ProvenanceJson["citation"],
    fetched_at: JSON.parse(metadata["dfo.fetched_at"]!) as string,
    question:
      metadata["dfo.question"] === undefined
        ? null
        : (JSON.parse(metadata["dfo.question"]) as string),
    ref,
    pinned: saved["pinned"] as boolean,
    held_until: saved["held_until"] as string | null,
    warnings: saved["warnings"] as ProvenanceJson["warnings"],
    complete: saved["complete"] as boolean,
    missing: saved["missing"] as ProvenanceJson["missing"],
    members: ref.members.map((member, index) => ({
      ...("dataset" in member
        ? {
            spec_id: member.dataset,
            content_version: member.version,
            digest: files[index]!.digest,
            parts: parts[index] ?? [],
            sentence: files[index]!.sentence,
          }
        : {
            spec_id: member.spec.spec_id,
            content_version: member.content_version,
            digest: member.artifact.digest,
            parts: member.parts,
            sentence: member.sentence,
          }),
      citation: citations[index]!,
      ...retention[index]!,
    })),
  };
}

describe("a dataset's provenance", async () => {
  const valid = await validator();
  for (const [name, make] of [
    ["two members", twoMembers],
    ["an old derived member", () => oldDataset("chain")],
    ["an old partial answer", partialAnswer],
    ["an old choice of place", placeChoice],
  ] as const) {
    test(`of ${name} meets the schema, reads back, and agrees with the saved file`, async () => {
      const dataset = await make();
      const record = dataset.provenance.toJSON();
      valid(record);
      // A pipeline stores the record as JSON text and reads it back.
      const text = JSON.stringify(dataset.provenance);
      assert.equal(text, JSON.stringify(record));
      assert.deepEqual(Provenance.fromJSON(text).toJSON(), record);
      assert.ok(Provenance.fromJSON(JSON.parse(text)).equals(dataset.provenance));
      assert.deepEqual(provenanceOfFile(await savedMetadata(dataset)), record);
      assert.ok(dataset.provenance.ref?.equals(dataset.ref));
      // A gap reads back as the live one, each option's place group included.
      assert.deepEqual(Provenance.fromJSON(text).missing, dataset.missing);
      assert.deepEqual((await Dataset.fromBytes(await dataset.toBytes())).missing, dataset.missing);
    });
  }

  test("names each member's retention, the question and the fetch time", async () => {
    const record = (await twoMembers()).provenance.toJSON();
    assert.equal(record.fetched_at, "2026-11-13T09:15:42Z");
    assert.equal(record.held_until, "2026-11-27");
    assert.equal(record.pinned, false);
    assert.deepEqual(
      record.members.map(({ pinned, held_until }) => [pinned, held_until]),
      [
        [false, "2026-11-27"],
        [true, null],
      ],
    );
    assert.equal(record.question, "Aid to Nigeria");
    // A manifest warning keeps the spec it names, as Python records it.
    assert.deepEqual(
      record.warnings.map((warning) => warning.spec_id),
      [null, `spec_${"1".repeat(32)}`],
    );
  });

  test("of a partial dataset states what it left out", async () => {
    const left = (await partialAnswer()).missing;
    const [complete, partial] = [await twoMembers(), await twoMembers({ missing: left })];
    const record = partial.provenance.toJSON();
    assert.deepEqual(
      [record.complete, record.missing.map((gap) => gap.kind)],
      [false, ["not_understood"]],
    );
    assert.deepEqual(complete.provenance.toJSON().missing, []);
    assert.ok(!partial.provenance.equals(complete.provenance));
    const read = Provenance.fromJSON(JSON.stringify(record));
    assert.deepEqual([read.complete, read.missing], [partial.complete, partial.missing]);
  });

  test("prints its sentence, members and fetch time", async () => {
    assert.equal(
      String((await twoMembers()).provenance),
      "Provenance(Sentence 1. Sentence 2., 2 members, fetched 13 November 2026 09:15 UTC)",
    );
  });
});

describe("Provenance.equals", async () => {
  const provenance = (await twoMembers()).provenance;

  test("holds for the same facts and fails on another member's retention", () => {
    const record = provenance.toJSON();
    assert.ok(provenance.equals(Provenance.fromJSON(JSON.stringify(record))));
    assert.ok(!provenance.equals(record));
    const later = { ...record.members[0]!, held_until: "2026-11-28" };
    const moved = { ...record, held_until: "2026-11-28", members: [later, record.members[1]!] };
    assert.ok(!provenance.equals(Provenance.fromJSON(moved)));
  });
});

describe("a pinned dataset", () => {
  test("pins every member", async () => {
    const pinned = pinnedDataset(await twoMembers());
    assert.deepEqual(
      pinned.members.map(({ pinned, heldUntil }) => [pinned, heldUntil]),
      [
        [true, null],
        [true, null],
      ],
    );
    assert.ok(Provenance.fromJSON(JSON.stringify(pinned.provenance)).equals(pinned.provenance));
  });
});

describe("Provenance.fromJSON ignores a key the format does not name", () => {
  test("at the top level and in a member", async () => {
    const provenance = (await twoMembers()).provenance;
    const record = provenance.toJSON();
    const added = {
      ...record,
      release: "2026-11",
      members: [{ ...record.members[0]!, release: { name: "2026-11" } }, record.members[1]!],
    };
    assert.ok(Provenance.fromJSON(JSON.stringify(added)).equals(provenance));
  });

  test("in a missing part", async () => {
    const provenance = (await partialAnswer()).provenance;
    const record = provenance.toJSON();
    const added = {
      ...record,
      missing: record.missing.map((gap) => ({ ...gap, source: "OECD" })),
    };
    assert.deepEqual(Provenance.fromJSON(added).toJSON(), record);
  });

  test("in a citation, its sources and a warning", async () => {
    const provenance = (await twoMembers()).provenance;
    const record = provenance.toJSON();
    const [first, second] = record.members;
    const added = {
      ...record,
      citation: {
        ...record.citation,
        doi: "10.1787/x",
        sources: record.citation.sources.map((source) => ({ ...source, edition: "2026" })),
      },
      warnings: record.warnings.map((warning) => ({ ...warning, url: "u" })),
      members: [{ ...first!, citation: { ...first!.citation, doi: "10.1787/x" } }, second!],
    };
    assert.deepEqual(Provenance.fromJSON(added).toJSON(), record);
  });
});

describe("Provenance.fromJSON refuses", async () => {
  const record = (await twoMembers()).provenance.toJSON();
  const [first, second] = record.members;
  const partial = (await partialAnswer()).provenance.toJSON();
  for (const [name, value, pointer] of [
    ["text that is not JSON", "{", ""],
    ["a value that is not an object", [], ""],
    ["a later format", { ...record, format_version: 2 }, "/format_version"],
    ["a pinned flag that is not a boolean", { ...record, pinned: "no" }, "/pinned"],
    [
      "a member's pinned flag that is not a boolean",
      { ...record, members: [{ ...first!, pinned: "no" }, second] },
      "/members/0/pinned",
    ],
    [
      "a member's day that does not exist",
      { ...record, members: [{ ...first!, held_until: "2026-02-30" }, second] },
      "/members/0/held_until",
    ],
    [
      "a member without held_until",
      { ...record, members: [{ ...first!, held_until: undefined }, second] },
      "/members/0/held_until",
    ],
    ["a pinned flag the members do not share", { ...record, pinned: true }, "/pinned"],
    [
      "a held_until that is not the members' earliest",
      { ...record, members: [{ ...first!, held_until: "2026-12-30" }, second] },
      "/held_until",
    ],
    ["a fetch time in another form", { ...record, fetched_at: "13 November 2026" }, "/fetched_at"],
    ["a day that does not exist", { ...record, held_until: "2026-02-30" }, "/held_until"],
    ["a ref with no members", { ...record, ref: { ...record.ref, members: [] } }, "/ref/members"],
    [
      "a member that differs from its ref member",
      { ...record, members: [{ ...first!, content_version: `cv_${"9".repeat(32)}` }, second] },
      "/members/0/content_version",
    ],
    [
      "an old member that differs from its ref member",
      { ...partial, members: [{ ...partial.members[0]!, parts: [] }] },
      "/members/0/parts",
    ],
    ["a complete flag that is not a boolean", { ...record, complete: "no" }, "/complete"],
    ["a complete record with a part missing", { ...partial, complete: true }, "/complete"],
    ["an incomplete record with no part missing", { ...partial, missing: [] }, "/complete"],
    ["a missing list that is not a list", { ...record, missing: {} }, "/missing"],
    [
      "a missing part of no gap kind",
      { ...partial, missing: [{ ...partial.missing[0]!, kind: "gone" }] },
      "/missing/0/kind",
    ],
  ] as const) {
    test(name, () => {
      assert.throws(
        () => Provenance.fromJSON(typeof value === "string" ? value : JSON.stringify(value)),
        (error: unknown) => {
          assert.ok(error instanceof FormatError);
          assert.equal(error.reason, "format_invalid");
          assert.equal(error.pointer, pointer);
          return true;
        },
      );
    });
  }
});
