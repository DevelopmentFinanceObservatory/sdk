/**
 * A calculation DFO runs over its datasets, described without running it.
 *
 * Each step method returns a new `Recipe` one step longer, so a recipe is a value that does no I/O
 * and needs no client. `client.fetch(recipe)` stores it through `POST /v2/datasets` and fetches
 * the dataset id that comes back. `derive()` gives the body it stores.
 *
 * A recipe holds a tree: a step over one or two readings, each a step or an input. An input is a
 * dataset id, which each build reads at its latest version, or an exact version of one. `derive()`
 * walks the tree from its last step, `data` before `other`, and names each input `in0`, `in1`, …
 * and each step `step0`, `step1`, … as it is first met, equal ones once. The names are part of what
 * DFO stores, so this order gives one calculation one dataset id in both clients.
 *
 * The server checks the columns, the periods, the bounds and which options go together, and its
 * refusal names the step.
 */

import { Dataset } from "./dataset.ts";
import { v2Role } from "./edits.ts";
import { checkedSpec, dcidsOf, invalid, mapOf } from "./fetch.ts";
import type { Dcid } from "./fetch.ts";
import { shareIdIn } from "./publication.ts";
import { capped } from "../core/errors.ts";
import { canonicalJson, isRecord } from "../core/json.ts";
import { checkOptions, declareOptions } from "../core/options.ts";
import { LatestYear, periodObject } from "../core/periods.ts";
import type { Year } from "../core/periods.ts";
import { DatasetRef, isVersionMember, memberVersion, OPS_ID, SPEC_ID } from "../core/ref.ts";
import type { Spec, VersionRefMember } from "../core/ref.ts";
import { inline, quoted } from "../core/text.ts";

/** What a calculation reads: a dataset id or a spec, read at its latest version; a `Dataset` or a
 *  `DatasetRef` of one member, read at the exact version it holds; or another recipe. */
export type RecipeInput = `spec_${string}` | `ops_${string}` | Spec | Dataset | DatasetRef | Recipe;

/** A column, such as `"provider"`, `"recipient"`, `"place"`, `"period"` or `"crsPurpose"`, or
 *  several. `"origin"` and `"destination"` name the first two as well. */
export type Columns = string | readonly string[];

/** A column at a level of its hierarchy, 0 being the top. */
export type ColumnLevel = { readonly role: string; readonly level: number };

/** The columns two readings match on: a column or columns both name alike, or an object from a
 *  column of the first to the column of the other with the same members, such as
 *  `{ recipient: "place" }`. */
export type Pairing = string | readonly string[] | Readonly<Record<string, string>>;

/** How several rows reduce to one. */
export type Aggregation = "sum" | "mean" | "max" | "min";

/** A condition on a column, such as `["period", ">=", 2015]`. */
export type Comparison = readonly [
  column: string,
  comparison: ">" | ">=" | "<" | "<=" | "=" | "!=",
  value: number | string | LatestYear,
];

export type FilterOptions = {
  /** Each column with the ids its rows keep, as `{ recipient: ["country/KEN"] }`. A `Node`, a
   *  `NodeMember` and a `Match` that is `found` stand for their ids. */
  keep?: Readonly<Record<string, Dcid | readonly Dcid[]>> | null;
  /** A condition the rows meet, or several they all meet. */
  where?: Comparison | readonly Comparison[] | null;
  /** The kind of place a column's rows keep, as `{ place: "Country" }`. */
  level?: Readonly<Record<string, string>> | null;
};

export type AggregateOptions = {
  /** The columns whose members stay apart, or none. The rows keep their years apart, unless
   *  `period` is `"all"`. */
  by: string | ColumnLevel | readonly (string | ColumnLevel)[];
  /** `sum` by default. */
  operation?: Aggregation;
  /** `"all"` reduces every year to one row; each year keeps its own by default. */
  period?: "all" | null;
  /** Whether to serve groups that have a value in under half of their combinations, which DFO
   *  refuses by default. */
  allowSparse?: boolean;
};

