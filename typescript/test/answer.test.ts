import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { inspect } from "node:util";

import { parquetMetadata } from "hyparquet";

import { Answer, answerFromBody, SearchWarning } from "../src/search/answer.ts";
import { partFacts } from "../src/core/parse.ts";
import { isRecord } from "../src/core/json.ts";
import { optionLine } from "../src/search/choices.ts";
import type { AnswerContext, Candidate, Gap, Option } from "../src/search/answer.ts";
import {
  ContractError,
  DeclinedError,
  IncompleteAnswerError,
  InvalidRequestError,
} from "../src/core/errors.ts";
import { toArrow } from "../src/datasets/arrow.ts";
import { clientOver } from "../src/client.ts";
import { Dataset } from "../src/datasets/dataset.ts";
import type { MemberRequest, Narrowing } from "../src/datasets/fetch.ts";
import { search } from "../src/search/search.ts";
import { Transport } from "../src/http/transport.ts";
import type { DfoWarning } from "../src/core/warnings.ts";
import type { CandidatesPart, DefinitePart } from "../src/wire.ts";
import { NO_EXCHANGES, replay, scenarioBytes, scenarios, stepOf } from "./replay.ts";
import type { Scenario } from "./replay.ts";
import { json, mockFetch } from "./support.ts";

const records = new Map((await scenarios()).map((scenario) => [scenario.name, scenario]));
const record = (name: string): Scenario => records.get(name)!;
/** The body of a scenario's first Search response, copied so a test can edit it. */
const body = (name: string): Record<string, unknown> =>
  structuredClone(record(name).exchanges[0]!.response.json) as Record<string, unknown>;

type Context = AnswerContext & {
  built: MemberRequest[][];
  narrowings: (Narrowing | undefined)[];
  warnings: DfoWarning[];
};

/** What the recording builder returns for every fetch: one member of recorded Parquet. */
const builtDataset = await Dataset.create(
  [
    {
      parts: [],
      spec: { spec_id: "spec_offline", definition: {} },
      sentence: "Built offline.",
      contentVersion: "cv_offline",
      manifest: {},
      digest: "sha256:offline",
      rendering: { format: "parquet", bundle: false },
      data: await scenarioBytes("answer-definite-fetch.parquet"),
    },
  ],
  { layout: "long" },
);

/** A context whose transport fails any request, or answers through `fetch`, and whose builder
 *  records its members. */
function offline(fetch?: typeof globalThis.fetch): Context {
  const built: MemberRequest[][] = [];
  const narrowings: (Narrowing | undefined)[] = [];
  const warnings: DfoWarning[] = [];
  return {
    transport: replay(NO_EXCHANGES, fetch === undefined ? {} : { fetch }).transport,
    onWarning: (warning) => warnings.push(warning),
    fetchMembers: (_, members, options) => {
      built.push([...members]);
      narrowings.push(options.narrowing);
      return Promise.resolve(builtDataset);
    },
    built,
    narrowings,
    warnings,
  };
}

/** The error a promise rejects with; the test fails when it resolves. */
async function rejection(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  return assert.fail("the call resolved");
}

const answerOf = (name: string, context: AnswerContext = offline()): Answer =>
  answerFromBody(body(name), context, null);

describe("IncompleteAnswerError", () => {
  test("lists the answered part, the missing one and the partial fetch", async () => {
    const answer = answerOf("answer-mixed-fetch-raises");
    const error = await rejection(answer.fetch());
    assert.ok(error instanceof IncompleteAnswerError);
    assert.equal(error.code, "answer_incomplete");
    assert.equal(error.answer, answer);
    assert.deepEqual(
      error.gaps.map((gap) => [gap.partIndex, gap.kind]),
      [[1, "not_understood"]],
    );
    // Node prints an uncaught error with its own properties; the answer's body stays out.
    assert.ok(!inspect(error, { depth: Infinity }).includes("query_echo"));
    assert.deepEqual(error.message.split("\n"), [
      "Search answered 1 of 2 parts of your question.",
      `  answered "debt service": Kenya's external debt service owed to all creditors, 1970 to 2025. Current US dollars · World Bank International Debt Statistics (IDS).`,
      `  missing  "price of tea": Could not match "price of tea" to a supported indicator. Try a different wording or a related indicator.`,
      "  Or take the answered part: answer.fetch({ partial: true })",
      "[answer_incomplete]",
    ]);
  });

  test("shows a shown warning of the answered part beside its reading", async () => {
    const edited = body("answer-mixed-fetch-raises");
    const [part] = edited["parts"] as DefinitePart[];
    part!.warnings = [
      { code: "stated_choice_not_applied", severity: "info", message: "Provider left out." },
      { code: "trace", severity: "info", message: "Hidden." },
    ];
    const error = await rejection(answerFromBody(edited, offline(), null).fetch());
    assert.ok(error instanceof IncompleteAnswerError);
    const lines = error.message.split("\n");
    assert.equal(lines[2], "    Note: Provider left out.");
    assert.ok(!error.message.includes("Hidden."));
    assert.match(lines[3]!, /^ {2}missing {2}"price of tea"/);
  });

  test("numbers a candidates part's readings and gives the call that settles it", async () => {
    const error = await rejection(answerOf("answer-candidates-choose-fetch").fetch());
    assert.ok(error instanceof IncompleteAnswerError);
    assert.deepEqual(error.message.split("\n"), [
      "Search answered 0 of 1 part of your question.",
      `  missing  "mortality": 2 readings`,
      "    [0] Kenya's deaths rate per 1,000 people, 2013 to 2022 · World Development Indicators",
      "    [1] Kenya's number of deaths, 2018 to 2022 · Kenya Census",
      "  Choose: (await answer.choose(0)).fetch()",
      "[answer_incomplete]",
    ]);
  });

  const hints: [string, string, string[]][] = [
    [
      "a place by its label when one part waits",
      "choose-place-one-part",
      [`  Choose: (await answer.choose("Congo [DRC]")).fetch()`],
    ],
    [
      "a place by its index when its label repeats",
      "choose-refused-shared-label",
      ["  Choose: (await answer.choose(0)).fetch()"],
    ],
    [
      "a part by the word it settles, or by its words when the word repeats",
      "choose-place-two-parts",
      [
        `  Choose: (await answer.choose("Congo [DRC]", { part: "GDP" })).fetch()`,
        `  Choose: (await answer.choose("Congo [DRC]", { part: "ODA disbursements" })).fetch()`,
      ],
    ],
  ];
  for (const [name, scenario, expected] of hints) {
    test(`names ${name}`, async () => {
      const error = (await rejection(answerOf(scenario).fetch())) as IncompleteAnswerError;
      assert.deepEqual(error.message.split("\n").slice(-expected.length - 1), [
        ...expected,
        "[answer_incomplete]",
      ]);
    });
  }

  test("names a reading by its index and its part when several parts wait", async () => {
    const answer = answerOf("resubmit-candidates-sibling");
    const error = (await rejection(answer.fetch())) as IncompleteAnswerError;
    const calls = error.message.split("\n").filter((line) => line.startsWith("  Choose: "));
    assert.deepEqual(
      calls,
      answer.gaps.map(
        (gap) =>
          `  Choose: (await answer.choose(0, { part: ${JSON.stringify(gap.part.variable_text)} })).fetch()`,
      ),
    );
    assert.equal(calls.length, 2);
  });
});

const ASSUMED = {
  kind: "declared_default",
  binding_ref: "how:dac2aAidType",
  text: "official development assistance",
  refs: ["DAC2aAidType206"],
};

