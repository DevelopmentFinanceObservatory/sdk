/**
 * The actions on an answer from `/v2/search/resolve`: `choose`, `follow`, `fetch`, `toJSON` and
 * `Answer.fromJSON` at format 4, as the Python client's tests/search/test_answer_v2_actions.py
 * checks them.
 *
 * The answers are the generated `/v2` answers in `python/tests/data-v2/`, some with an
 * alternative added that the fixtures do not hold: a source row carrying an `edit`, and a
 * refusal alternative carrying an `ask`. `POST /v2/datasets` is answered by a mock built from the
 * `/v2` contract. When `DFO_V2_OPENAPI` names that contract, the packaged
 * `src/dfo_apis/v2/openapi.json` of dfo-apis, every body a test posts is checked against it, and
 * every answer and dataset a mock serves is checked as well.
 */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import Ajv2020 from "ajv/dist/2020.js";
import { parquetWriteBuffer } from "hyparquet-writer";
import ts from "typescript";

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
import { isKnownPart } from "../src/core/parts.ts";
import { Dataset, Provenance } from "../src/datasets/dataset.ts";
import { Answer, answerFromBody } from "../src/search/answer.ts";
import { answerFromV2Body, replacePart } from "../src/search/answer-v2.ts";
import { PER_DATASET_FETCH } from "../src/search/answer-text.ts";
import { Transport } from "../src/http/transport.ts";
import type { TransportOptions } from "../src/http/transport.ts";
import { json, mockFetch } from "./support.ts";
import type { Seen } from "./support.ts";
import { offContract } from "./served.ts";
import { v2Problem } from "./v2-bodies.ts";

const ORIGIN = "https://api.example.org";
const BASE = `${ORIGIN}/api/v1`;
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

const OPENAPI = process.env["DFO_V2_OPENAPI"];
const CONTRACT: Body =
  OPENAPI === undefined ? {} : (JSON.parse(await readFile(OPENAPI, "utf8")) as Body);
