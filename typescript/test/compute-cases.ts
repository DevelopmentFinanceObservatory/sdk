/**
 * A recipe of each `analysis` operation, and its figures computed again from the rows of its
 * inputs. `test/e2e/compute.e2e.ts` runs them against a server, and `compute-cases.test.ts` checks
 * them on small tables. The names, recipes and inputs are those of
 * `python/tests/e2e/test_compute_live.py`, so both runs can compare what DFO stored.
 */
import assert from "node:assert/strict";

import { analysis, latestYear } from "../src/index.ts";
import type { Recipe, Row } from "../src/types.ts";

export const [FIRST, RANKED, LAST] = [2018, 2022, 2023];
export const SPAN = `${FIRST}/${LAST}`;

/** The frame's column for each word a step uses. */
export const COLUMNS = {
  provider: "financingProvider",
  recipient: "financingRecipient",
  place: "observationAbout",
} as const;
type Role = keyof typeof COLUMNS;

export type InputName = "aid" | "donors" | "people" | "purposes";
export type Ids = Readonly<Record<InputName, `spec_${string}`>>;
export type Tables = Readonly<Partial<Record<InputName, readonly Row[]>>>;

/** Amounts by key: the member each line holds, or `""` for a line of totals, then the period. */
type Lines = ReadonlyMap<string, number>;
const keyOf = (member: string, period: string): string => `${member} ${period}`;
const memberOf = (key: string): string => key.slice(0, key.lastIndexOf(" "));
const periodOf = (key: string): string => key.slice(key.lastIndexOf(" ") + 1);

const text = (value: unknown): string => {
  assert.ok(typeof value === "string", `a key column holds ${String(value)}`);
  return value;
};

/** The sum of the lines that `rename` gives one key. */
function regrouped(lines: Lines, rename: (key: string) => string): Lines {
  const sums = new Map<string, number>();
  for (const [key, value] of lines) {
    sums.set(rename(key), (sums.get(rename(key)) ?? 0) + value);
  }
  return sums;
}

/** The sum of `value` for each member of `role` and period, over every other column, group totals
 *  left out. */
function linesOf(rows: readonly Row[] | undefined, role?: Role): Lines {
  assert.ok(rows, "the calculation does not read this input");
  const sums = new Map<string, number>();
  for (const row of rows) {
    const total = Object.entries(row).some(
      ([column, value]) => column.endsWith("_party_kind") && value === "total",
    );
    if (total || row["value"] === null) continue;
    const key = keyOf(role === undefined ? "" : text(row[COLUMNS[role]]), text(row["time_period"]));
    sums.set(key, (sums.get(key) ?? 0) + Number(row["value"]));
  }
  return sums;
}

const kept = (lines: Lines, keep: (key: string) => boolean): Lines =>
  new Map([...lines].filter(([key]) => keep(key)));

const inPeriod = (lines: Lines, period: string): Lines =>
  kept(lines, (key) => periodOf(key) === period);

/** One member's lines, as lines of totals. */
const only = (lines: Lines, member: string): Lines =>
  regrouped(
    kept(lines, (key) => memberOf(key) === member),
    (key) => keyOf("", periodOf(key)),
  );

/** Each member's sum over its years, under the period `SPAN`. */
const overAllYears = (lines: Lines): Lines => regrouped(lines, (key) => keyOf(memberOf(key), SPAN));

/** The `limit` largest lines, and every line tied with the last of them. */
function largest(lines: Lines, limit: number): Lines {
  const values = [...lines.values()].sort((a, b) => b - a);
  const last = values[Math.min(limit, values.length) - 1] ?? Infinity;
  return new Map([...lines].filter(([, value]) => value >= last));
}

/** `figure` of each key both sides have. */
const matched = (left: Lines, right: Lines, figure: (a: number, b: number) => number): Lines =>
  new Map(
    [...left].flatMap(([key, a]) => {
      const b = right.get(key);
      return b === undefined ? [] : [[key, figure(a, b)] as const];
    }),
  );

const sharesOf = (part: Lines, total: Lines): Lines =>
  new Map(
    [...part].flatMap(([key, value]) => {
      const whole = total.get(keyOf("", periodOf(key)));
      return whole === undefined ? [] : [[key, (100 * value) / whole] as const];
    }),
  );

/** Each member's change from FIRST to LAST. */
const changeOf = (lines: Lines, figure: (start: number, end: number) => number): Lines =>
  matched(
    overAllYears(inPeriod(lines, String(FIRST))),
    overAllYears(inPeriod(lines, String(LAST))),
    figure,
  );

const close = (a: number, b: number): boolean =>
  Math.abs(a - b) <= 1e-9 * Math.max(Math.abs(a), Math.abs(b));

/** Every key on both sides, each with values equal to a relative 1e-9. */
function same(computed: Lines, expected: Lines): void {
  assert.ok(expected.size > 0, "the check has no rows");
  assert.deepEqual([...computed.keys()].sort(), [...expected.keys()].sort());
  const apart = [...expected].filter(([key, value]) => !close(computed.get(key)!, value));
  assert.deepEqual(
    apart.map(([key, value]) => [key, computed.get(key), value]),
    [],
  );
}

/** A recipe over named inputs, and the check of its result against their rows. */
type Case = {
  recipe: (ids: Ids) => Recipe;
  check: (result: readonly Row[], inputs: Tables) => void;
};

const WINDOW = [FIRST, LAST] as const;
const KENYA = "country/KEN";
const GHANA = "country/GHA";
const GERMANY = "country/DEU";

const aidTo = (recipient: string, { aid }: Ids): Recipe =>
  analysis.filter(aid, { keep: { recipient: [recipient] } });