describe("gaps", () => {
  test("a candidate splits its sentence into label, source and unit, and carries its assumptions", () => {
    const edited = body("answer-candidates-choose-fetch");
    const [part] = edited["parts"] as CandidatesPart[];
    const [first, second] = part!.candidates.specs;
    part!.reading_assumptions = { [first!.spec_id]: [ASSUMED] };
    // The recorded readings name no unit in their byline, so the first is given one.
    const unit = "Deaths per 1,000 people";
    first!.resolved.sentence_plan = [
      ...(first!.resolved.sentence_plan ?? []),
      { kind: "slot", axis: "unit", segment: "byline", text: unit },
    ];
    const [candidate, other] = answerFromBody(edited, offline(), null).gaps[0]!.options;
    assert.ok(candidate?.kind === "candidate" && other?.kind === "candidate");
    assert.deepEqual(
      {
        label: candidate.label,
        source: candidate.source,
        unit: candidate.unit,
        assumptions: candidate.assumptions,
      },
      {
        label: "Kenya's deaths rate per 1,000 people, 2013 to 2022.",
        source: "World Development Indicators",
        unit,
        assumptions: [ASSUMED],
      },
    );
    assert.equal(other.spec.spec_id, second!.spec_id);
    assert.equal(other.unit, null);
    assert.deepEqual(other.assumptions, []);
  });

  for (const sentence of [undefined, ""]) {
    test(`a candidate with no heading and ${sentence === undefined ? "no" : "an empty"} sentence has a null label`, () => {
      const edited = body("answer-candidates-choose-fetch");
      const [part] = edited["parts"] as CandidatesPart[];
      const { resolved } = part!.candidates.specs[0]!;
      delete resolved.sentence_plan;
      if (sentence === undefined) delete resolved.rendered_sentence;
      else resolved.rendered_sentence = sentence;
      const [candidate] = answerFromBody(edited, offline(), null).gaps[0]!.options;
      assert.ok(candidate?.kind === "candidate");
      assert.equal(candidate.label, null);
    });
  }

  test("a no_data part with an empty message takes its reason's text", () => {
    const edited = body("answer-mixed-fetch-raises");
    const part = (edited["parts"] as { no_data?: { message: string; reason: string } }[])[1]!;
    part.no_data!.message = "";
    assert.equal(answerFromBody(edited, offline(), null).gaps[0]?.message, part.no_data!.reason);
  });

  test("Search's time limit leaves each no_data part its reason's gap kind", () => {
    const edited = body("answer-mixed-fetch-raises");
    (edited["diagnostics"] as Record<string, unknown>)["timed_out"] = true;
    const answer = answerFromBody(edited, offline(), null);
    assert.equal(answer.timedOut, true);
    assert.deepEqual(
      answer.gaps.map((gap) => [gap.partIndex, gap.kind, gap.options.length]),
      [[1, "not_understood", 0]],
    );
  });

  test("a part whose own reason is timed_out marks the answer and its JSON timed out", () => {
    const edited = body("answer-mixed-fetch-raises");
    (edited["diagnostics"] as Record<string, unknown>)["timed_out"] = false;
    const parts = edited["parts"] as { no_data?: { reason: string } }[];
    parts[1]!.no_data!.reason = "timed_out";
    const answer = answerFromBody(edited, offline(), null);
    assert.equal(answer.timedOut, true);
    const client = clientOver(offline().transport);
    assert.equal(Answer.fromJSON(JSON.stringify(answer), client).timedOut, true);
  });

  test("diagnostics holds the response's diagnostics, or nothing when it sent none", () => {
    for (const name of ["answer-mixed-fetch-raises", "answer-declined"]) {
      assert.deepEqual(answerOf(name).diagnostics, body(name)["diagnostics"], name);
    }
    const bare = body("answer-declined");
    delete bare["diagnostics"];
    assert.deepEqual(answerFromBody(bare, offline(), null).diagnostics, {});
  });

  test("a place option carries the index of the wording it settles, or null", () => {
    const edited = body("search-place-ambiguous");
    const [part] = edited["parts"] as { no_data: { options: Record<string, unknown>[] } }[];
    const [option] = part!.no_data.options;
    part!.no_data.options = [0, 1, undefined, -1, 1.5, "0", true].map((choice) => ({
      ...option,
      entity_choice: choice,
    }));
    const options = answerFromBody(edited, offline(), null).gaps[0]!.options as Option[];
    assert.deepEqual(
      options.map((each) => each.entityChoice),
      [0, 1, null, null, null, null, null],
    );
  });

  test("a no_data reason with no contract row is a no_data gap", () => {
    const edited = body("search-place-ambiguous");
    const [part] = edited["parts"] as { no_data: { reason: string } }[];
    part!.no_data.reason = "reason_from_a_later_server";
    assert.equal(answerFromBody(edited, offline(), null).gaps[0]?.kind, "no_data");
  });
});

