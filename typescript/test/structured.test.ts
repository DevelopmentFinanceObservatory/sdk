// A search by series codes, against python/tests/data-v2/search-codes.json: two IDS codes DFO holds
// exactly and one it does not hold. Each gap case changes only the code names of the first part.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { Client } from "../src/client.ts";
import type { SearchOptions } from "../src/search/answer.ts";
import { answerText, incompleteMessage } from "../src/search/answer-text.ts";
import type { CodeSearchOptions } from "../src/search/structured.ts";
import { json, mockFetch, recordedV2 } from "./support.ts";
import type { Seen } from "./support.ts";

const CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD", "XX.NOPE.CD"];
const MLAT = { kind: "code", text: "DT.TDS.MLAT.CD", exact: true };

type Name = Record<string, unknown>;
type Body = { parts: { names: Name[]; warnings?: unknown[] }[] };

/** The reply with its first part's code names replaced by `codes`. */
async function reply(codes: readonly Name[] = [MLAT]): Promise<Body> {
  const body = (await recordedV2("search-codes.json")) as Body;
  const [part] = body.parts;
  part!.names = [...part!.names.filter((name) => name["kind"] !== "code"), ...codes];
  return body;
}

function serving(...bodies: Body[]): { client: Client; seen: Seen[] } {
  const { fetch, seen } = mockFetch(...bodies.map((body) => json(body)));
  return { client: new Client({ apiKey: false, fetch }), seen };
}