/** Aid to one recipient summed by provider. A recipient column left in would set Kenya against
 *  Ghana, and DFO refuses two sides with no member in common. */
const fromGermanyTo = (recipient: string, ids: Ids): Recipe =>
  aidTo(recipient, ids).aggregate({ by: "provider" });

const twoSides = (figure: (a: number, b: number) => number): Case["check"] => {
  return (result, { aid }) => {
    const lines = linesOf(aid, "recipient");
    same(linesOf(result), matched(only(lines, KENYA), only(lines, GHANA), figure));
  };
};

export const CASES: Readonly<Record<string, Case>> = {
  aggregate: {
    recipe: ({ donors }) => analysis.aggregate(donors, { by: "recipient" }),
    check: (result, { donors }) => {
      same(linesOf(result, "recipient"), linesOf(donors, "recipient"));
    },
  },
  aggregate_variables: {
    recipe: ({ purposes }) => analysis.aggregate(purposes, { by: "recipient" }),
    check: (result, { purposes }) => {
      same(linesOf(result, "recipient"), linesOf(purposes, "recipient"));
    },
  },
  aggregate_all_years: {
    recipe: ({ donors }) => analysis.aggregate(donors, { by: "provider", period: "all" }),
    check: (result, { donors }) => {
      const expected = overAllYears(linesOf(donors, "provider"));
      same(overAllYears(linesOf(result, "provider")), expected);
      assert.equal(result.length, expected.size);
    },
  },
  rank_year: {
    recipe: ({ donors }) => analysis.rank(donors, { period: RANKED, limit: 3 }),
    check: (result, { donors }) => {
      const ranked = inPeriod(linesOf(donors, "provider"), String(RANKED));
      same(linesOf(result, "provider"), largest(ranked, 3));
    },
  },
  rank_latest: {
    recipe: ({ donors }) => analysis.rank(donors, { period: latestYear(), limit: 3 }),
    check: (result, { donors }) => {
      // DFO settles the latest year by how many lines have it, so the result states it.
      const years = [...new Set(result.map((row) => text(row["time_period"])))];
      assert.equal(years.length, 1);
      const ranked = inPeriod(linesOf(donors, "provider"), years[0]!);
      same(linesOf(result, "provider"), largest(ranked, 3));
    },
  },
  rank_span: {
    recipe: ({ donors }) => analysis.rank(donors, { period: WINDOW, operation: "sum", limit: 2 }),
    check: (result, { donors }) => {
      const ranked = overAllYears(linesOf(donors, "provider"));
      same(linesOf(result, "provider"), largest(ranked, 2));
    },
  },
  growth: {
    recipe: ({ aid }) => analysis.growth(aid, { period: WINDOW }),
    check: (result, { aid }) => {
      const expected = changeOf(linesOf(aid, "recipient"), (start, end) => end / start - 1);
      same(linesOf(result, "recipient"), expected);
    },
  },
  growth_difference: {
    recipe: ({ aid }) => analysis.growth(aid, { period: WINDOW, operation: "difference" }),
    check: (result, { aid }) => {
      const expected = changeOf(linesOf(aid, "recipient"), (start, end) => end - start);
      same(linesOf(result, "recipient"), expected);
    },
  },
  share_pooled: {
    recipe: ({ donors }) => analysis.shareOf(donors, { by: "provider" }),
    check: (result, { donors }) => {
      const computed = linesOf(result, "provider");
      same(computed, sharesOf(linesOf(donors, "provider"), linesOf(donors)));
      for (const total of linesOf(result).values()) assert.ok(close(total, 100), String(total));
    },
  },
  share_of_total: {
    recipe: ({ donors }) =>
      analysis.filter(donors, { keep: { provider: [GERMANY] } }).shareOf({ total: donors }),
    check: (result, { donors }) => {
      const german = only(linesOf(donors, "provider"), GERMANY);
      same(linesOf(result), sharesOf(german, linesOf(donors)));
    },
  },
  quotient: {
    recipe: (ids) => aidTo(KENYA, ids).quotientOf(ids.people, { by: { recipient: "place" } }),
    check: (result, { aid, people }) => {
      const toKenya = only(linesOf(aid, "recipient"), KENYA);
      same(
        linesOf(result),
        matched(toKenya, linesOf(people), (a, b) => a / b),
      );
    },
  },
  compare: {
    recipe: (ids) =>
      fromGermanyTo(KENYA, ids).compare(fromGermanyTo(GHANA, ids), { by: "provider" }),
    check: twoSides((a, b) => a - b),
  },
  sum_of: {
    recipe: (ids) => fromGermanyTo(KENYA, ids).sumOf(fromGermanyTo(GHANA, ids), { by: "provider" }),
    check: twoSides((a, b) => a + b),
  },
  join: {
    recipe: (ids) => aidTo(KENYA, ids).join(ids.people, { by: { recipient: "place" } }),
    check: (result, { aid, people = [] }) => {
      const toKenya = only(linesOf(aid, "recipient"), KENYA);
      // `stat_var` tells the sides apart.
      const variables = new Set(people.map((row) => row["stat_var"]));
      assert.equal(variables.size, 1);
      const [ofPeople, ofAid] = [true, false].map((side) =>
        linesOf(result.filter((row) => variables.has(row["stat_var"]) === side)),
      ) as [Lines, Lines];
      same(
        ofPeople,
        matched(linesOf(people), toKenya, (a) => a),
      );
      same(
        ofAid,
        matched(toKenya, linesOf(people), (a) => a),
      );
    },
  },
};
