/**
 * What an answer reads as: its text, its gaps, the refusals of `choose` and `fetch`, and the
 * violations its reader raises. The bodies are the recorded `/v2` answers in
 * `python/tests/data-v2/`, some edited to hold what no recording does.
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { clientOver } from "../src/client.ts";
import { envFrom } from "../src/config/env.ts";
import {
  ContractError,
  DeclinedError,
  IncompleteAnswerError,
  InvalidRequestError,
} from "../src/core/errors.ts";
import { SearchWarning } from "../src/core/warnings.ts";
import type { DfoWarning } from "../src/core/warnings.ts";
import { Transport } from "../src/http/transport.ts";
import type { TransportOptions } from "../src/http/transport.ts";
import { answerFromV2Body } from "../src/search/answer-v2.ts";
import { Answer } from "../src/search/answer.ts";
import { json, mockFetch, recordedV2 } from "./support.ts";
import { v2Problem } from "./v2-bodies.ts";

type Body = Record<string, unknown>;
type Edit = (body: Body, parts: Body[]) => void;

const BASE = "https://api.example.org/v2";

function transportOf(
  fetch: typeof globalThis.fetch,
  options: Partial<TransportOptions> = {},
): Transport {
  return new Transport({
    baseUrl: BASE,
    env: envFrom({}),
    readCredentialsFile: () => null,
    maxRetries: 0,
    fetch,
    ...options,
  });
}

/** The recorded answer `name`, edited, over a transport that answers with `handlers`. */
async function answerOf(
  name: string,
  edit: Edit = () => undefined,
  ...handlers: Parameters<typeof mockFetch>
) {
  const body = await recordedV2(`${name}.json`);
  edit(body, (body["parts"] ?? []) as Body[]);
  const { fetch, seen } = mockFetch(...handlers);
  const warnings: DfoWarning[] = [];
  const context = {
    transport: transportOf(fetch),
    onWarning: (warning: DfoWarning) => warnings.push(warning),
  };
  const answer = answerFromV2Body(body, context, String(body["question"]), "trace-9");
  return { answer, body, seen, warnings };
}

const linesOf = (value: unknown): string[] => String(value).split("\n");

/** Gives part `index` a refusal whose alternatives are `labels`, each with an ask. */
const offering =
  (index: number, ...labels: string[]): Edit =>
  (_, parts) => {
    parts[index]!["refusal"] = {
      code: "entity_ambiguous",
      action: "fix",
      detail: "Name the place.",
      alternatives: labels.map((label, at) => ({
        relation: "edit",
        label,
        ask: { question: `asked ${at}` },
      })),
    };
  };

/** An error's message without its last line, which names its code and trace. */
const saidBy = (error: Error): string => error.message.replace(/\n\[[^\n]*\]$/, "");

/** What `call` is refused with, an `InvalidRequestError` with the code `choice_invalid`. */
async function refusal(call: Promise<unknown>): Promise<string> {
  let message = "";
  await assert.rejects(call, (error: unknown) => {
    assert.ok(error instanceof InvalidRequestError, String(error));
    assert.equal(error.code, "choice_invalid");
    message = saidBy(error);
    return true;
  });
  return message;
}

async function incomplete(answer: Answer): Promise<IncompleteAnswerError> {
  try {
    await answer.fetch();
  } catch (error) {
    assert.ok(error instanceof IncompleteAnswerError);
    return error;
  }
  throw new Error("the answer fetched");
}

