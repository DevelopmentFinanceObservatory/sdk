/**
 * The actions on an answer from `/v2/search/resolve`: `choose`, `follow`, `fetch`, `toJSON` and
 * `Answer.fromJSON` at format 4, as the Python client's tests/search/test_answer_v2_actions.py
 * checks them.
 *
 * The answers are the generated `/v2` answers in `python/tests/data-v2/`, some with an
 * alternative added that the fixtures do not hold: a source row carrying an `edit`, and a
 * refusal alternative carrying an `ask`. Every body a test posts, and every answer and dataset a
 * mock serves, is checked against the contract.
 */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { describe, test } from "node:test";

import Ajv2020 from "ajv/dist/2020.js";
import { parquetWriteBuffer } from "hyparquet-writer";

import { clientOver } from "../src/client.ts";
import type { Client } from "../src/client.ts";
import { envFrom } from "../src/config/env.ts";
import {
  ContractError,
  DeclinedError,
  FormatError,
  IncompleteAnswerError,
  InvalidRequestError,
} from "../src/errors.ts";
import { isRecord } from "../src/core/json.ts";
import { isKnownPart, partText } from "../src/core/parts.ts";
import { Dataset, Provenance } from "../src/datasets/dataset.ts";
import { Answer } from "../src/search/answer.ts";
import type { AnswerFetchOptions } from "../src/search/answer.ts";
import { answerFromV2Body, replacePart } from "../src/search/answer-v2.ts";
import { Transport } from "../src/http/transport.ts";
import type { TransportOptions } from "../src/http/transport.ts";
import { withKeys } from "./datasets.ts";
import { contractJson, json, mockFetch } from "./support.ts";
import type { Seen } from "./support.ts";
import { offContract } from "./served.ts";
import { v2Problem } from "./v2-bodies.ts";

const ORIGIN = "https://api.example.org";
const V2 = `${ORIGIN}/v2`;
const RESOLVE_V2 = `${V2}/search/resolve`;
const DATASETS_V2 = `${V2}/datasets`;
const KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe";
const V2_DATA = new URL("../../python/tests/data-v2/", import.meta.url);
const STORED = "spec_0c41acf54a7c0d2e74ef665e261f5cfa";
const VERSION = "cv_e41f0eed4c2657bedc73118f49f188cd";

type Body = Record<string, unknown>;
type WirePart = Body & { dataset?: { id: string }; candidates?: { dataset: { id: string } }[] };

const v2Of = async (name: string): Promise<Body> =>
  JSON.parse(await readFile(new URL(name, V2_DATA), "utf8")) as Body;
const partsOf = (body: Body): WirePart[] => body["parts"] as WirePart[];

const CONTRACT = await contractJson<Body>("v2/openapi.strict.json");
const ajv = new Ajv2020.default({ strict: false, validateFormats: false });
/** Checks a value against a schema of the `/v2` contract. */
function conforms(schema: string, value: unknown): void {
  const validate = ajv.compile({
    $ref: `#/components/schemas/${schema}`,
    components: CONTRACT["components"],
  });
  assert.ok(validate(value), `${schema}: ${JSON.stringify(validate.errors)}`);
}

/** The body a request posted, checked against the contract's schema for its route. */
function posted(request: Seen): unknown {
  const body: unknown = JSON.parse(request.body!);
  conforms(request.url === DATASETS_V2 ? "DatasetCreateRequest" : "AnswerRequest", body);
  return body;
}

/** A mock that serves `body` as a `/v2` answer, checked against the contract first. */
function answering(body: Body) {
  conforms("Answer", body);
  return json(body);
}

function transportOf(
  fetch: typeof globalThis.fetch,
  options: Partial<TransportOptions> = {},
): Transport {
  return new Transport({
    baseUrl: V2,
    apiKey: KEY,
    env: envFrom({}),
    readCredentialsFile: () => null,
    maxRetries: 0,
    fetch,
    ...options,
  });
}

/** The answer a fixture holds, read through a client whose requests go to `handlers`. */
async function answerOver(
  name: string,
  ...handlers: Parameters<typeof mockFetch>
): Promise<{ answer: Answer; seen: Seen[]; body: Body; client: Client }> {
  const body = await v2Of(name);
  const { fetch, seen } = mockFetch(...handlers);
  const client = clientOver(transportOf(fetch));
  const answer = Answer.fromJSON(
    { format_version: 4, question: body["question"], answer: body },
    client,
  );
  return { answer, seen, body, client };
}

/** The one-part answer Search gives for `{"base": id}`: search-1.json's part, naming `id`. */
async function describedAs(id: string): Promise<Body> {
  const body = await v2Of("search-1.json");
  const [part] = partsOf(body);
  return {
    ...body,
    question: id,
    parts: [
      { ...part, question: id, dataset: { href: `/v2/datasets/${id}`, id }, alternatives: [] },
    ],
  };
}