describe("choose", () => {
  test("refuses a part that offers no options, with no request", async () => {
    const edited = body("search-place-ambiguous");
    const [part] = edited["parts"] as { no_data: { options: unknown[] } }[];
    part!.no_data.options = [];
    const answer = answerFromBody(edited, offline(), null);
    await assert.rejects(answer.choose(0), (error: unknown) => {
      assert.ok(error instanceof InvalidRequestError);
      assert.equal(error.code, "choice_invalid");
      return true;
    });
  });

  const queries: [string, (query: { parts: unknown[] }) => unknown][] = [
    ["no data_query", () => undefined],
    ["an empty data_query", () => ({})],
    ["a two-part data_query", (query) => ({ ...query, parts: [query.parts[0], query.parts[0]] })],
  ];
  for (const name of ["choose-place-one-part", "choose-place-two-parts"]) {
    for (const [what, edit] of queries) {
      test(`refuses an option with ${what} in ${name}, with no request`, async () => {
        const edited = body(name);
        const parts = edited["parts"] as { no_data?: { options: Record<string, unknown>[] } }[];
        const part = parts.find((candidate) => candidate.no_data !== undefined)!;
        for (const option of part.no_data!.options) {
          option["data_query"] = edit(option["data_query"] as { parts: unknown[] });
        }
        const answer = answerFromBody(edited, offline(), null);
        const index = parts.indexOf(part);
        await assert.rejects(answer.choose(0, { part: index }), {
          name: "ContractError",
          code: "contract_violation",
        });
      });
    }
  }

  const invalidChoices: [string, () => Promise<Answer>][] = [
    ["an answer with nothing to choose", () => answerOf("answer-definite-fetch").choose(0)],
    ["an option label no option has", () => answerOf("choose-place-one-part").choose("Nowhere")],
    ["an option index out of range", () => answerOf("choose-place-one-part").choose(2)],
    [
      "a boolean option key",
      () => answerOf("choose-place-one-part").choose(false as unknown as number),
    ],
    ["no part when several await a choice", () => answerOf("choose-place-two-parts").choose(0)],
    [
      "a word two parts share",
      () => answerOf("choose-place-two-parts").choose("Congo [DRC]", { part: "Congo" }),
    ],
    ["a part index out of range", () => answerOf("choose-place-one-part").choose(0, { part: 3 })],
    [
      "a boolean part key",
      () => answerOf("choose-place-two-parts").choose(0, { part: true as unknown as number }),
    ],
    [
      "a part that already has a reading",
      () => answerOf("answer-mixed-fetch-raises").choose(0, { part: 0 }),
    ],
  ];
  for (const [name, choose] of invalidChoices) {
    test(`refuses ${name}, with no request`, async () => {
      await assert.rejects(choose(), { name: "InvalidRequestError", code: "choice_invalid" });
    });
  }

  // Each row names a part or an option that matches nothing, and the refusal's advice and the
  // choices it lists on its second line.
  for (const [name, choose, advice, choices] of [
    [
      "a label in another case",
      () => answerOf("choose-place-one-part").choose("congo [drc]"),
      'did you mean "Congo [DRC]"?',
      "0 = Congo [DRC], 1 = Congo [Republic]",
    ],
    [
      "a label like none",
      () => answerOf("choose-place-one-part").choose("Kinshasa"),
      "name it by index or label:",
      "0 = Congo [DRC], 1 = Congo [Republic]",
    ],
    [
      "a part word one letter short",
      () => answerOf("choose-place-two-parts").choose(0, { part: "GD" }),
      'did you mean "GDP"?',
      "0 = GDP / Congo's, 1 = ODA disbursements / Congo's",
    ],
  ] as const) {
    test(`refuses ${name} with the nearest match and the choices`, async () => {
      const error = await rejection(choose());
      assert.ok(error instanceof InvalidRequestError);
      assert.equal(error.code, "choice_invalid");
      const [first, second, bracket] = error.message.split("\n");
      assert.ok(first!.endsWith(advice), first);
      assert.equal(second, `  ${choices}`);
      assert.equal(bracket, "[choice_invalid]");
    });
  }

  test("refuses an option out of range with the options it offers", async () => {
    await assert.rejects(answerOf("choose-place-one-part").choose(5), {
      code: "choice_invalid",
      message: /offers 2: 0 = Congo \[DRC\], 1 = Congo \[Republic\]\. \[choice_invalid\]$/,
    });
  });

  test("refuses options that are not an object, with no request", async () => {
    const answer = answerOf("choose-place-two-parts");
    const untyped = answer as unknown as { choose(part: string, option: string): Promise<Answer> };
    await assert.rejects(untyped.choose("GDP", "Congo [DRC]"), {
      name: "InvalidRequestError",
      code: "invalid_argument",
    });
  });

  const refusedSiblingEntry = {
    entry_kind: "placeholder",
    variable_text: "savings",
    status: "no_data",
    reason: "variable_not_resolved",
    restatement: { variable_text: "savings", entities: [] },
    form: { variable_text: "savings", time_text: "since 2015" },
    bound_roles: ["observationAbout"],
    direction_readings: [{ Kenya: "destination" }],
    untold_groups: [["origin"]],
  };
  for (const ready of [true, false]) {
    test(`a pick posts ${ready ? "its ready entry" : "its identity when no ready entry names it"}, and a refused sibling its entry whole`, async () => {
      const resolution = body("resubmit-placeholder-without-restatement");
      const [candidates, refused] = resolution["parts"] as [
        CandidatesPart,
        Record<string, unknown>,
      ];
      const chosen = candidates.candidates.specs[1]!;
      const readyEntry = {
        entry_kind: "identity",
        variable_text: candidates.variable_text,
        identity: chosen.definition.identity,
        asked: { window: "named", excluded_datasets: ["IATI"] },
      };
      const keyedBy = candidates.candidates.specs[ready ? 1 : 0]!.spec_id;
      (candidates as Record<string, unknown>)["reading_entries"] = { [keyedBy]: readyEntry };
      refused["entry"] = refusedSiblingEntry;
      const { fetch, seen } = mockFetch(json(body("answer-definite-fetch")));
      const answer = answerFromBody(resolution, offline(fetch), null);

      await answer.choose(1, { part: 0 });

      const posted = JSON.parse(seen[0]!.body!) as { input: { entries: unknown[] } };
      const picked = ready
        ? readyEntry
        : {
            variable_text: candidates.variable_text,
            entry_kind: "identity",
            identity: chosen.definition.identity,
            ...(chosen.resolved.entity_groups
              ? { entity_groups: chosen.resolved.entity_groups }
              : {}),
            ...(candidates.reading_assumptions?.[chosen.spec_id]
              ? { assumptions: candidates.reading_assumptions[chosen.spec_id] }
              : {}),
          };
      assert.deepEqual(posted.input.entries, [picked, refusedSiblingEntry]);
    });
  }

  test("a several-part choice of a candidate posts identities for the definite and the chosen part", async () => {
    const definite = (body("answer-definite-fetch")["parts"] as DefinitePart[])[0]!;
    const groups = { origin: { label: "Germany", ref: "country/DEU" } };
    definite.spec.resolved.entity_groups = groups;
    // A part without the entry Search built posts the identity built from its spec.
    delete definite["entry"];
    const candidates = (body("answer-candidates-choose-fetch")["parts"] as CandidatesPart[])[0]!;
    // A part without the ready entry for the pick posts the identity built from the candidate.
    delete candidates.reading_entries;
    const chosen = candidates.candidates.specs[1]!;
    const resolution = {
      ...body("answer-definite-fetch"),
      status: "mixed",
      parts: [definite, candidates],
    };
    const { fetch, seen } = mockFetch(json(body("answer-definite-fetch")));
    const answer = answerFromBody(resolution, offline(fetch), null);

    await answer.choose(1, { part: candidates.variable_text! });

    const posted = JSON.parse(seen[0]!.body!) as { input: unknown };
    assert.deepEqual(posted.input, {
      kind: "dataset_resubmit",
      entries: [
        {
          variable_text: definite.variable_text,
          entry_kind: "identity",
          identity: definite.spec.definition.identity,
          entity_groups: groups,
          assumptions: definite.assumptions,
        },
        {
          variable_text: candidates.variable_text,
          entry_kind: "identity",
          identity: chosen.definition.identity,
          ...(chosen.resolved.entity_groups
            ? { entity_groups: chosen.resolved.entity_groups }
            : {}),
          assumptions: candidates.reading_assumptions![chosen.spec_id],
        },
      ],
    });
  });
});

