/**
 * The bodies `client.search` posts and the reader of an answer, as the Python client's
 * tests/search/test_answer_v2.py checks them.
 *
 * The answers in `python/tests/data-v2/`, which the Python client's tests read too, are generated
 * by dfo-apis's `scripts/project_consumer_fixtures.py`.
 */

import assert from "node:assert/strict";
import { readdir } from "node:fs/promises";
import { describe, test } from "node:test";

import Ajv2020 from "ajv/dist/2020.js";

import { clientOver } from "../src/client.ts";
import { envFrom } from "../src/config/env.ts";
import { IncompleteAnswerError, RateLimitError } from "../src/core/errors.ts";
import { loadGap } from "../src/datasets/saved.ts";
import { isKnownPart, partText } from "../src/core/parts.ts";
import type { AnswerContext } from "../src/search/answer.ts";
import { answerFromV2Body, partsBody } from "../src/search/answer-v2.ts";
import { codeParts } from "../src/search/structured.ts";
import type { CodeSearchOptions } from "../src/search/structured.ts";
import { Transport } from "../src/http/transport.ts";
import type { TransportOptions } from "../src/http/transport.ts";
import { contractJson, json, mockFetch, recordedV2 as v2Of } from "./support.ts";
import { v2Problem } from "./v2-bodies.ts";

const ORIGIN = "https://api.example.org";
const RESOLVE_V2 = `${ORIGIN}/v2/search/resolve`;
const KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe";
/** The codes the search behind `search-codes.json` named, one per part. */
const CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD", "XX.NOPE.CD"];

/** The members of a `/v2` part these tests read. */
type WirePart = {
  status: string;
  dataset: { id: string };
  alternatives?: { relation: string; settled_by?: string }[];
  candidates: { dataset: { id: string }; reason?: string }[];
  refusal: { code: string; detail?: string };
  question?: string;
  sentence?: string;
  warnings?: { code: string; severity: string; detail?: string }[];
  departures?: { code: string; detail: string; asked?: string; served?: string }[];
  steps?: { verb: string; phrase: string; over?: string }[];
  assumptions?: { code: string; about: string }[];
};

const ANSWERS = (await readdir(new URL("../../python/tests/data-v2/", import.meta.url)))
  .filter((name) => name.endsWith(".json") && !["manifest.json", "equality.json"].includes(name))
  .sort();

/** A context whose transport fails any request. */
function offline(): AnswerContext {
  return {
    transport: transportOf(() => {
      throw new Error("a reader test sends no request");
    }),
  };
}

function transportOf(
  fetch: typeof globalThis.fetch,
  options: Partial<TransportOptions> = {},
): Transport {
  return new Transport({
    baseUrl: ORIGIN,
    apiKey: KEY,
    env: envFrom({}),
    readCredentialsFile: () => null,
    maxRetries: 0,
    fetch,
    ...options,
  });
}