describe("choose", () => {
  test("a candidate posts its dataset as a base and reads that part in place", async () => {
    const fixture = await v2Of("search-two-parts-candidates.json");
    const chosen = partsOf(fixture)[1]!.candidates![1]!.dataset.id;
    const described = await describedAs(chosen);
    const { answer, seen } = await answerOver(
      "search-two-parts-candidates.json",
      answering(described),
    );
    const next = await answer.choose(1);
    assert.deepEqual(
      seen.map((r) => [r.method, r.url]),
      [["POST", RESOLVE_V2]],
    );
    assert.deepEqual(posted(seen[0]!), { base: chosen });
    assert.equal(next.status, "definite");
    assert.equal(next.complete, true);
    assert.deepEqual(next.datasets, [partsOf(fixture)[0]!.dataset!.id, chosen]);
    assert.deepEqual(next.parts[0], answer.parts[0]);
    // The part keeps the words it was asked by, where the description gives the dataset's id.
    assert.equal(partText(next.parts[1]!), partText(answer.parts[1]!));
    const sentences = [partsOf(fixture)[0]!, partsOf(described)[0]!].map((p) => p["sentence"]);
    assert.equal(next.sentence, sentences.join(" "));
    assert.equal(next.question, answer.question);
    assert.equal((next.raw["parts"] as Body[])[1]!["index"], 1);
  });

  test("a one-part answer takes the described part whole", async () => {
    const fixture = await v2Of("search-2.json");
    const chosen = partsOf(fixture)[0]!.candidates![0]!.dataset.id;
    const { answer, seen } = await answerOver(
      "search-2.json",
      answering(await describedAs(chosen)),
    );
    const next = await answer.choose(0);
    assert.deepEqual(posted(seen[0]!), { base: chosen });
    assert.deepEqual(next.datasets, [chosen]);
    assert.equal(next.kind, "resolution");
  });

  test("an option posts its ask and reads Search's one-part answer in that part's place", async () => {
    const fixture = await v2Of("search-4.json");
    const ask = { question: "official development assistance to Kenya" };
    const noData = partsOf(fixture)[1]!;
    const refusal = noData["refusal"] as Body;
    const edited = {
      ...fixture,
      parts: [
        partsOf(fixture)[0],
        {
          ...noData,
          refusal: { ...refusal, alternatives: [{ relation: "edit", label: "ODA to Kenya", ask }] },
        },
      ],
    };
    conforms("Answer", edited);
    const reply = await v2Of("search-oda-deu-ken.json");
    const { fetch, seen } = mockFetch(answering(reply));
    const client = clientOver(transportOf(fetch));
    const answer = Answer.fromJSON(
      JSON.stringify({ format_version: 4, question: "q", answer: edited }),
      client,
    );
    const option = answer.gaps[0]?.options[0];
    assert.ok(option?.kind === "query");
    assert.deepEqual(option.dataQuery, ask);
    const next = await answer.choose("ODA to Kenya");
    assert.deepEqual(posted(seen[0]!), ask);
    // The review's two-part case: the option on part 1 keeps part 0's reading.
    assert.equal(next.question, "q");
    assert.deepEqual(next.raw["parts"], [partsOf(fixture)[0], { ...partsOf(reply)[0], index: 1 }]);
    assert.deepEqual(next.datasets, [
      partsOf(fixture)[0]!.dataset!.id,
      partsOf(reply)[0]!.dataset!.id,
    ]);
    conforms("Answer", next.raw);
  });

  test("an option asked by code is checked against its code", async () => {
    const fixture = await v2Of("search-4.json");
    const ask = { parts: [{ text: "population", code: "SP.POP.TOTL" }] };
    const noData = partsOf(fixture)[1]!;
    const edited = {
      ...fixture,
      parts: [
        partsOf(fixture)[0],
        {
          ...noData,
          refusal: {
            ...(noData["refusal"] as Body),
            alternatives: [{ relation: "edit", label: "Population", ask }],
          },
        },
      ],
    };
    const reply = await v2Of("search-oda-deu-ken.json");
    const { fetch } = mockFetch(answering(reply));
    const answer = answerFromV2Body(edited, { transport: transportOf(fetch) }, null, null, [
      "DT.TDS.DECT.CD",
      "XX.NOPE.CD",
    ]);
    const next = await answer.choose("Population", { part: 1 });
    // The reply names no SP.POP.TOTL code, so the chosen part is a gap of its code.
    assert.deepEqual(
      next.gaps.map((gap) => gap.partIndex),
      [0, 1],
    );
    assert.match(next.gaps[1]!.message, /SP\.POP\.TOTL/);
  });

  for (const exact of [false, true]) {
    test(`an option asked by code in an answer to words, answered with exact ${exact}`, async () => {
      const fixture = await v2Of("search-4.json");
      const ask = { parts: [{ text: "population", code: "SP.POP.TOTL" }] };
      const noData = partsOf(fixture)[1]!;
      const edited = {
        ...fixture,
        parts: [
          partsOf(fixture)[0],
          {
            ...noData,
            refusal: {
              ...(noData["refusal"] as Body),
              alternatives: [{ relation: "edit", label: "Population", ask }],
            },
          },
        ],
      };
      const reply = await describedAs(STORED);
      partsOf(reply)[0]!["names"] = [{ kind: "code", text: "SP.POP.TOTL", exact }];
      const { fetch, seen } = mockFetch(answering(reply));
      const answer = Answer.fromJSON(
        { format_version: 4, question: "q", answer: edited },
        clientOver(transportOf(fetch)),
      );
      assert.equal(answer.complete, false);
      const next = await answer.choose("Population");
      assert.deepEqual(posted(seen[0]!), ask);
      assert.deepEqual(
        next.gaps.map((gap) => gap.partIndex),
        exact ? [] : [1],
      );
      assert.equal(next.complete, exact);
      const read = Answer.fromJSON(JSON.stringify(next), clientOver(transportOf(fetch)));
      assert.deepEqual(
        read.gaps.map((gap) => gap.partIndex),
        exact ? [] : [1],
      );
    });
  }

  test("an option ask answered with several parts is a new answer", async () => {
    const fixture = await v2Of("search-4.json");
    const ask = { question: "aid and debt" };
    const noData = partsOf(fixture)[1]!;
    const edited = {
      ...fixture,
      parts: [
        partsOf(fixture)[0],
        {
          ...noData,
          refusal: {
            ...(noData["refusal"] as Body),
            alternatives: [{ relation: "edit", label: "Both", ask }],
          },
        },
      ],
    };
    const reply = await v2Of("probe-resubmit-candidate-chosen.json");
    const { fetch, seen } = mockFetch(answering(reply));
    const answer = answerFromV2Body(edited, { transport: transportOf(fetch) }, "q");
    const next = await answer.choose("Both");
    assert.deepEqual(next.raw, reply);
    assert.equal(next.question, ask.question);
    assert.equal(seen.length, 1);
  });

  /** search-4.json with an option on its no-data part whose ask is `ask`. */
  async function withAsk(ask: Body): Promise<Body> {
    const fixture = await v2Of("search-4.json");
    const noData = partsOf(fixture)[1]!;
    return {
      ...fixture,
      parts: [
        partsOf(fixture)[0],
        {
          ...noData,
          refusal: {
            ...(noData["refusal"] as Body),
            alternatives: [{ relation: "edit", label: "Asked", ask }],
          },
        },
      ],
    };
  }

  for (const [name, ask, reply] of [
    [
      "a coded ask answered with two parts",
      { parts: [{ text: "population", code: "SP.POP.TOTL" }] },
      "probe-resubmit-candidate-chosen.json",
    ],
    [
      "an ask of two coded parts answered with one",
      {
        parts: [
          { text: "population", code: "SP.POP.TOTL" },
          { text: "debt", code: "DT.TDS.DECT.CD" },
        ],
      },
      "search-oda-deu-ken.json",
    ],
  ] as const) {
    test(`${name} is a contract violation`, async () => {
      const { fetch } = mockFetch(answering(await v2Of(reply)));
      const answer = answerFromV2Body(await withAsk(ask), { transport: transportOf(fetch) }, "q");
      await assert.rejects(
        answer.choose("Asked"),
        (error: unknown) => error instanceof ContractError && error.code === "contract_violation",
      );
    });
  }

  test("a problem from Search raises by its action", async () => {
    const { answer } = await answerOver("search-2.json", () => v2Problem("dataset_unknown"));
    await assert.rejects(answer.choose(0), (error: unknown) => {
      assert.ok(error instanceof Error && "code" in error);
      assert.equal(error.code, "dataset_unknown");
      return true;
    });
  });

  test("a description of more than one part is a contract violation", async () => {
    const two = await v2Of("search-two-parts-candidates.json");
    const { answer } = await answerOver("search-2.json", json(two));
    await assert.rejects(
      answer.choose(0),
      (error: unknown) => error instanceof ContractError && error.code === "contract_violation",
    );
  });
});