describe("an incomplete answer's text", () => {
  test("lists the answered part, the missing one and the partial fetch", async () => {
    const { answer, seen } = await answerOf("search-4");
    const error = await incomplete(answer);
    assert.deepEqual(linesOf(saidBy(error)), [
      "Search answered 1 of 2 parts of your question.",
      '  answered "debt service": Kenya\'s external debt service owed to all creditors, 1970 to 2024. Current US dollars · World Bank International Debt Statistics (IDS).',
      '  missing  "price of tea": Could not match "price of tea" to a supported indicator. Try a different wording or a related indicator. No other dataset serves this.',
      "  Or take the answered part: answer.fetch({ partial: true })",
    ]);
    assert.equal(
      String(answer),
      saidBy(error).replace("Search answered 1 of 2", "Answered 1 of 2"),
    );
    assert.equal(error.code, "answer_incomplete");
    assert.equal(error.traceId, "trace-9");
    assert.equal(error.answer, answer);
    assert.deepEqual(error.gaps, answer.gaps);
    assert.equal(seen.length, 0);
  });

  test("numbers a candidates part's readings and gives the call that settles it", async () => {
    const { answer } = await answerOf("search-2");
    const lines = linesOf(answer);
    assert.equal(lines[1], '  missing  "GNI": 3 readings');
    assert.equal(
      lines[2],
      "    [0] Germany's primary income for gross of fixed capital consumption, 2015 to 2022. Current US dollars · OECD DAC1",
    );
    assert.ok(lines[4]!.startsWith("    [2] "));
    assert.deepEqual(lines.slice(5), ["  Choose: (await answer.choose(0)).fetch()"]);
  });

  test("names each part to choose for when several wait", async () => {
    const both: Edit = (body, parts) => {
      offering(0, "Congo [DRC]", "Congo [Republic]")(body, parts);
      offering(1, "Guinea", "Guinea")(body, parts);
    };
    const { answer } = await answerOf("probe-resubmit-placeholders", both);
    const lines = linesOf(answer);
    assert.deepEqual(lines.slice(2, 4), ["    [0] Congo [DRC]", "    [1] Congo [Republic]"]);
    // A label two options share cannot name one, so the hint names its index.
    assert.deepEqual(lines.slice(-2), [
      '  Choose: (await answer.choose("Congo [DRC]", { part: "GDP" })).fetch()',
      '  Choose: (await answer.choose(0, { part: "ODA disbursements" })).fetch()',
    ]);
    const same = await answerOf("probe-resubmit-placeholders", (body, parts) => {
      both(body, parts);
      parts[1]!["question"] = parts[0]!["question"];
    });
    assert.ok(linesOf(same.answer).at(-1)!.includes("{ part: 1 }"), String(same.answer));
  });

  test("a no-data part with no detail takes its reason's text, an unlisted reason too", async () => {
    for (const [code, kind] of [
      ["variable_not_resolved", "not_understood"],
      ["reason_of_a_newer_server", "no_data"],
    ] as const) {
      const { answer } = await answerOf("search-4", (_, parts) => {
        parts[1]!["refusal"] = { code, action: "fix" };
      });
      assert.deepEqual(
        answer.gaps.map((gap) => [gap.partIndex, gap.kind]),
        [[1, kind]],
      );
      assert.notEqual(answer.gaps[0]!.message, "");
    }
  });

  test("keeps the transport out of what a caller can print or serialise", async () => {
    const { answer } = await answerOf("search-2");
    const error = await incomplete(answer);
    for (const gap of error.gaps) {
      for (const option of gap.options) {
        const held = Object.values(option as Body);
        assert.ok(!held.some((value) => value instanceof Transport || value instanceof Answer));
      }
    }
    assert.ok(!JSON.stringify(error.gaps).includes(BASE));
  });
});

describe("timedOut", () => {
  for (const [name, edit] of [
    ["a partial part", ((_, parts) => (parts[0]!["partial"] = true)) as Edit],
    [
      "a no-data part whose reason is timed_out",
      ((_, parts) => (parts[1]!["refusal"] = { code: "timed_out", action: "retry" })) as Edit,
    ],
  ] as const) {
    test(`${name} marks the answer, read from Search or from its JSON`, async () => {
      const { answer } = await answerOf("search-4", edit);
      assert.equal(answer.timedOut, true);
      const client = clientOver(transportOf(mockFetch().fetch));
      assert.equal(Answer.fromJSON(JSON.stringify(answer), client).timedOut, true);
    });
  }

  test("is false when every part was read in time", async () => {
    assert.equal((await answerOf("search-4")).answer.timedOut, false);
  });
});

