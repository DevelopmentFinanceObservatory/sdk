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

export const waitingGaps = (answer: Pick<Answer, "gaps">): Gap[] =>
  answer.gaps.filter((gap) => gap.kind === "choice" || gap.options.length > 0);

export function onlyChoice(answer: Answer): Gap {
  const waiting = waitingGaps(answer);
  if (waiting.length === 1) return waiting[0]!;
  if (waiting.length === 0) throw refuse("No part of this answer awaits a choice.");
  throw refuse(
    `${waiting.length} parts of this answer await a choice; name the part: ` +
      "answer.choose(option, { part }).",
  );
}

export function gapNamed(answer: Answer, key: ChoiceKey): Gap {
  const index = partIndex(answer.parts, answer.gaps, key);
  const gap = answer.gaps.find((candidate) => candidate.partIndex === index);
  if (gap === undefined) throw refuse(`Part ${JSON.stringify(key)} already has a reading.`);
  return gap;
}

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

const labelFold = (label: string): string => label.trim().toLowerCase();

/** Option text as an answer prints it: on one line, trimmed, without a closing full stop. The
 *  label match reads it too, so a label copied from `String(answer)` names its option. */
const shownText = (text: string): string => trimEnd(inline(text).trim(), ".");

/** An option as `String(answer)` prints it, such as
 *  `Kenya's GDP, 1960 to 2024 · World Development Indicators`. A candidate's sentence stands in
 *  for a missing label. */
export function optionLine(option: Candidate | Option): string {
  if (option.kind === "query") return shownText(option.label);
  const label = shownText(option.label || option.sentence || "");
  return [label, option.source, option.unit]
    .filter((piece): piece is string => Boolean(piece))
    .map(inline)
    .join(" · ");
}

/** A label or a printed line, each read by `shownText`, so a line whose source or unit ends in a
 *  full stop pastes back. A candidate with no label matches only by its line. */
function labels(option: Candidate | Option, key: unknown): boolean {
  const asked = typeof key === "string" ? shownText(key) : "";
  if (asked === "") return false;
  return (
    (option.label !== null && shownText(option.label) === asked) ||
    shownText(optionLine(option)) === asked
  );
}

const optionList = ({ options }: Gap): string =>
  options
    .map((option, index) => {
      const shown = optionLine(option) || (option.kind === "candidate" ? option.spec.spec_id : "");
      return `${index} = ${shown}`;
    })
    .join(", ");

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

export function isAnswered(answer: Answer, index: number): boolean {
  return !answer.gaps.some((gap) => gap.partIndex === index);
}

export const followable = (alternative: Alternative): boolean =>
  isRecord(alternative.raw["edit"]) ||
  alternative.dataset !== null ||
  isRecord(alternative.raw["ask"]);

export const sourceRows = (answer: Answer, index: number): readonly Alternative[] =>
  answer.facts[index]!.alternatives.filter(
    (each) => each.relation === "scope" && each.axis === "source",
  );

export const otherSources = (answer: Answer, index: number): readonly Alternative[] =>
  sourceRows(answer, index).filter(
    (row) => row.available !== false && row.active !== true && followable(row),
  );
