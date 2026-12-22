/**
 * How an answer reads: its text, the hints under its sentence, and its incomplete-answer
 * message, which lists every gap and the call that settles it.
 */
import type { Answer, Gap } from "./answer.ts";
import { isAnswered, mentionsOf, optionLine, waitingGaps } from "./choices.ts";
import { followable, followableParts } from "./sources.ts";
import { askedCode } from "./structured.ts";
import { partFacts } from "../core/parse.ts";
import { definiteParts, partSentence, partText } from "../core/parts.ts";
import type { Part } from "../core/parts.ts";
import { inline } from "../core/text.ts";
import type { Notice } from "../wire.ts";

const SHOWN_SEVERITIES = new Set(["warn", "degraded"]);

const DECLINED_REASONS: Readonly<Record<string, string>> = {
  out_of_scope:
    "Search declined the question: it asks for no published statistic about a place, a " +
    "population or a financial flow.",
  requires_analysis:
    "Search declined the question: it asks for an argument and names no data to show.",
};
const CATALOGUE =
  "Search answered with the catalogue: the question asks what DFO holds and names no indicator.\n" +
  "  Next: client.lookup.catalogue() lists what DFO holds, with example questions.";
const DECLINED_NEXT =
  "\n  Next: ask for a figure DFO publishes; client.lookup.catalogue() lists example questions.";

/** The line that shows a `warn` or `degraded` warning, null for any other. */
const noteOf = ({ severity, message }: Notice): string | null =>
  SHOWN_SEVERITIES.has(severity) && message ? `Note: ${message}` : null;

export type Hint = { readonly code: string; readonly line: string };

/**
 * How the answered parts differ from the question: each computation Search did not run, each
 * `warn` and `degraded` warning of the answer and its answered parts and, with `departures`, each
 * departure. Search's sentence already closes with the departures, so the display leaves them
 * out. `info` warnings stay hidden. Each line passes through `inline`.
 */
export function readingHints(answer: Answer, { departures }: { departures: boolean }): Hint[] {
  const found = new Map<string, string>();
  const add = (line: string, code: string): void => {
    const shown = inline(line);
    if (!found.has(shown)) found.set(shown, code);
  };
  const addNotices = (warnings: readonly Notice[]): void => {
    for (const warning of warnings) {
      const note = noteOf(warning);
      if (note !== null) add(note, warning.code);
    }
  };
  for (const part of definiteParts(answer.parts.filter((_, index) => isAnswered(answer, index)))) {
    const facts = partFacts(part);
    for (const { verb, phrase } of facts.operations) {
      add(`Not done: ${verb} (${JSON.stringify(phrase)})`, verb);
    }
    if (departures) {
      for (const departure of facts.departures) add(departure.text, departure.code);
    }
    addNotices(facts.warnings);
  }
  addNotices(answer.warnings);
  return [...found].map(([line, code]) => ({ code, line }));
}

/** The answer as a reader sees it: the sentence, its hints and the call that fetches it, what
 *  is missing, or why Search gave no readings and the call that lists what it holds. Each line
 *  passes through `inline`, so the server's text keeps to its line. `codes` are the series codes
 *  its parts are checked against, null for a question in words. */
export function answerText(
  answer: Answer,
  codes: readonly (string | null)[] | null,
  v2 = false,
): string {
  if (answer.kind !== "resolution") return declinedText(answer.kind, answer.reason);
  if (answer.complete) {
    const hints = readingHints(answer, { departures: false });
    const calls = perDataset(answer, v2);
    return [
      answer.sentence ?? "",
      ...hints.map((hint) => `  ${hint.line}`),
      ...followLines(answer),
      calls === null ? "  Fetch: answer.fetch()" : `  Fetch each dataset: ${calls}`,
    ]
      .map(inline)
      .join("\n");
  }
  return gapText(answer, "Answered", codes, v2);
}

/** The code that fetches each dataset of an answer, one `client.fetch` after another, since a
 *  caller holds few waits open at once. */
export const PER_DATASET_FETCH =
  "const frames = []; for (const dataset of answer.datasets) frames.push(await client.fetch(dataset))";

/** The code that fetches each dataset of a `/v2` answer that names several, which its `fetch`
 *  refuses; null for any other answer. */
function perDataset(answer: Answer, v2: boolean): string | null {
  return v2 && answer.datasets.length > 1 ? PER_DATASET_FETCH : null;
}

/** The refusal code of a `/v2` answer to a question about the catalogue. */
const CATALOGUE_QUESTION = "catalogue_question";

/** Why Search gave a declined or catalogue answer, which holds no readings, and the call that
 *  lists what DFO holds, each on a line of its own. */
export function declinedText(kind: string, reason: string | null): string {
  if (kind === "catalogue" || reason === CATALOGUE_QUESTION) return CATALOGUE;
  if (kind === "declined") {
    const why =
      DECLINED_REASONS[reason ?? ""] ??
      inline(`Search declined the question (${reason ?? "no reason given"}).`);
    return why + DECLINED_NEXT;
  }
  return inline(`Search answered with kind ${JSON.stringify(kind)}, which holds no readings.`);
}