/** search-oda-deu-ken.json with two source rows: the current one, and one carrying an edit. */
async function withSources(): Promise<Body> {
  const fixture = await v2Of("search-oda-deu-ken.json");
  const [part] = partsOf(fixture);
  const id = part!.dataset!.id;
  const rows = [
    {
      relation: "scope",
      axis: "source",
      label: "OECD DAC2a",
      node: "provenance/OECDDAC2A",
      active: true,
      available: true,
    },
    {
      relation: "scope",
      axis: "source",
      label: "OECD CRS",
      node: "provenance/OECDCreditorReportingSystem",
      active: false,
      available: true,
      edit: { base: id, clear: ["facets.provenance"] },
    },
    {
      relation: "scope",
      axis: "source",
      label: "IATI",
      node: "provenance/IATI",
      active: false,
      available: false,
      reason: "source_not_offered",
    },
  ];
  const edited = {
    ...fixture,
    parts: [{ ...part, alternatives: [...(part!["alternatives"] as Body[]), ...rows] }],
  };
  conforms("Answer", edited);
  return edited;
}

/** Route 5's answer for a stored edit, checked against the contract. */
function storedDataset(status = 201, id = STORED) {
  const dataset = {
    id,
    kind: "base",
    sentence: "Germany's ODA to Kenya.",
    latest_version: null,
    links: { versions: `/v2/datasets/${id}/versions` },
  };
  conforms("Dataset", dataset);
  return json(dataset, status);
}

async function sourcedAnswer(...handlers: Parameters<typeof mockFetch>) {
  const body = await withSources();
  const { fetch, seen } = mockFetch(...handlers);
  const answer = Answer.fromJSON(
    { format_version: 4, question: String(body["question"]), answer: body },
    clientOver(transportOf(fetch)),
  );
  return { answer, seen, body };
}

