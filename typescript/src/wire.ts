/**
 * The DFO wire types, generated from the `/v2` OpenAPI document in
 * `contract/v2/openapi.strict.json`. Every schema has an alias named after it. String enums are
 * open unions, so a value the server adds still typechecks. `Part` joins the four parts the
 * document lists with `UnknownPart`, and their `status` stays closed, so it narrows `KnownPart`.
 */
export type * from "./generated/openapi.ts";
export type { UnknownPart } from "./core/unknown-part.ts";

import type {
  PartCandidates,
  PartDefinite,
  PartNoData,
  PartUnsupported,
} from "./generated/openapi.ts";

/** A part whose status this release knows. Its `status` narrows it. */
export type KnownPart = PartDefinite | PartCandidates | PartNoData | PartUnsupported;
