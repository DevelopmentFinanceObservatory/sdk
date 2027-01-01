/**
 * The calculations DFO runs over its datasets, as the package's `analysis` namespace.
 *
 * Each function takes the reading it starts from, then the options of the `Recipe` method of its
 * name, and returns a `Recipe`. Nothing runs until `client.fetch(recipe)`:
 *
 * ```ts
 * const top = await client.fetch(analysis.rank(id, { limit: 5 }));
 * ```
 *
 * Every function throws `InvalidRequestError` (`invalid_argument`) for a reading that is no
 * `RecipeInput`, that names several members, or that names a version of an API DFO does not serve.
 */

import { startingAt } from "./recipe.ts";
import type {
  AggregateOptions,
  FilterOptions,
  GrowthOptions,
  JoinOptions,
  PairOptions,
  RankOptions,
  Recipe,
  RecipeInput,
  ShareOfOptions,
} from "./recipe.ts";

/**
 * Keeps the rows that hold one of the ids of `keep`, meet `where` and are of the kind of place
 * `level` names: `analysis.filter(id, { where: ["period", ">=", 2015] })`.
 *
 * @throws {InvalidRequestError} None of the three names anything, or `keep` holds a `Match` that is
 *   not `found` (`invalid_argument`).
 */
export const filter = (data: RecipeInput, options: FilterOptions): Recipe =>
  startingAt(data).filter(options);

/** Reduces the rows to one for each year and each combination of the members of `by`, or with
 *  `period: "all"` to one for all years. */
export const aggregate = (data: RecipeInput, options: AggregateOptions): Recipe =>
  startingAt(data).aggregate(options);

/** The change of each series between two years: `relative`, a fraction where 0.25 is a 25% rise, or
 *  `difference`, in the data's unit. */
export const growth = (data: RecipeInput, options: GrowthOptions = {}): Recipe =>
  startingAt(data).growth(options);

/** Orders the rows of a year by value, the largest first, and keeps the first 10. */
export const rank = (data: RecipeInput, options: RankOptions = {}): Recipe =>
  startingAt(data).rank(options);

/** Divides each row by the matching row of `other`, such as aid by population:
 *  `analysis.quotientOf(aid, people, { by: { recipient: "place" } })`. */
export const quotientOf = (
  data: RecipeInput,
  other: RecipeInput,
  options: PairOptions = {},
): Recipe => startingAt(data).quotientOf(other, options);

/**
 * Each row as a percentage of its total, from 0 to 100: of the rows of `total`, or with none of the
 * sum of the reading's own rows in each year, as `analysis.shareOf(aid, { by: "provider" })`.
 *
 * @throws {InvalidRequestError} Neither `total` nor `by` is given, or `match` is `keyed` with no
 *   `total` (`invalid_argument`).
 */
export const shareOf = (data: RecipeInput, options: ShareOfOptions): Recipe =>
  startingAt(data).shareOf(options);

/** Adds the matching rows of `other`, for the years both hold. */
export const sumOf = (data: RecipeInput, other: RecipeInput, options: PairOptions = {}): Recipe =>
  startingAt(data).sumOf(other, options);

/** Subtracts the matching rows of `other`, for the years both hold. */
export const compare = (data: RecipeInput, other: RecipeInput, options: PairOptions = {}): Recipe =>
  startingAt(data).compare(other, options);

/** Puts the matching rows of `other` beside those of `data`, told apart by `stat_var`. */
export const join = (data: RecipeInput, other: RecipeInput, options: JoinOptions): Recipe =>
  startingAt(data).join(other, options);