describe("follow (mock route 5)", () => {
  test("a source row with an edit posts it to route 5, then the stored id as a base", async () => {
    const { answer, seen, body } = await sourcedAnswer(
      storedDataset(),
      answering(await describedAs(STORED)),
    );
    const next = await answer.follow("provenance/OECDCreditorReportingSystem");
    assert.deepEqual(
      seen.map((r) => [r.method, r.url]),
      [
        ["POST", DATASETS_V2],
        ["POST", RESOLVE_V2],
      ],
    );
    assert.deepEqual(posted(seen[0]!), {
      base: partsOf(body)[0]!.dataset!.id,
      clear: ["facets.provenance"],
    });
    assert.deepEqual(posted(seen[1]!), { base: STORED });
    assert.deepEqual(next.datasets, [STORED]);
    assert.equal(next.question, answer.question);
  });

  test("a source names the other measure it shows", async () => {
    const body = await withSources();
    partsOf(body)[0]!["alternatives"] = (partsOf(body)[0]!["alternatives"] as Body[]).map((row) =>
      row["label"] === "OECD CRS" ? { ...row, about: "commitments" } : row,
    );
    conforms("Answer", body);
    const { sources } = answerFromV2Body(body, { transport: transportOf(mockFetch().fetch) }, "q")
      .facts[0]!;
    assert.deepEqual(
      sources.map((row) => [row.label, row.measureLabel, row.measureDiffers]),
      [
        ["OECD DAC2a", null, false],
        ["OECD CRS", "commitments", true],
        ["IATI", null, false],
      ],
    );
  });

  test("the printed answer lists the sources to follow", async () => {
    const lines = (answer: Answer): string[] =>
      String(answer)
        .split("\n")
        .filter((line) => line.includes("Other sources"));
    const { answer } = await sourcedAnswer();
    assert.deepEqual(lines(answer), [
      '  Other sources: OECD CRS · await answer.follow("provenance/OECDCreditorReportingSystem")',
    ]);
    const plain = answerFromV2Body(
      await v2Of("search-oda-deu-ken.json"),
      { transport: transportOf(mockFetch().fetch) },
      "q",
    );
    assert.deepEqual(lines(plain), []);
  });

  test("a row is named by its index or label, and an already stored edit answers 200", async () => {
    for (const key of [1, "OECD CRS"]) {
      const { answer, seen } = await sourcedAnswer(
        storedDataset(200),
        answering(await describedAs(STORED)),
      );
      const next = await answer.follow(key);
      assert.equal(seen.length, 2);
      assert.deepEqual(next.datasets, [STORED]);
    }
  });

  test("route 5 answering no spec_ id is a contract violation", async () => {
    const { answer } = await sourcedAnswer(() =>
      offContract(
        "a stored dataset without its id, which the client refuses",
        Response.json({ kind: "base" }, { status: 201 }),
      ),
    );
    await assert.rejects(
      answer.follow("OECD CRS"),
      (error: unknown) => error instanceof ContractError && error.code === "contract_violation",
    );
  });

  for (const [name, key, pattern] of [
    ["the current row", "provenance/OECDDAC2A", /reads already/],
    ["a row not available", "IATI", /source_not_offered/],
    ["a row that names nothing", "nope", /lists no source/],
    ["an index out of range", 7, /out of range/],
  ] as const) {
    test(`${name} is refused before any request`, async () => {
      const { answer, seen } = await sourcedAnswer();
      await assert.rejects(answer.follow(key), (error: unknown) => {
        assert.ok(error instanceof InvalidRequestError);
        assert.equal(error.code, "choice_invalid");
        assert.match(error.message, pattern);
        return true;
      });
      assert.equal(seen.length, 0);
    });
  }

  test("an Alternative with a dataset posts it as a base, and the part's code is dropped", async () => {
    const fixture = await v2Of("search-1.json");
    const { fetch, seen } = mockFetch();
    const answer = answerFromV2Body(fixture, { transport: transportOf(fetch) }, "q", null, [
      "DT.TDS.DEGG.CD",
    ]);
    const measure = answer.facts[0]!.alternatives.find((each) => each.dataset !== null)!;
    const described = await describedAs(measure.dataset!);
    const reply = mockFetch(answering(described));
    const live = answerFromV2Body(fixture, { transport: transportOf(reply.fetch) }, "q", null, [
      "DT.TDS.DEGG.CD",
    ]);
    const next = await live.follow(measure);
    assert.equal(seen.length, 0);
    assert.deepEqual(posted(reply.seen[0]!), { base: measure.dataset });
    assert.deepEqual(next.datasets, [measure.dataset]);
    assert.equal((next.toJSON() as { codes?: unknown }).codes?.toString(), [null].toString());
  });

  test("a reading on a no-data part posts its dataset as a base", async () => {
    const fixture = await v2Of("search-4.json");
    const source = await v2Of("search-1.json");
    const reading = (partsOf(source)[0]!["alternatives"] as Body[])[0]!;
    const dataset = (reading["dataset"] as { id: string }).id;
    const edited = {
      ...fixture,
      parts: [partsOf(fixture)[0], { ...partsOf(fixture)[1]!, alternatives: [reading] }],
    };
    conforms("Answer", edited);
    const { fetch, seen } = mockFetch(answering(await describedAs(dataset)));
    const answer = answerFromV2Body(edited, { transport: transportOf(fetch) }, "q");
    assert.deepEqual(answer.facts[1]!.refusal!.alternatives, []);
    await answer.follow(answer.facts[1]!.alternatives[0]!);
    assert.deepEqual(posted(seen[0]!), { base: dataset });
  });

  test("an Alternative binds to its own part when an earlier part offers an equal one", async () => {
    const fixture = await v2Of("search-4.json");
    const source = await v2Of("search-1.json");
    const reading = (partsOf(source)[0]!["alternatives"] as Body[])[0]!;
    const dataset = (reading["dataset"] as { id: string }).id;
    const edited = {
      ...fixture,
      parts: [
        { ...partsOf(fixture)[0], alternatives: [reading] },
        { ...partsOf(fixture)[1]!, alternatives: [reading] },
      ],
    };
    conforms("Answer", edited);
    const described = await describedAs(dataset);
    const { fetch, seen } = mockFetch(answering(described), answering(described));
    const answer = answerFromV2Body(edited, { transport: transportOf(fetch) }, "q");
    const next = await answer.follow(answer.facts[1]!.alternatives[0]!);
    assert.deepEqual(posted(seen[0]!), { base: dataset });
    assert.deepEqual((next.raw["parts"] as Body[])[0], edited.parts[0]);
    assert.equal((next.raw["parts"] as Body[])[1]!["status"], "definite");
    // A copy equal to both parts' alternatives names no part, so it is refused until one is named.
    const copy = structuredClone(answer.facts[1]!.alternatives[0]!);
    await assert.rejects(answer.follow(copy), (error: unknown) => {
      assert.ok(error instanceof InvalidRequestError);
      assert.equal(error.code, "choice_invalid");
      assert.match(error.message, /part 0 and part 1/);
      return true;
    });
    assert.equal(seen.length, 1);
    const named = await answer.follow(copy, { part: 1 });
    assert.deepEqual((named.raw["parts"] as Body[])[0], edited.parts[0]);
  });

  test("an Alternative is equal by every member, raw read as canonical JSON", async () => {
    const { answer, seen } = await sourcedAnswer(
      storedDataset(),
      answering(await describedAs(STORED)),
    );
    const stored = answer.facts[0]!.alternatives.find((each) => isRecord(each.raw["edit"]))!;
    for (const other of [
      { ...stored, label: "x" },
      { ...stored, raw: { ...stored.raw, edit: { base: STORED } } },
      { ...stored, raw: { ...stored.raw, available: 1 } },
    ]) {
      await assert.rejects(answer.follow(other), (error: unknown) => {
        assert.ok(error instanceof InvalidRequestError);
        assert.equal(error.code, "choice_invalid");
        return true;
      });
    }
    assert.equal(seen.length, 0);
    const reordered = {
      ...stored,
      raw: Object.fromEntries(Object.entries(stored.raw).reverse()),
    };
    await answer.follow(reordered);
    assert.deepEqual(posted(seen[0]!), stored.raw["edit"]);
  });

  test("an alternative with an ask reads Search's one-part answer in that part's place", async () => {
    const fixture = await v2Of("search-4.json");
    const ask = { question: "official development assistance to Kenya" };
    const noData = partsOf(fixture)[1]!;
    const edited = {
      ...fixture,
      parts: [
        partsOf(fixture)[0],
        {
          ...noData,
          refusal: {
            ...(noData["refusal"] as Body),
            alternatives: [{ relation: "edit", label: "ODA to Kenya", ask }],
          },
        },
      ],
    };
    conforms("Answer", edited);
    const reply = await v2Of("search-oda-deu-ken.json");
    const { fetch, seen } = mockFetch(answering(reply));
    const answer = answerFromV2Body(edited, { transport: transportOf(fetch) }, "q");
    const next = await answer.follow(answer.facts[1]!.refusal!.alternatives[0]!);
    assert.deepEqual(posted(seen[0]!), ask);
    assert.equal(next.question, "q");
    assert.deepEqual(next.raw["parts"], [partsOf(fixture)[0], { ...partsOf(reply)[0], index: 1 }]);
  });

  test("an Alternative this answer does not offer is refused", async () => {
    const other = answerFromV2Body(
      await v2Of("search-1.json"),
      { transport: transportOf(mockFetch().fetch) },
      "q",
    );
    const { answer, seen } = await sourcedAnswer();
    await assert.rejects(
      answer.follow(other.facts[0]!.alternatives.find((each) => each.dataset !== null)!),
      (error: unknown) => error instanceof InvalidRequestError && error.code === "choice_invalid",
    );
    assert.equal(seen.length, 0);
  });
});

