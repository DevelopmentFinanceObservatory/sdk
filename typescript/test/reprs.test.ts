import assert from "node:assert/strict";
import { test } from "node:test";
import { inspect } from "node:util";

import { clientOver } from "../src/client.ts";
import { DfoError, NotFoundError, serverCode } from "../src/core/errors.ts";
import { describing } from "../src/core/trace.ts";
import { DataWarning, DfoWarning, SeriesLeftOutWarning } from "../src/core/warnings.ts";
import { Dataset, LeftOutSeries } from "../src/datasets/dataset.ts";
import { Card, Served, Share } from "../src/datasets/publication.ts";
import type { ShareUrl } from "../src/datasets/publication.ts";
import { memberVersion } from "../src/core/ref.ts";
import { latestYear } from "../src/core/periods.ts";
import { RawResponse, Transport } from "../src/http/transport.ts";
import { answerFromV2Body } from "../src/search/answer-v2.ts";
import { Answer, SearchWarning } from "../src/search/answer.ts";
import { Code, Match, Members, Node, NodeMember } from "../src/core/lookup-results.ts";
import { StatVar, StatVars } from "../src/search/stat-vars.ts";
import { FLOWS, member } from "./datasets.ts";
import { mockFetch, recordedV2 } from "./support.ts";

const SPEC_ID = `spec_${"3f1a".repeat(8)}`;
const VERSION = `cv_${"b92d".repeat(8)}`;

/** A transport that sends nothing: a request fails the test. */
const transport = new Transport({
  baseUrl: "https://api.example/v2",
  apiKey: false,
  fetch: mockFetch().fetch,
});
const client = clientOver(transport);

/** A dataset of one version with `taint` in its sentence, source, spec id and version. */
const datasetOf = (taint: string) =>
  Dataset.create([
    member(FLOWS, {
      spec: { spec_id: `${SPEC_ID}${taint}`, definition: {} },
      sentence: `Germany's gross ODA disbursements to Nigeria.${taint}`,
      contentVersion: `${VERSION}${taint}`,
      manifest: { citation: { text: "", sources: [{ ref: "oecd", label: `OECD${taint}` }] } },
    }),
  ]);
const dataset = await datasetOf("");
const answer = answerFromV2Body(await recordedV2("search-1.json"), { transport }, null);

// Each row builds the object and gives what it prints: the whole text when `whole` is set, which
// holds at most two lines of at most 200 characters, else the start of the text.
const CARD_ID = "comp_01K6ZV8Q4T3N7R2M9X5B1C0DEF";
const cardOf = (title: string): Card =>
  new Card({
    id: CARD_ID,
    revision: 1,
    kind: "line",
    ref: dataset.ref,
    title,
  });

const shareOf = (url: ShareUrl): Share =>
  new Share({
    id: "k3Qx8vTa",
    url,
    embedUrl: "https://developmentfinance.org/embed/k3Qx8vTa",
    dataUrls: ["https://developmentfinance.org/v2/components/k3Qx8vTa/data?slot=1"],
    revision: 2,
    latest: true,
  });

const KENYA = { id: "country/KEN", kind: "place", label: "Kenya", origin: "base" } as const;
const HEALTH = new NodeMember({
  id: "purpose/12220",
  label: "Basic health care",
  code: "12220",
  parent: null,
});

