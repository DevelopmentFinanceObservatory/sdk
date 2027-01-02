/* eslint-disable no-control-regex -- these patterns name the control characters they match */

/** Checks on text the client sends or shows. A fault names the kind of character and its
 *  position counting from 1, so an error can say where a key or header breaks without quoting
 *  it. */

const OUTSIDE_VISIBLE_ASCII = /[^\x21-\x7e]/;

const OUTSIDE_HEADER = /[^\x20-\x7e\t]/;

const CONTROL = /[\x00-\x1f\x7f-\x9f]/;

/** The characters that steer a terminal or hide in text: the C0 controls but tab and line feed,
 *  DEL, the C1 controls, the Unicode format characters (category Cf), and the other
 *  default-ignorable code points, which most terminals draw as nothing. */
const UNPRINTABLE_CLASS =
  "[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f\\p{Cf}\\p{Default_Ignorable_Code_Point}]";
const UNPRINTABLE = new RegExp(UNPRINTABLE_CLASS, "gu");

const DOT_SEGMENT = /^(?:\.|%2e){1,2}$/i;

export const printable = (text: string): string => text.replace(UNPRINTABLE, "");

const LINE_BREAK = /[\n\u2028\u2029]/g;

/** `text` as one display line, so text from the server can neither steer a terminal nor start a
 *  line that reads as the client's. */
export const inline = (text: string): string => printable(text).replace(LINE_BREAK, " ");

export const plural = (count: number, noun: string): string =>
  `${count} ${noun}${count === 1 ? "" : "s"}`;

/** A pattern that matches `secret` with any run of the characters `printable` strips between its
 *  characters, so redacted text has no `secret` after `printable` runs on it either. `printable`
 *  keeps tab and line feed, so a key split by them shows as two pieces and is not matched. */
export const secretPattern = (secret: string): RegExp =>
  new RegExp(
    Array.from(secret, (character) => character.replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&")).join(
      `${UNPRINTABLE_CLASS}*`,
    ),
    "gu",
  );

function fault(text: string, pattern: RegExp): string | null {
  const match = pattern.exec(text);
  if (match === null) return null;
  const character = match[0];
  const kind =
    character === "\r" || character === "\n"
      ? "a line break"
      : character === " " || character === "\t"
        ? "whitespace"
        : character > "\x7f"
          ? "a non-ASCII character"
          : "a control character";
  return `${kind} at character ${match.index + 1}`;
}

export const keyFault = (key: string): string | null => fault(key, OUTSIDE_VISIBLE_ASCII);

export const headerFault = (value: string): string | null => fault(value, OUTSIDE_HEADER);

export const controlFault = (text: string): string | null => fault(text, CONTROL);

const SEGMENT_SEPARATOR = /[/\\]|%2f|%5c/i;

export const hasDotSegment = (path: string): boolean =>
  path.split(SEGMENT_SEPARATOR).some((segment) => DOT_SEGMENT.test(segment));

/** `message` with one bracket naming `labels`, as in `No entry. [code_not_found trace=4f2a]`: on
 *  its last line, or on a separate line after a message of several lines. */
export function bracketed(message: string, labels: readonly string[]): string {
  if (labels.length === 0) return message;
  return `${message}${message.includes("\n") ? "\n" : " "}[${printable(labels.join(" "))}]`;
}

export function quoted(value: unknown): string {
  if (value === undefined) return "undefined";
  if (typeof value === "function" || typeof value === "symbol") return `a ${typeof value}`;
  if (typeof value === "bigint") return `${value.toString()}n`;
  try {
    return JSON.stringify(value);
  } catch {
    return "a value JSON cannot hold";
  }
}

export const WHITESPACE =
  "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff";

/** `text` without the trailing characters that appear in `chars`. A pattern such as `/x+$/`
 *  rescans every run of `x` that is not at the end, which takes quadratic time. */
export function trimEnd(text: string, chars: string): string {
  let end = text.length;
  while (end > 0 && chars.includes(text.charAt(end - 1))) end -= 1;
  return text.slice(0, end);
}

export const trimTrailingSlashes = (text: string): string => trimEnd(text, "/");
