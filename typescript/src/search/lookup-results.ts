/**
 * What `client.lookup.errorCode` returns: a frozen `Code` whose `raw` holds the decoded response
 * body untouched. It prints as one line of at most `LINE_MAX` characters through `toString` and
 * Node's `util.inspect`, with the server's text passed through `inline`.
 */

import { inline } from "../core/text.ts";

/** A code's registry entry, as `GET /codes/{code}` answers it. */
export type CodeRegistryEntry = {
  code: string;
  classification: ("refusal" | "warning") | (string & {}) | null;
  definition: string | null;
  lifecycle: ("active" | "retired") | (string & {}) | null;
  /** Where each surface of DFO answers the code. */
  mappings: Record<string, unknown>[];
  title: string | null;
  detail: string | null;
};

const INSPECT = Symbol.for("nodejs.util.inspect.custom");

/** The most characters a result's line holds. */
const LINE_MAX = 180;

/** `text` on one line, cut to `LINE_MAX` characters, counted as code points, the last one `…`. */
export function clippedLine(text: string): string {
  const characters = Array.from(inline(text));
  if (characters.length <= LINE_MAX) return characters.join("");
  return `${characters
    .slice(0, LINE_MAX - 1)
    .join("")
    .trimEnd()}…`;
}

/** A code's registry entry: what a refusal or warning code means. */
export class Code {
  readonly code: CodeRegistryEntry["code"];
  /** Null for a code the registry does not define. */
  readonly definition: CodeRegistryEntry["definition"];
  /** The registry's response body, untouched. */
  readonly raw: CodeRegistryEntry;

  /** @internal Codes come from `client.lookup.errorCode`. */
  constructor(entry: CodeRegistryEntry) {
    this.code = entry.code;
    this.definition = entry.definition ?? null;
    this.raw = entry;
    Object.freeze(this);
  }

  /** `spec_not_found: No definition is registered at this id, ...`. */
  toString(): string {
    return clippedLine(this.definition === null ? this.code : `${this.code}: ${this.definition}`);
  }

  /** Node's `console.log` and `util.inspect` show the code as `String(code)` does. */
  [INSPECT](): string {
    return this.toString();
  }
}
