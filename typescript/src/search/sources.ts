/**
 * Which source row a `follow` call names, and what it posts to Search.
 *
 * A part lists the sources its answer can read from in `sources`. Each offered row other than the
 * current one carries `request`, a complete Search input that answers the response with that part
 * read from the row's source and every other part as it stands. `follow` posts that input
 * unchanged. The current row and a greyed row carry none, and following one is refused before any
 * request, as is a part or row named by a value that is not an index or a string, out of range,
 * or matching no row or several.
 */
import type { Answer } from "./answer.ts";
import { partIndex, unmatched } from "./choices.ts";
import type { ChoiceKey } from "./choices.ts";
import { clientError } from "../core/errors.ts";
import type { InvalidRequestError } from "../core/errors.ts";
import { isRecord, list } from "../core/json.ts";
import type { Frozen } from "../core/json.ts";
import { partText } from "../core/parts.ts";
import { nearest } from "../core/nearest.ts";
import type { PartSource } from "../core/parse.ts";
import type { DatasetResubmitInput } from "../wire.ts";

/** A source row named by its index in the part's `sources` or its `key`. */
export type SourceKey = number | string;

const refuse = (detail: string): InvalidRequestError => clientError("choice_invalid", { detail });

const isKey = (key: unknown): key is number | string =>
  typeof key === "string" || (typeof key === "number" && Number.isInteger(key));

/** The part a click on a row reads again, and the Search input it posts: the named row's
 *  `request`, whole. The rows are those `facts` shows and the keys they match are read from the
 *  same frozen body, so the row a key matches, the row the answer shows and the request it posts
 *  are one item's. */
export function sourceRequest(
  answer: Answer,
  source: SourceKey,
  part: ChoiceKey | undefined,
): { index: number; input: Frozen<DatasetResubmitInput> } {
  for (const key of part === undefined ? [source] : [source, part]) {
    if (!isKey(key)) throw refuse(`${String(key)} is not an index or a key.`);
  }
  const index = part === undefined ? sourcedPart(answer) : sourcedPartNamed(answer, part);
  // The rows `facts` shows, and the items of the answer's frozen body they were read from.
  const rows = answer.facts[index]!.sources;
  const raw = list(answer.parts[index]!["sources"]);
  if (rows.length === 0) throw refuse(`Part ${index} lists no sources.`);
  const row = sourceRow(index, rows, raw, source);
  // The current row and a row of any status but offered are refused whatever they carry, so a
  // malformed row that holds a request beside such a state posts nothing.
  const named = JSON.stringify(row.label || row.key);
  if (row.current) throw refuse(`${named} is already the source of part ${index}.`);
  if (row.status === "greyed") {
    throw refuse(`${named} cannot answer part ${index} (${row.reason ?? "greyed"}).`);
  }
  if (row.status !== "offered") {
    throw refuse(
      `${named} is not offered for part ${index} (status ${JSON.stringify(row.status)}).`,
    );
  }
  if (row.request === null) {
    throw refuse(`${named} carries no request to follow in part ${index}.`);
  }
  return { index, input: row.request };
}

/** The index of the part a key names: its index, or its variable text. A text that names no
 *  part is refused with the nearest name and the parts that list sources. */
function sourcedPartNamed(answer: Answer, key: ChoiceKey): number {
  if (typeof key === "number") return partIndex(answer.parts, [], key);
  const named = answer.parts.flatMap((part, index) => (partText(part) === key ? [index] : []));
  if (named.length === 1) return named[0]!;
  if (named.length > 1) {
    throw refuse(`${named.length} parts are named ${JSON.stringify(key)}; use an index.`);
  }
  const listed = answer.parts.flatMap((part, index) => {
    const name = partText(part);
    return answer.facts[index]!.sources.length > 0 && name !== null && name !== ""
      ? [{ index, name }]
      : [];
  });
  throw unmatched(
    `No part is named ${JSON.stringify(key)}`,
    nearest(
      key,
      listed.map(({ name }) => name),
      (name) => name.trim().toLowerCase(),
    ),
    "name a part by its index or its words",
    listed.map(({ index, name }) => `${index} = ${name}`).join(", "),
  );
}

/** Whether `follow` can read a part from `row`: offered, not current and carrying a request. */
export const followable = (row: PartSource): boolean =>
  row.status === "offered" && !row.current && row.request !== null;

/** The indices of the parts with a row to follow, which `follow` without `part` picks among. */
export const followableParts = (answer: Answer): number[] =>
  answer.facts.flatMap((facts, index) => (facts.sources.some(followable) ? [index] : []));

/** The index of the only part with a row to follow: offered, not current and carrying a
 *  request. */
function sourcedPart(answer: Answer): number {
  const listed = followableParts(answer);
  if (listed.length === 1) return listed[0]!;
  if (listed.length === 0) throw refuse("No part of this answer has another source to follow.");
  throw refuse(
    `${listed.length} parts of this answer have another source to follow; name the part: ` +
      "answer.follow(source, { part }).\n  " +
      listed.map((index) => `${index} = ${partText(answer.parts[index]!) || index}`).join(", "),
  );
}

/** The row a key names among a part's rows: by index, else by the `key` the server sent, else by
 *  its exact `label`, so a row whose key or label is not a string matches no caller's key. */
function sourceRow(
  index: number,
  rows: readonly PartSource[],
  raw: readonly unknown[],
  key: SourceKey,
): PartSource {
  if (typeof key === "number") {
    const row = rows[key];
    if (row !== undefined) return row;
    throw refuse(
      `Source ${key} is out of range; part ${index} lists ${rows.length}: ${sourceList(rows)}.`,
    );
  }
  for (const member of ["key", "label"]) {
    const found = rows.filter((_, at) => isRecord(raw[at]) && raw[at][member] === key);
    if (found.length === 1) return found[0]!;
    if (found.length > 1) {
      throw refuse(
        `${found.length} sources of part ${index} have the ${member} ${JSON.stringify(key)}; ` +
          `name one by its key:\n  ${sourceList(found, rows)}`,
      );
    }
  }
  const names = rows.flatMap((row) => [row.key, row.label]).filter((each) => each !== "");
  throw unmatched(
    `Part ${index} lists no source ${JSON.stringify(key)}`,
    nearest(key, names, (each) => each.trim().toLowerCase()),
    "name it by its key or label",
    sourceList(rows),
  );
}

/** Source rows as a refusal lists them, each by its index among `every` (the rows themselves by
 *  default), its key and its label, as `0 = provenance/OECDDAC2A "OECD DAC2a" (current)`. */
const sourceList = (rows: readonly PartSource[], every: readonly PartSource[] = rows): string =>
  rows
    .map(
      (row) =>
        `${every.indexOf(row)} = ${row.key}` +
        (row.label ? ` ${JSON.stringify(row.label)}` : "") +
        (row.current ? " (current)" : ""),
    )
    .join(", ");
