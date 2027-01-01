// The answer format, which both clients write and read: `answer.toJSON()` and `Answer.fromJSON`.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { Answer } from "../src/search/answer.ts";
import { Client } from "../src/client.ts";
import { FormatError } from "../src/core/ref.ts";
import { isRecord } from "../src/core/json.ts";
import { IncompleteAnswerError } from "../src/core/errors.ts";
import { json, mockFetch, recordedV2 } from "./support.ts";

const TRACE = "7f3c0a5be2d94e1c8a6f0b2d4e6a8c10";
const QUESTION = "Germany's ODA and GNI from 2015 to 2022";
const body = await recordedV2("search-two-parts-candidates.json");
const SAVED = JSON.stringify({
  format_version: 4,
  question: QUESTION,
  answer: { ...body, trace_id: TRACE },
});

/** A client that answers `replies` alone. */
const clientOf = (...replies: Parameters<typeof mockFetch>): Client =>
  new Client({ apiKey: false, fetch: mockFetch(...replies).fetch });

const searched = (): Promise<Answer> =>
  clientOf(json(body, 200, { "x-dfo-trace-id": TRACE })).search(QUESTION);

describe("the answer format", () => {
  test("an answer writes its question, body and trace id, and reads back to itself", async () => {
    assert.deepEqual(JSON.parse(JSON.stringify(await searched())), JSON.parse(SAVED));
    const revived = Answer.fromJSON(SAVED, clientOf());
    assert.deepEqual(revived.raw, body);
    assert.deepEqual(revived.toJSON(), JSON.parse(SAVED));
  });

  test("a revived answer keeps its question, sentence, gaps and trace id", async () => {
    const answer = await searched();
    const revived = Answer.fromJSON(JSON.stringify(answer), clientOf());
    assert.equal(revived.question, answer.question);
    assert.equal(revived.sentence, answer.sentence);
    assert.equal(String(revived), String(answer));
    const read = (held: Answer) =>
      held.gaps.map(({ partIndex, kind, message, options }) => ({
        partIndex,
        kind,
        message,
        options: options.map((option) =>
          option.kind === "candidate" ? { ...option, spec: option.spec.spec_id } : option,
        ),
      }));
    assert.deepEqual(read(revived), read(answer));
    assert.ok(answer.traceId !== null);
    assert.equal(revived.traceId, answer.traceId);
    await assert.rejects(revived.fetch(), (error: unknown) => {
      assert.ok(error instanceof IncompleteAnswerError);
      assert.equal(error.traceId, answer.traceId);
      return true;
    });
  });

  const parsed = (): Record<string, unknown> => JSON.parse(SAVED) as Record<string, unknown>;
  /** The saved answer as an answer to a search by codes. */
  const withCodes = (codes: unknown): Record<string, unknown> => ({ ...parsed(), codes });

  for (const [name, codes, read] of [
    ["trimmed", [" DT.TDS.MLAT.CD\ufeff", "DT.TDS.BLAT.CD"], ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"]],
    ["null for a part checked against none", [null, "DT.TDS.BLAT.CD"], [null, "DT.TDS.BLAT.CD"]],
    [
      "one code for two parts",
      ["DT.TDS.MLAT.CD", " DT.TDS.MLAT.CD"],
      ["DT.TDS.MLAT.CD", "DT.TDS.MLAT.CD"],
    ],
  ] as const) {
    test(`reads codes back one per part, ${name}`, () => {
      const written = Answer.fromJSON(JSON.stringify(withCodes(codes)), clientOf()).toJSON();
      assert.deepEqual(written.codes, read);
    });
  }

  for (const version of [1, 2, 3]) {
    test(`refuses format ${version}, an answer from /api/v1, saying to ask again`, () => {
      const saved = { format_version: version, question: "aid", answer: { kind: "resolution" } };
      assert.throws(() => Answer.fromJSON(saved, clientOf()), {
        name: "FormatError",
        reason: "format_invalid",
        pointer: "/format_version",
        message: /\/api\/v1.*ask the question again/,
      });
    });
  }

  test("writes JSON that a change leaves the answer apart from", () => {
    const revived = Answer.fromJSON(SAVED, clientOf());
    const before = JSON.stringify(revived.raw);
    const written = revived.toJSON() as unknown as { answer: { parts: Record<string, unknown>[] } };
    for (const part of written.answer.parts) {
      for (const value of Object.values(part)) {
        if (isRecord(value)) value["edited"] = true;
        if (Array.isArray(value)) value.reverse();
      }
    }
    assert.equal(JSON.stringify(revived.raw), before);
  });

  const refusals: [string, () => unknown, string][] = [
    ["text that is not JSON", () => "{", ""],
    ["a value that is not an object", () => [parsed()], ""],
    ["a missing member", () => ({ ...parsed(), question: undefined }), "/question"],
    ["a member the format does not name", () => ({ ...parsed(), extra: 1 }), "/extra"],
    ["a question that is not a string", () => ({ ...parsed(), question: 5 }), "/question"],
    ["an answer that is not an object", () => ({ ...parsed(), answer: [] }), "/answer"],
    ["another format version", () => ({ ...parsed(), format_version: 5 }), "/format_version"],
    ["codes that are not an array", () => withCodes("DT.TDS.MLAT.CD"), "/codes"],
    ["codes short of the parts", () => withCodes(["DT.TDS.MLAT.CD"]), "/codes"],
    ["a blank code", () => withCodes(["DT.TDS.MLAT.CD", " "]), "/codes"],
    ["a code only a byte order mark", () => withCodes(["DT.TDS.MLAT.CD", "\ufeff"]), "/codes"],
    ["a code that is not a string", () => withCodes([1, "DT.TDS.MLAT.CD"]), "/codes"],
    ["null codes", () => withCodes(null), "/codes"],
  ];
  for (const [name, value, pointer] of refusals) {
    test(`refuses ${name} as format_invalid`, () => {
      const given = value();
      const json = typeof given === "string" ? given : JSON.stringify(given);
      assert.throws(
        () => Answer.fromJSON(json, clientOf()),
        (error: unknown) => {
          assert.ok(error instanceof FormatError);
          assert.equal(error.reason, "format_invalid");
          assert.equal(error.pointer, pointer);
          return true;
        },
      );
    });
  }

  test("checks the body as a fresh Search response, with its trace id", () => {
    const value = parsed();
    const body = value["answer"] as { parts: Record<string, unknown>[]; trace_id: string };
    delete body.parts[1]!["status"];
    assert.throws(() => Answer.fromJSON(value, clientOf()), {
      name: "ContractError",
      code: "contract_violation",
      pointer: "/parts/1/status",
      traceId: body.trace_id,
    });
  });

  test("reads a trace id that is not an HTTP token as none", async () => {
    const value = parsed();
    (value["answer"] as Record<string, unknown>)["trace_id"] = "x\u001b[31mRED\nINJECTED line";
    const revived = Answer.fromJSON(value, clientOf());
    assert.equal(revived.traceId, null);
    await assert.rejects(revived.fetch(), (error: unknown) => {
      assert.ok(error instanceof IncompleteAnswerError);
      assert.equal(error.traceId, null);
      assert.match(error.message, /\n\[answer_incomplete\]$/);
      return true;
    });
  });

  test("refuses a client that is not a Client", () => {
    assert.throws(() => Answer.fromJSON(SAVED, {} as never), {
      name: "InvalidRequestError",
      code: "invalid_argument",
    });
  });
});
