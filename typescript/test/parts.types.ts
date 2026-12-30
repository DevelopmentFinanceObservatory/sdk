// Checked by `pnpm typecheck` and never run. An answer's part types the members the client checks
// and leaves every other member `unknown`, so each `@ts-expect-error` line reads an unchecked
// member as a type of its own and the check fails if the part types ever claim it.
import type {
  PartSource,
  CandidatesPart,
  DefinitePart,
  NoDataPart,
  Part,
  UnsupportedPart,
} from "../src/types.ts";
import type { Client, Spec } from "../src/index.ts";

/** True when the two types are the same. */
type Same<A, B> = [A] extends [B] ? ([B] extends [A] ? true : false) : false;
/** Compiles only for `true`. */
type Holds<T extends true> = T;

/** The members a part names, its index signature left out. */
type Typed<T> = keyof {
  [Member in keyof T as string extends Member ? never : Member]: T[Member];
};

// The typed members are exactly the ones `isKnownPart` checks.
export type CheckedMembersTyped = [
  Holds<Same<Typed<DefinitePart>, "status" | "spec">>,
  Holds<Same<Typed<CandidatesPart>, "status" | "candidates">>,
  Holds<Same<Typed<CandidatesPart["candidates"]>, "specs">>,
  Holds<Same<Typed<NoDataPart>, "status" | "no_data">>,
  Holds<Same<Typed<NoDataPart["no_data"]>, "reason">>,
  Holds<Same<Typed<UnsupportedPart>, "status" | "unsupported">>,
  Holds<Same<Typed<UnsupportedPart["unsupported"]>, "code">>,
  Holds<Same<Typed<DefinitePart["spec"]>, "spec_id" | "definition" | "resolved">>,
  Holds<Same<Typed<DefinitePart["spec"]["definition"]>, "spec_id" | "identity">>,
  Holds<Same<CandidatesPart["candidates"]["specs"][number], DefinitePart["spec"]>>,
];

export function specMembers(part: DefinitePart): unknown[] {
  const { spec } = part;
  const checked: [string, string, Readonly<Record<string, unknown>>] = [
    spec.spec_id,
    spec.definition.spec_id,
    spec.definition.identity,
  ];
  // @ts-expect-error A spec's identity is checked only as an object.
  const place: string = spec.definition.identity["place"];
  // @ts-expect-error The members of a spec's resolved reading are unchecked.
  const sentence: string = spec.resolved["sentence"];
  return [checked, place, sentence];
}

// What an answer holds fetches as it is.
export async function fetched(client: Client, part: DefinitePart): Promise<unknown[]> {
  const answer = await client.search("aid to Kenya");
  return [await client.fetch(part.spec), await client.fetch(answer.datasets[0]!)];
}

export function unchecked(part: Part): unknown[] {
  if (part.status !== "definite" && part.status !== "candidates") return [];
  // @ts-expect-error A part's assumptions are unchecked; answer.facts holds the read ones.
  const assumptions: readonly object[] | undefined = part["assumptions"];
  // @ts-expect-error A part's variable text is unchecked.
  const variableText: string | null | undefined = part["variable_text"];
  return [assumptions, variableText];
}

export function nested(part: CandidatesPart | NoDataPart | UnsupportedPart): unknown[] {
  if (part.status === "candidates") {
    const specs: readonly Spec[] = part.candidates.specs;
    // @ts-expect-error A candidate set's other members are unchecked.
    const truncated: boolean = part.candidates["truncated"];
    return [specs, truncated];
  } else if (part.status === "no_data") {
    const reason: string = part.no_data.reason;
    // @ts-expect-error A refusal's message is unchecked.
    const message: string | null | undefined = part.no_data["message"];
    return [reason, message];
  } else {
    const code: string = part.unsupported.code;
    // @ts-expect-error An unsupported part's detail is unchecked.
    const detail: string = part.unsupported["detail"];
    return [code, detail];
  }
}

// A row's request is frozen to its leaves, so an edit to it does not typecheck.
export function editsARequest(row: PartSource): void {
  if (row.request === null) return;
  // @ts-expect-error The request's members are readonly.
  row.request.kind = "dataset_resubmit";
}