describe("the generated fixtures", () => {
  for (const name of ANSWERS) {
    test(`${name} reads`, async () => {
      const body = await v2Of(name);
      const answer = answerFromV2Body(body, offline(), String(body["question"]));
      const wire = body["parts"] as WirePart[];
      assert.equal(answer.status, body["status"]);
      assert.equal(answer.sentence, body["sentence"] ?? null);
      if (body["status"] === "declined") {
        assert.equal(answer.kind, "declined");
        assert.equal(answer.reason, (body["refusal"] as { code: string }).code);
        return;
      }
      assert.equal(answer.parts.length, wire.length);
      answer.parts.forEach((part, index) => {
        const sent = wire[index]!;
        assert.equal(part.status, sent.status);
        assert.ok(isKnownPart(part), `part ${index} narrows on its status`);
        assert.equal(partText(part), sent.question ?? null);
        assert.equal(part["rendered_sentence"], sent.sentence ?? null);
        const facts = answer.facts[index]!;
        assert.deepEqual(
          facts.warnings.map((each) => [each.code, each.severity, each.message]),
          (sent.warnings ?? []).map((each) => [each.code, each.severity, each.detail ?? ""]),
        );
        assert.deepEqual(
          facts.departures.map(({ code, text, asked, shown }) => [code, text, asked, shown]),
          (sent.departures ?? []).map((each) => [
            each.code,
            each.detail,
            each.asked ?? null,
            each.served ?? null,
          ]),
        );
        assert.deepEqual(
          facts.operations.map(({ verb, phrase, over }) => [verb, phrase, over ?? null]),
          (sent.steps ?? []).map((each) => [each.verb, each.phrase, each.over ?? null]),
        );
        assert.deepEqual(
          (facts.assumptions ?? []).map((each) => [each.kind, each.binding_ref]),
          (sent.assumptions ?? []).map((each) => [each.code, each.about]),
        );
        assert.ok((facts.assumptions ?? []).every((each) => each.text));
        assert.deepEqual(
          facts.alternatives.map((each) => each.relation),
          (sent.alternatives ?? []).map((each) => each.relation),
        );
        assert.deepEqual(
          facts.alternatives.map((each) => each.settledBy),
          (sent.alternatives ?? []).map((each) => each.settled_by ?? null),
        );
        switch (part.status) {
          case "definite":
            assert.equal(part.spec.spec_id, sent.dataset.id);
            assert.deepEqual(part.spec.definition.identity, {});
            break;
          case "candidates":
            assert.deepEqual(
              answer.gaps
                .find((gap) => gap.partIndex === index)
                ?.options.map((o) => (o.kind === "candidate" ? [o.spec.spec_id, o.reason] : null)),
              sent.candidates.map((c) => [c.dataset.id, c.reason ?? null]),
            );
            break;
          case "no_data":
            assert.equal(part.no_data.reason, sent.refusal.code);
            assert.equal(part.no_data["message"] ?? null, sent.refusal.detail ?? null);
            assert.equal(facts.refusal?.code, sent.refusal.code);
            break;
          case "unsupported":
            assert.equal(part.unsupported.code, sent.refusal.code);
            assert.equal(part.unsupported["detail"] ?? null, sent.refusal.detail ?? null);
            assert.equal(facts.refusal?.code, sent.refusal.code);
            break;
        }
      });
      const gapped = new Set(answer.gaps.map((gap) => gap.partIndex));
      assert.deepEqual(answer.datasets, [
        ...new Set(
          answer.parts.flatMap((part, index) =>
            isKnownPart(part) && part.status === "definite" && !gapped.has(index)
              ? [part.spec.spec_id]
              : [],
          ),
        ),
      ]);
    });
  }

  test("a next request keeps the schema its body is written to", async () => {
    const body = await v2Of("search-catalogue.json");
    const refusal = body["refusal"] as { next: unknown[] };
    refusal.next.push({
      method: "POST",
      href: "/v2/datasets",
      body_schema: "DatasetCreateRequest",
    });
    const answer = answerFromV2Body(body, offline(), String(body["question"]));
    const template = answer.refusal?.next[1];
    assert.deepEqual([template?.body, template?.bodySchema], [null, "DatasetCreateRequest"]);
  });

  test("a declined answer keeps its refusal and next request", async () => {
    const body = await v2Of("search-catalogue.json");
    const answer = answerFromV2Body(body, offline(), String(body["question"]));
    assert.deepEqual(
      [answer.kind, answer.status, answer.reason],
      ["declined", "declined", "catalogue_question"],
    );
    const { refusal } = answer;
    assert.ok(refusal !== null);
    assert.equal(refusal.action, "fix");
    assert.deepEqual(
      refusal.next.map((each) => [each.method, each.href]),
      [["GET", "/v2/graph/node?kind=source"]],
    );
  });

  test("loose_match keeps its params", async () => {
    const body = await v2Of("search-debt-stock-ken.json");
    const answer = answerFromV2Body(body, offline(), String(body["question"]));
    assert.deepEqual(
      answer.facts[0]!.warnings.filter((n) => n.code === "loose_match").map((n) => n.params),
      [{ label: "Outstanding external debt" }],
    );
  });

  test("a warning's params keep every JSON value", async () => {
    const body = await v2Of("search-4.json");
    const parts = body["parts"] as { warnings?: { params?: Record<string, unknown> }[] }[];
    const params = {
      members: [{ dcid: "country/KEN", share: 0.5 }, "plain"],
      flag: true,
      nested: { depth: { n: 1 } },
      none: null,
    };
    parts.flatMap((part) => part.warnings ?? [])[0]!.params = params;
    const answer = answerFromV2Body(body, offline(), String(body["question"]));
    const kept = answer.facts.flatMap((fact) => fact.warnings.map((n) => n.params));
    assert.deepEqual(kept[0], params);
  });

  test("a warning names the dataset it is about", async () => {
    const body = await v2Of("search-codes.json");
    const id = `spec_${"a".repeat(32)}`;
    const href = `/v2/datasets/${id}`;
    const warning = { code: "date_coverage_partial", severity: "warn", detail: "Cut." };
    for (const holder of [body, ...(body["parts"] as Record<string, unknown>[])]) {
      holder["warnings"] = [
        { ...warning, dataset: { id, href } },
        warning,
        { ...warning, dataset: { id: 7, href } },
      ];
    }
    const codes = ["DT.TDS.MLAT.CD", "DT.TDS.DEGG.CD", "XX.NOPE.CD"];
    const answer = answerFromV2Body(body, offline(), null, null, codes);
    const read = [answer, ...answer.facts].map(({ warnings }) => warnings);
    const raw = answer.parts.map(
      (part) => (part as { warnings?: typeof answer.warnings }).warnings,
    );
    for (const warnings of [...read, ...raw]) {
      assert.deepEqual(
        warnings?.map((each) => each.spec_id),
        [id, undefined, undefined],
      );
    }
  });

  // The part has no warning of its own, so the candidate is the one place that says why it has
  // no figures. Readings of one dataset each keep their own, and a severity this client does not
  // know reads as `warn`.
  test("a candidate's own warning prints under it and is saved", async () => {
    const body = await v2Of("search-2.json");
    const [part] = body["parts"] as { candidates: Record<string, unknown>[] }[];
    const [first, withheld, last] = [0, 1, 2].map((index) => part!.candidates[index]!) as [
      Record<string, unknown>,
      Record<string, unknown>,
      Record<string, unknown>,
    ];
    first["dataset"] = last["dataset"] = withheld["dataset"];
    const { id } = withheld["dataset"] as { id: string };
    withheld["warnings"] = [
      {
        code: "observations_withdrawn",
        severity: "warn",
        detail: "The published figures are withdrawn.",
        dataset: withheld["dataset"],
      },
      { code: "routine", severity: "info", detail: "Kept out of the text." },
    ];
    last["warnings"] = [{ code: "heavier", severity: "severe", detail: "Unsafe." }];
    const answer = answerFromV2Body(body, offline(), "q", null);
    const [gap] = answer.gaps;
    const { partIndex: part_index, part: raw, kind, message: said } = gap!;
    const saved = JSON.stringify({ part_index, part: raw, kind, message: said, options: [] });
    const loaded = loadGap(JSON.parse(saved), "/missing/0");
    for (const { options } of [gap!, loaded]) {
      assert.deepEqual(
        options.map((option) =>
          option.kind === "candidate"
            ? option.warnings.map((each) => [each.code, each.spec_id])
            : null,
        ),
        [
          [],
          [
            ["observations_withdrawn", id],
            ["routine", undefined],
          ],
          [["heavier", undefined]],
        ],
      );
    }
    assert.deepEqual(answer.facts[0]!.warnings, []);

    let message = "";
    await assert.rejects(answer.fetch(), (error: unknown) => {
      assert.ok(error instanceof IncompleteAnswerError);
      message = error.message;
      return true;
    });
    for (const shown of [String(answer), message]) {
      const lines = shown.split("\n");
      const at = lines.findIndex((line) => line.startsWith("    [1] "));
      assert.equal(lines[at + 1], "        Note: The published figures are withdrawn.");
      assert.ok(lines[at + 2]!.startsWith("    [2] "));
      assert.equal(lines[at + 3], "        Note: Unsafe.");
      assert.equal(shown.split("Note: ").length, 3);
    }
  });

  test("an answer that could not read the years sent is refused", async () => {
    const body = await v2Of("search-codes.json");
    const parts = body["parts"] as Record<string, unknown>[];
    parts[0]!["warnings"] = [{ code: "time_text_not_parsed", severity: "warn", detail: "Unread." }];
    assert.throws(
      () =>
        answerFromV2Body(
          body,
          offline(),
          null,
          null,
          parts.map(() => null),
        ),
      { code: "contract_violation", message: /time_text_not_parsed/ },
    );
  });

  test("a code part whose code name names another code is a gap", async () => {
    const body = await v2Of("search-codes.json");
    const codes = ["DT.TDS.MLAT.CD", "DT.TDS.DEGG.CD", "XX.NOPE.CD"];
    const answer = answerFromV2Body(body, offline(), null, null, codes);
    assert.deepEqual(
      answer.gaps.map((gap) => [gap.partIndex, gap.kind]),
      [
        [1, "no_data"],
        [2, "no_data"],
      ],
    );
    const parts = body["parts"] as { dataset: { id: string } }[];
    assert.deepEqual(answer.datasets, [parts[0]!.dataset.id]);
  });

  // The same code text with `exact` false or missing leaves a gap, so `fetch` asks the reader to
  // confirm it.
  for (const [name, change] of [
    ["inexact", (code: Record<string, unknown>) => (code["exact"] = false)],
    ["exactness unknown", (code: Record<string, unknown>) => delete code["exact"]],
    ["another code", (code: Record<string, unknown>) => (code["text"] = "DT.TDS.BLAT.CD")],
  ] as const) {
    test(`a code part is confirmed only by an exact code name: ${name}`, async () => {
      const body = await v2Of("search-codes.json");
      const exact = answerFromV2Body(body, offline(), null, null, CODES);
      assert.deepEqual(
        exact.gaps.map((gap) => gap.partIndex),
        [2],
      );
      const parts = body["parts"] as {
        names: Record<string, unknown>[];
        dataset: { id: string };
      }[];
      change(parts[0]!.names.find((each) => each["kind"] === "code")!);
      const answer = answerFromV2Body(body, offline(), null, null, CODES);
      assert.deepEqual(
        answer.gaps.map((gap) => [gap.partIndex, gap.kind]),
        [
          [0, "no_data"],
          [2, "no_data"],
        ],
      );
      assert.deepEqual(answer.datasets, [parts[1]!.dataset.id]);
    });
  }

  test("a code part reads its names and not its tokens", async () => {
    const body = await v2Of("search-codes.json");
    const part = (body["parts"] as Record<string, unknown>[])[0]!;
    part["tokens"] = [
      ...((part["tokens"] as unknown[] | undefined) ?? []),
      { kind: "code", text: "DT.TDS.MLAT.CD", segment: "byline" },
    ];
    part["names"] = (part["names"] as Record<string, unknown>[]).filter(
      (each) => each["kind"] !== "code",
    );
    const answer = answerFromV2Body(body, offline(), null, null, CODES);
    assert.deepEqual(
      answer.gaps.map((gap) => gap.partIndex),
      [0, 2],
    );
  });
});

