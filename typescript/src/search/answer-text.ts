/**
 * How an answer reads: its text, the hints under its sentence, and its incomplete-answer
 * message, which lists every gap and the call that settles it.
 */
import type { Answer, Gap } from "./answer.ts";
import { isAnswered, optionLine, otherSources, waitingGaps } from "./choices.ts";
import { partFacts } from "../core/parse.ts";
import { definiteParts, partText } from "../core/parts.ts";
import type { Part } from "../core/parts.ts";
import type { Departure, Notice } from "../core/facts.ts";
import { text } from "../core/json.ts";
import { inline, plural } from "../core/text.ts";

const DECLINED_REASONS: Readonly<Record<string, string>> = {
  out_of_scope:
    "Search declined the question: it asks for no published statistic about a place, a " +
    "population or a financial flow.",
  requires_analysis:
    "Search declined the question: it asks for an argument and names no data to show.",
};
const CATALOGUE =
  "Search answered with the catalogue: the question asks what DFO holds and names no indicator.\n" +
  "  Next: client.lookup.statVars() lists the indicators DFO holds.";
const DECLINED_NEXT =
  "\n  Next: ask for a figure DFO publishes; client.lookup.statVars() lists the " +
  "indicators DFO holds.";

/** The line that shows a warning, null for an `info` one. A severity this client does not know
 *  reads as `warn`. */
const noteOf = ({ severity, message }: Notice): string | null =>
  severity !== "info" && message ? `Note: ${message}` : null;

/** The line that shows a departure: its text, else what the question asked for and what the reading
 *  shows where the server names them, with the code. */
function departureLine({ code, text: words, asked, shown }: Departure): string {
  if (words) return words;
  const named = [
    ...(asked ? [`asked for ${quote(asked)}`] : []),
    ...(shown ? [`shows ${quote(shown)}`] : []),
  ];
  return named.length === 0 ? `Differs: ${code}` : `Differs: ${named.join(", ")} (${code})`;
}

export type Hint = { readonly code: string; readonly line: string };

/**
 * How the answered parts differ from the question: each computation Search did not run, each
 * warning above `info` of the answer and its answered parts and each departure. Search's sentence
 * closes with the departures it words, so without `departures` only those it gives no words are
 * listed. `info` warnings stay hidden. Each line passes through `inline`.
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
    for (const departure of facts.departures) {
      if (departures || !departure.text) add(departureLine(departure), departure.code);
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
export function answerText(answer: Answer, codes: readonly (string | null)[] | null): string {
  if (answer.kind !== "resolution") return declinedText(answer.reason);
  if (answer.complete) {
    const hints = readingHints(answer, { departures: false });
    return [
      answer.sentence ?? "",
      ...hints.map((hint) => `  ${hint.line}`),
      ...followLines(answer),
      "  Fetch: answer.fetch()",
    ]
      .map(inline)
      .join("\n");
  }
  return gapText(answer, "Answered", codes);
}

/** The refusal code of a question about the catalogue. */
const CATALOGUE_QUESTION = "catalogue_question";

/** Why Search gave a declined answer, which holds no readings, and the call to make next, each
 *  on a line of its own. */
export function declinedText(reason: string | null): string {
  if (reason === CATALOGUE_QUESTION) return CATALOGUE;
  const why =
    DECLINED_REASONS[reason ?? ""] ??
    inline(`Search declined the question (${reason ?? "no reason given"}).`);
  return why + DECLINED_NEXT;
}

/** The `IncompleteAnswerError` message: every gap and the call that settles it. `codes` are as
 *  `answerText` takes them. */
export function incompleteMessage(
  answer: Answer,
  codes: readonly (string | null)[] | null,
): string {
  return gapText(answer, "Search answered", codes);
}

const quote = (value: string | null | undefined): string => JSON.stringify(value ?? "");

/** What the parts ask for: series codes when each part is checked against one, else parts of the
 *  question. */
function asked(parts: readonly Part[], codes: readonly (string | null)[] | null): string {
  return codes?.every((code) => code !== null) === true
    ? plural(parts.length, "series code")
    : `${plural(parts.length, "part")} of your question`;
}

/** An incomplete answer's text: how many parts it answered, each part with its gap and
 *  options, and the calls that settle the gaps. Each line passes through `inline`. */
function gapText(answer: Answer, lead: string, codes: readonly (string | null)[] | null): string {
  const gaps = new Map(answer.gaps.map((gap) => [gap.partIndex, gap]));
  const count = answer.parts.filter((_, index) => isAnswered(answer, index)).length;
  const lines = [`${lead} ${count} of ${asked(answer.parts, codes)}.`];
  for (const [index, part] of answer.parts.entries()) {
    const name = quote(partText(part));
    const gap = gaps.get(index);
    if (gap === undefined) {
      lines.push(`  answered ${name}: ${text(part.rendered_sentence) ?? ""}`.trimEnd());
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
  if (count > 0) {
    lines.push(
      `  Or take the answered ${count === 1 ? "part" : "parts"}: answer.fetch({ partial: true })`,
    );
  }
  return lines.map(inline).join("\n");
}

/** One line per part with another source to read: their names and the call that follows the first,
 *  naming the part when several have one. */
function followLines(answer: Answer): string[] {
  const offered = answer.parts.flatMap((part, index) => {
    const sources = otherSources(answer, index);
    return sources.length === 0 ? [] : [{ part, index, sources }];
  });
  return offered.map(({ part, index, sources }) => {
    const first = quote(sources[0]!.node ?? sources[0]!.label);
    const names = sources.map(({ label, node }) => label || node).join(", ");
    return offered.length === 1
      ? `  Other sources: ${names} · await answer.follow(${first})`
      : `  Other sources for ${quote(partText(part))}: ${names} · ` +
          `await answer.follow(${first}, { part: ${namedPart(answer, index)} })`;
  });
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
  return `answer.choose(${option}, { part: ${namedPart(answer, gap.partIndex)} })`;
}

/** The part's words when they name it alone, else its index. */
function namedPart(answer: Answer, index: number): string {
  const words = partText(answer.parts[index]!);
  const named = answer.parts.filter((part) => partText(part) === words);
  return words !== null && words !== "" && named.length === 1 ? quote(words) : String(index);
}
