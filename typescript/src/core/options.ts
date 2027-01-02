/**
 * The check every public options object passes before a call reads it.
 *
 * Each options type declares its keys once, as an `OptionKeys` literal, and the build fails when
 * the literal and the type differ. A key outside the set raises an error that names the nearest
 * key, compared in lower case with `_` and `-` dropped, so the Python spelling `party_totals` finds
 * `partyTotals`.
 */
import { capped, clientError } from "./errors.ts";
import { isRecord } from "./json.ts";
import { nearest } from "./nearest.ts";

export type OptionKeys<T> = { readonly [K in keyof T]-?: true };

export type DeclaredOptions<T> = {
  readonly call: string;
  readonly keys: readonly (keyof T & string)[];
  readonly taken: ReadonlySet<string>;
};

export function declareOptions<T>(call: string, keys: OptionKeys<T>): DeclaredOptions<T> {
  const names = Object.keys(keys) as (keyof T & string)[];
  return Object.freeze({ call, keys: Object.freeze(names), taken: new Set<string>(names) });
}

const keyFold = (key: string): string => key.toLowerCase().replace(/[_-]/g, "");

export function checkOptions<T extends object>(
  { call, keys, taken }: DeclaredOptions<T>,
  options: T | null | undefined,
): T {
  // An options type has only optional members, so `{}` is one.
  if (options === null || options === undefined) return {} as T;
  if (!isRecord(options)) {
    throw clientError("invalid_argument", {
      detail: `${call} takes an options object, not ${shown(options)}.`,
    });
  }
  const unknown = Object.keys(options).find((key) => !taken.has(key));
  if (unknown === undefined) return options;
  const named = `${call} has no option ${JSON.stringify(capped(unknown))}`;
  const near = nearest(unknown, keys, keyFold);
  throw clientError("invalid_argument", {
    detail:
      near === undefined
        ? `${named}; its options are ${keys.join(", ")}.`
        : `${named}; did you mean ${JSON.stringify(near)}?`,
  });
}

function shown(value: unknown): string {
  if (typeof value === "function") return "a function";
  if (Array.isArray(value)) return "an array";
  return capped(String(typeof value === "string" ? JSON.stringify(value) : value));
}
