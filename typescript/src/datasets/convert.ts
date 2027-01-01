/**
 * The conversion options of a fetch or an edit, as the unit an edited definition holds. DFO
 * converts a dataset into another one, with its own `spec_id`, currency and price basis.
 */
import { capped } from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { invalid } from "./fetch.ts";

/** The unit a fetch asks for, named after the row columns it sets: `currency`, `price_basis`
 *  and `base_year`. */
export type Conversion = {
  /** The ISO 4217 code of the currency to convert to, in capitals, such as `"EUR"`. */
  currency?: string;
  /** `"current"` (each year's own prices, the default) or `"constant"` (one base year's).
   *  Needs `currency`. */
  priceBasis?: "current" | "constant";
  /** The year whose prices constant-price values are in, such as 2022. Needed with
   *  `priceBasis: "constant"` and refused with `"current"`. */
  baseYear?: number;
};

/** A call's conversion options as read. A JavaScript caller's need not hold the declared
 *  types. */
export type ConversionArgs = { readonly [K in keyof Conversion]?: unknown };

/** The names `Conversion` holds, in the order a refusal lists them. */
export const CONVERSION_KEYS = ["currency", "priceBasis", "baseYear"] as const;

/** The unit request as Search's identity holds it under `facets.unit.request`. */
export type UnitRequest = {
  readonly currency: string;
  readonly prices: "current" | "constant";
  readonly base_year?: number;
};

const CURRENCY_CODE = /^[A-Z]{3}$/;

/** The conversion names a call gives, null read as unset as for a narrowing. */
export const givenConversion = (conversion: ConversionArgs): string[] =>
  CONVERSION_KEYS.filter((key) => conversion[key] !== undefined && conversion[key] !== null);

/**
 * The unit request a call's options ask for, or undefined when they name no currency.
 *
 * @throws {InvalidRequestError} `priceBasis` or `baseYear` is given without `currency`;
 *   `currency` is not three capital letters; `priceBasis` is neither `"current"` nor
 *   `"constant"`; `baseYear` is not an integer, or is missing for constant prices or given for
 *   current ones; or `facets` binds `unit` beside `currency` (`invalid_argument`).
 */
export function checkedConversion(
  conversion: ConversionArgs,
  facets: unknown,
): UnitRequest | undefined {
  const { currency, priceBasis, baseYear } = conversion;
  const given = (value: unknown): boolean => value !== undefined && value !== null;
  if (!given(currency)) {
    if (given(priceBasis) || given(baseYear)) {
      throw invalid(
        "priceBasis and baseYear go with currency, such as " +
          '{ currency: "EUR", priceBasis: "constant", baseYear: 2022 }.',
      );
    }
    return undefined;
  }
  if (typeof currency !== "string" || !CURRENCY_CODE.test(currency)) {
    throw invalid(
      `currency is an ISO 4217 code in capitals, such as "EUR", not ${shown(currency)}.`,
    );
  }
  const prices = given(priceBasis) ? priceBasis : "current";
  if (prices !== "current" && prices !== "constant") {
    throw invalid(`priceBasis is "current" or "constant", not ${shown(priceBasis)}.`);
  }
  if (given(baseYear) && (typeof baseYear !== "number" || !Number.isSafeInteger(baseYear))) {
    throw invalid(`baseYear is a year such as 2022, not ${shown(baseYear)}.`);
  }
  if (prices === "current" && given(baseYear)) {
    throw invalid(
      'baseYear goes with priceBasis: "constant"; current prices are each year\'s own and take ' +
        "no base year.",
    );
  }
  if (prices === "constant" && !given(baseYear)) {
    throw invalid(
      'priceBasis: "constant" needs baseYear, the year whose prices the values are in, such as ' +
        "baseYear: 2022.",
    );
  }
  if (isRecord(facets) && Object.hasOwn(facets, "unit")) {
    throw invalid(
      "facets.unit and currency both set the unit; drop facets.unit to convert, or currency " +
        "to bind a unit the series holds.",
    );
  }
  return prices === "constant"
    ? { currency, prices, base_year: baseYear as number }
    : { currency, prices };
}

function shown(value: unknown): string {
  return typeof value === "string" ? JSON.stringify(capped(value)) : capped(String(value));
}