describe("choose refuses before any request", () => {
  const congo = offering(1, "Congo [DRC]", "Congo [Republic]");
  const twice = offering(1, "Guinea", "Guinea");
  const both: Edit = (body, parts) => {
    offering(0, "Kenya", "Kentucky")(body, parts);
    offering(1, "Guinea", "Guyana")(body, parts);
  };
  const same: Edit = (body, parts) => {
    both(body, parts);
    parts[1]!["question"] = parts[0]!["question"];
  };
  const placeholders = "probe-resubmit-placeholders";
  const rows: [string, [string, Edit?], [number | string, { part: number | string }?], RegExp][] = [
    ["an answer that waits for no choice", ["search-1"], [0], /^No part of this answer awaits/],
    ["a part to name", [placeholders, both], [0], /^2 parts of this answer await a choice/],
    ["a part out of range", ["search-2"], [0, { part: 3 }], /has 1 parts/],
    ["a part with a reading", ["search-4", congo], [0, { part: 0 }], /already has a reading/],
    [
      "a part that offers nothing",
      ["search-4"],
      [0, { part: 1 }],
      /^Part 1 offers no choice: Could/,
    ],
    [
      "an option out of range",
      ["search-4", congo],
      [2],
      /part 1 offers 2: 0 = Congo \[DRC\], 1 = Congo \[Republic\]/,
    ],
    ["a label two options share", ["search-4", twice], ["Guinea"], /^2 options of part 1 are/],
    ["an empty label", ["search-4", congo], [""], /has no option labelled ""/],
    ["words two parts share", [placeholders, same], [0, { part: "GDP" }], /^2 parts are named/],
    [
      "a part word near one",
      [placeholders, both],
      [0, { part: "ODA disbursement" }],
      /did you mean "ODA disbursements"\?\n {2}0 = GDP, 1 = ODA disbursements$/,
    ],
    [
      "a part word near none",
      [placeholders, both],
      [0, { part: "zzz" }],
      /name a part by its index or its words:\n {2}0 = GDP, 1 = ODA disbursements$/,
    ],
    [
      "a label near one",
      ["search-4", congo],
      ["congo [drc"],
      /did you mean "Congo \[DRC\]"\?\n {2}0 = Congo \[DRC\], 1 = Congo \[Republic\]$/,
    ],
  ];
  for (const [name, [recorded, edit], [option, options], pattern] of rows) {
    test(name, async () => {
      const { answer, seen } = await answerOf(recorded, edit);
      assert.match(await refusal(answer.choose(option, options)), pattern);
      assert.equal(seen.length, 0);
    });
  }

  test("options that are not an object", async () => {
    const { answer, seen } = await answerOf("search-4", congo);
    // A JavaScript caller can pass the part itself.
    const choose = answer.choose.bind(answer) as (option: number, part: unknown) => Promise<Answer>;
    await assert.rejects(choose(0, "price of tea"), {
      name: "InvalidRequestError",
      code: "invalid_argument",
    });
    assert.equal(seen.length, 0);
  });
});

describe("choose by label", () => {
  /** search-1.json's answer, which describes a chosen dataset with one part. */
  const described = async () => json(await recordedV2("search-1.json"));

  test("a reading is named by its sentence and by its printed line, closing stop or not", async () => {
    const { answer } = await answerOf("search-2");
    const printed = linesOf(answer)[3]!.replace("    [1] ", "");
    for (const key of [printed, `${printed}.`, `  ${printed} `]) {
      const {
        answer: asked,
        body,
        seen,
      } = await answerOf("search-2", undefined, await described());
      await asked.choose(key);
      const [part] = body["parts"] as { candidates: { dataset: { id: string } }[] }[];
      assert.deepEqual(JSON.parse(seen[0]!.body!), { base: part!.candidates[1]!.dataset.id });
    }
  });

  test("an option is named beside its part, by index when its label repeats", async () => {
    const { answer, seen } = await answerOf(
      "search-4",
      offering(1, "Guinea", "Guinea"),
      await described(),
    );
    await answer.choose(1, { part: "price of tea" });
    assert.deepEqual(JSON.parse(seen[0]!.body!), { question: "asked 1" });
  });
});

describe("a declined answer", () => {
  for (const [name, code, first] of [
    ["search-catalogue", "catalogue_question", /^Search answered with the catalogue: /],
    ["search-declined", "requires_analysis", /^Search declined the question: it asks for an argu/],
    ["search-declined", "reason_of_a_newer_server", /\(reason_of_a_newer_server\)\.$/],
  ] as const) {
    test(`${code} prints why and the call that lists what DFO holds, as its error does`, async () => {
      const { answer, seen } = await answerOf(name, (body) => {
        (body["refusal"] as Body)["code"] = code;
      });
      const lines = linesOf(answer);
      assert.match(lines[0]!, first);
      assert.match(lines[1]!, /^ {2}Next: .*client\.lookup\.statVars\(\)/);
      await assert.rejects(answer.fetch({ partial: true }), (error: unknown) => {
        assert.ok(error instanceof DeclinedError);
        assert.equal(saidBy(error), String(answer));
        assert.equal(error.traceId, "trace-9");
        return true;
      });
      assert.equal(seen.length, 0);
    });
  }
});

