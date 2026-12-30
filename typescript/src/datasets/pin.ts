/**
 * Pinning: making a dataset's exact versions permanent, and linking to their files.
 *
 * `pin` cites each member's version, one after another, which makes the version permanent. It
 * cannot be undone. A call that fails part-way leaves the members before the failing one pinned,
 * and its error names their versions in `pinned` and in its message. A frame DFO computed for an
 * analysis is refused before any request.
 *
 * `fileUrl` gives a member's file as a link a pipeline can commit and read with any HTTP client,
 * `GET /v2/datasets/{id}/versions/{cv}/data`. It reads the version's facts once and changes
 * nothing. The facts do not say how long DFO holds the version, so the link is given whether or
 * not the version is permanent.
 */

import { citeVersion } from "./components.ts";
import { Dataset, pinnedDataset } from "./dataset.ts";
import type { DerivedMember, Member } from "./dataset.ts";
import { invalid } from "./fetch.ts";
import { versionFileUrl } from "./v2.ts";
import { DfoError, withHint } from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { CONTENT_VERSION, FRAME_RENDERING, isDerived, isRendering, SPEC_ID } from "../core/ref.ts";
import type { DerivedRefMember, RefMember, Rendering, VersionRefMember } from "../core/ref.ts";
import type { Transport } from "../http/transport.ts";

/**
 * Keeps `data`'s versions fetchable with no time limit, and returns it pinned.
 *
 * @throws {InvalidRequestError} `data` is not a Dataset, names no version, or holds frames DFO
 *   computed (`invalid_argument`); no request is sent.
 * @throws {QuotaExceededError} The caller's daily pin allowance is spent
 *   (`allowance_exhausted`).
 * @throws {ContractError} DFO answered for another version (`contract_violation`).
 * @throws {DfoError} Whatever the failing pin threw, with `pinned` naming the versions pinned
 *   before it, which stay pinned.
 */
export async function pin(transport: Transport, data: Dataset): Promise<Dataset> {
  const members = datasetMembers(data);
  const deadline = transport.callDeadline();
  for (const [index, member] of members.entries()) {
    try {
      await citeVersion(transport, member.spec.spec_id, member.contentVersion, deadline);
    } catch (error) {
      if (index === 0 || !(error instanceof DfoError)) throw error;
      throw partWay(error, members.slice(0, index));
    }
  }
  return pinnedDataset(data);
}

/** `error`, of its own class, naming the members a pin pinned before it failed. */
function partWay(error: DfoError, pinned: readonly Member[]): DfoError {
  const named = pinned.map((member) => `${member.spec.spec_id} at ${member.contentVersion}`);
  return withHint(error, `Pinned before it failed, and still pinned: ${named.join(", ")}.`, {
    pinned: pinned.map((member) => member.contentVersion),
  });
}

function datasetMembers(data: unknown): readonly Member[] {
  if (!(data instanceof Dataset)) {
    throw invalid(`pin takes a Dataset, such as await client.fetch(spec), not ${typeName(data)}.`);
  }
  if (data.members.length === 0) {
    throw invalid(
      "The dataset has no members, as one read from a saved file that names no version, so " +
        "it has no version to pin. Fetch the dataset with client.fetch, then pin it.",
    );
  }
  const derived = data.members.find(isDerived);
  if (derived !== undefined) {
    throw invalid(
      `pin keeps dataset versions, and ${derived.spec.spec_id} at ${derived.contentVersion} is ` +
        "a frame DFO computed for an analysis. data.toBytes() keeps its rows.",
    );
  }
  return data.members.filter((member): member is Member => !isDerived(member));
}

const typeName = (value: unknown): string =>
  value === null ? "null" : Array.isArray(value) ? "an array" : typeof value;

/**
 * The URL of a version's file in the member's format, for as long as DFO holds the version. A
 * Parquet member in the frame layout, as every ref of a `/v2` version is, links the Parquet file
 * a fetch reads.
 *
 * @throws {VersionUnavailableError} The version expired or was withdrawn.
 * @throws {InvalidRequestError} `member` is not a member of a dataset or its ref, or names a
 *   frame DFO computed (`invalid_argument`), and no request is sent.
 * @throws {NotFoundError} DFO never stored the version, or it has no file in the member's format.
 * @throws {DfoError} Whatever else reading the version's facts threw.
 */
export async function fileUrl(
  transport: Transport,
  member: Member | VersionRefMember | RefMember | DerivedMember | DerivedRefMember,
): Promise<string> {
  const { version, rendering } = readingOf(member);
  return versionFileUrl(transport, version, rendering, { deadline: transport.callDeadline() });
}

/** Whether a value is a string `pattern` matches, so it can stand as a URL path segment. */
const matches = (pattern: RegExp, value: unknown): value is string =>
  typeof value === "string" && pattern.test(value);

/** The version and rendering `member`'s link is built from, refused unless it is a dataset
 *  version's member. */
function readingOf(member: unknown): { version: VersionRefMember; rendering: Rendering } {
  const notMember = () =>
    invalid(
      "fileUrl takes a member of a dataset, such as data.members[0] or data.ref.members[0] " +
        `after const data = await client.fetch(spec), not ${member instanceof Dataset ? "a Dataset" : typeName(member)}.`,
    );
  // The ids become path segments, so each must have its id's form.
  const read = (dataset: unknown, version: unknown, rendering: unknown) => {
    if (
      !matches(SPEC_ID, dataset) ||
      !matches(CONTENT_VERSION, version) ||
      !isRendering(rendering)
    ) {
      throw notMember();
    }
    return { version: { dataset, version }, rendering };
  };
  if (!isRecord(member)) throw notMember();
  if (!("spec" in member)) return read(member["dataset"], member["version"], FRAME_RENDERING);
  if (!isRecord(member["spec"])) throw notMember();
  const reading = member as Member | RefMember | DerivedRefMember;
  if (isDerived(reading)) {
    throw invalid(
      `fileUrl links to dataset versions, and ${reading.spec.spec_id} at ` +
        `${reading.contentVersion} is a frame DFO computed, which has no stored file to link to. ` +
        "data.toBytes() keeps its rows.",
    );
  }
  return read(reading.spec.spec_id, reading.contentVersion, reading.rendering);
}