const ajv = new Ajv2020.default({ strict: false, validateFormats: false });
/** Checks a value against a schema of the `/v2` contract, when `DFO_V2_OPENAPI` names one. */
function conforms(schema: string, value: unknown): void {
  if (OPENAPI === undefined) return;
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
    baseUrl: BASE,
    apiKey: KEY,
    env: envFrom({}),
    readCredentialsFile: () => null,
    dataApi: "v2",
    searchApi: "v2",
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

/**
 * The type errors of `code` as a caller writes it, beside `client` and `answer` declared with the
 * package's types, under the repo's own compiler options. It typechecks the source tree, so it
 * takes about a second.
 */
function compileErrors(code: string): string[] {
  const file = fileURLToPath(new URL("./printed.ts", import.meta.url));
  const source = [
    'import type { Answer, Client } from "../src/index.ts";',
    "declare const client: Client;",
    "declare const answer: Answer;",
    code,
  ].join("\n");
  const config = fileURLToPath(new URL("../tsconfig.json", import.meta.url));
  const { options } = ts.parseJsonConfigFileContent(
    ts.readConfigFile(config, (path) => ts.sys.readFile(path)).config as object,
    ts.sys,
    fileURLToPath(new URL("..", import.meta.url)),
  );
  const compilerOptions = { ...options, noEmit: true };
  const host = ts.createCompilerHost(compilerOptions);
  const readSource = host.getSourceFile.bind(host);
  host.getSourceFile = (name, language, ...rest) =>
    name === file
      ? ts.createSourceFile(name, source, language)
      : readSource(name, language, ...rest);
  host.fileExists = (
    (exists) => (name: string) =>
      name === file || exists(name)
  )(host.fileExists.bind(host));
  const program = ts.createProgram([file], compilerOptions, host);
  return ts
    .getPreEmitDiagnostics(program, program.getSourceFile(file))
    .map((each) => ts.flattenDiagnosticMessageText(each.messageText, "\n"));
}

/** The one-part answer Search gives for `{"base": id}`: search-1.json's part, naming `id`. */
async function describedAs(id: string): Promise<Body> {
  const body = await v2Of("search-1.json");
  const [part] = partsOf(body);
  return {
    ...body,
    parts: [{ ...part, dataset: { href: `/v2/datasets/${id}`, id }, alternatives: [] }],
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
    await assert.rejects(
      next.fetch({ window: "latest" }),
      (error: unknown) => error instanceof InvalidRequestError && error.code === "invalid_argument",
    );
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

  test("a client without dataApi v2 refuses before any request", async () => {
    const body = await v2Of("search-2.json");
    const { fetch, seen } = mockFetch();
    const client = clientOver(transportOf(fetch, { dataApi: "v1", searchApi: "v1" }));
    const answer = Answer.fromJSON({ format_version: 4, question: null, answer: body }, client);
    await assert.rejects(
      answer.choose(0),
      (error: unknown) => error instanceof InvalidRequestError && error.code === "invalid_argument",
    );
    assert.equal(seen.length, 0);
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
function storedDataset(status = 201) {
  const dataset = {
    id: STORED,
    kind: "base",
    sentence: "Germany's ODA to Kenya.",
    latest_version: null,
    links: { versions: `/v2/datasets/${STORED}/versions` },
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

  test("an answer from /api/v1 refuses an Alternative before any request", async () => {
    const v1 = JSON.parse(
      await readFile(new URL("../../python/tests/data/search-1.json", import.meta.url), "utf8"),
    ) as Body;
    const { fetch, seen } = mockFetch();
    const answer = answerFromBody(v1, { transport: transportOf(fetch) }, "q");
    const other = answerFromV2Body(
      await v2Of("search-1.json"),
      { transport: transportOf(fetch) },
      "q",
    );
    await assert.rejects(
      answer.follow(other.facts[0]!.alternatives[0]!),
      (error: unknown) => error instanceof InvalidRequestError && error.code === "choice_invalid",
    );
    assert.equal(seen.length, 0);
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
  citation: [],
  warnings: [],
  files: {
    parquet: {
      href: `/v2/datasets/${dataset}/versions/${VERSION}/data?format=parquet`,
      bytes: FILE.byteLength,
      sha256: createHash("sha256").update(FILE).digest("hex"),
      state: "stored",
    },
  },
  facts_format: 1,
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
      gaps.map((gap) => [gap.partIndex, gap.kind, gap.message, gap.part.status]);
    const loaded = await Dataset.fromBytes(await dataset.toBytes());
    assert.deepEqual(readBack(loaded.missing), readBack(dataset.missing));
    const provenance = Provenance.fromJSON(JSON.stringify(dataset.provenance));
    assert.deepEqual(readBack(provenance.missing), readBack(dataset.missing));
  });

  test("an answer naming several datasets names the fetch of each", async () => {
    const fixture = await v2Of("search-codes.json");
    const { fetch, seen } = mockFetch();
    const answer = answerFromV2Body(fixture, { transport: transportOf(fetch) }, null, null, [
      "DT.TDS.MLAT.CD",
      "DT.TDS.BLAT.CD",
      "XX.NOPE.CD",
    ]);
    assert.equal(
      String(answer).split("\n").at(-1),
      `  Or take each answered dataset: ${PER_DATASET_FETCH}`,
    );
    await assert.rejects(answer.fetch({ partial: true }), (error: unknown) => {
      assert.ok(error instanceof InvalidRequestError);
      assert.ok(error.message.includes(PER_DATASET_FETCH));
      return true;
    });
    assert.equal(seen.length, 0);
  });

  // The /v2 data path reads a dataset whole, so a fetch that narrows, converts or asks the long
  // layout sends nothing, to /api/v1 or /v2, and a narrowing or conversion names the edit route.
  for (const [options, edit] of [
    [{ window: [2015, 2020] as [number, number] }, true],
    [{ entities: { destination: ["country/NGA"] } }, true],
    [{ facets: { unit: null } }, true],
    [{ currency: "EUR" }, true],
    [{ layout: "long" as const }, false],
    [{ partyTotals: true }, false],
    [{ onProgress: () => undefined }, false],
  ] as const) {
    test(`refuses ${Object.keys(options)[0]!} before any request`, async () => {
      const { answer, seen } = await answerOver("search-oda-deu-ken.json");
      await assert.rejects(answer.fetch(options), (error: unknown) => {
        assert.ok(error instanceof InvalidRequestError);
        assert.equal(error.code, "invalid_argument");
        assert.equal(error.message.includes("POST /v2/datasets"), edit);
        return true;
      });
      assert.equal(seen.length, 0);
    });
  }

  test("several datasets are refused before any request", async () => {
    const { answer, seen } = await answerOver("probe-resubmit-candidate-chosen.json");
    assert.equal(answer.datasets.length, 2);
    await assert.rejects(answer.fetch(), (error: unknown) => {
      assert.ok(error instanceof InvalidRequestError);
      assert.equal(error.code, "invalid_argument");
      assert.ok(error.message.includes(PER_DATASET_FETCH));
      return true;
    });
    assert.equal(seen.length, 0);
  });

  test("an answer a choice settled refuses a fetch of both datasets", async () => {
    const fixture = await v2Of("search-two-parts-candidates.json");
    const chosen = partsOf(fixture)[1]!.candidates![0]!.dataset.id;
    const { fetch, seen } = mockFetch(answering(await describedAs(chosen)));
    const answer = answerFromV2Body(fixture, { transport: transportOf(fetch) }, "q");
    const next = await answer.choose(0);
    assert.equal(next.datasets.length, 2);
    const read = Answer.fromJSON(JSON.stringify(next), clientOver(transportOf(fetch)));
    for (const settled of [next, read]) {
      await assert.rejects(settled.fetch(), (error: unknown) => {
        assert.ok(error instanceof InvalidRequestError);
        assert.equal(error.code, "invalid_argument");
        assert.ok(error.message.includes(PER_DATASET_FETCH));
        return true;
      });
    }
    assert.equal(seen.length, 1);
  });

  test("the per-dataset fetch it prints compiles", async () => {
    const { answer } = await answerOver("probe-resubmit-candidate-chosen.json");
    const printed = String(answer).split("\n").at(-1)!;
    assert.ok(printed.endsWith(`: ${PER_DATASET_FETCH}`));
    assert.deepEqual(compileErrors(`${PER_DATASET_FETCH};`), []);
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