describe("follow", () => {
  const CRS = "provenance/OECDCreditorReportingSystem";
  /** The Search response at `index` of `search-sources-offered`: 0 is a one-part answer whose
   *  part reads DAC2a and offers the CRS and IATI, 2 a two-part answer whose parts both list
   *  sources. */
  const offered = (index: number): Record<string, unknown> =>
    structuredClone(record("search-sources-offered").exchanges[index]!.response.json) as Record<
      string,
      unknown
    >;
  const rowsOf = (wire: Record<string, unknown>): Record<string, unknown>[] =>
    (wire["parts"] as { sources: Record<string, unknown>[] }[])[0]!.sources;

  const CRS_LABEL = "OECD Creditor Reporting System (CRS)";
  const sharingALabel = (): Record<string, unknown> => {
    const wire = offered(0);
    const rows = rowsOf(wire);
    rows[4]!["label"] = rows[0]!["label"];
    return wire;
  };

  for (const [by, source] of [
    ["index", 0],
    ["key", CRS],
    ["label", CRS_LABEL],
  ] as const) {
    test(`posts the row's request unchanged, the row named by its ${by}`, async () => {
      const scenario = record("search-sources-offered");
      const { transport } = replay({ ...scenario, exchanges: scenario.exchanges.slice(1, 2) });
      const answer = answerFromBody(offered(0), { ...offline(), transport }, "ODA to Kenya");
      const rows = answer.facts[0]!.sources;
      assert.deepEqual(
        rows.slice(0, 3).map((row) => [row.key, row.status, row.current, row.reason]),
        [
          [CRS, "offered", false, null],
          ["provenance/OECDDAC1", "greyed", false, "role_not_published"],
          ["provenance/OECDDAC2A", "offered", true, null],
        ],
      );
      const followed = await answer.follow(source);
      assert.deepEqual(
        followed.facts[0]!.sources.filter((row) => row.current).map((row) => row.key),
        [CRS],
      );
      assert.equal(followed.question, "ODA to Kenya");
    });
  }

  const withoutRequest = (): Record<string, unknown> => {
    const wire = offered(0);
    delete rowsOf(wire)[0]!["request"];
    return wire;
  };
  /** Part 0 of the one-part answer with row `at` given row 0's request. */
  const withRequestOn = (at: number) => (): Record<string, unknown> => {
    const wire = offered(0);
    const rows = rowsOf(wire);
    rows[at]!["request"] = rows[0]!["request"];
    return wire;
  };
  /** The CRS row, with its request, at a status this client does not know. */
  const unknownStatus = (): Record<string, unknown> => {
    const wire = offered(0);
    rowsOf(wire)[0]!["status"] = "pending";
    return wire;
  };
  const sharingAKey = (): Record<string, unknown> => {
    const wire = offered(0);
    const rows = rowsOf(wire);
    rows[4]!["key"] = rows[0]!["key"];
    return wire;
  };
  const refused: [string, () => Record<string, unknown>, unknown, unknown][] = [
    ["the current row", () => offered(0), 2, undefined],
    ["the current row by key", () => offered(0), "provenance/OECDDAC2A", 0],
    ["a greyed row", () => offered(0), 1, undefined],
    ["a row out of range", () => offered(0), 5, undefined],
    ["a negative row", () => offered(0), -1, undefined],
    ["a key no row has", () => offered(0), "provenance/Nope", undefined],
    ["a boolean row key", () => offered(0), true, undefined],
    ["a row key of null", () => offered(0), null, undefined],
    ["a boolean part key", () => offered(0), 0, true],
    ["a part out of range", () => offered(0), 0, 1],
    ["no part when several list sources", () => offered(2), 0, undefined],
    ["no part when none lists sources", () => body("answer-candidates-choose-fetch"), 0, undefined],
    ["a part that lists no sources", () => body("answer-mixed-fetch-raises"), 0, 1],
    ["an offered row without a request", withoutRequest, 0, undefined],
    ["a key two rows share", sharingAKey, CRS, undefined],
    ["a label two rows share", sharingALabel, CRS_LABEL, undefined],
    [
      "no part when no part has a row to follow",
      () => body("choose-option-beside-definite"),
      0,
      undefined,
    ],
    ["the current row though it carries a request", withRequestOn(2), 2, undefined],
    ["a greyed row though it carries a request", withRequestOn(1), 1, undefined],
    ["a row of an unknown status in a named part", unknownStatus, CRS, 0],
  ];
  for (const [name, wire, source, part] of refused) {
    test(`refuses ${name}, with no request`, async () => {
      const answer = answerFromBody(wire(), offline(), null);
      const untyped = answer as unknown as {
        follow(source: unknown, options: { part?: unknown }): Promise<Answer>;
      };
      const error = await rejection(untyped.follow(source, part === undefined ? {} : { part }));
      assert.ok(error instanceof InvalidRequestError);
      assert.equal(error.code, "choice_invalid");
      assert.equal(error.traceId, null);
    });
  }

  test("a choice beside a followed part posts the part's entry unchanged", async () => {
    const scenario = record("choose-beside-followed-source");
    const { transport } = replay({ ...scenario, exchanges: scenario.exchanges.slice(1) });
    const first = structuredClone(scenario.exchanges[0]!.response.json) as Record<string, unknown>;
    const followed = await answerFromBody(first, { ...offline(), transport }, null).follow(CRS, {
      part: 1,
    });
    const { entry } = followed.parts[1]!;
    assert.ok(isRecord(entry) && "origin" in entry);
    // The replay refuses a request whose body differs from the recorded one, which posts it.
    await followed.choose(0, { part: 0 });
    const posted = scenario.exchanges[2]!.request.json as { input: { entries: unknown[] } };
    assert.deepEqual(posted.input.entries[1], entry);
  });

  /** Swaps the CRS row and the IATI row of a part's `sources`. */
  const swapRows = (rows: unknown[]): void => {
    [rows[0], rows[4]] = [rows[4], rows[0]];
  };
  const swaps: [string, (answer: Answer) => void][] = [
    [
      "in its exported JSON",
      (answer) => {
        const { answer: body } = answer.toJSON() as unknown as {
          answer: { parts: { sources: unknown[] }[] };
        };
        swapRows(body.parts[0]!.sources);
      },
    ],
    [
      "in the part it holds, which refuses the edit",
      (answer) => {
        assert.throws(() => {
          swapRows(answer.parts[0]!["sources"] as unknown[]);
        }, TypeError);
      },
    ],
  ];
  for (const [name, swap] of swaps) {
    test(`follows the row a key names after its rows are swapped ${name}`, async () => {
      const scenario = record("search-sources-offered");
      // The replay refuses a request whose body differs from the recorded CRS request.
      const { transport } = replay({ ...scenario, exchanges: scenario.exchanges.slice(1, 2) });
      const answer = answerFromBody(offered(0), { ...offline(), transport }, null);
      assert.equal(answer.facts[0]!.sources.length, 5);
      swap(answer);
      const followed = await answer.follow(CRS);
      assert.deepEqual(
        followed.facts[0]!.sources.filter((row) => row.current).map((row) => row.key),
        [CRS],
      );
    });
  }

  /** The CRS row's request with its first entry's words edited. */
  const editRequest = (rows: Record<string, unknown>[]): void => {
    const request = rows[0]!["request"] as { entries: { variable_text: string }[] };
    request.entries[0]!.variable_text = "edited";
  };
  const edits: [string, (rows: Record<string, unknown>[]) => void][] = [
    ["its rows swapped", swapRows],
    ["a request edited", editRequest],
  ];
  /** An answer read from a caller-owned value, and that value's first part's rows. */
  const reads: [
    string,
    (context: Context) => { answer: Answer; rows: Record<string, unknown>[] },
  ][] = [
    [
      "revived from a parsed value",
      (context) => {
        const saved = answerFromBody(offered(0), offline(), null).toJSON() as unknown as {
          answer: Record<string, unknown>;
        };
        const answer = Answer.fromJSON(saved, clientOver(context.transport));
        return { answer, rows: rowsOf(saved.answer) };
      },
    ],
    [
      "read live from a body",
      (context) => {
        const wire = offered(0);
        return { answer: answerFromBody(wire, context, null), rows: rowsOf(wire) };
      },
    ],
  ];
  for (const [read, from] of reads) {
    for (const [name, edit] of edits) {
      test(`an answer ${read} keeps the rows it shows once its input has ${name}`, async () => {
        const scenario = record("search-sources-offered");
        // The replay refuses a request whose body differs from the recorded CRS request.
        const { transport } = replay({ ...scenario, exchanges: scenario.exchanges.slice(1, 2) });
        const { answer, rows } = from({ ...offline(), transport });
        assert.equal(answer.facts[0]!.sources[0]!.key, CRS);
        const saved = JSON.stringify(answer);
        edit(rows);
        assert.equal(JSON.stringify(answer), saved);
        const followed = await answer.follow(0);
        assert.deepEqual(
          followed.facts[0]!.sources.filter((row) => row.current).map((row) => row.key),
          [CRS],
        );
      });
    }
  }

  test("refuses a part word that names no part with the nearest and the sourced parts", async () => {
    const error = await rejection(
      answerFromBody(offered(2), offline(), null).follow(0, { part: "gross OD" }),
    );
    assert.ok(error instanceof InvalidRequestError);
    assert.deepEqual(error.message.split("\n"), [
      'No part is named "gross OD"; did you mean "gross ODA"?',
      "  0 = gross ODA, 1 = net ODA",
      "[choice_invalid]",
    ]);
  });

  test("holds each row's request frozen, apart from the part it was read from", () => {
    const wire = offered(0);
    const answer = answerFromBody(wire, offline(), null);
    const { request } = answer.facts[0]!.sources[0]!;
    assert.ok(request !== null);
    const [entry] = request.entries;
    assert.throws(() => {
      (entry as { variable_text: string }).variable_text = "edited";
    }, TypeError);
    (rowsOf(wire)[0]!["request"] as { kind: string }).kind = "edited";
    assert.equal(request.kind, "dataset_resubmit");
  });

  test("refuses a key no row has with the nearest key and the rows", async () => {
    const error = await rejection(
      answerFromBody(offered(0), offline(), null).follow("provenance/OECDDAC2"),
    );
    assert.ok(error instanceof InvalidRequestError);
    assert.deepEqual(error.message.split("\n"), [
      'Part 0 lists no source "provenance/OECDDAC2"; did you mean "provenance/OECDDAC1"?',
      '  0 = provenance/OECDCreditorReportingSystem "OECD Creditor Reporting System (CRS)", ' +
        '1 = provenance/OECDDAC1 "OECD DAC1", 2 = provenance/OECDDAC2A "OECD DAC2a" (current), ' +
        '3 = provenance/OECDDAC2B "OECD DAC2b", ' +
        '4 = dataset/InternationalAidTransparencyInitiative "IATI"',
      "[choice_invalid]",
    ]);
  });

  test("refuses a label two rows share, listing them by key and label", async () => {
    const error = await rejection(
      answerFromBody(sharingALabel(), offline(), null).follow(CRS_LABEL),
    );
    assert.ok(error instanceof InvalidRequestError);
    assert.deepEqual(error.message.split("\n"), [
      `2 sources of part 0 have the label "${CRS_LABEL}"; name one by its key:`,
      `  0 = provenance/OECDCreditorReportingSystem "${CRS_LABEL}", ` +
        `4 = dataset/InternationalAidTransparencyInitiative "${CRS_LABEL}"`,
      "[choice_invalid]",
    ]);
  });

  test("without a part follows the only part with a row to follow", async () => {
    // Part 0 lists only its current row, so part 1 holds the only row to follow.
    const first = offered(2);
    const gross = (first["parts"] as { sources: Record<string, unknown>[] }[])[0]!;
    gross.sources = gross.sources.filter((row) => row["current"] === true);
    const { fetch, seen } = mockFetch(json(offered(3)));
    await answerFromBody(first, offline(fetch), null).follow(CRS);
    const posted = JSON.parse(seen[0]!.body!) as { input: unknown };
    const net = (first["parts"] as { sources: { request: unknown }[] }[])[1]!;
    assert.deepEqual(posted.input, net.sources[0]!.request);
  });

  test("the answer text names the other sources and the call that follows the first", () => {
    const lines = String(answerFromBody(offered(0), offline(), null)).split("\n");
    assert.deepEqual(lines.slice(1), [
      `  Other sources: ${CRS_LABEL}, IATI · await answer.follow("${CRS}")`,
      "  Fetch: answer.fetch()",
    ]);
  });

  test("the answer text names each part with other sources", () => {
    const lines = String(answerFromBody(offered(2), offline(), null)).split("\n");
    assert.deepEqual(lines.slice(-3), [
      '  Other sources for "gross ODA": OECD DAC2a, IATI · ' +
        'await answer.follow("provenance/OECDDAC2A", { part: "gross ODA" })',
      `  Other sources for "net ODA": ${CRS_LABEL} · ` +
        `await answer.follow("${CRS}", { part: "net ODA" })`,
      "  Fetch: answer.fetch()",
    ]);
  });

  test("without a part lists the parts that have a row to follow", async () => {
    const error = await rejection(answerFromBody(offered(2), offline(), null).follow(CRS));
    assert.ok(error instanceof InvalidRequestError);
    assert.deepEqual(error.message.split("\n"), [
      "2 parts of this answer have another source to follow; name the part: " +
        "answer.follow(source, { part }).",
      "  0 = gross ODA, 1 = net ODA",
      "[choice_invalid]",
    ]);
  });
});

