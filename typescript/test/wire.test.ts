// Type-level checks on the generated wire types; `pnpm typecheck` fails when one breaks.
import assert from "node:assert/strict";
import { test } from "node:test";

import { isKnownPart, PART_STATUSES } from "../src/core/parts.ts";
import type { DefinitePart, Part } from "../src/core/parts.ts";
import type { KnownPart, PartDefinite, UnknownPart, Warning } from "../src/wire.ts";
import type { Part as WirePart } from "../src/wire.ts";

/** Compiles only when the two types are the same. */
// eslint-disable-next-line @typescript-eslint/no-unnecessary-type-parameters -- a type-level proof
function sameType<A, B extends A>(...proof: A extends B ? [] : [never]): void {
  assert.equal(proof.length, 0);
}

function describePart(part: Part): string {
  if (!isKnownPart(part)) {
    sameType<typeof part, UnknownPart>();
    return part.status;
  }
  switch (part.status) {
    case "definite":
      sameType<typeof part, DefinitePart>();
      return part.spec.spec_id;
    case "candidates":
      return `${String(part.candidates.specs.length)} readings`;
    case "no_data":
      return part.no_data.reason;
    case "unsupported":
      return part.unsupported.code;
  }
}

test("a part of a status this release does not know is an UnknownPart", () => {
  const parts: Part[] = [
    { status: "status_from_a_newer_server" },
    { status: "unsupported", unsupported: { code: "capability_unavailable" } },
  ];
  assert.deepEqual(parts.map(describePart), [
    "status_from_a_newer_server",
    "capability_unavailable",
  ]);
  assert.deepEqual(PART_STATUSES, ["definite", "candidates", "no_data", "unsupported"]);
});

const SPEC = { spec_id: "spec_a", definition: { spec_id: "spec_a", identity: {} }, resolved: {} };

test("isKnownPart needs the members the client checks for the part's status", () => {
  const cases: [string, Record<string, unknown>, boolean][] = [
    ["definite", { status: "definite", spec: SPEC }, true],
    ["definite without a spec", { status: "definite" }, false],
    [
      "definite spec without resolved",
      { status: "definite", spec: { ...SPEC, resolved: null } },
      false,
    ],
    [
      "definite spec without an identity",
      { status: "definite", spec: { ...SPEC, definition: { spec_id: "spec_a" } } },
      false,
    ],
    ["candidates", { status: "candidates", candidates: { specs: [SPEC] } }, true],
    ["candidates without specs", { status: "candidates", candidates: {} }, false],
    [
      "candidates with a spec lacking its id",
      { status: "candidates", candidates: { specs: [SPEC, { ...SPEC, spec_id: 7 }] } },
      false,
    ],
    ["no_data", { status: "no_data", no_data: { reason: "no_match" } }, true],
    ["no_data with a reason not a string", { status: "no_data", no_data: { reason: 3 } }, false],
    [
      "unsupported",
      { status: "unsupported", unsupported: { code: "capability_unavailable" } },
      true,
    ],
    ["unsupported without a code", { status: "unsupported", unsupported: { detail: "x" } }, false],
    ["a status this release does not know", { status: "toString" }, false],
  ];
  for (const [name, part, known] of cases) {
    assert.equal(isKnownPart({ status: "", ...part }), known, name);
  }
});

test("a wire part joins the four statuses with UnknownPart, and string enums stay open", () => {
  sameType<WirePart, KnownPart | UnknownPart>();
  sameType<Extract<KnownPart, { status: "definite" }>, PartDefinite>();
  const severity: Warning["severity"] = "severity_from_a_newer_server";
  assert.ok(severity);
});
