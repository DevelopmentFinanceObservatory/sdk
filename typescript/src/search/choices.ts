/**
 * Which part and option a `choose` call names: a part by its index or its variable text, and an
 * option by its index or its label. A key that names nothing, or several, is refused before any
 * request.
 */
import type { Answer, Candidate, Gap, Option } from "./answer.ts";
import { clientError } from "../core/errors.ts";
import type { InvalidRequestError } from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { nearest } from "../core/nearest.ts";
import type { Alternative } from "../core/parse.ts";
import { partText } from "../core/parts.ts";
import type { Part } from "../core/parts.ts";
import { inline, trimEnd } from "../core/text.ts";
/** A part or option named by its index or its words. */
export type ChoiceKey = number | string;
/** A source row named by its index in the part's `sources`, its `key` or its `label`. */
export type SourceKey = number | string;

const refuse = (detail: string): InvalidRequestError => clientError("choice_invalid", { detail });

/** The gaps of the parts that await a choice: a candidates part's, or one that offers options. */
export const waitingGaps = (answer: Pick<Answer, "gaps">): Gap[] =>
  answer.gaps.filter((gap) => gap.kind === "choice" || gap.options.length > 0);

/** The gap of the only part that awaits a choice. */
export function onlyChoice(answer: Answer): Gap {
  const waiting = waitingGaps(answer);
  if (waiting.length === 1) return waiting[0]!;
  if (waiting.length === 0) throw refuse("No part of this answer awaits a choice.");
  throw refuse(
    `${waiting.length} parts of this answer await a choice; name the part: ` +
      "answer.choose(option, { part }).",
  );
}

/** The gap of the part a key names: its index or its variable text. */
export function gapNamed(answer: Answer, key: ChoiceKey): Gap {
  const index = partIndex(answer.parts, answer.gaps, key);
  const gap = answer.gaps.find((candidate) => candidate.partIndex === index);
  if (gap === undefined) throw refuse(`Part ${JSON.stringify(key)} already has a reading.`);
  return gap;
}

/** The index of the part a key names among `parts`: its index or its variable text. A refusal lists
 *  the parts of `gaps` that await a choice. */
export function partIndex(parts: readonly Part[], gaps: readonly Gap[], key: ChoiceKey): number {
  if (typeof key === "number") {
    if (Number.isInteger(key) && key >= 0 && key < parts.length) return key;
    throw refuse(`Part ${key} is out of range; the answer has ${parts.length} parts.`);
  }
  const named = parts.flatMap((part, index) => (partText(part) === key ? [index] : []));
  if (named.length === 1) return named[0]!;
  if (named.length === 0) {
    const waiting = waitingGaps({ gaps }).flatMap((gap) => {
      const name = partText(gap.part);
      return name ? [{ index: gap.partIndex, name }] : [];
    });
    throw unmatched(
      `No part is named ${JSON.stringify(key)}`,
      typeof key === "string"
        ? nearest(
            key,
            waiting.map(({ name }) => name),
            labelFold,
          )
        : undefined,
      "name a part by its index or its words",
      waiting.map(({ index, name }) => `${index} = ${name}`).join(", "),
    );
  }
  throw refuse(`${named.length} parts are named ${JSON.stringify(key)}; use an index.`);
}

/** The refusal of a key that names nothing: `lead`, then the nearest match, or else `how` to
 *  name one, and the valid choices on a line of their own. */
function unmatched(
  lead: string,
  near: string | undefined,
  how: string,
  choices: string,
): InvalidRequestError {
  if (choices === "") return refuse(`${lead}; ${how}.`);
  const advice = near === undefined ? `${how}:` : `did you mean ${JSON.stringify(near)}?`;
  return refuse(`${lead}; ${advice}\n  ${choices}`);
}

/** A label as it compares with a caller's: trimmed and in lower case. */
const labelFold = (label: string): string => label.trim().toLowerCase();