export type GrowthOptions = {
  /** The first and last years, such as `[2018, latestYear()]`. A null first year is the oldest
   *  year at least half the series hold, and a null last one the latest. */
  period?: readonly [from: Year | null, to: Year | null] | null;
  /** `relative` by default, the change divided by the first year's value, a fraction where 0.25 is
   *  a 25% rise. `difference` is the last year's value minus the first's, in the data's unit. */
  operation?: "relative" | "difference";
};

export type RankOptions = {
  /** The year ranked, a span `[from, to]` or `"all"`; the latest year by default. */
  period?: Year | readonly [from: Year, to: Year] | "all" | null;
  /** How the values of several years reduce to the one ranked, `sum` by default. It goes with a
   *  period of several years alone. */
  operation?: Aggregation | null;
  /** The most rows kept, from 1 to 1000, or `"all"`; 10 by default. Rows that tie at the last
   *  place are all kept. */
  limit?: number | "all";
  /** `desc`, the largest first, by default. */
  order?: "desc" | "asc";
  /** The columns whose members are each ranked apart, such as `"recipient"` for the largest
   *  providers of each recipient. */
  partitionBy?: Columns | null;
};

export type PairOptions = {
  /** The columns the two readings match on; every step also matches on the year. */
  by?: Pairing | null;
};

export type JoinOptions = {
  /** The columns the two readings match on, beside the year. */
  by: Pairing;
};

export type ShareOfOptions = PairOptions & {
  /** The reading that holds the totals. Left out, each row is a share of the sum of the reading's
   *  own rows in its year, and `by` is required. */
  total?: RecipeInput | null;
  /** `keyed` divides each row by the total's row with the same members of `by`, and `pooled` by the
   *  sum of the total's rows. */
  match?: "keyed" | "pooled" | null;
};

const FILTER = declareOptions<FilterOptions>("filter", { keep: true, where: true, level: true });
const AGGREGATE = declareOptions<AggregateOptions>("aggregate", {
  by: true,
  operation: true,
  period: true,
  allowSparse: true,
});
const GROWTH = declareOptions<GrowthOptions>("growth", { period: true, operation: true });
const RANK = declareOptions<RankOptions>("rank", {
  period: true,
  operation: true,
  limit: true,
  order: true,
  partitionBy: true,
});
const PAIR = declareOptions<PairOptions>("a step over two readings", { by: true });
const JOIN = declareOptions<JoinOptions>("join", { by: true });
const SHARE_OF = declareOptions<ShareOfOptions>("shareOf", { total: true, by: true, match: true });

/** An input as the body names it: a dataset id, or an exact version. */
export type DeriveInput = string | { readonly dataset: string; readonly version: string };

/** The body `POST /v2/datasets` takes under `derive`. */
export type Derive = {
  readonly inputs: Readonly<Record<string, DeriveInput>>;
  readonly steps: readonly Readonly<Record<string, unknown>>[];
};

type InputNode = {
  readonly kind: "input";
  readonly input: DeriveInput;
  /** Whether an earlier client saved the version, whose ids a calculation does not take. */
  readonly saved?: boolean;
};

type StepNode = {
  readonly kind: "step";
  /** The step's members as they are sent, less `as`, `input` and `of`. */
  readonly members: Readonly<Record<string, unknown>>;
  readonly data: TreeNode;
  readonly other: TreeNode | undefined;
  readonly call: Call;
};

/** The call that adds a step, as the text form prints it. */
type Call = {
  readonly method: string;
  /** Whether the other reading prints as the first argument or as the option `total`. */
  readonly other?: "argument" | "total";
  readonly options: Readonly<Record<string, unknown>>;
};

/** One step of a filter: its `where`, and the options that ask for it alone. */
type FilterStep = readonly [
  where: Record<string, unknown>,
  options: Readonly<Record<string, unknown>>,
];

type TreeNode = InputNode | StepNode;

/** The nodes of a recipe by the names `derive()` gives them. */
type Named = {
  readonly inputs: ReadonlyMap<string, InputNode>;
  readonly steps: readonly StepNode[];
  readonly derive: Derive;
};