/** A canonical frame of two rows. */
const FILE = new Uint8Array(
  parquetWriteBuffer({
    columnData: [
      { name: "time_period", data: ["2021", "2022"] },
      { name: "financingRecipient", data: ["country/KEN", "country/KEN"] },
      { name: "value", data: [1.5, 2.5] },
      { name: "unit", data: ["USDollar", "USDollar"] },
      { name: "provenance", data: ["provenance/WorldBank", "provenance/WorldBank"] },
      { name: "stat_var", data: ["dcid:DT_DOD_DECT_CD", "dcid:DT_DOD_DECT_CD"] },
    ],
  }),
);

/** Route 8's facts for the latest version of `dataset`. */
const factsOf = (dataset: string): Body => ({
  id: VERSION,
  dataset: { id: dataset, href: `/v2/datasets/${dataset}` },
  built_at: "2026-12-12T11:30:00Z",
  release: "a".repeat(64),
  sentence: "Kenya's external debt stocks.",
  rows_sha256: "0".repeat(64),
  coverage: { places: 1, from: 2021, to: 2022, series: 1, rows: 2 },
  series: [],
  series_total: 1,
  citation: [{ source: `The source of ${dataset}`, level: "processed" }],
  warnings: [],
  files: {
    parquet: {
      href: `/v2/datasets/${dataset}/versions/${VERSION}/data?format=parquet`,
      bytes: FILE.byteLength,
      sha256: createHash("sha256").update(FILE).digest("hex"),
      state: "stored",
    },
  },
  cite_as: `https://developmentfinance.org/v/${VERSION}`,
  retention: "temporary",
  expires_at: "2027-01-11T11:30:00Z",
});

const SIGNED = "https://storage.googleapis.com/bucket/object?X-Goog-Signature=redacted";
/** The rows URL's redirect to a signed URL, then the file it serves. */
const parquet = [
  () => new Response(null, { status: 302, headers: { location: SIGNED } }),
  () => new Response(FILE.slice(), { status: 200 }),
] as const;

const editedId = (n: number): string => `spec_8e41${String(n).padStart(28, "0")}`;

/** Handlers for up to `count` requests in any order: each version and file, and each edit, the
 *  nth stored as the dataset `editedId(n)`, whose body `edits` keeps. */
const versionsAndEdits = (count: number, edits: unknown[] = []) =>
  Array<(request: Seen) => Response>(count).fill((request) => {
    if (request.url === DATASETS_V2) {
      const body: unknown = JSON.parse(String(request.body));
      conforms("DatasetCreateRequest", body);
      edits.push(body);
      return storedDataset(201, editedId(edits.length))();
    }
    const built = /\/datasets\/([^/]+)\/versions$/.exec(request.url);
    if (built !== null) return json(factsOf(built[1]!), 201)();
    return request.url === SIGNED ? parquet[1]() : parquet[0]();
  });