/** Option text as an answer prints it: on one line, trimmed, without a closing full stop. The
 *  printout and the label match both read it, so a label copied from `String(answer)` names its
 *  option. */
const shownText = (text: string): string => trimEnd(inline(text).trim(), ".");

/** An option as `String(answer)` prints it: a candidate's label, source and unit joined by
 *  ` · `, as `Kenya's GDP, 1960 to 2024 · World Development Indicators`, its sentence standing
 *  in for a missing label, or a place option's label. */
export function optionLine(option: Candidate | Option): string {
  if (option.kind === "query") return shownText(option.label);
  // An empty label falls through to the sentence, as Python's `or` does.
  const label = shownText(option.label || option.sentence || "");
  return [label, option.source, option.unit]
    .filter((piece): piece is string => Boolean(piece))
    .map(inline)
    .join(" · ");
}

/** Whether `key` names an option: its label or its printed line, each read by `shownText`, so a
 *  line whose source or unit ends in a full stop pastes back. A candidate with no label matches
 *  only by its line. */
function labels(option: Candidate | Option, key: unknown): boolean {
  const asked = typeof key === "string" ? shownText(key) : "";
  if (asked === "") return false;
  return (
    (option.label !== null && shownText(option.label) === asked) ||
    shownText(optionLine(option)) === asked
  );
}

/** A gap's options as a refusal lists them, as `0 = Congo [DRC], 1 = Congo [Republic]`, each as
 *  the answer prints it. A candidate the answer prints as nothing shows its `spec_id`. */
const optionList = ({ options }: Gap): string =>
  options
    .map((option, index) => {
      const shown = optionLine(option) || (option.kind === "candidate" ? option.spec.spec_id : "");
      return `${index} = ${shown}`;
    })
    .join(", ");

/** The candidate or option a key names in a gap. */
export function pick(gap: Gap, key: ChoiceKey): Candidate | Option {
  const { options } = gap;
  if (options.length === 0) throw refuse(`Part ${gap.partIndex} offers no choice: ${gap.message}`);
  if (typeof key === "number") {
    const option = Number.isInteger(key) ? options[key] : undefined;
    if (option !== undefined) return option;
    throw refuse(
      `Option ${key} is out of range; part ${gap.partIndex} offers ${options.length}: ` +
        `${optionList(gap)}.`,
    );
  }
  const found = options.filter((option) => labels(option, key));
  if (found.length === 1) return found[0]!;
  if (found.length === 0) {
    const shown = options.map(optionLine).filter((line) => line !== "");
    throw unmatched(
      `Part ${gap.partIndex} has no option labelled ${JSON.stringify(key)}`,
      typeof key === "string" ? nearest(key, shown, labelFold) : undefined,
      "name it by index or label",
      optionList(gap),
    );
  }
  throw refuse(
    `${found.length} options of part ${gap.partIndex} are labelled ${JSON.stringify(key)}; ` +
      "use an index.",
  );
}

/** Whether part `index` of `answer` has a reading `fetch` builds: the parts that leave no gap. */
export function isAnswered(answer: Answer, index: number): boolean {
  return !answer.gaps.some((gap) => gap.partIndex === index);
}

/** Whether an alternative names a dataset, carries an edit, or carries an ask to follow. */
export const followable = (alternative: Alternative): boolean =>
  isRecord(alternative.raw["edit"]) ||
  alternative.dataset !== null ||
  isRecord(alternative.raw["ask"]);

/** A part's source rows: its `scope` alternatives on axis `source`, in the order `sources`
 *  lists them. */
export const sourceRows = (answer: Answer, index: number): readonly Alternative[] =>
  answer.facts[index]!.alternatives.filter(
    (each) => each.relation === "scope" && each.axis === "source",
  );

/** The sources `follow` can read a part from in place of its own. */
export const otherSources = (answer: Answer, index: number): readonly Alternative[] =>
  sourceRows(answer, index).filter(
    (row) => row.available !== false && row.active !== true && followable(row),
  );
