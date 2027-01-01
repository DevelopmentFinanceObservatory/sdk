/**
 * What the lookups return: a `Match` per name resolved, a `Node`, the `Members` of a node, and a
 * `Code`.
 *
 * Each is a frozen object read from a decoded response body. `raw`, on all but the members, holds
 * the wire object untouched. Each prints as one line of at most `LINE_MAX` characters, such as
 * `Kenya -> Kenya  country/KEN  (place)`, through `toString` and Node's `util.inspect`, with the
 * server's text passed through `inline`.
 */

import type { NameLookup, Node as WireNode, NodeDetail } from "../wire.ts";
import { inline } from "./text.ts";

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

/** The most characters a match's name and a listed node's label take in a line, and the most
 *  nodes a line lists before it counts the rest. */
const TEXT_MAX = 40;
const LABEL_MAX = 30;
const SHOWN_MAX = 3;

/** `text` cut to `width` characters, counted as code points, the last one `…`. */
function clipped(text: string, width: number): string {
  const characters = Array.from(text);
  if (characters.length <= width) return text;
  return `${characters
    .slice(0, width - 1)
    .join("")
    .trimEnd()}…`;
}

/** `text` on one line, cut to `LINE_MAX` characters. */
export const clippedLine = (text: string): string => clipped(inline(text), LINE_MAX);

/** `Kenya  country/KEN`, or the id alone when there is no label. */
const named = (
  { id, label }: { readonly id: string; readonly label: string },
  width = LINE_MAX,
): string => (label === "" ? id : `${clipped(label, width)}  ${id}`);

/** Up to `SHOWN_MAX` nodes as `label  id`, joined by ` | `, then `+N more`. */
function listed(nodes: readonly Node[]): string {
  const shown = nodes.slice(0, SHOWN_MAX).map((node) => named(node, LABEL_MAX));
  const rest = nodes.length - shown.length;
  return [...shown, ...(rest > 0 ? [`+${rest} more`] : [])].join(" | ");
}

/** One node of DFO's graph: a place, a group, an organisation, an indicator, a source or a code. */
export class Node {
  /** The node's id, such as `country/KEN`. */
  readonly id: string;
  /** What the node is, such as `place`. A newer server can send another kind. */
  readonly kind: NodeDetail["kind"];
  readonly label: string;
  /** Where the node comes from: `base`, `dfo` or `un_system`. */
  readonly origin: NodeDetail["origin"];
  /** The prose held on the node, or null when it holds none. */
  readonly description: string | null;
  /** The server's node, untouched. From `client.lookup.node` it also holds `documentation`,
   *  `coverage` and `neighbours`. */
  readonly raw: NodeDetail;

  /** @internal Nodes come from `client.lookup`. */
  constructor(node: NodeDetail) {
    this.id = node.id;
    this.kind = node.kind;
    this.label = node.label;
    this.origin = node.origin;
    this.description = node.description ?? null;
    this.raw = node;
    Object.freeze(this);
  }

  /** `Kenya  country/KEN  (place)`. */
  toString(): string {
    return clippedLine(`${named(this)}  (${this.kind})`);
  }

  /** Node's `console.log` and `util.inspect` show the node as `String(node)` does. */
  [INSPECT](): string {
    return this.toString();
  }
}

/** What one name resolved to. A `Match` whose `status` is `found` is taken wherever a node's id
 *  is, such as in `entities`. */
export class Match {
  /** The name as asked. */
  readonly name: string;
  /** `found`, `ambiguous` or `not_held`. A newer server can send another status. */
  readonly status: "found" | "ambiguous" | "not_held" | (string & {});
  /** The node a `found` name means. A `not_held` name can carry the node DFO knows and holds no
   *  data on. Null for any other. */
  readonly node: Node | null;
  /** The nodes an `ambiguous` name can mean, in the server's order; empty for any other. */
  readonly choices: readonly Node[];
  /** The nodes with a name similar to a `not_held` one, in the server's order; empty for any
   *  other. */
  readonly nearMatches: readonly Node[];
  /** The server's result for the name, untouched. */
  readonly raw: NameLookup["items"][number];

