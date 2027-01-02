export const isRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);

export const list = (value: unknown): readonly unknown[] => (Array.isArray(value) ? value : []);

export const objects = (value: unknown): Record<string, unknown>[] => list(value).filter(isRecord);

export const strings = (value: unknown): string[] =>
  list(value).filter((item): item is string => typeof item === "string");

export const text = (value: unknown): string | null => (typeof value === "string" ? value : null);

/** A JSON value readonly to its leaves, as `frozenJson` returns it. */
export type Frozen<T> = T extends (infer Item)[]
  ? readonly Frozen<Item>[]
  : T extends object
    ? { readonly [Key in keyof T]: Frozen<T[Key]> }
    : T;

export function frozenJson<T>(value: T): T {
  const freeze = (item: unknown): void => {
    if (item === null || typeof item !== "object") return;
    for (const child of Object.values(item)) freeze(child);
    Object.freeze(item);
  };
  const copy = structuredClone(value);
  freeze(copy);
  return copy;
}

export const present = <T extends Record<string, unknown>>(
  fields: T,
): { [K in keyof T]?: Exclude<T[K], undefined> } =>
  Object.fromEntries(Object.entries(fields).filter(([, value]) => value !== undefined)) as {
    [K in keyof T]?: Exclude<T[K], undefined>;
  };

/** A JSON value as its RFC 8785 (JCS) text, so equal values write equal text. Undefined, which
 *  stands only for a missing member, writes `null`. */
export function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (isRecord(value)) {
    const keys = Object.keys(value).sort();
    return `{${keys.map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
  }
  return value === undefined ? "null" : JSON.stringify(value);
}

/** Orders two strings by their Unicode code points, as Python orders `str`. `<` on JavaScript
 *  strings orders UTF-16 code units and puts U+FFFF after U+10000. A lone surrogate counts as a
 *  code point. */
export function compareCodePoints(a: string, b: string): number {
  let index = 0;
  while (index < a.length && index < b.length) {
    const left = a.codePointAt(index) ?? 0;
    const right = b.codePointAt(index) ?? 0;
    if (left !== right) return left < right ? -1 : 1;
    index += left > 0xffff ? 2 : 1;
  }
  return Math.sign(a.length - b.length);
}

/** The deepest nesting `parseJson` reads. `JSON.parse` reads any depth, but the client walks a
 *  parsed body recursively, and that recursion overflows the call stack at a depth that depends
 *  on the platform. */
export const JSON_MAX_DEPTH = 256;

const QUOTE = 0x22;
const BACKSLASH = 0x5c;
const OPEN_ARRAY = 0x5b;
const OPEN_OBJECT = 0x7b;
const CLOSE_ARRAY = 0x5d;
const CLOSE_OBJECT = 0x7d;

function tooDeep(text: string): boolean {
  if (text.length <= JSON_MAX_DEPTH) return false;
  let depth = 0;
  let inString = false;
  for (let index = 0; index < text.length; index++) {
    const char = text.charCodeAt(index);
    if (inString) {
      if (char === BACKSLASH) index++;
      else if (char === QUOTE) inString = false;
    } else if (char === QUOTE) {
      inString = true;
    } else if (char === OPEN_ARRAY || char === OPEN_OBJECT) {
      if (++depth > JSON_MAX_DEPTH) return true;
    } else if (char === CLOSE_ARRAY || char === CLOSE_OBJECT) {
      depth--;
    }
  }
  return false;
}

/** @throws {SyntaxError} The text is not JSON, or is nested deeper than `JSON_MAX_DEPTH`. */
export function parseJson(text: string): unknown {
  if (tooDeep(text)) throw new SyntaxError(`nested deeper than ${JSON_MAX_DEPTH} levels`);
  return JSON.parse(text) as unknown;
}