describe("client.search", () => {
  test("a question posts to /v2/search/resolve and reads the answer", async () => {
    const body = await v2Of("search-oda-deu-ken.json");
    const { fetch, seen } = mockFetch(json(body));
    const answer = await clientOver(transportOf(fetch)).search(String(body["question"]));
    assert.deepEqual(
      seen.map((r) => [r.method, r.url]),
      [["POST", RESOLVE_V2]],
    );
    assert.deepEqual(JSON.parse(seen[0]!.body!), { question: body["question"] });
    const [part] = body["parts"] as { dataset: { id: string } }[];
    assert.deepEqual(answer.datasets, [part!.dataset.id]);
    assert.equal(answer.complete, true);
  });

  test("a problem raises by its action", async () => {
    const { fetch } = mockFetch(() => v2Problem("rate_limited"));
    await assert.rejects(
      clientOver(transportOf(fetch)).search("aid to Kenya"),
      (error: unknown) => {
        assert.ok(error instanceof RateLimitError);
        assert.equal(error.retryable, true);
        return true;
      },
    );
  });

  test("a search by codes posts a parts body", async () => {
    const body = await v2Of("search-codes.json");
    const { fetch, seen } = mockFetch(json(body));
    const answer = await clientOver(transportOf(fetch)).search({
      codes: CODES,
      entities: { destination: ["country/KEN"] },
      window: [2015, 2020],
    });
    assert.deepEqual(JSON.parse(seen[0]!.body!), {
      parts: CODES.map((code) => ({
        text: code,
        separate: true,
        entities: [{ text: "country/KEN", node: "country/KEN", role: "recipient" }],
        time: "2015 to 2020",
        code,
      })),
    });
    assert.deepEqual(
      answer.gaps.map((gap) => gap.partIndex),
      [2],
    );
  });
});