const ROWS: [string, () => { toString(): string }, string, boolean][] = [
  [
    "answer",
    () => answer,
    "Germany's gross ODA disbursements to Nigeria for basic health care",
    false,
  ],
  ["dataset", () => dataset, "<Dataset Germany's gross ODA disbursements to Nigeria.\n", false],
  ["dataset-ref", () => dataset.ref, `DatasetRef(1 member: ${SPEC_ID} at ${VERSION}, exact)`, true],
  [
    "lookup",
    () => client.lookup,
    "<Lookup: resolve(names), node(id), members(id), errorCode(code), statVars()>",
    true,
  ],
  ["node", () => new Node(KENYA), "Kenya  country/KEN  (place)", true],
  [
    "match-found",
    () => new Match({ name: "Kenya", status: "found", node: KENYA }),
    "Kenya -> Kenya  country/KEN  (place)",
    true,
  ],
  [
    "match-ambiguous",
    () => new Match({ name: "Congo", status: "ambiguous", choices: Array(5).fill(KENYA) as [] }),
    `Congo -> ambiguous: ${Array(3).fill("Kenya  country/KEN").join(" | ")} | +2 more`,
    true,
  ],
  [
    "match-not-held",
    () => new Match({ name: "Germny", status: "not_held" }),
    "Germny -> not held",
    true,
  ],
  ["node-member", () => HEALTH, "Basic health care  purpose/12220  code 12220", true],
  [
    "members",
    () => new Members({ items: [HEALTH], count: 54, gaps: ["label"] }),
    "1 of 54 members; gaps: label",
    true,
  ],
  [
    "code",
    () =>
      new Code({
        code: "spec_not_found",
        classification: "refusal",
        definition: "No definition is registered at this id.",
        lifecycle: "active",
        mappings: [],
        title: null,
        detail: null,
      }),
    "spec_not_found: No definition is registered at this id.",
    true,
  ],
  [
    "stat-var",
    () => new StatVar("Amount_Debt_Service", "Debt service", ["dfo", "data_commons"], [], []),
    "Debt service  Amount_Debt_Service  (dfo, data_commons)",
    true,
  ],
  [
    "stat-var-unnamed",
    () => new StatVar("Count_Person", null, ["data_commons"], [], []),
    "Count_Person  (data_commons)",
    true,
  ],
  [
    "stat-vars",
    () =>
      new StatVars({
        items: Array.from({ length: 1234 }, () => new StatVar("Count_Person", null, [], [], [])),
        complete: true,
        gaps: ["labels_not_held"],
        builtFrom: {},
        originsServed: ["dfo"],
      }),
    "1,234 StatVars, complete; gaps: labels_not_held",
    true,
  ],
  [
    "stat-vars-not-served",
    () =>
      new StatVars({
        items: [],
        complete: false,
        gaps: ["origin_not_served"],
        builtFrom: {},
        originsServed: ["dfo"],
      }),
    "0 StatVars, incomplete; gaps: origin_not_served",
    true,
  ],
  [
    "raw-response",
    () =>
      new RawResponse(
        200,
        new Headers({ "content-type": "application/json" }),
        new Uint8Array([123, 125]),
      ),
    "RawResponse(200, application/json, 2 bytes)",
    true,
  ],
  [
    "raw-response-untyped",
    () => new RawResponse(204, new Headers(), new Uint8Array([0])),
    "RawResponse(204, 1 byte)",
    true,
  ],
  ["latest-year", () => latestYear(-4), "latestYear(-4)", true],
  [
    "left-out-series-of-a-computed-value",
    () =>
      new LeftOutSeries({
        coordinates: {
          stat_var: `dcid:ops_${"f72f".repeat(8)}`,
          financingRecipient: "country/NGA",
        },
        step: { verb: "growth", node: 0 },
        side: "data",
        reason: "endpoint_missing",
        rows: 1,
      }),
    "LeftOutSeries(financingRecipient=country/NGA: growth dropped 1 row from data, endpoint_missing)",
    true,
  ],
  [
    "left-out-series-long-entity",
    () =>
      new LeftOutSeries({
        coordinates: { donor: `dcid:${"a".repeat(70)}`, stat_var: "dcid:MalariaGrants" },
        step: { verb: "quotient_of", node: 1 },
        side: "other",
        reason: "unmatched_key",
        rows: 2,
      }),
    `LeftOutSeries(donor=dcid:${"a".repeat(70)}, stat_var=dcid:MalariaGrants: quotient_of ` +
      "dropped 2 rows from other, unmatched_key)",
    true,
  ],
  ["cards", () => client.cards, "<Cards: line, bar, table, stat, source>", true],
  [
    "card",
    () => cardOf("German ODA, last ten years"),
    `Card(line ${CARD_ID}, "German ODA, last ten years", draws ` + `${SPEC_ID} at ${VERSION})`,
    true,
  ],
  [
    "share",
    () => shareOf("https://developmentfinance.org/s/k3Qx8vTa"),
    "Share(live https://developmentfinance.org/s/k3Qx8vTa, 1 slot, revision 2)",
    true,
  ],
  [
    "served",
    () =>
      new Served({
        slot: 1,
        cardId: CARD_ID,
        cardRevision: 1,
        specId: `ops_${"a".repeat(32)}`,
        contentVersion: `ocv_${"b".repeat(32)}`,
        firstServed: new Date("2026-09-24T08:00:00Z"),
        fetchable: true,
      }),
    `Served(slot 1 ${CARD_ID} from 24 Sep 2026: ops_${"a".repeat(32)} at ` +
      `ocv_${"b".repeat(32)} · fetchable)`,
    true,
  ],
  [
    "served-no-card",
    () =>
      new Served({
        slot: 2,
        cardId: null,
        cardRevision: null,
        specId: null,
        contentVersion: null,
        firstServed: new Date("2026-09-24T08:00:00Z"),
        fetchable: false,
      }),
    "Served(slot 2 showed no card from 24 Sep 2026)",
    true,
  ],
];