describe("choose by the printed label", () => {
  const printed = "Kenya's number of deaths, 2018 to 2022 · Kenya Census";
  // Each key names the second reading of `answer-candidates-choose-fetch`: its label, and its
  // whole printed line as copied from `String(answer)`, with the white space around it.
  for (const key of ["label", "printed line"] as const) {
    test(`a candidate chosen by its ${key} posts that reading`, async () => {
      const answer = answerOf("answer-candidates-choose-fetch");
      const option = answer.gaps[0]!.options[1] as Candidate;
      assert.ok(String(answer).includes(`[1] ${printed}`), String(answer));
      const given = {
        label: option.label!,
        "printed line": `  ${printed} `,
      }[key];
      const { fetch, seen } = mockFetch(json(body("answer-definite-fetch")));
      await answerFromBody(body("answer-candidates-choose-fetch"), offline(fetch), null).choose(
        given,
      );
      const posted = JSON.parse(seen[0]!.body!) as {
        input: { entries: { identity: unknown }[] };
      };
      assert.deepEqual(posted.input.entries[0]!.identity, option.spec.definition["identity"]);
    });
  }
});

describe("choose by a printed line that ends in a full stop", () => {
  test("a candidate whose source ends in a full stop is chosen by its printed line", async () => {
    const wire = body("answer-candidates-choose-fetch");
    const parts = wire["parts"] as { candidates?: { specs: WireSpecShape[] } | null }[];
    const resolved = parts.find((part) => part.candidates)!.candidates!.specs[1]!.resolved;
    resolved.facets.provenance.label += ".";
    const printed = "Kenya's number of deaths, 2018 to 2022 · Kenya Census.";
    const answer = answerFromBody(structuredClone(wire), offline(), null);
    assert.ok(String(answer).includes(`[1] ${printed}`), String(answer));
    const option = answer.gaps[0]!.options[1] as Candidate;
    const { fetch, seen } = mockFetch(json(body("answer-definite-fetch")));
    await answerFromBody(wire, offline(fetch), null).choose(printed);
    const posted = JSON.parse(seen[0]!.body!) as { input: { entries: { identity: unknown }[] } };
    assert.deepEqual(posted.input.entries[0]!.identity, option.spec.definition["identity"]);
  });
});

describe("optionLine", () => {
  // Python's `option_line` reads `label or sentence`, so an empty label prints the sentence.
  test("a candidate with an empty label prints its sentence, then its source", () => {
    const candidate = answerOf("answer-candidates-choose-fetch").gaps[0]!.options[1] as Candidate;
    assert.equal(
      optionLine({ ...candidate, label: "", sentence: "Kenya's deaths." }),
      "Kenya's deaths · Kenya Census",
    );
  });
});

type WireSpecShape = { resolved: { facets: { provenance: { label: string } } } };

/** Every value reachable from `root` through own properties, `root` included. */
function reachable(root: unknown): unknown[] {
  const seen = new Set<unknown>();
  const queue = [root];
  while (queue.length > 0) {
    const value = queue.pop();
    if (value === null || typeof value !== "object" || seen.has(value)) continue;
    seen.add(value);
    for (const key of Reflect.ownKeys(value)) {
      queue.push((value as Record<PropertyKey, unknown>)[key]);
    }
  }
  return [...seen];
}

const candidatesOf = (gaps: readonly Gap[]): Candidate[] =>
  gaps.flatMap((gap) =>
    gap.options.filter((option): option is Candidate => option.kind === "candidate"),
  );