/** The `IncompleteAnswerError` message: every gap and the call that settles it. `codes` are as
 *  `answerText` takes them. */
export function incompleteMessage(
  answer: Answer,
  codes: readonly (string | null)[] | null,
  v2 = false,
): string {
  return gapText(answer, "Search answered", codes, v2);
}

const quote = (value: string | null | undefined): string => JSON.stringify(value ?? "");

const plural = (count: number, noun: string): string => `${count} ${noun}${count === 1 ? "" : "s"}`;

/** What the parts ask for: series codes when each part is checked against one, by the codes the
 *  answer carries or else by its restatement, else parts of the question. */
function asked(parts: readonly Part[], codes: readonly (string | null)[] | null): string {
  const checks = codes ?? parts.map(askedCode);
  if (parts.length > 0 && checks.every((code) => code !== null)) {
    return plural(parts.length, "series code");
  }
  return `${plural(parts.length, "part")} of your question`;
}

/** An incomplete answer's text: how many parts it answered, each part with its gap and
 *  options, and the calls that settle the gaps. Each line passes through `inline`. */
function gapText(
  answer: Answer,
  lead: string,
  codes: readonly (string | null)[] | null,
  v2: boolean,
): string {
  const gaps = new Map(answer.gaps.map((gap) => [gap.partIndex, gap]));
  const count = answer.parts.filter((_, index) => isAnswered(answer, index)).length;
  const lines = [`${lead} ${count} of ${asked(answer.parts, codes)}.`];
  for (const [index, part] of answer.parts.entries()) {
    const name = quote(partText(part));
    const gap = gaps.get(index);
    if (gap === undefined) {
      lines.push(`  answered ${name}: ${partSentence(part) ?? ""}`.trimEnd());
      continue;
    }
    lines.push(`  missing  ${name}: ${gap.message}`);
    for (const [number, option] of gap.options.entries()) {
      lines.push(`    [${number}] ${optionLine(option)}`);
      if (option.kind !== "candidate") continue;
      for (const note of option.warnings.map(noteOf)) {
        if (note !== null) lines.push(`        ${note}`);
      }
    }
  }
  const several = waitingGaps(answer).length > 1;
  for (const gap of answer.gaps) {
    const call = chooseCall(answer, gap, several);
    if (call !== null) lines.push(`  Choose: (await ${call}).fetch()`);
  }
  lines.push(...followLines(answer));
  const calls = perDataset(answer, v2);
  if (calls !== null) {
    lines.push(`  Or take each answered dataset: ${calls}`);
  } else if (count > 0) {
    lines.push(
      `  Or take the answered ${count === 1 ? "part" : "parts"}: answer.fetch({ partial: true })`,
    );
  }
  return lines.map(inline).join("\n");
}

/** The call that settles a gap with its first choice, or null when none can. A place option is
 *  named by its label when no other option of the gap shares it, a reading by its index, and
 *  the part only when several parts await a choice. */
function chooseCall(answer: Answer, gap: Gap, several: boolean): string | null {
  const first = gap.options[0];
  if (first === undefined) return null;
  const shared = gap.options.filter((option) => option.label === first.label).length > 1;
  const option = first.kind === "query" && !shared ? quote(first.label) : "0";
  if (!several) return `answer.choose(${option})`;
  const part =
    first.kind === "query" ? optionKey(answer, gap, first.mentions) : partKey(answer, gap);
  return `answer.choose(${option}, { part: ${part} })`;
}

/** One line per part with a row to follow: the other sources it offers and the call that
 *  follows the first, naming the part when several qualify. */
function followLines(answer: Answer): string[] {
  const listed = followableParts(answer);
  return listed.map((index) => {
    const rows = answer.facts[index]!.sources.filter(followable);
    const names = rows.map((row) => row.label || row.key).join(", ");
    const key = quote(rows[0]!.key);
    if (listed.length === 1) return `  Other sources: ${names} · await answer.follow(${key})`;
    const part = namedPart(answer, index);
    return (
      `  Other sources for ${quote(partText(answer.parts[index]!))}: ${names}` +
      ` · await answer.follow(${key}, { part: ${part} })`
    );
  });
}

/** The gap's part's words when they name it alone, else its index. */
const partKey = (answer: Answer, gap: Gap): string => namedPart(answer, gap.partIndex);

/** The part's words when they name it alone, else its index. */
function namedPart(answer: Answer, index: number): string {
  const words = partText(answer.parts[index]!);
  const named = answer.parts.filter((part) => partText(part) === words);
  return words !== null && words !== "" && named.length === 1 ? quote(words) : String(index);
}

/** The word the first option settles when it names the part alone, else the part's key. */
function optionKey(answer: Answer, gap: Gap, mentions: readonly string[]): string {
  const mention = mentions[0];
  if (mention !== undefined) {
    const elsewhere =
      answer.parts.some((part) => partText(part) === mention) ||
      answer.gaps.some(
        (other) =>
          other.partIndex !== gap.partIndex &&
          other.options.some((option) => mentionsOf(option).includes(mention)),
      );
    if (!elsewhere) return quote(mention);
  }
  return partKey(answer, gap);
}