describe("fetch", () => {
  test("partial with no answered part raises IncompleteAnswerError", async () => {
    const { answer, seen } = await answerOf("search-2");
    await assert.rejects(answer.fetch({ partial: true }), IncompleteAnswerError);
    assert.equal(seen.length, 0);
  });

  /** A version build the server refuses, which ends a fetch after its warnings. */
  const refused = () => v2Problem("dataset_unknown");

  test("a step, a departure and a warning arrive as one SearchWarning", async () => {
    const { answer, warnings, seen } = await answerOf(
      "search-1",
      (body, parts) => {
        parts[0]!["steps"] = [{ verb: "rank", phrase: "top 5" }];
        parts[0]!["departures"] = [
          { code: "operation_not_applied", about: "operation", detail: "Not ranked." },
        ];
        parts[0]!["warnings"] = [{ code: "trace", severity: "info", detail: "Hidden." }];
        body["warnings"] = [{ code: "slow_leg", severity: "warn", detail: "One source was slow." }];
      },
      refused,
    );
    // Search's sentence states the departure, so the text leaves it out.
    assert.deepEqual(linesOf(answer).slice(1), [
      '  Not done: rank ("top 5")',
      "  Note: One source was slow.",
      "  Fetch: answer.fetch()",
    ]);
    await assert.rejects(answer.fetch({ strict: true }), SearchWarning);
    assert.equal(seen.length, 0);
    await assert.rejects(answer.fetch(), { code: "dataset_unknown" });
    assert.equal(warnings.length, 1);
    const [warning] = warnings;
    assert.ok(warning instanceof SearchWarning);
    assert.equal(warning.code, null);
    assert.equal(warning.traceId, "trace-9");
    assert.deepEqual(linesOf(warning.message), [
      "Search's reading differs from your question:",
      '  Not done: rank ("top 5")',
      "  Not ranked.",
      "  Note: One source was slow.",
    ]);
  });

  for (const [departure, line] of [
    [
      { code: "year_unavailable", asked: "2015 to 2030", served: "to 2025" },
      '  Differs: asked for "2015 to 2030", shows "to 2025" (year_unavailable)',
    ],
    [
      { code: "measure_not_applied", asked: "bilateral" },
      '  Differs: asked for "bilateral" (measure_not_applied)',
    ],
    [
      { code: "stated_choice_not_applied", asked: { id: "source:a" } },
      "  Differs: stated_choice_not_applied",
    ],
  ] as const) {
    test(`a ${departure.code} departure without a sentence shows what it names`, async () => {
      const { answer } = await answerOf("search-1", (body, parts) => {
        delete body["warnings"];
        Object.assign(parts[0]!, { departures: [departure], steps: [], warnings: [] });
      });
      // Search's sentence cannot word it, so the answer shows it too.
      assert.deepEqual(linesOf(answer).slice(1), [line, "  Fetch: answer.fetch()"]);
      await assert.rejects(answer.fetch({ strict: true }), (error: unknown) => {
        assert.ok(error instanceof SearchWarning);
        assert.equal(linesOf(error.message)[1], line);
        return true;
      });
    });
  }

  for (const [name, code, edit] of [
    [
      "one departure",
      "operation_not_applied",
      (parts: Body[]) => {
        parts[0]!["departures"] = [{ code: "operation_not_applied", detail: "Not ranked." }];
      },
    ],
    [
      "one warning with no code",
      "",
      (parts: Body[]) => {
        parts[0]!["warnings"] = [{ severity: "warn", detail: "One source was slow." }];
      },
    ],
  ] as const) {
    test(`strict with ${name} throws a SearchWarning with the code ${JSON.stringify(code)}`, async () => {
      const { answer, seen } = await answerOf("search-1", (_, parts) => {
        parts[0]!["warnings"] = [];
        edit(parts);
      });
      await assert.rejects(answer.fetch({ strict: true }), { name: "SearchWarning", code });
      assert.equal(seen.length, 0);
    });
  }
});