for (const [name, build, expected, whole] of ROWS) {
  test(`${name} prints its summary in a template string and through util.inspect`, () => {
    const value = build();
    // What a template string prints.
    const text = value.toString();
    assert.equal(inspect(value), text);
    assert.ok(!text.includes("[object Object]"), text);
    if (!whole) {
      assert.ok(text.startsWith(expected), text);
      return;
    }
    assert.equal(text, expected);
    const lines = text.split("\n");
    assert.ok(lines.length <= 2 && lines.every((line) => line.length <= 200), text);
  });
}

// Each row gives an error or warning and the message it carries, the bracket at its end.
for (const [name, build, message] of [
  [
    "an error with a trace id",
    () =>
      new NotFoundError({
        code: serverCode("code_not_found"),
        detail: "No entry.",
        traceId: "4f2a",
      }),
    "No entry. [code_not_found trace=4f2a]",
  ],
  [
    "an error with no trace id",
    () => new DfoError({ code: "invalid_argument", detail: "Bad window." }),
    "Bad window. [invalid_argument]",
  ],
  [
    "an error of several lines",
    () => new DfoError({ code: "invalid_argument", detail: "Bad window.\n  Use [2022, 2022]." }),
    "Bad window.\n  Use [2022, 2022].\n[invalid_argument]",
  ],
  [
    "an error that settles the trace id of the response it describes",
    () => {
      try {
        return describing("trace-9", () => {
          throw new DfoError({ code: "contract_violation", detail: "No members." });
        });
      } catch (error) {
        return error as DfoError;
      }
    },
    "No members. [contract_violation trace=trace-9]",
  ],
  [
    "a data warning, whose trace id stays out",
    () => new DataWarning("empty_result", "No rows.", "warn", "4f2a"),
    "No rows. [empty_result]",
  ],
  [
    "a search warning of several lines",
    () => new SearchWarning("closest_match", "Differs:\n  shows 2022"),
    "Differs:\n  shows 2022\n[closest_match]",
  ],
  ["a warning with no code", () => new DfoWarning(null, "Differs."), "Differs."],
  [
    "a series-left-out warning",
    () =>
      new SeriesLeftOutWarning("series_left_out", "3 series left out for missing data by growth"),
    "3 series left out for missing data by growth [series_left_out]",
  ],
  [
    "an error whose trace id holds terminal controls",
    () => new DfoError({ code: "invalid_argument", detail: "Bad.", traceId: "x\u001b[31mRED" }),
    "Bad. [invalid_argument trace=x[31mRED]",
  ],
  [
    "a warning whose code holds terminal controls",
    () => new DfoWarning("odd\u009b2J", "Differs."),
    "Differs. [odd2J]",
  ],
] as const) {
  test(`${name} ends its message with its code`, () => {
    const value = build();
    assert.equal(value.message, message);
    assert.equal(String(value), `${value.name}: ${message}`);
  });
}

// Server text that would steer a terminal or start a line of its own: an ESC sequence that
// clears the screen, the one-byte C1 control sequence introducer and a line break.
const TAINT = "x\u001b[2J\u009by\nz";
// A control that may not reach a display: any C0 control but the display's own line feed,
// DEL and the C1 controls.
// eslint-disable-next-line no-control-regex -- the pattern names the controls it matches
const STEERING = /[\x00-\x09\x0b-\x1f\x7f-\x9f]/;