/** Makes a recipe and reads its tree; Recipe's static block assigns them. */
let makeRecipe: (tree: TreeNode) => Recipe;
let treeOf: (recipe: Recipe) => TreeNode;

/**
 * A calculation DFO runs, which `client.fetch` stores as a dataset and fetches. The functions of
 * `analysis` make one, and each has a method of its name here that adds a step to the chain:
 * `analysis.aggregate(id, { by: "provider" }).rank({ limit: 5 })`. A step that reads two takes the
 * other as a dataset id, a spec, a `Dataset`, a `DatasetRef` or a recipe.
 *
 * `String(recipe)` prints the calls, and `equals` compares the calculations of two recipes.
 */
export class Recipe {
  readonly #tree: TreeNode;

  static {
    makeRecipe = (tree) => new Recipe(tree);
    treeOf = (recipe) => recipe.#tree;
  }

  private constructor(tree: TreeNode) {
    this.#tree = tree;
    Object.freeze(this);
  }

  /** The calls that make the recipe, each input by its id, as
   *  `growth(spec_…, { period: [2018, 2023] }).rank({ limit: 5 })`. */
  toString(): string {
    return inline(textOf(this.#tree));
  }

  /** Node's `console.log` and `util.inspect` show the recipe as `String(recipe)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }

  /** Whether `other` is a recipe of the same calculation: one whose `derive()` is equal. */
  equals(other: unknown): boolean {
    return (
      other instanceof Recipe && canonicalJson(this.derive()) === canonicalJson(other.derive())
    );
  }

  /** The body `POST /v2/datasets` takes under `derive`, as a new object on each call. */
  derive(): Derive {
    return structuredClone(named(this.#tree).derive);
  }

  /**
   * Keeps the rows that hold one of the ids of `keep`, meet `where` and are of the kind of place
   * `level` names, one step per entry in that order.
   *
   * @throws {InvalidRequestError} None of the three names anything, or `keep` holds a `Match`
   *   that is not `found` (`invalid_argument`).
   */
  filter(options: FilterOptions): Recipe {
    const { keep, where, level } = checkOptions(FILTER, options);
    const steps: FilterStep[] = [
      ...Object.entries(mapOf("keep", keep ?? {})).map(([column, given]): FilterStep => {
        const ids = keptIds(column, given);
        return [{ column: columnOf(column), in: ids }, { keep: { [column]: ids } }];
      }),
      ...comparisons(where).map((each): FilterStep => {
        const [column, comparison, value] = each;
        return [{ column: columnOf(column), comparison, value: compared(value) }, { where: each }];
      }),
      ...Object.entries(mapOf("level", level ?? {})).map(([column, kind]): FilterStep => [
        { column: columnOf(column), place_level: kind },
        { level: { [column]: kind } },
      ]),
    ];
    if (steps.length === 0) {
      throw invalid(
        "filter keeps the rows that keep, where or level names; pass one, such as " +
          'filter({ keep: { recipient: ["country/KEN"] } }).',
      );
    }
    return steps.reduce<Recipe>(
      (recipe, [condition, given]) =>
        recipe.#step({ op: "filter", where: condition }, { method: "filter", options: given }),
      this,
    );
  }

  /** Reduces the rows to one for each year and each combination of the members of `by`, or with
   *  `period: "all"` to one for all years. Several statistical variables are read as their sum. */
  aggregate(options: AggregateOptions): Recipe {
    const { by, operation = "sum", period, allowSparse } = checkOptions(AGGREGATE, options);
    return this.#step(
      {
        op: "aggregate",
        by: (isRecord(by) ? [by] : listOf("by", by)).map((column) =>
          isRecord(column) ? column : columnOf(column),
        ),
        operation,
        ...(period == null ? {} : { period }),
        ...(allowSparse === true ? { allow_sparse: true } : {}),
      },
      {
        method: "aggregate",
        options: {
          by,
          ...stated({ operation, period, allowSparse }, { operation: "sum", allowSparse: false }),
        },
      },
    );
  }

  /** The change of each row's series between two years. The rows' `time_period` is the span, such as
   *  `2018/2023`. */
  growth(options: GrowthOptions = {}): Recipe {
    const { period, operation = "relative" } = checkOptions(GROWTH, options);
    const members: Record<string, unknown> = { op: "growth", operation };
    if (period != null) {
      const [from, to] = pair(period);
      members["period"] = {
        ...(from == null ? {} : { from: bound(from) }),
        ...(to == null ? {} : { to: bound(to) }),
      };
    }
    return this.#step(members, {
      method: "growth",
      options: stated({ period, operation }, { operation: "relative" }),
    });
  }

  /** Orders the rows of a year, or of a period of several, by value and keeps the first `limit`. */
  rank(options: RankOptions = {}): Recipe {
    const {
      period,
      operation,
      limit = 10,
      order = "desc",
      partitionBy,
    } = checkOptions(RANK, options);
    return this.#step(
      {
        op: "rank",
        by: "value",
        order,
        limit,
        ...(period == null ? {} : { period: periodOf(period) }),
        ...(operation == null ? {} : { operation }),
        ...(partitionBy == null ? {} : { partition_by: columnsOf("partitionBy", partitionBy) }),
      },
      {
        method: "rank",
        options: stated(
          { period, operation, limit, order, partitionBy },
          { limit: 10, order: "desc" },
        ),
      },
    );
  }