const STRUCTURED: CodeSearchOptions[] = [
  { codes: ["DT.TDS.DEGG.CD"] },
  {
    codes: ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"],
    variable: "debt service",
    entities: { origin: ["country/DEU"], destination: ["country/KEN"] },
    window: "latest",
    openRoles: ["origin"],
    source: "IDS",
  },
  { codes: ["NY.GDP.MKTP.CD"], entities: { place: ["country/NGA"] }, window: "all" },
];

test("a parts body posts open roles as v2 role words", () => {
  const body = partsBody(
    codeParts({ codes: ["DT.TDS.MLAT.CD"], openRoles: ["origin", "destination"] }),
  );
  assert.deepEqual(body.parts[0]!["open_roles"], ["provider", "recipient"]);
});

describe("request bodies match the /v2 contract", async () => {
  const { components } = await contractJson<{ components: unknown }>("v2/openapi.strict.json");
  const ajv = new Ajv2020.default({ strict: false, validateFormats: false });
  const validate = ajv.compile({ $ref: "#/components/schemas/AnswerRequest", components });
  for (const [index, search] of STRUCTURED.entries()) {
    test(`parts body ${index}`, () => {
      const body = partsBody(codeParts(search));
      assert.ok(validate(body), JSON.stringify(validate.errors));
    });
  }
  test("question body", () => {
    assert.ok(validate({ question: "aid to Kenya" }), JSON.stringify(validate.errors));
  });
});