describe("candidates", () => {
  test("a malformed assumption reads as absent on the candidate and its dataset, and its echo posts the read items", async () => {
    const scenario = structuredClone(record("answer-candidates-choose-fetch"));
    const [search, resubmit] = scenario.exchanges;
    const assumed = {
      kind: "declared_default",
      binding_ref: "how:causeOfDeath",
      text: "every cause of death",
      refs: ["AllCauses"],
    };
    const listed = [null, { kind: "declared_default", binding_ref: 3, text: "bad" }, assumed];
    const offered = (search!.response.json as { parts: Record<string, unknown>[] }).parts[0]!;
    const specId = (offered as CandidatesPart).candidates.specs[0]!.spec_id;
    offered["reading_assumptions"] = { [specId]: listed };
    // The echo is the built identity's; a ready entry would post as Search sent it.
    delete offered["reading_entries"];
    (resubmit!.response.json as { parts: Record<string, unknown>[] }).parts[0]!["assumptions"] =
      listed;
    // The pick posts the identity built from the part, with the items the client read.
    const posted = resubmit!.request.json as { input: { entries: Record<string, unknown>[] } };
    const { entry_kind, variable_text, identity } = posted.input.entries[0]!;
    posted.input.entries[0] = { entry_kind, variable_text, identity, assumptions: [assumed] };
    const { transport, remaining } = replay(scenario);

    const answer = await clientOver(transport).search(stepOf(scenario, 0, "search").question);
    const candidate = candidatesOf(answer.gaps)[0]!;
    const dataset = await (await answer.choose(0)).fetch();
    assert.deepEqual(remaining(), []);
    assert.deepEqual(candidate.assumptions, [assumed]);
    assert.deepEqual(dataset.assumptions, candidate.assumptions);
  });

  test("a partial fetch's dataset and an IncompleteAnswerError hold candidates with no client", async () => {
    const scenario = record("choose-candidate-two-parts");
    const [search, , , , , ...oda] = scenario.exchanges;
    const { transport, remaining } = replay({ ...scenario, exchanges: [search!, ...oda] });
    const answer = await clientOver(transport).search(stepOf(scenario, 0, "search").question);
    const dataset = await answer.fetch({ partial: true });
    assert.deepEqual(remaining(), []);

    const error = (await rejection(answer.fetch())) as IncompleteAnswerError;
    assert.ok(error instanceof IncompleteAnswerError);
    for (const held of [dataset, error.gaps]) {
      assert.deepEqual(
        reachable(held).filter((value) => value instanceof Transport),
        [],
      );
    }
    // The missing part's candidates are the two the recorded Search response offers.
    const [mortality] = (search!.response.json as { parts: CandidatesPart[] }).parts;
    assert.equal(mortality!.candidates.specs.length, 2);
    assert.equal(candidatesOf(dataset.missing).length, 2);
    assert.deepEqual(
      candidatesOf(answer.gaps).map((candidate) => candidate.spec),
      candidatesOf(error.gaps).map((candidate) => candidate.spec),
    );
  });
});

describe("fetch", () => {
  test("normalizes malformed optional part metadata through Search, fetch, toRows, toArrow and a toBytes() reopen", async () => {
    const scenario = structuredClone(record("answer-definite-fetch"));
    const search = scenario.exchanges[0]!.response.json as { parts: Record<string, unknown>[] };
    const [part] = search.parts;
    part!["assumptions"] = [
      null,
      { kind: "declared_default", binding_ref: 3, text: "bad" },
      { kind: "declared_default", binding_ref: "how:aid", text: "aid", refs: ["A", 2] },
    ];
    part!["departures"] = [
      null,
      { code: 3, text: "bad" },
      { code: "operation_not_applied", text: "Not ranked.", asked: 2, shown: {} },
    ];
    part!["operations"] = [
      null,
      { verb: 3, phrase: "bad" },
      { verb: "rank", phrase: "top 5", over: 2, target_year: 2030.5 },
    ];
    const { transport, remaining } = replay(scenario);

    const answer = await clientOver(transport).search(stepOf(scenario, 0, "search").question);
    // The answer's hints read the same operations the dataset keeps.
    assert.deepEqual(String(answer).split("\n").slice(1), [
      '  Not done: rank ("top 5")',
      "  Fetch: answer.fetch()",
    ]);
    assert.deepEqual(answer.facts[0], partFacts(answer.parts[0]!));
    assert.deepEqual(answer.facts[0].assumptions, [
      { kind: "declared_default", binding_ref: "how:aid", text: "aid", refs: ["A"] },
    ]);
    assert.deepEqual(answer.facts[0].departures, [
      { code: "operation_not_applied", text: "Not ranked." },
    ]);
    assert.deepEqual(answer.facts[0].operations, [{ verb: "rank", phrase: "top 5" }]);
    assert.deepEqual(answer.facts[0].warnings, []);
    assert.equal(answer.facts, answer.facts);
    const dataset = await answer.fetch();
    assert.deepEqual(remaining(), []);
    assert.deepEqual(dataset.assumptions, [
      { kind: "declared_default", binding_ref: "how:aid", text: "aid", refs: ["A"] },
    ]);
    assert.deepEqual(dataset.departures, [{ code: "operation_not_applied", text: "Not ranked." }]);
    assert.deepEqual(dataset.requestedOperations, [{ verb: "rank", phrase: "top 5" }]);

    const rows = await dataset.toRows();
    assert.equal(rows.length, dataset.rowCount);
    const table = await toArrow(dataset);
    assert.equal(table.numRows, dataset.rowCount);
    assert.deepEqual(
      table.schema.fields.map((field) => field.name),
      dataset.columns,
    );

    const saved = await dataset.toBytes();
    const reopened = await Dataset.create([{ ...dataset.members[0]!, manifest: {}, data: saved }], {
      layout: "long",
    });
    assert.deepEqual(await reopened.toRows(), rows);
    const metadata = new Map(
      (parquetMetadata(saved.slice().buffer).key_value_metadata ?? []).map(({ key, value }) => [
        key,
        value,
      ]),
    );
    const provenance = JSON.parse(metadata.get("dfo.dataset")!) as Record<string, unknown>;
    assert.deepEqual(
      {
        assumptions: provenance["assumptions"],
        departures: provenance["departures"],
        requested_operations: provenance["requested_operations"],
      },
      {
        assumptions: [
          { kind: "declared_default", binding_ref: "how:aid", text: "aid", refs: ["A"] },
        ],
        departures: [
          {
            code: "operation_not_applied",
            text: "Not ranked.",
            asked: null,
            shown: null,
            binding_ref: null,
          },
        ],
        requested_operations: [{ verb: "rank", phrase: "top 5", over: null, target_year: null }],
      },
    );
  });

  test("a declined or catalogue answer prints its reason and the catalogue call, as its error does", async () => {
    for (const [name, next] of [
      [
        "answer-declined",
        "  Next: ask for a figure DFO publishes; client.lookup.catalogue() lists example questions.",
      ],
      [
        "answer-catalogue",
        "  Next: client.lookup.catalogue() lists what DFO holds, with example questions.",
      ],
    ] as const) {
      const answer = answerOf(name);
      const [reason, ...rest] = String(answer).split("\n");
      assert.match(reason!, /^Search (declined|answered with the catalogue)/, name);
      assert.deepEqual(rest, [next], name);
      const error = await rejection(answer.fetch());
      assert.ok(error instanceof DeclinedError);
      assert.equal(error.detail, String(answer));
    }
  });

  test("a declined or catalogue answer raises DeclinedError", async () => {
    for (const name of ["answer-declined", "answer-catalogue"]) {
      await assert.rejects(answerOf(name).fetch(), (error: unknown) => {
        assert.ok(error instanceof DeclinedError, name);
        assert.equal(error.code, "answer_declined");
        return true;
      });
    }
  });

  test("partial with no answered part still raises IncompleteAnswerError", async () => {
    const context = offline();
    await assert.rejects(
      answerOf("search-place-ambiguous", context).fetch({ partial: true }),
      IncompleteAnswerError,
    );
    assert.equal(context.built.length, 0);
  });

  test("builds each distinct spec once, naming every folded part", async () => {
    const context = offline();
    const answer = answerOf("answer-several-readings-folded", context);
    await answer.fetch();
    const [health, education, gdp] = (answer.parts as DefinitePart[]).map(
      (part) => part.variable_text,
    );
    assert.deepEqual(
      context.built[0]!.map((member) => member.parts),
      [[health, education], [gdp]],
    );
    // A folded reading keeps its first part's spec.
    assert.equal(answer.specs[0], (answer.parts[0] as DefinitePart).spec);
  });

  test("window, entities and facets narrow every reading, null read as unset", async () => {
    const context = offline();
    const answer = answerOf("answer-several-readings-folded", context);
    await answer.fetch({ window: [2015, 2020], entities: null, facets: { unit: null } });
    assert.deepEqual(context.narrowings, [{ window: [2015, 2020], facets: { unit: null } }]);
  });

  test("refuses a role a reading does not take, naming each reading's roles, with no request", async () => {
    // No fetchMembers stand-in: the fetch goes through the build path, whose transport fails
    // any request.
    const answer = answerFromBody(
      body("answer-several-readings-folded"),
      { transport: replay(NO_EXCHANGES).transport, onWarning: () => {} },
      null,
    );
    const [health, education, gdp] = (answer.parts as DefinitePart[]).map((part) =>
      JSON.stringify(part.variable_text),
    );
    const error = await rejection(answer.fetch({ entities: { destination: ["country/GHA"] } }));
    assert.ok(error instanceof InvalidRequestError);
    assert.equal(error.code, "invalid_argument");
    assert.equal(
      error.detail,
      `entities names "destination", a role ${gdp} does not declare. Each part's roles:\n` +
        `  ${health} / ${education}: destination, origin\n  ${gdp}: place`,
    );
  });

  test("a part with empty variable text adds nothing to its member's parts", async () => {
    const edited = body("answer-definite-fetch");
    const [part] = edited["parts"] as DefinitePart[];
    part!.variable_text = "";
    const context = offline();
    await answerFromBody(edited, context, null).fetch();
    assert.deepEqual(context.built[0]![0]!.parts, []);
  });

  test("a departure, a skipped computation and a warn notice arrive as one SearchWarning", async () => {
    const edited = body("answer-definite-fetch");
    const [part] = edited["parts"] as DefinitePart[];
    part!.departures = [{ code: "operation_not_applied", text: "Not ranked: rank skipped." }];
    part!.operations = [{ verb: "rank", phrase: "top 5" }];
    (edited["diagnostics"] as { warnings: unknown[] }).warnings = [
      { code: "slow_leg", severity: "warn", message: "One source answered slowly." },
      { code: "trace", severity: "info", message: "Hidden." },
      { code: "stated_choice_not_applied", severity: "info", message: "Provider left out." },
    ];
    const context = offline();
    const answer = answerFromBody(edited, context, null);

    assert.equal(
      answer.toString(),
      `${answer.sentence!}\n  Not done: rank ("top 5")\n  Note: One source answered slowly.\n  Note: Provider left out.\n  Fetch: answer.fetch()`,
    );
    await answer.fetch();
    assert.equal(context.warnings.length, 1);
    const [warning] = context.warnings;
    assert.ok(warning instanceof SearchWarning);
    assert.equal(warning.code, null);
    assert.deepEqual(warning.message.split("\n"), [
      "Search's reading differs from your question:",
      `  Not done: rank ("top 5")`,
      "  Not ranked: rank skipped.",
      "  Note: One source answered slowly.",
      "  Note: Provider left out.",
    ]);
    assert.equal(context.built.length, 1);

    await assert.rejects(answer.fetch({ strict: true }), SearchWarning);
    assert.equal(context.built.length, 1);
  });

  test('a warn notice with no code shows its note and raises under strict with the code ""', async () => {
    const edited = body("answer-definite-fetch");
    (edited["diagnostics"] as { warnings: unknown[] }).warnings = [
      { severity: "warn", message: "One source answered slowly." },
    ];
    const context = offline();
    const answer = answerFromBody(edited, context, null);
    assert.equal(
      answer.toString(),
      `${answer.sentence!}\n  Note: One source answered slowly.\n  Fetch: answer.fetch()`,
    );
    await assert.rejects(answer.fetch({ strict: true }), { name: "SearchWarning", code: "" });
    assert.equal(context.built.length, 0);
  });

  test("a strict fetch with one departure throws a SearchWarning with its code", async () => {
    const edited = body("answer-definite-fetch");
    const [part] = edited["parts"] as DefinitePart[];
    part!.departures = [{ code: "operation_not_applied", text: "Not ranked: rank skipped." }];
    const context = offline();
    await assert.rejects(answerFromBody(edited, context, null).fetch({ strict: true }), {
      name: "SearchWarning",
      code: "operation_not_applied",
    });
    assert.equal(context.built.length, 0);
  });
});