  /** Divides each row by the matching row of `other`, such as aid by population with
   *  `{ by: { recipient: "place" } }`. With no `by`, the total of the first by the total of the
   *  other, in each year. */
  quotientOf(other: RecipeInput, options: PairOptions = {}): Recipe {
    return this.#pair("quotientOf", { op: "share", operation: "quotient" }, other, options);
  }

  /**
   * Each row as a percentage of its total, from 0 to 100. The totals are those of `total`, or with
   * none the sum of the reading's own rows in each year, as `shareOf({ by: "provider" })`.
   *
   * @throws {InvalidRequestError} Neither `total` nor `by` is given, or `match` is `keyed` with no
   *   `total` (`invalid_argument`).
   */
  shareOf(options: ShareOfOptions): Recipe {
    const { total, by, match } = checkOptions(SHARE_OF, options);
    if (total == null && by == null) {
      throw invalid(
        "shareOf takes total, the reading that holds the totals, or by, the column whose members " +
          'share the total, such as shareOf({ by: "provider" }).',
      );
    }
    if (total == null && match != null && match !== "pooled") {
      throw invalid(
        `shareOf with no total divides by the sum of its own rows, so match is "pooled", not ` +
          `${quoted(match)}; pass total to match its rows.`,
      );
    }
    const matched = total == null ? "pooled" : match;
    return this.#step(
      {
        op: "share",
        operation: "share",
        ...(by == null ? {} : { by: pairing(by) }),
        ...(matched == null ? {} : { match: matched }),
      },
      {
        method: "shareOf",
        options: stated({ by, match }),
        ...(total == null ? {} : { other: "total" }),
      },
      total == null ? this.#tree : nodeOf(total),
    );
  }

  /** Adds the matching rows of `other`, for the years both hold. */
  sumOf(other: RecipeInput, options: PairOptions = {}): Recipe {
    return this.#pair("sumOf", { op: "compare", operation: "sum" }, other, options);
  }

  /** Subtracts the matching rows of `other`, for the years both hold. */
  compare(other: RecipeInput, options: PairOptions = {}): Recipe {
    return this.#pair("compare", { op: "compare", operation: "difference" }, other, options);
  }

  /** Puts the matching rows of `other` beside these, told apart by `stat_var`. */
  join(other: RecipeInput, options: JoinOptions): Recipe {
    const { by } = checkOptions(JOIN, options);
    return this.#pair("join", { op: "join" }, other, { by });
  }

  #pair(
    method: string,
    members: Readonly<Record<string, unknown>>,
    other: RecipeInput,
    options: PairOptions,
  ): Recipe {
    const { by } = checkOptions(PAIR, options);
    return this.#step(
      { ...members, ...(by == null ? {} : { by: pairing(by) }) },
      { method, options: stated({ by }), other: "argument" },
      nodeOf(other),
    );
  }

  #step(members: Record<string, unknown>, call: Call, other?: TreeNode): Recipe {
    return makeRecipe({
      kind: "step",
      members: structuredClone(members),
      data: this.#tree,
      other,
      call: { ...call, options: copied(call.options) },
    });
  }
}