describe("a search by codes", () => {
  for (const [name, keys, expected] of [
    ["code", {}, {}],
    ["variable", { variable: " debt service " }, { text: "debt service" }],
    [
      "place",
      { entities: { place: [" country/KEN "] } },
      { entities: [{ text: "country/KEN", node: "country/KEN", role: "place" }] },
    ],
    [
      "flow",
      { entities: { origin: ["country/FRA"], destination: ["country/KEN", "country/UGA"] } },
      {
        entities: [
          { text: "country/FRA", node: "country/FRA", role: "provider" },
          { text: "country/KEN", node: "country/KEN", role: "recipient" },
          { text: "country/UGA", node: "country/UGA", role: "recipient" },
        ],
      },
    ],
    ["years", { window: [2015, 2020] }, { time: "2015 to 2020" }],
    ["latest", { window: "latest" }, { time: "latest" }],
    ["all", { window: "all" }, {}],
    ["open", { openRoles: ["origin"] }, { open_roles: ["provider"] }],
    ["source", { source: "IDS" }, { sources: [{ text: "IDS" }] }],
  ] as const) {
    test(`fills every part from ${name}`, async () => {
      const { client, seen } = serving(await reply());
      await client.search({ codes: [` ${CODES[0]!}`, ...CODES.slice(1)], ...keys });
      assert.deepEqual(JSON.parse(seen[0]!.body!), {
        parts: CODES.map((code) => ({ text: code, separate: true, code, ...expected })),
      });
    });
  }

  for (const [name, keys] of [
    ["codes as a string", { codes: "DT.TDS.MLAT.CD" }],
    ["no codes", { codes: [] }],
    ["a blank code", { codes: ["DT.TDS.MLAT.CD", " "] }],
    ["a code twice", { codes: ["DT.TDS.MLAT.CD", "dt.tds.mlat.cd"] }],
    ["an empty variable", { variable: "" }],
    ["entities as a list", { entities: ["country/KEN"] }],
    ["a wire word for a role", { entities: { recipient: ["country/KEN"] } }],
    ["a null role", { entities: { place: null } }],
    ["a role as a string", { entities: { place: "country/KEN" } }],
    ["reversed years", { window: [2020, 2015] }],
    ["open roles as a string", { openRoles: "origin" }],
    ["place as an open role", { openRoles: ["place"] }],
    ["an open role that is not a string", { openRoles: [{ toString: () => "origin" }] }],
    ["a source that is not text", { source: 3 }],
    ["a key it does not take", { partial: true }],
  ] as const) {
    test(`refuses ${name} before any request`, async () => {
      const { client, seen } = serving();
      const search = { codes: ["DT.TDS.MLAT.CD"], ...keys } as unknown as CodeSearchOptions;
      await assert.rejects(client.search(search), {
        name: "InvalidRequestError",
        code: "invalid_argument",
      });
      assert.deepEqual(seen, []);
    });
  }

  for (const [name, question, options] of [
    ["a question beside codes", "debt service of Kenya", { codes: CODES }],
    ["a question beside a window", "debt service of Kenya", { window: [2015, 2020] }],
    ["keys without codes", { entities: { place: ["country/KEN"] } }, undefined],
    ["an empty object", {}, undefined],
    ["codes beside a second options object", { codes: CODES }, { timeout: 1000 }],
  ] as const) {
    test(`refuses ${name} before any request`, async () => {
      const { client, seen } = serving();
      await assert.rejects(client.search(question as string, options as unknown as SearchOptions), {
        name: "InvalidRequestError",
        code: "invalid_argument",
      });
      assert.deepEqual(seen, []);
    });
  }

  test("names codes for a list asked as the question, beside a key too", async () => {
    const { client, seen } = serving();
    await assert.rejects(
      client.search(
        ["DT.TDS.MLAT.CD"] as unknown as string,
        { entities: { place: ["country/KEN"] } } as unknown as SearchOptions,
      ),
      (error: Error) => /series codes/.test(error.message) && !/not both/.test(error.message),
    );
    assert.deepEqual(seen, []);
  });

  test("reads a key of a search by codes set to undefined as absent beside a question", async () => {
    const { client, seen } = serving(await reply());
    const options = { window: undefined, codes: undefined } as unknown as SearchOptions;
    await client.search("debt service of Kenya", options);
    assert.deepEqual(JSON.parse(seen[0]!.body!), { question: "debt service of Kenya" });
  });

  for (const [name, codes, gaps] of [
    ["the code", [MLAT], [2]],
    ["the code in lower case", [{ ...MLAT, text: "dt.tds.mlat.cd" }], [2]],
    ["a second code", [MLAT, { ...MLAT, text: "DT.TDS.MLAT.CD.X" }], [0, 2]],
    ["no code", [], [0, 2]],
  ] as const) {
    test(`a reading that names ${name} leaves gaps at ${gaps.join(" and ")}`, async () => {
      const { client } = serving(await reply(codes));
      const answer = await client.search({ codes: CODES });
      assert.equal(answer.question, null);
      assert.deepEqual(
        answer.gaps.map((gap) => [gap.partIndex, gap.kind]),
        gaps.map((index) => [index, "no_data"]),
      );
      assert.equal(answer.datasets.length, 3 - gaps.length);
      assert.equal(answer.complete, false);
      await assert.rejects(answer.fetch(), { code: "answer_incomplete" });
    });
  }

  test("a gap names the asked code and the codes its part holds", async () => {
    const held = [
      { ...MLAT, exact: false },
      { ...MLAT, text: "DT.X" },
    ];
    const answer = await serving(await reply(held)).client.search({ codes: CODES });
    const { message } = answer.gaps[0]!;
    assert.match(message, /"DT\.TDS\.MLAT\.CD" \(not exact\)/);
    assert.match(message, /"DT\.X"/);
    assert.ok(message.includes("client.fetch((answer.parts[0] as DefinitePart).spec)"));
    const lines = incompleteMessage(answer, CODES).split("\n");
    assert.equal(lines[0], "Search answered 1 of 3 series codes.");
    assert.ok(lines[1]!.startsWith('  missing  "DT.TDS.MLAT.CD": '));
    assert.equal(answerText(answer, CODES).split("\n")[0], "Answered 1 of 3 series codes.");
  });

  for (const [name, edit] of [
    ["another number of parts", (body: Body) => void body.parts.pop()],
    [
      "a time_text_not_parsed warning",
      (body: Body) =>
        (body.parts[1]!.warnings = [
          { code: "time_text_not_parsed", severity: "warn", detail: "unread" },
        ]),
    ],
  ] as const) {
    test(`raises contract_violation on ${name}`, async () => {
      const body = await reply();
      edit(body);
      await assert.rejects(serving(body).client.search({ codes: CODES }), {
        name: "ContractError",
        code: "contract_violation",
      });
    });
  }
});