describe("fetch", () => {
  test("fetches the one dataset's latest version through the /v2 data path", async () => {
    const fixture = await v2Of("search-debt-stock-ken.json");
    const id = partsOf(fixture)[0]!.dataset!.id;
    const { answer, seen } = await answerOver(
      "search-debt-stock-ken.json",
      json(factsOf(id), 201),
      ...parquet,
    );
    const dataset = await answer.fetch({ strict: false, layout: "frame" });
    assert.deepEqual(
      seen.map((r) => [r.method, r.url]),
      [
        ["POST", `${DATASETS_V2}/${id}/versions`],
        ["GET", `${DATASETS_V2}/${id}/versions/${VERSION}/data?format=parquet`],
        ["GET", SIGNED],
      ],
    );
    assert.equal(dataset.question, answer.question);
    assert.equal(dataset.complete, true);
    assert.equal(dataset.layout, "frame");
    assert.equal(dataset.rowCount, 2);
  });

  test("partial fetches the one dataset of an answer with a gap, which it lists", async () => {
    const fixture = await v2Of("search-codes.json");
    const codes = ["DT.TDS.MLAT.CD", "DT.TDS.DEGG.CD", "XX.NOPE.CD"];
    const id = partsOf(fixture)[0]!.dataset!.id;
    const ask = { question: "multilateral debt service of Kenya" };
    Object.assign(partsOf(fixture)[2]!["refusal"] as Body, {
      alternatives: [{ relation: "edit", label: "Multilateral debt service", ask }],
    });
    const { fetch, seen } = mockFetch(json(factsOf(id), 201), ...parquet);
    const answer = answerFromV2Body(fixture, { transport: transportOf(fetch) }, null, null, codes);
    await assert.rejects(answer.fetch(), IncompleteAnswerError);
    const dataset = await answer.fetch({ partial: true });
    assert.equal(seen.length, 3);
    assert.equal(dataset.complete, false);
    assert.deepEqual(
      dataset.missing.map((gap) => gap.partIndex),
      [1, 2],
    );
    const readBack = (gaps: Dataset["missing"]) =>
      gaps.map((gap) => [gap.partIndex, gap.kind, gap.message, gap.part.status, gap.options]);
    const [option] = dataset.missing[1]!.options;
    assert.ok(option?.kind === "query");
    assert.deepEqual(option.dataQuery, ask);
    const loaded = await Dataset.fromBytes(await dataset.toBytes());
    assert.deepEqual(readBack(loaded.missing), readBack(dataset.missing));
    const provenance = Provenance.fromJSON(JSON.stringify(dataset.provenance));
    assert.deepEqual(readBack(provenance.missing), readBack(dataset.missing));
  });

  test("a dataset holds what the answer states of the parts it fetches, and a file keeps it", async () => {
    const fixture = await v2Of("search-two-parts-candidates.json");
    const [first, gapped] = partsOf(fixture);
    const rank = { verb: "rank", phrase: "top 5 donors", over: "origin", period: 2022 };
    const share = { verb: "share_of", phrase: "what share" };
    const about = "how:dac2aAidType";
    const code = "declared_default";
    const oda = { code, about, detail: "official development assistance" };
    const place = {
      code: "place_scope",
      about: "place:",
      value: [{ id: "country/KEN", label: "Kenya" }],
    };
    const bilateral = { code: "closest_match", about, detail: "Reads ODA.", asked: "aid" };
    const other = { code: "scope_limited", about: "origin:", detail: "Official donors." };
    const stated = (steps: Body[], departures: Body[], assumptions: Body[]): Body => ({
      steps,
      departures,
      assumptions,
    });
    const second = { ...first, index: 1, dataset: { ...first!.dataset, id: STORED } };
    const body = {
      ...fixture,
      parts: [
        { ...first, ...stated([rank], [bilateral], [oda]) },
        { ...second, ...stated([share, rank], [bilateral, other], [oda, place]) },
        { ...gapped, index: 2, steps: [{ verb: "forecast", phrase: "in 2030" }] },
      ],
    };
    const { fetch } = mockFetch(...versionsAndEdits(6));
    const answer = answerFromV2Body(body, { transport: transportOf(fetch) }, "q");
    const data = await answer.fetch({ partial: true });
    const read = ({ requestedOperations, departures, assumptions }: Dataset) => ({
      requestedOperations,
      departures,
      assumptions,
    });
    assert.deepEqual(read(data), {
      requestedOperations: [
        { verb: "rank", phrase: "top 5 donors", over: "origin", target_year: 2022 },
        { verb: "share_of", phrase: "what share", over: null, target_year: null },
      ],
      departures: [
        {
          code: "closest_match",
          binding_ref: about,
          asked: "aid",
          shown: null,
          text: "Reads ODA.",
        },
        {
          code: "scope_limited",
          binding_ref: "origin:",
          asked: null,
          shown: null,
          text: "Official donors.",
        },
      ],
      assumptions: [
        { kind: code, binding_ref: about, text: "official development assistance", refs: [] },
        { kind: "place_scope", binding_ref: "place:", text: "", refs: ["country/KEN"] },
      ],
    });
    assert.deepEqual(read(await Dataset.fromBytes(await data.toBytes())), read(data));
  });

  for (const second of ["education ODA", undefined]) {
    test(`parts that share a dataset share a member that names them, the last ${second === undefined ? "without" : "with"} words`, async () => {
      const body = await v2Of("probe-resubmit-candidate-chosen.json");
      const [health, debt] = partsOf(body);
      // JSON leaves an undefined member out, as a part without words does.
      const folded = JSON.parse(JSON.stringify({ ...health, index: 2, question: second })) as Body;
      const parts = [{ ...health, question: "health ODA" }, debt, folded];
      const { fetch } = mockFetch(...versionsAndEdits(6));
      const answer = answerFromV2Body({ ...body, parts }, { transport: transportOf(fetch) }, null);
      const data = await answer.fetch();
      const named = second === undefined ? ["health ODA"] : ["health ODA", second];
      const partsNamed = (dataset: { members: Dataset["members"] }) =>
        dataset.members.map((member) => member.parts);
      assert.deepEqual(partsNamed(data), [named, [debt!["question"]]]);
      assert.deepEqual(
        [...new Set((await data.toRows()).map((row) => row["part"]))],
        [named.join("; "), debt!["question"]],
      );
      const bytes = await data.toBytes();
      const loaded = await Dataset.fromBytes(bytes);
      assert.deepEqual(partsNamed(loaded), partsNamed(data));
      assert.ok(loaded.provenance.equals(data.provenance));
      assert.ok(Provenance.fromJSON(JSON.stringify(data.provenance)).equals(data.provenance));
      for (const [damaged, pointer] of [
        [[], "/dfo.version_parts"],
        [[["a"], "b"], "/dfo.version_parts/1"],
        [[["a"], [""]], "/dfo.version_parts/1/0"],
      ] as const) {
        await assert.rejects(
          Dataset.fromBytes(withKeys(bytes, { "dfo.version_parts": damaged })),
          (error: unknown) => error instanceof FormatError && error.pointer === pointer,
        );
      }
    });
  }

  test("datasets an edit makes one share a member", async () => {
    const stored = storedDataset(201, editedId(1));
    const [handler] = versionsAndEdits(1);
    const { answer } = await answerOver(
      "probe-resubmit-candidate-chosen.json",
      ...Array<(request: Seen) => Response>(5).fill((request) =>
        request.url === DATASETS_V2 ? stored() : handler!(request),
      ),
    );
    const data = await answer.fetch({ window: [2015, 2020] });
    assert.deepEqual(
      data.members.map((member) => member.parts),
      [answer.parts.map((part) => partText(part))],
    );
  });

  for (const options of [{ layout: "long" }, { onProgress: () => undefined }]) {
    test(`refuses ${Object.keys(options)[0]!} before any request`, async () => {
      const { answer, seen } = await answerOver("search-oda-deu-ken.json");
      await assert.rejects(
        answer.fetch(options as unknown as AnswerFetchOptions),
        (error: unknown) =>
          error instanceof InvalidRequestError && error.code === "invalid_argument",
      );
      assert.equal(seen.length, 0);
    });
  }

  test("stacks every dataset of an answer, one a choice settled included", async () => {
    const fixture = await v2Of("search-two-parts-candidates.json");
    const chosen = partsOf(fixture)[1]!.candidates![0]!.dataset.id;
    const asked = mockFetch(answering(await describedAs(chosen)));
    const answer = answerFromV2Body(fixture, { transport: transportOf(asked.fetch) }, "q");
    const next = await answer.choose(0);
    assert.equal(next.datasets.length, 2);
    assert.equal(String(next).split("\n").at(-1), "  Fetch: answer.fetch()");
    const { fetch } = mockFetch(...versionsAndEdits(6));
    const read = Answer.fromJSON(JSON.stringify(next), clientOver(transportOf(fetch)));
    const data = await read.fetch();
    assert.deepEqual(
      data.members.map((member) => "spec" in member && member.spec.spec_id),
      next.datasets,
    );
    assert.deepEqual(
      data.citation.sources.map((source) => source.label),
      next.datasets.map((id) => `The source of ${id}`),
    );
    assert.equal(data.question, "q");
    assert.equal(data.rowCount, 4);
    const words = next.parts.map((part) => partText(part)!);
    assert.deepEqual(
      data.members.map((member) => member.parts),
      words.map((each) => [each]),
    );
    assert.deepEqual(
      (await data.toRows()).map((row) => row["part"]),
      words.flatMap((each) => [each, each]),
    );
  });

  test("a narrowed fetch edits every dataset before it builds", async () => {
    const edits: unknown[] = [];
    const { answer, seen } = await answerOver(
      "probe-resubmit-candidate-chosen.json",
      ...versionsAndEdits(8, edits),
    );
    assert.equal(answer.datasets.length, 2);
    const data = await answer.fetch({ window: [2015, 2020], partyTotals: true });
    const window = { kind: "range", from: 2015, to: 2020 };
    assert.deepEqual(
      edits,
      answer.datasets.map((base) => ({ base, set: { window, party_totals: "kept" } })),
    );
    assert.deepEqual(
      seen.slice(0, 2).map(({ method, url }) => `${method} ${url}`),
      [`POST ${DATASETS_V2}`, `POST ${DATASETS_V2}`],
    );
    assert.deepEqual(
      data.members.map((member) => "spec" in member && member.spec.spec_id),
      [editedId(1), editedId(2)],
    );
  });

  test("a declined answer raises DeclinedError", async () => {
    const { answer, seen } = await answerOver("search-declined.json");
    await assert.rejects(answer.fetch(), DeclinedError);
    assert.equal(seen.length, 0);
  });
});