/** The reading a chain starts from, for its first step to be added to: a recipe as it is, or an
 *  input. Only `analysis.ts` calls it, and each of its functions adds a step.
 *
 * @throws {InvalidRequestError} `data` is no `RecipeInput`, or names several members
 *   (`invalid_argument`). */
export const startingAt = (data: RecipeInput): Recipe =>
  data instanceof Recipe ? data : makeRecipe(nodeOf(data));

function nodeOf(data: unknown): TreeNode {
  if (data instanceof Recipe) return treeOf(data);
  if (data instanceof Dataset || data instanceof DatasetRef) {
    const [member, ...others] = (data instanceof Dataset ? data.ref : data).members;
    if (member === undefined || others.length > 0) {
      throw invalid(
        `A calculation reads one dataset per input, and this one names ` +
          `${member === undefined ? "none" : others.length + 1}; pass one member's id, such as ` +
          "data.ref.members[0].dataset.",
      );
    }
    const [dataset, version] = memberVersion(member);
    return { kind: "input", input: { dataset, version }, saved: !isVersionMember(member) };
  }
  const id =
    typeof data === "string"
      ? data
      : isRecord(data) && "spec_id" in data
        ? checkedSpec(data).spec_id
        : null;
  if (id !== null && (SPEC_ID.test(id) || OPS_ID.test(id))) return { kind: "input", input: id };
  throw invalid(
    "A calculation reads a dataset id, a spec, a Dataset, a DatasetRef or a Recipe, not " +
      `${shareIdIn(data) === null ? capped(described(data)) : "a share; fetch the share first"}.`,
  );
}

/**
 * `recipe` with each version an earlier client saved read at the one `keptFor` gives for it, since a
 * calculation takes only the ids `/v2` gives.
 */
export async function withKeptVersions(
  recipe: Recipe,
  keptFor: (saved: VersionRefMember) => Promise<VersionRefMember>,
): Promise<Recipe> {
  const kept = new Map<string, InputNode>();
  for (const { input, saved } of named(treeOf(recipe)).inputs.values()) {
    if (saved !== true || typeof input === "string") continue;
    const { dataset, version } = await keptFor(input);
    kept.set(canonicalJson(input), { kind: "input", input: { dataset, version } });
  }
  if (kept.size === 0) return recipe;
  const swapped = new Map<TreeNode, TreeNode>();
  const swap = (node: TreeNode): TreeNode => {
    const done = swapped.get(node);
    if (done !== undefined) return done;
    const next =
      node.kind === "input"
        ? (kept.get(canonicalJson(node.input)) ?? node)
        : { ...node, data: swap(node.data), other: node.other && swap(node.other) };
    swapped.set(node, next);
    return next;
  };
  return makeRecipe(swap(treeOf(recipe)));
}

/** What an input that is none of these is, for a refusal. */
function described(value: unknown): string {
  if (Array.isArray(value)) return "an array";
  return isRecord(value) ? "an object with no spec_id" : quoted(value);
}

/** The names, inputs and steps of the tree under `last`, in the order the module states. */
function named(last: TreeNode): Named {
  const inputs = new Map<string, InputNode>();
  const steps: StepNode[] = [];
  const sent: Record<string, unknown>[] = [];
  const nameByText = new Map<string, string>();
  // A reading two steps share is one node, walked once.
  const nameByNode = new Map<TreeNode, string>();
  const nameOf = (node: TreeNode): string => {
    const known = nameByNode.get(node);
    if (known !== undefined) return known;
    let name: string;
    if (node.kind === "input") {
      const key = `input ${canonicalJson(node.input)}`;
      name = nameByText.get(key) ?? `in${inputs.size}`;
      nameByText.set(key, name);
      if (!inputs.has(name)) inputs.set(name, node);
    } else {
      const input = nameOf(node.data);
      const of = node.other === undefined ? {} : { of: nameOf(node.other) };
      // Its readings' names stand for them, so equal steps write equal text.
      const body = { input, ...of, ...node.members };
      const key = `step ${canonicalJson(body)}`;
      const held = nameByText.get(key);
      name = held ?? `step${steps.length}`;
      if (held === undefined) {
        nameByText.set(key, name);
        steps.push(node);
        sent.push({ as: name, ...body });
      }
    }
    nameByNode.set(node, name);
    return name;
  };
  nameOf(last);
  return {
    inputs,
    steps,
    derive: {
      inputs: Object.fromEntries([...inputs].map(([name, { input }]) => [name, input])),
      steps: sent,
    },
  };
}

