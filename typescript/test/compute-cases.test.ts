/** The checks of the live compute run, on small tables. */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { Row } from "../src/types.ts";
import { CASES, COLUMNS, FIRST, LAST, RANKED, SPAN } from "./compute-cases.ts";
import type { Ids, InputName, Tables } from "./compute-cases.ts";

const flow = (
  provider: string,
  recipient: string,
  period: number | string,
  value: number,
  more: Row = {},
): Row => ({
  [COLUMNS.provider]: `country/${provider}`,
  [COLUMNS.recipient]: `country/${recipient}`,
  time_period: String(period),
  value,
  stat_var: "aid",
  ...more,
});
const people = (period: number, value: number): Row => ({
  [COLUMNS.place]: "country/KEN",
  time_period: String(period),
  value,
  stat_var: "people",
});
const amount = (period: number, value: number): Row => ({ time_period: String(period), value });

const TABLES = {
  aid: [
    flow("DEU", "KEN", FIRST, 10),
    flow("DEU", "KEN", RANKED, 30),
    flow("DEU", "KEN", LAST, 15),
    flow("DEU", "GHA", FIRST, 8),
    flow("DEU", "GHA", LAST, 4),
    flow("DEU", "NGA", LAST, 1),
  ],
  donors: [
    flow("DEU", "ETH", RANKED, 40),
    flow("FRA", "ETH", RANKED, 20),
    flow("GBR", "ETH", RANKED, 20),
    flow("JPN", "ETH", RANKED, 20),
    flow("USA", "ETH", RANKED, 100),
    flow("USA", "ETH", LAST, 5),
    flow("DEU", "ETH", LAST, 15),
  ],
  people: [people(FIRST, 5), people(LAST, 3)],
  // Two variables of one flow, and a group total beside its member.
  purposes: [
    flow("DEU", "KEN", FIRST, 1, { financingProvider_party_kind: "party" }),
    flow("DEU", "KEN", FIRST, 2, { stat_var: "more" }),
    flow("G7", "KEN", FIRST, 90, { financingProvider_party_kind: "total" }),
  ],
} satisfies Record<InputName, Row[]>;

const inYear = (year: number): Row[] =>
  TABLES.donors.filter((row) => row["time_period"] === String(year));

// The figures of each case, worked by hand.
const ANSWERS: Readonly<Record<string, Row[]>> = {
  aggregate: [flow("", "ETH", RANKED, 200), flow("", "ETH", LAST, 20)],
  aggregate_variables: [flow("", "KEN", FIRST, 3)],
  aggregate_all_years: [
    flow("DEU", "", SPAN, 55),
    flow("FRA", "", SPAN, 20),
    flow("GBR", "", SPAN, 20),
    flow("JPN", "", SPAN, 20),
    flow("USA", "", SPAN, 105),
  ],
  // Three share the third place, so five rows come back.
  rank_year: inYear(RANKED),
  rank_latest: inYear(LAST),
  rank_span: [flow("USA", "ETH", SPAN, 105), flow("DEU", "ETH", SPAN, 55)],
  // Nigeria has no first year, so it has no growth.
  growth: [flow("DEU", "KEN", SPAN, 0.5), flow("DEU", "GHA", SPAN, -0.5)],
  growth_difference: [flow("DEU", "KEN", SPAN, 5), flow("DEU", "GHA", SPAN, -4)],
  share_pooled: [
    flow("DEU", "", RANKED, 20),
    flow("FRA", "", RANKED, 10),
    flow("GBR", "", RANKED, 10),
    flow("JPN", "", RANKED, 10),
    flow("USA", "", RANKED, 50),
    flow("DEU", "", LAST, 75),
    flow("USA", "", LAST, 25),
  ],
  share_of_total: [amount(RANKED, 20), amount(LAST, 75)],
  quotient: [amount(FIRST, 2), amount(LAST, 5)],
  // Ghana has no amount in 2022.
  compare: [amount(FIRST, 2), amount(LAST, 11)],
  sum_of: [amount(FIRST, 18), amount(LAST, 19)],
  join: [...TABLES.people, flow("DEU", "KEN", FIRST, 10), flow("DEU", "KEN", LAST, 15)],
};

const ID = "0".repeat(31);
const IDS: Ids = {
  aid: `spec_${ID}1`,
  donors: `spec_${ID}2`,
  people: `spec_${ID}3`,
  purposes: `spec_${ID}4`,
};

for (const [name, { recipe, check }] of Object.entries(CASES)) {
  describe(name, () => {
    const answer = ANSWERS[name]!;
    const read = new Set<unknown>(Object.values(recipe(IDS).derive().inputs));
    // The rows of the inputs the recipe names, and no other.
    const inputs: Tables = Object.fromEntries(
      Object.entries(TABLES).filter(([each]) => read.has(IDS[each as InputName])),
    );
    test("accepts the figures worked by hand", () => {
      check(answer, inputs);
    });
    test("refuses a wrong value and a missing row", () => {
      const [first, ...rest] = answer as [Row, ...Row[]];
      const wrong = { ...first, value: Number(first["value"]) * (1 + 1e-6) };
      assert.throws(() => {
        check([wrong, ...rest], inputs);
      }, assert.AssertionError);
      assert.throws(() => {
        check(rest, inputs);
      }, assert.AssertionError);
    });
  });
}