describe("toJSON and fromJSON at format 4", () => {
  for (const name of [
    "search-1.json",
    "search-2.json",
    "search-4.json",
    "search-catalogue.json",
    "search-two-parts-candidates.json",
  ]) {
    test(`${name} reads back as the answer it came from`, async () => {
      const body = await v2Of(name);
      const { fetch } = mockFetch();
      const client = clientOver(transportOf(fetch));
      const answer = answerFromV2Body(body, { transport: transportOf(fetch) }, "a question");
      const written = answer.toJSON();
      assert.deepEqual(written, { format_version: 4, question: "a question", answer: body });
      const read = Answer.fromJSON(JSON.stringify(answer), client);
      assert.deepEqual(read.toJSON(), written);
      assert.deepEqual(
        [read.kind, read.status, read.sentence, read.datasets, read.parts.map((p) => p.status)],
        [
          answer.kind,
          answer.status,
          answer.sentence,
          answer.datasets,
          answer.parts.map((p) => p.status),
        ],
      );
      assert.equal(read.parts.every(isKnownPart), answer.parts.every(isKnownPart));
    });
  }

  test("codes carry through", async () => {
    const body = await v2Of("search-codes.json");
    const codes = ["DT.TDS.MLAT.CD", "DT.TDS.DEGG.CD", "XX.NOPE.CD"];
    const answer = answerFromV2Body(
      body,
      { transport: transportOf(mockFetch().fetch) },
      null,
      null,
      codes,
    );
    const written = answer.toJSON();
    assert.deepEqual(written, { format_version: 4, question: null, answer: body, codes });
    const read = Answer.fromJSON(written, clientOver(transportOf(mockFetch().fetch)));
    assert.deepEqual(
      read.gaps.map((gap) => [gap.partIndex, gap.kind]),
      answer.gaps.map((gap) => [gap.partIndex, gap.kind]),
    );
  });

  test("the written JSON is a copy", async () => {
    const answer = answerFromV2Body(
      await v2Of("search-1.json"),
      { transport: transportOf(mockFetch().fetch) },
      "q",
    );
    const written = answer.toJSON() as { answer: Body };
    written.answer["status"] = "edited";
    assert.equal(answer.raw["status"], "definite");
  });

  test("format 4 codes are one per part", async () => {
    const body = await v2Of("search-codes.json");
    assert.throws(
      () =>
        Answer.fromJSON(
          { format_version: 4, question: null, answer: body, codes: ["DT.TDS.MLAT.CD"] },
          clientOver(transportOf(mockFetch().fetch)),
        ),
      (error: unknown) => error instanceof FormatError && error.pointer === "/codes",
    );
  });
});