describe("reading a Search answer", () => {
  const refusals: [string, string, Edit, string][] = [
    ["no status", "search-1", (body) => delete body["status"], "/status"],
    ["no parts", "search-1", (_, parts) => parts.splice(0), "/parts"],
    ["a part that is not an object", "search-1", (_, p) => p.splice(0, 1, 5 as never), "/parts/0"],
    ["a part with no status", "search-1", (_, p) => delete p[0]!["status"], "/parts/0/status"],
    [
      "a part whose status is a number",
      "search-1",
      (_, p) => (p[0]!["status"] = 5),
      "/parts/0/status",
    ],
    [
      "a definite part with no dataset",
      "search-1",
      (_, p) => delete p[0]!["dataset"],
      "/parts/0/dataset/id",
    ],
    [
      "a candidate with no dataset id",
      "search-2",
      (_, p) => ((p[0]!["candidates"] as Body[])[1]!["dataset"] = {}),
      "/parts/0/candidates/1/dataset/id",
    ],
    [
      "a no-data part with no refusal",
      "search-4",
      (_, p) => delete p[1]!["refusal"],
      "/parts/1/refusal",
    ],
    [
      "a declined answer with no refusal",
      "search-declined",
      (body) => delete body["refusal"],
      "/refusal",
    ],
  ];
  for (const [name, recorded, edit, pointer] of refusals) {
    test(`refuses ${name}`, async () => {
      await assert.rejects(answerOf(recorded, edit), {
        name: "ContractError",
        code: "contract_violation",
        pointer,
      });
    });
  }

  test("refuses a body that is not an object", () => {
    const context = { transport: transportOf(mockFetch().fetch) };
    assert.throws(() => answerFromV2Body([], context, null), ContractError);
  });

  test("reads optional metadata of the wrong type as absent", async () => {
    const { answer } = await answerOf("search-1", (body, parts) => {
      body["warnings"] = "slow";
      Object.assign(parts[0]!, {
        question: 5,
        warnings: [7, null],
        departures: [{ detail: "no code" }],
        steps: [{ verb: "rank" }],
        assumptions: {},
        alternatives: null,
        names: "code",
      });
    });
    assert.deepEqual(answer.warnings, []);
    const { assumptions, departures, operations, warnings, alternatives } = answer.facts[0]!;
    assert.deepEqual(
      [assumptions, departures, operations, warnings, alternatives],
      [[], [], [], [], []],
    );
    assert.equal(answer.complete, true);
  });

  test("a candidate with no sentence has a null label and prints its dataset id in a refusal", async () => {
    const { answer, body } = await answerOf("search-2", (_, parts) => {
      delete (parts[0]!["candidates"] as Body[])[1]!["sentence"];
    });
    const option = answer.gaps[0]!.options[1]!;
    assert.equal(option.label, null);
    const [part] = body["parts"] as { candidates: { dataset: { id: string } }[] }[];
    const message = await refusal(answer.choose(9));
    assert.ok(message.includes(`1 = ${part!.candidates[1]!.dataset.id}`), message);
  });
});

describe("client.search", () => {
  /** A reply that arrives after `ms`, or fails when the request aborts. */
  const slow =
    (ms: number, body: unknown) =>
    (_request: unknown, init: RequestInit): Promise<Response> =>
      new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          resolve(json(body)());
        }, ms);
        init.signal?.addEventListener("abort", () => {
          clearTimeout(timer);
          reject(init.signal?.reason);
        });
      });

  test("its timeout bounds the whole call, each attempt reading until its deadline", async () => {
    const body = await recordedV2("search-1.json");
    // The client's 20 ms attempt timeout does not cut off a search that takes 60 ms.
    const quick = mockFetch(slow(60, body));
    const patient = clientOver(transportOf(quick.fetch, { attemptTimeout: 20 }));
    assert.equal((await patient.search("q")).question, "q");
    // A search past its own timeout raises once, with no retry.
    const late = mockFetch(slow(1_000, body), slow(1_000, body));
    const stuck = clientOver(transportOf(late.fetch, { maxRetries: 2 }));
    await assert.rejects(stuck.search("q", { timeout: 30 }), {
      name: "DfoTimeoutError",
      code: "deadline_exceeded",
    });
    assert.equal(late.seen.length, 1);
  });
});