// The members of a `/v2` answer whose text an answer shows.
const SHOWN_MEMBERS = new Set(["sentence", "detail", "label"]);

/** `body` with `taint` appended to each string an answer shows. */
function tainted(body: unknown, taint: string): unknown {
  if (Array.isArray(body)) return body.map((item) => tainted(item, taint));
  if (body === null || typeof body !== "object") return body;
  return Object.fromEntries(
    Object.entries(body).map(([key, value]) => [
      key,
      typeof value === "string" && SHOWN_MEMBERS.has(key)
        ? `${value}${taint}`
        : tainted(value, taint),
    ]),
  );
}

/** The recorded answers the rows below read, each read with `taint` in its shown text. */
const ANSWERS = new Map(
  await Promise.all(
    ["search-1", "search-2", "search-4"].map(async (name) => {
      const body = await recordedV2(`${name}.json`);
      return [
        name,
        (taint: string) => answerFromV2Body(tainted(body, taint), { transport }, null),
      ] as const;
    }),
  ),
);

// Each row builds an object whose display shows server text with `taint` in it. The empty
// taint builds the clean twin, whose lines the tainted display must keep.
/** `datasetOf`'s datasets, built before the rows below read them synchronously, with no
 *  taint and with `TAINT`. */
const DATASETS = new Map([
  ["", await datasetOf("")],
  [TAINT, await datasetOf(TAINT)],
]);

const TAINTED_ROWS: [string, (taint: string) => { toString(): string }][] = [
  ["a definite answer", ANSWERS.get("search-1")!],
  [
    "a revived definite answer",
    (taint) => Answer.fromJSON(ANSWERS.get("search-1")!(taint).toJSON(), client),
  ],
  ["an answer awaiting a choice", ANSWERS.get("search-2")!],
  ["a partly answered answer", ANSWERS.get("search-4")!],
  [
    "a declined answer",
    (taint) =>
      answerFromV2Body(
        { status: "declined", refusal: { code: `out_of_reach${taint}`, action: "stop" } },
        { transport },
        null,
      ),
  ],
  ["a dataset", (taint) => DATASETS.get(taint)!],
  [
    "a code",
    (taint) =>
      new Code({
        code: "spec_not_found",
        classification: null,
        definition: `No spec.${taint}`,
        lifecycle: null,
        mappings: [],
        title: null,
        detail: null,
      }),
  ],
  [
    "a StatVar",
    (taint) => new StatVar(`Count_Person${taint}`, `People${taint}`, [`dfo${taint}`], [], []),
  ],
  ["a dataset ref", (taint) => DATASETS.get(taint)!.ref],
  ["a card", (taint) => cardOf(`German ODA${taint}`)],
  ["a share", (taint) => shareOf(`https://developmentfinance.org/s/k3Qx8vTa${taint}`)],
  [
    "a raw response",
    // A header value holds no line break, so the response's taint stops at the controls.
    (taint) =>
      new RawResponse(
        200,
        new Headers({ "content-type": `application/json${taint.replaceAll("\n", " ")}` }),
        new Uint8Array([123, 125]),
      ),
  ],
];

for (const [name, build] of TAINTED_ROWS) {
  test(`${name} shows server text without terminal controls or line breaks of its own`, () => {
    const lines = String(build("")).split("\n").length;
    const value = build(TAINT);
    for (const text of [String(value), inspect(value)]) {
      assert.doesNotMatch(text, STEERING);
      // What the display leaves of the taint: the controls dropped, the line break a space.
      assert.ok(text.includes("x[2Jy z"), text);
      assert.equal(text.split("\n").length, lines, text);
    }
  });
}

test("an answer and a dataset keep the server text their display cleans", () => {
  assert.ok(ANSWERS.get("search-1")!(TAINT).sentence?.endsWith(TAINT));
  const data = DATASETS.get(TAINT)!;
  assert.ok(data.sentence.endsWith(TAINT));
  assert.ok(memberVersion(data.ref.members[0]!)[1].endsWith(TAINT));
});