  /** @internal Matches come from `client.lookup.resolve`. */
  constructor(item: NameLookup["items"][number]) {
    // The result of a status this release does not know can hold either.
    const {
      node,
      choices,
      near_matches,
    }: {
      readonly node?: WireNode | null;
      readonly choices?: readonly WireNode[];
      readonly near_matches?: readonly WireNode[];
    } = item;
    this.name = item.name;
    this.status = item.status;
    this.node = node == null ? null : new Node(node);
    this.choices = Object.freeze((choices ?? []).map((choice) => new Node(choice)));
    this.nearMatches = Object.freeze((near_matches ?? []).map((near) => new Node(near)));
    this.raw = item;
    Object.freeze(this);
  }

  /** The name and what it resolved to: `Kenya -> Kenya  country/KEN  (place)`,
   *  `Congo -> ambiguous: ` and the choices, or `Germny -> not held; nearest: ` and the near matches. */
  toString(): string {
    const name = clipped(this.name, TEXT_MAX);
    if (this.status === "found" && this.node !== null) {
      return clippedLine(`${name} -> ${this.node.toString()}`);
    }
    const status = this.status.replaceAll("_", " ");
    if (this.node !== null) return clippedLine(`${name} -> ${status}: ${this.node.toString()}`);
    const choices = this.choices.length > 0 ? `: ${listed(this.choices)}` : "";
    const near = this.nearMatches.length > 0 ? `; nearest: ${listed(this.nearMatches)}` : "";
    return clippedLine(`${name} -> ${status}${choices}${near}`);
  }

  /** Node's `console.log` and `util.inspect` show the match as `String(match)` does. */
  [INSPECT](): string {
    return this.toString();
  }
}

/** One member of a node, as `client.lookup.members` lists it. */
export class NodeMember {
  /** The member's id, such as `country/KEN`. */
  readonly id: string;
  readonly label: string;
  /** The publisher's code, for the members of a code system; else null. */
  readonly code: string | null;
  /** The id of the code above it, for the members of a code system; else null. */
  readonly parent: string | null;

  /** @internal Members come from `client.lookup.members`. */
  constructor(member: { id: string; label: string; code: string | null; parent: string | null }) {
    this.id = member.id;
    this.label = member.label;
    this.code = member.code;
    this.parent = member.parent;
    Object.freeze(this);
  }

  /** `Basic health care  CRSPurposeCode/12220  code 12220`, or the label and id with no code. */
  toString(): string {
    return clippedLine(`${named(this)}${this.code === null ? "" : `  code ${this.code}`}`);
  }

  /** Node's `console.log` and `util.inspect` show the member as `String(member)` does. */
  [INSPECT](): string {
    return this.toString();
  }
}

/** The members of one node by one relation, from every page of the listing. */
export class Members {
  readonly items: readonly NodeMember[];
  /** How many members the server counts, or null when it gives no count. */
  readonly count: number | null;
  /** What the listing lacks, as codes. The listing is incomplete when this is not empty. */
  readonly gaps: readonly string[];

  /** @internal Members come from `client.lookup.members`. */
  constructor(fields: {
    items: readonly NodeMember[];
    count: number | null;
    gaps: readonly string[];
  }) {
    this.items = Object.freeze([...fields.items]);
    this.count = fields.count;
    this.gaps = Object.freeze([...fields.gaps]);
    Object.freeze(this);
  }

  /** `54 members`, or `50 of 54 members` where the server counts more than it lists, then
   *  `; gaps: ` and the gaps when there are some. */
  toString(): string {
    const listed = this.items.length;
    const total = this.count ?? listed;
    const counted =
      (listed === total ? "" : `${listed.toLocaleString("en-US")} of `) +
      `${total.toLocaleString("en-US")} member${total === 1 ? "" : "s"}`;
    const gaps = this.gaps.length > 0 ? `; gaps: ${this.gaps.join(", ")}` : "";
    return clippedLine(`${counted}${gaps}`);
  }

  /** Node's `console.log` and `util.inspect` show the members as `String(members)` does. */
  [INSPECT](): string {
    return this.toString();
  }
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