/** The sentence that says which call of `recipe` a problem's `pointer` is about, such as
 *  `/derive/steps/1/period`, or null when it names no step or input of it. */
export function recipeHint(recipe: Recipe, pointer: unknown): string | null {
  const found =
    typeof pointer === "string"
      ? /^\/derive\/(?:steps\/(\d+)|inputs\/(in\d+))(?:\/|$)/.exec(pointer)
      : null;
  if (found === null) return null;
  const [, position, name = ""] = found;
  const { inputs, steps } = named(treeOf(recipe));
  if (position === undefined) {
    const node = inputs.get(name);
    return node === undefined ? null : `${name} is ${textOf(node)}.`;
  }
  const step = steps[Number(position)];
  return step === undefined
    ? null
    : `step${position} is ${step.call.method}(${optionsText(step.call.options)}).`;
}

/** The calls that make `node`: `growth(spec_…).rank({ limit: 5 })`. */
function textOf(node: TreeNode): string {
  if (node.kind === "input") {
    const { input } = node;
    return typeof input === "string" ? input : `${input.dataset} at ${input.version}`;
  }
  const { data, other, call } = node;
  const reading = other === undefined || call.other === undefined ? "" : textOf(other);
  const args = [
    call.other === "argument" ? reading : "",
    optionsText(call.options, call.other === "total" ? `total: ${reading}` : undefined),
  ].filter((arg) => arg !== "");
  return data.kind === "input"
    ? `${call.method}(${[textOf(data), ...args].join(", ")})`
    : `${textOf(data)}.${call.method}(${args.join(", ")})`;
}

/** A call's options as code writes them, after `first`, or "" for none. */
function optionsText(options: Call["options"], first?: string): string {
  const given = [
    ...(first === undefined ? [] : [first]),
    ...Object.entries(options).map(([key, value]) => `${key}: ${valueText(value)}`),
  ];
  return given.length === 0 ? "" : `{ ${given.join(", ")} }`;
}

/** A value as code writes it: text quoted, a latest year as its call, arrays and objects in their
 *  literal forms. */
function valueText(value: unknown): string {
  if (value instanceof LatestYear) return String(value);
  if (Array.isArray(value)) return `[${value.map(valueText).join(", ")}]`;
  if (isRecord(value)) {
    const entries = Object.entries(value).map(
      ([key, item]) =>
        `${/^[A-Za-z_$][\w$]*$/.test(key) ? key : JSON.stringify(key)}: ${valueText(item)}`,
    );
    return entries.length === 0 ? "{}" : `{ ${entries.join(", ")} }`;
  }
  return quoted(value);
}

/** A copy of a call's options that a later change to the caller's own objects does not reach.
 *  `structuredClone` would drop a latest year's class. */
const copied = <T>(value: T): T => {
  if (value instanceof LatestYear) return value;
  if (Array.isArray(value)) return value.map(copied) as T;
  if (isRecord(value)) {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, copied(item)])) as T;
  }
  return value;
};

/** The conditions of `where`: one, whose first item is a column, or a list of them. */
function comparisons(where: FilterOptions["where"]): readonly Comparison[] {
  if (where == null) return [];
  const listed = typeof where[0] === "string" ? [where as Comparison] : where;
  for (const each of listed as readonly unknown[]) {
    if (!Array.isArray(each) || each.length !== 3) {
      throw invalid(
        'where holds conditions such as ["period", ">=", 2015], not ' + `${capped(quoted(each))}.`,
      );
    }
  }
  return listed as readonly Comparison[];
}