describe("reading a Search response", () => {
  test("refuses an answer kind this client does not know", () => {
    assert.throws(
      () => answerFromBody({ ...body("answer-declined"), kind: "essay" }, offline(), null),
      ContractError,
    );
  });

  test("refuses a definite part with no spec_id", () => {
    const edited = body("answer-definite-fetch");
    delete (edited["parts"] as { spec: Record<string, unknown> }[])[0]!.spec["spec_id"];
    assert.throws(() => answerFromBody(edited, offline(), null), ContractError);
  });

  type Edit = (parts: Record<string, unknown>[]) => void;
  const unlike = "spec_00000000000000000000000000000000";
  const refusals: [string, string, Edit, string][] = [
    ["a resolution with no parts", "answer-definite-fetch", (p) => p.splice(0), "/parts"],
    [
      "a part with no status",
      "answer-definite-fetch",
      (p) => delete p[0]!["status"],
      "/parts/0/status",
    ],
    [
      "a part whose status is not a string",
      "answer-definite-fetch",
      (p) => (p[0]!["status"] = 5),
      "/parts/0/status",
    ],
    [
      "a definite spec whose definition names another spec",
      "answer-definite-fetch",
      (p) =>
        ((p[0]!["spec"] as Record<string, Record<string, unknown>>)["definition"]!["spec_id"] =
          unlike),
      "/parts/0/spec/definition/spec_id",
    ],
    [
      "a candidate whose definition names another spec",
      "answer-candidates-choose-fetch",
      (p) => ((p[0] as unknown as CandidatesPart).candidates.specs[1]!.definition.spec_id = unlike),
      "/parts/0/candidates/specs/1/definition/spec_id",
    ],
  ];
  for (const [name, scenarioName, edit, pointer] of refusals) {
    test(`refuses ${name}`, () => {
      const edited = body(scenarioName);
      edit(edited["parts"] as Record<string, unknown>[]);
      assert.throws(() => answerFromBody(edited, offline(), null), {
        name: "ContractError",
        code: "contract_violation",
        pointer,
      });
    });
  }

  type BodyEdit = (body: Record<string, unknown>, parts: Record<string, unknown>[]) => void;
  type Read = (answer: Answer, context: ReturnType<typeof offline>) => void | Promise<void>;
  const specsOf = (part: Record<string, unknown>): Record<string, unknown>[] =>
    (part["candidates"] as { specs: Record<string, unknown>[] }).specs;
  const resolvedOf = (spec: Record<string, unknown>): Record<string, unknown> =>
    spec["resolved"] as Record<string, unknown>;
  const textOf = (name: string): string => String(answerFromBody(body(name), offline(), null));
  const malformed: [string, string, BodyEdit, string | Read][] = [
    [
      "candidates.specs that is not an array",
      "answer-candidates-choose-fetch",
      (_, p) => ((p[0]!["candidates"] as Record<string, unknown>)["specs"] = {}),
      "/parts/0/candidates/specs",
    ],
    ["parts that is not an array", "answer-definite-fetch", (b) => (b["parts"] = {}), "/parts"],
    [
      "a part that is not an object",
      "answer-definite-fetch",
      (_, p) => p.unshift(null!),
      "/parts/0",
    ],
    [
      "a null token in a sentence plan",
      "answer-candidates-choose-fetch",
      (_, p) => (resolvedOf(specsOf(p[0]!)[0]!)["sentence_plan"] as unknown[]).unshift(null),
      (answer) => {
        assert.equal(answer.gaps.length, 1);
      },
    ],
    [
      "a sentence plan that is not an array",
      "answer-candidates-choose-fetch",
      (_, p) => (resolvedOf(specsOf(p[0]!)[0]!)["sentence_plan"] = {}),
      (answer) => {
        const [candidate] = answer.gaps[0]!.options as Candidate[];
        assert.equal(candidate!.label, candidate!.sentence);
      },
    ],
    [
      "reading assumptions that are not an array",
      "answer-candidates-choose-fetch",
      (_, p) => {
        const id = String(specsOf(p[0]!)[0]!["spec_id"]);
        (p[0]!["reading_assumptions"] as Record<string, unknown>)[id] = {};
      },
      (answer) => {
        assert.deepEqual((answer.gaps[0]!.options[0] as Candidate).assumptions, []);
      },
    ],
    [
      "operations that are not an array",
      "answer-definite-fetch",
      (_, p) => (p[0]!["operations"] = {}),
      (answer) => {
        assert.equal(String(answer), textOf("answer-definite-fetch"));
      },
    ],
    [
      "warnings that are not an array",
      "answer-definite-fetch",
      (_, p) => (p[0]!["warnings"] = {}),
      (answer) => {
        assert.equal(String(answer), textOf("answer-definite-fetch"));
      },
    ],
    ...[null, 5].map((segment): [string, string, BodyEdit, Read] => [
      `a sentence-plan token whose segment is ${String(segment)}`,
      "answer-candidates-choose-fetch",
      (_, p) =>
        (resolvedOf(specsOf(p[0]!)[0]!)["sentence_plan"] as unknown[]).unshift({
          segment,
          text: "ZZZ ",
        }),
      (answer) => {
        const [candidate] = answer.gaps[0]!.options as Candidate[];
        assert.equal(candidate!.label?.startsWith("ZZZ "), true);
      },
    ]),
    [
      "an option mention that is not a string",
      "choose-place-one-part",
      (_, p) => {
        for (const option of (p[0]!["no_data"] as { options: Record<string, unknown>[] }).options) {
          option["mentions"] = [5, "Congo"];
        }
      },
      (answer) => {
        assert.deepEqual((answer.gaps[0]!.options[0] as Option).mentions, ["Congo"]);
      },
    ],
    [
      "a variable_text that is not a string, in a fetched member",
      "answer-definite-fetch",
      (_, p) => (p[0]!["variable_text"] = 5),
      async (answer, { built }) => {
        await answer.fetch();
        assert.deepEqual(built[0]![0]!.parts, []);
      },
    ],
    [
      "a variable_text that is not a string, in a gap line",
      "choose-place-one-part",
      (_, p) => (p[0]!["variable_text"] = 7),
      (answer) => {
        assert.match(String(answer), /^ {2}missing {2}"": /m);
      },
    ],
    [
      "a null departure",
      "answer-definite-fetch",
      (_, p) => (p[0]!["departures"] = [null]),
      async (answer) => {
        await answer.fetch();
        assert.equal(String(answer), textOf("answer-definite-fetch"));
      },
    ],
  ];
  for (const [name, scenarioName, edit, expected] of malformed) {
    test(`reads ${name} ${typeof expected === "string" ? `as a violation at ${expected}` : "as absent"}`, async () => {
      const edited = body(scenarioName);
      edit(edited, edited["parts"] as Record<string, unknown>[]);
      if (typeof expected === "string") {
        assert.throws(() => answerFromBody(edited, offline(), null), {
          name: "ContractError",
          code: "contract_violation",
          pointer: expected,
        });
      } else {
        const context = offline();
        await expected(answerFromBody(edited, context, null), context);
      }
    });
  }

  const resubmits: [string, string, BodyEdit, (entries: Record<string, unknown>[]) => void][] = [
    [
      "a restatement that is not an object posts a placeholder",
      "choose-place-two-parts",
      // A part without the entry Search built posts the entry built from the part.
      (_, p) => {
        delete p[1]!["entry"];
        p[1]!["restatement"] = "ODA disbursements";
      },
      (entries) => {
        assert.deepEqual(entries[1], {
          entry_kind: "placeholder",
          status: "no_data",
          reason: "entity_ambiguous",
          variable_text: "ODA disbursements",
        });
      },
    ],
    [
      "assumptions that are not an array post none",
      "choose-candidate-echoes-assumptions",
      (_, p) => {
        delete p[1]!["entry"];
        p[1]!["assumptions"] = {};
      },
      (entries) => {
        assert.equal("assumptions" in entries[1]!, false);
      },
    ],
  ];
  for (const [name, scenarioName, edit, check] of resubmits) {
    test(`choose: ${name}`, async () => {
      const edited = body(scenarioName);
      edit(edited, edited["parts"] as Record<string, unknown>[]);
      const { fetch, seen } = mockFetch(json(record(scenarioName).exchanges[1]!.response.json));
      await answerFromBody(edited, offline(fetch), null).choose(0, { part: 0 });
      const posted = JSON.parse(seen[0]!.body!) as {
        input: { entries: Record<string, unknown>[] };
      };
      check(posted.input.entries);
    });
  }

  test("search bounds the whole call, each attempt reading until its deadline", async () => {
    const answered = record("answer-definite-fetch").exchanges[0]!.response.json;
    const slow =
      (ms: number) =>
      (_request: unknown, init: RequestInit): Promise<Response> =>
        new Promise((resolve, reject) => {
          const socket = setTimeout(() => {
            resolve(json(answered)());
          }, ms);
          init.signal?.addEventListener("abort", () => {
            clearTimeout(socket);
            reject(init.signal?.reason);
          });
        });
    // The client's 20 ms attempt timeout does not cut off a search that takes 60 ms.
    const quick = mockFetch(slow(60));
    const context = {
      ...offline(),
      transport: replay(NO_EXCHANGES, { fetch: quick.fetch, attemptTimeout: 20 }).transport,
    };
    assert.equal((await search(context, "q")).kind, "resolution");
    // A search past its own timeout raises once, with no retry.
    const late = mockFetch(slow(1_000), slow(1_000));
    const stuck = {
      ...offline(),
      transport: replay(NO_EXCHANGES, { fetch: late.fetch, now: () => performance.now() })
        .transport,
    };
    await assert.rejects(search(stuck, "q", { timeout: 30 }), {
      name: "DfoTimeoutError",
      code: "deadline_exceeded",
    });
    assert.equal(late.seen.length, 1);
  });

  for (const [code, name, errorCode] of [
    ["internal_error", "ServerError", "internal_error"],
    ["query_too_long", "InvalidRequestError", "query_too_long"],
    ["rate_limited", "RateLimitError", "rate_limited"],
    ["code_from_a_newer_server", "ContractError", "contract_violation"],
  ] as const) {
    test(`search raises a 200 problem document with the code ${code} as ${name}`, async () => {
      const problem = { code, detail: "Down.", trace_id: "body-trace" };
      const { fetch } = mockFetch(json(problem, 200, { "x-dfo-trace-id": "header-trace" }));
      const context = { ...offline(), transport: replay(NO_EXCHANGES, { fetch }).transport };
      await assert.rejects(search(context, "q"), { name, code: errorCode, traceId: "body-trace" });
    });
  }

  test("search posts the raw question and keeps it on the answer", async () => {
    const scenario = record("answer-definite-fetch");
    const { transport } = replay({ ...scenario, exchanges: scenario.exchanges.slice(0, 1) });
    const question = "ODA disbursements from Germany to Nigeria for basic health care";
    const answer = await search({ ...offline(), transport }, question);
    assert.equal(answer.question, question);
  });
});
