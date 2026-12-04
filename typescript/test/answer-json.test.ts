// The answer format: `answer.toJSON()` and `Answer.fromJSON`. The fixture under test/data is
// the format the Python client reads and writes too.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { describe, test } from "node:test";

import { Answer } from "../src/search/answer.ts";
import { answerJson } from "../src/search/answer-json.ts";
import { clientOver } from "../src/client.ts";
import { FormatError } from "../src/core/ref.ts";
import { isRecord } from "../src/core/json.ts";
import { IncompleteAnswerError } from "../src/core/errors.ts";
import { replay, scenario, stepOf } from "./replay.ts";
import type { Scenario } from "./replay.ts";

const FIXTURE = "answer-choose-candidate-two-parts.json";
const fixture = await readFile(new URL(`data/${FIXTURE}`, import.meta.url), "utf8");
const record = await scenario("choose-candidate-two-parts");

/** A client that answers from the scenario's exchanges from `from` on. */
const clientFrom = (from: number, of: Scenario = record) => {
  const replayed = replay({ ...of, exchanges: of.exchanges.slice(from) });
  return { client: clientOver(replayed.transport), remaining: replayed.remaining };
};

/** The scenario's answer, read from its recorded Search response. */
async function searched(): Promise<Answer> {
  const { client } = clientFrom(0, { ...record, exchanges: record.exchanges.slice(0, 1) });
  return client.search(stepOf(record, 0, "search").question);
}

describe("the answer format", () => {
  test(`the recorded answer writes ${FIXTURE}, and the fixture reads back to itself`, async () => {
    const answer = await searched();
    assert.deepEqual(JSON.parse(JSON.stringify(answer)), JSON.parse(fixture));
    const { client } = clientFrom(1);
    assert.deepEqual(Answer.fromJSON(fixture, client).toJSON(), JSON.parse(fixture));
  });

  test("a revived fixture chooses and fetches as the recorded answer does", async () => {
    const { client, remaining } = clientFrom(1);
    const revived = Answer.fromJSON(JSON.parse(fixture), client);
    const step = stepOf(record, 1, "choose");
    const chosen = await revived.choose(step.option, { part: step.part! });
    const dataset = await chosen.fetch();
    assert.deepEqual(remaining(), []);
    const expected = record.expect[2]!;
    assert.ok("dataset" in expected);
    assert.deepEqual(
      dataset.members.map((member) => member.contentVersion),
      expected.dataset.members.map((member) => member.content_version),
    );
  });

  test("a revived answer keeps its question, sentence, gaps and trace id", async () => {
    const answer = await searched();
    const revived = Answer.fromJSON(JSON.stringify(answer), clientFrom(1).client);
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

  const parsed = (): Record<string, unknown> => JSON.parse(fixture) as Record<string, unknown>;
  /** The fixture as an answer to a search by codes, at `version`. */
  const withCodes = (codes: unknown, version = 2): Record<string, unknown> => ({
    ...parsed(),
    format_version: version,
    codes,
  });

  /** A name, the format and codes read, the codes read back, and the format they write. */
  const accepted: [string, number, unknown[], (string | null)[], number][] = [
    [
      "trimmed",
      2,
      [" DT.TDS.MLAT.CD\ufeff", "DT.TDS.BLAT.CD"],
      ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"],
      2,
    ],
    [
      "null for a part checked against none",
      3,
      [null, "DT.TDS.BLAT.CD"],
      [null, "DT.TDS.BLAT.CD"],
      3,
    ],
    [
      "one code for two parts",
      3,
      ["DT.TDS.MLAT.CD", " DT.TDS.MLAT.CD"],
      ["DT.TDS.MLAT.CD", "DT.TDS.MLAT.CD"],
      3,
    ],
    [
      "format 3 codes that search takes",
      3,
      ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"],
      ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"],
      2,
    ],
  ];
  for (const [name, version, codes, read, writes] of accepted) {
    test(`reads codes back one per part in the lowest format, ${name}`, () => {
      const value = JSON.stringify(withCodes(codes, version));
      const written = Answer.fromJSON(value, clientFrom(1).client).toJSON();
      assert.equal(written.format_version, writes);
      assert.deepEqual("codes" in written ? written.codes : undefined, read);
    });
  }

  test("writes JSON that a change leaves the answer apart from", () => {
    const revived = Answer.fromJSON(fixture, clientFrom(1).client);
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
    ["another format version", () => ({ ...parsed(), format_version: 4 }), "/format_version"],
    ["codes that are not an array", () => withCodes("DT.TDS.MLAT.CD"), "/codes"],
    ["codes short of the parts", () => withCodes(["DT.TDS.MLAT.CD"]), "/codes"],
    ["a blank code", () => withCodes(["DT.TDS.MLAT.CD", " "]), "/codes"],
    ["a code only a byte order mark", () => withCodes(["DT.TDS.MLAT.CD", "\ufeff"]), "/codes"],
    ["a code that is not a string", () => withCodes([1, "DT.TDS.MLAT.CD"]), "/codes"],
    ["a null code in format 2", () => withCodes([null, "DT.TDS.BLAT.CD"]), "/codes"],
    ["one code twice in format 2", () => withCodes(["DT.TDS.MLAT.CD", "dt.tds.mlat.cd"]), "/codes"],
    ["a blank code in format 3", () => withCodes(["DT.TDS.MLAT.CD", " "], 3), "/codes"],
    ["format 3 codes short of the parts", () => withCodes([null], 3), "/codes"],
    ["codes in format 1", () => withCodes(["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"], 1), "/codes"],
    ["format 2 without codes", () => ({ ...parsed(), format_version: 2 }), "/codes"],
    ["format 3 without codes", () => ({ ...parsed(), format_version: 3 }), "/codes"],
  ];
  for (const [name, value, pointer] of refusals) {
    test(`refuses ${name} as format_invalid`, () => {
      const given = value();
      const json = typeof given === "string" ? given : JSON.stringify(given);
      assert.throws(
        () => Answer.fromJSON(json, clientFrom(1).client),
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
    assert.throws(() => Answer.fromJSON(value, clientFrom(1).client), {
      name: "ContractError",
      code: "contract_violation",
      pointer: "/parts/1/status",
      traceId: body.trace_id,
    });
  });

  test("reads a trace id that is not an HTTP token as none", async () => {
    const value = parsed();
    (value["answer"] as Record<string, unknown>)["trace_id"] = "x\u001b[31mRED\nINJECTED line";
    const revived = Answer.fromJSON(value, clientFrom(1).client);
    assert.equal(revived.traceId, null);
    await assert.rejects(revived.fetch(), (error: unknown) => {
      assert.ok(error instanceof IncompleteAnswerError);
      assert.equal(error.traceId, null);
      assert.match(error.message, /\n\[answer_incomplete\]$/);
      return true;
    });
  });

  test("drops members named after Object.prototype's properties", () => {
    const body = JSON.parse(
      '{"kind":"resolution","constructor":{"a":1},"toString":"x","hasOwnProperty":2,' +
        '"__proto__":{"b":1},"secret":1}',
    ) as Record<string, unknown>;
    const { answer } = answerJson(null, body, null, null);
    assert.deepEqual(answer, { kind: "resolution" });
    assert.equal(Object.getPrototypeOf(answer), Object.prototype);
  });

  test("refuses a client that is not a Client", () => {
    assert.throws(() => Answer.fromJSON(fixture, {} as never), {
      name: "InvalidRequestError",
      code: "invalid_argument",
    });
  });
});