describe("an answer whose part is described in place", () => {
  test("a chosen candidate is checked against no code", async () => {
    const fixture = await v2Of("search-two-parts-candidates.json");
    const chosen = partsOf(fixture)[1]!.candidates![0]!.dataset.id;
    const { fetch } = mockFetch(answering(await describedAs(chosen)));
    const answer = answerFromV2Body(fixture, { transport: transportOf(fetch) }, null, null, [
      null,
      "DT.TDS.MLAT.CD",
    ]);
    const next = await answer.choose(0);
    assert.equal(next.complete, true);
    assert.deepEqual((next.toJSON() as { codes?: unknown }).codes, [null, null]);
  });

  test("keeps both answers' warnings and drops a derive request no part needs", async () => {
    const fixture = await v2Of("search-two-parts-candidates.json");
    const chosen = partsOf(fixture)[1]!.candidates![0]!.dataset.id;
    const kept = { code: "kept", severity: "warn", detail: "Of the question." };
    const added = { code: "added", severity: "warn", detail: "Of the dataset." };
    const derive = { method: "POST", href: "/v2/datasets", body_schema: "DatasetCreateRequest" };
    const others = [
      { method: "GET", href: "/v2/datasets" },
      { method: "POST", href: "/v2/datasets", body: { spec_id: chosen } },
    ];
    const stepped = structuredClone(fixture);
    partsOf(stepped)[1]!["steps"] = [{ verb: "rank", phrase: "top 5" }];
    stepped["warnings"] = [kept];
    stepped["next"] = [derive, ...others];
    const described = { ...(await describedAs(chosen)), warnings: [kept, added] };
    const { fetch } = mockFetch(answering(described));
    const answer = answerFromV2Body(stepped, { transport: transportOf(fetch) }, "q");
    const next = await answer.choose(0);
    assert.deepEqual(next.raw["warnings"], [kept, added]);
    assert.deepEqual(
      next.warnings.map((each) => each.code),
      ["kept", "added"],
    );
    assert.deepEqual(next.raw["next"], others);
    conforms("Answer", next.raw);
  });
});

describe("format 4 and the reader", () => {
  test("format 4 keeps the trace id", async () => {
    const body = await v2Of("search-two-parts-candidates.json");
    const client = clientOver(transportOf(mockFetch().fetch));
    const answer = answerFromV2Body(
      body,
      { transport: transportOf(mockFetch().fetch) },
      "q",
      "trace-4f8Kq2",
    );
    const read = Answer.fromJSON(JSON.stringify(answer), client);
    assert.equal(read.traceId, "trace-4f8Kq2");
    assert.deepEqual(read.raw, body);
    assert.deepEqual(read.toJSON(), answer.toJSON());
  });

  test("an unlisted answer status reads as mixed", async () => {
    const body = { ...(await v2Of("search-1.json")), status: "partial" };
    const answer = answerFromV2Body(body, { transport: transportOf(mockFetch().fetch) }, "q");
    assert.equal(answer.status, "mixed");
  });

  test("an answer status that is not a string is a contract violation", async () => {
    const body = { ...(await v2Of("search-1.json")), status: 7 };
    assert.throws(
      () => answerFromV2Body(body, { transport: transportOf(mockFetch().fetch) }, "q"),
      (error: unknown) => error instanceof ContractError && error.code === "contract_violation",
    );
  });
});

describe("replacePart", () => {
  // The top-level `release` is the shared one, and `as_of` holds only when every part was read on that day.
  for (const [name, kept, replyRelease, release, asOf] of [
    ["same release", [0, 1], "same", "same", "2026-12-14"],
    ["only part replaced", [1], "r".repeat(64), "r".repeat(64), "2026-12-15"],
  ] as const) {
    test(`reads release and day from the parts: ${name}`, async () => {
      const whole = await v2Of("search-two-parts-candidates.json");
      const asked = {
        ...whole,
        release: "same",
        as_of: "2026-12-14",
        parts: kept.map((index) => partsOf(whole)[index]),
      };
      const reply = {
        ...(await describedAs(`spec_${"1".repeat(32)}`)),
        release: replyRelease,
        as_of: replyRelease === "same" ? "2026-12-14" : "2026-12-15",
      };
      const replaced = replacePart(asked, kept.length - 1, reply);
      assert.equal(replaced["release"], release);
      assert.equal(replaced["as_of"], asOf);
    });
  }

  test("refuses a reply read against another release", async () => {
    const whole = await v2Of("search-two-parts-candidates.json");
    const asked = { ...whole, release: "same", as_of: "2026-12-14" };
    const reply = {
      ...(await describedAs(`spec_${"1".repeat(32)}`)),
      release: "r".repeat(64),
      as_of: "2026-12-15",
    };
    assert.throws(
      () => replacePart(asked, 1, reply),
      (error: unknown) => error instanceof InvalidRequestError && error.code === "choice_invalid",
    );
  });
});