/** What a condition compares with: a latest year as `{ latest: offset }`, a number or text.
 *
 * @throws {InvalidRequestError} It is none of these (`invalid_argument`). */
function compared(value: unknown): unknown {
  if (value instanceof LatestYear) return { latest: value.offset };
  if (Number.isFinite(value) || typeof value === "string") return value;
  throw invalid(
    `where compares with a number, text or latestYear(-4), not ${capped(quoted(value))}.`,
  );
}

/** A year as a step names it, a latest year as `{ latest: offset }`.
 *
 * @throws {InvalidRequestError} It is no year from 1000 to 9999 (`invalid_argument`). */
function bound(year: unknown): unknown {
  return year instanceof LatestYear
    ? { latest: year.offset }
    : Number(periodObject(year, "period"));
}

/** The two years of a span.
 *
 * @throws {InvalidRequestError} It does not hold two (`invalid_argument`). */
function pair(period: unknown): readonly [unknown, unknown] {
  if (Array.isArray(period) && period.length === 2) return period as [unknown, unknown];
  throw invalid(
    "period is a first and a last year, such as [2018, 2023] or [latestYear(-5), latestYear()], " +
      `not ${capped(quoted(period))}.`,
  );
}

function periodOf(period: NonNullable<RankOptions["period"]>): unknown {
  if (period === "all") return period;
  if (!Array.isArray(period)) return bound(period);
  const [from, to] = pair(period);
  return { from: bound(from), to: bound(to) };
}

/** The ids `keep` binds a column to, one or a list.
 *
 * @throws {InvalidRequestError} They are not ids, or hold a `Match` that is not `found`
 *   (`invalid_argument`). */
function keptIds(column: string, given: unknown): readonly string[] {
  const ids = dcidsOf(Array.isArray(given) ? given : [given], `keep.${column}`);
  if (ids !== undefined) return ids;
  throw invalid(
    `keep.${column} is an id such as "country/KEN" or a list of them, not ` +
      `${capped(quoted(given))}.`,
  );
}

/** A column under the name `/v2` gives it.
 *
 * @throws {InvalidRequestError} It is not non-empty text (`invalid_argument`). */
function columnOf(column: unknown): string {
  if (typeof column === "string" && column !== "") return v2Role(column);
  throw invalid(
    'A column is a name such as "provider", "recipient", "place" or "period", not ' +
      `${capped(quoted(column))}.`,
  );
}

/** One column or a list, as a list.
 *
 * @throws {InvalidRequestError} It is neither (`invalid_argument`). */
function listOf(argument: string, value: unknown): readonly unknown[] {
  if (typeof value === "string") return [value];
  if (Array.isArray(value)) return value;
  throw invalid(`${argument} is a column or a list of columns, not ${capped(quoted(value))}.`);
}

const columnsOf = (argument: string, value: unknown): string[] =>
  listOf(argument, value).map(columnOf);

/** A pairing under the names `/v2` gives its columns.
 *
 * @throws {InvalidRequestError} It names one column by two keys, or holds what is no column
 *   (`invalid_argument`). */
function pairing(by: Pairing): string | string[] | Record<string, string> {
  if (typeof by === "string") return columnOf(by);
  if (!isRecord(by)) return columnsOf("by", by);
  const pairs = Object.entries(by).map(([left, right]) => [columnOf(left), columnOf(right)]);
  const columns = Object.fromEntries(pairs) as Record<string, string>;
  if (Object.keys(columns).length < pairs.length) {
    throw invalid(
      "by names one column by two keys: origin is provider, and destination is recipient.",
    );
  }
  return columns;
}

/** The options of a call that are given and are not their defaults. */
const stated = (
  options: Readonly<Record<string, unknown>>,
  defaults: Readonly<Record<string, unknown>> = {},
): Record<string, unknown> =>
  Object.fromEntries(
    Object.entries(options).filter(([key, value]) => value != null && value !== defaults[key]),
  );
