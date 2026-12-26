/**
 * Pinning: keeping a dataset's exact versions fetchable with no time limit.
 *
 * `pin` posts each member's artifact digest to `POST /datasets/{spec_id}/{content_version}/pin`,
 * `{schema_version: 1, artifact_digest}`, one member after another. DFO keeps the artifact and a
 * frame that serves its version in the pinned tier, so every format of the version stays
 * fetchable by its ref. Pinning cannot be undone, and each new pin counts against a daily
 * allowance per caller, which answers 429 `allowance_exhausted` once spent. A call that fails
 * part-way leaves the members before the failing one pinned, and its error names their versions
 * in `pinned` and in its message.
 *
 * The pin route takes dataset versions alone, so a derived dataset, whose members name `ops_`
 * frames, is refused before any request.
 *
 * `fileUrl` gives a pinned member's file as a link a pipeline can commit and read with any HTTP
 * client: the file selector, `GET /datasets/{spec_id}/{content_version}/file`, under the client's
 * base URL, with the query of the rendering the member was built in, so it serves the same table.
 * It reads the version's manifest first and refuses a version that is not pinned, since DFO holds
 * an unpinned version for 30 days and a committed link to it breaks after that.
 *
 * With `componentApi: "v2"`, `pin` cites each version, which makes it permanent, and `fileUrl`
 * links to `GET /v2/datasets/{id}/versions/{cv}/data`. It reads the version's facts once and
 * changes nothing. The facts do not say how long DFO holds the version, so the link is given
 * whether or not the version is permanent.
 */

import { citeVersion } from "./components.ts";
import { Dataset, dayText, heldUntilOf, pinnedDataset } from "./dataset.ts";
import type { DerivedMember, Member } from "./dataset.ts";
import { invalid } from "./fetch.ts";
import { storedManifest } from "./resolve.ts";
import { versionFileUrl } from "./v2.ts";
import { clientError, DfoError, withHint } from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { CONTENT_VERSION, isDerived, isRendering, selectorPath, SPEC_ID } from "../core/ref.ts";
import type { DerivedRefMember, RefMember } from "../core/ref.ts";
import type { Transport } from "../http/transport.ts";

/**
 * Keeps `data`'s versions fetchable with no time limit, and returns it pinned.
 *
 * @throws {InvalidRequestError} `data` is not a Dataset, names no version, or holds frames DFO
 *   computed (`invalid_argument`); no request is sent.
 * @throws {QuotaExceededError} The caller's daily pin allowance is spent
 *   (`allowance_exhausted`).
 * @throws {ContractError} DFO answered for another version or artifact (`contract_violation`).
 * @throws {DfoError} Whatever the failing pin threw, with `pinned` naming the versions pinned
 *   before it, which stay pinned.
 */
export async function pin(transport: Transport, data: Dataset): Promise<Dataset> {
  const members = datasetMembers(data);
  const deadline = transport.callDeadline();
  for (const [index, member] of members.entries()) {
    try {
      await pinMember(transport, member, deadline);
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
        "a frame DFO computed, which the pin route does not take. data.toBytes() keeps its rows, " +
        "and client.fetch(data.ref, { latest: true }) computes it again.",
    );
  }
  return data.members.filter((member): member is Member => !isDerived(member));
}

const typeName = (value: unknown): string =>
  value === null ? "null" : Array.isArray(value) ? "an array" : typeof value;

/** Pins one member's artifact, once DFO's answer names its version and digest. */
async function pinMember(transport: Transport, member: Member, deadline: number): Promise<void> {
  if (transport.componentBaseUrl !== null) {
    await citeVersion(transport, member.spec.spec_id, member.contentVersion, deadline);
    return;
  }
  const path = `/datasets/${member.spec.spec_id}/${member.contentVersion}/pin`;
  const response = await transport.request({
    path,
    json: { schema_version: 1, artifact_digest: member.digest },
    deadline,
  });
  const pinned = isRecord(response.body) ? response.body["pinned"] : undefined;
  if (
    !isRecord(pinned) ||
    pinned["content_version"] !== member.contentVersion ||
    pinned["artifact_digest"] !== member.digest
  ) {
    throw clientError("contract_violation", {
      detail: `POST ${path} answered no pin of ${member.contentVersion} at ${member.digest}.`,
      traceId: response.traceId,
    });
  }
}

/**
 * The URL of a pinned member's file, in the rendering it was built in. With
 * `componentApi: "v2"`, the URL of the version's file in the member's format, for as long as DFO
 * holds the version. A Parquet member in the frame layout links the version's canonical Parquet,
 * the `frame` file where the version lists one.
 *
 * @throws {VersionNotPinnedError} The version is not pinned (`version_not_pinned`), with
 *   `heldUntil` naming when DFO stops guaranteeing it. Not thrown with `componentApi: "v2"`.
 * @throws {VersionUnavailableError} With `componentApi: "v2"`, the version expired or was
 *   withdrawn.
 * @throws {InvalidRequestError} `member` is not a member of a dataset or its ref, or names a
 *   frame DFO computed (`invalid_argument`), and no request is sent.
 * @throws {DfoError} Whatever reading the version's manifest threw, such as `NotFoundError` for a
 *   version DFO never stored. With `componentApi: "v2"`, `NotFoundError` also for a version with no
 *   file in the member's format.
 */
export async function fileUrl(
  transport: Transport,
  member: Member | RefMember | DerivedMember | DerivedRefMember,
): Promise<string> {
  const reading = readingOf(member);
  const { spec_id: specId } = reading.spec;
  const base = transport.v2BaseUrl ?? transport.componentBaseUrl;
  if (base !== null) {
    return versionFileUrl(
      transport,
      base,
      { dataset: specId, version: reading.contentVersion },
      reading.rendering,
      { deadline: transport.callDeadline() },
    );
  }
  const { manifest, traceId } = await storedManifest(transport, specId, reading.contentVersion, {
    deadline: transport.callDeadline(),
  });
  const retention = isRecord(manifest["retention"]) ? manifest["retention"] : {};
  if (retention["pinned"] !== true) {
    const heldUntil = heldUntilOf(retention["held_until"]);
    const held = heldUntil === null ? "" : `, held until ${dayText(heldUntil)}`;
    throw clientError("version_not_pinned", {
      detail:
        `${specId} at ${reading.contentVersion} is not pinned${held}, so a link to it stops ` +
        "working once DFO drops the version. Pin the dataset the member came from with " +
        "client.pin(data), then ask for the link again.",
      traceId,
      heldUntil,
    });
  }
  return transport.url({ path: selectorPath(reading) }).href;
}

/** Whether a value is a string `pattern` matches, so it can stand as a URL path segment. */
const matches = (pattern: RegExp, value: unknown): boolean =>
  typeof value === "string" && pattern.test(value);

/** `member`, refused unless it is a dataset version's member, with the spec id, version and
 *  rendering its link is built from. */
function readingOf(member: unknown): Member | RefMember {
  const notMember = () =>
    invalid(
      "fileUrl takes a member of a dataset, such as data.members[0] or data.ref.members[0] " +
        `after const data = await client.fetch(spec), not ${member instanceof Dataset ? "a Dataset" : typeName(member)}.`,
    );
  if (!isRecord(member) || !isRecord(member["spec"])) throw notMember();
  const reading = member as Member | RefMember | DerivedRefMember;
  if (isDerived(reading)) {
    throw invalid(
      `fileUrl links to dataset versions, and ${reading.spec.spec_id} at ` +
        `${reading.contentVersion} is a frame DFO computed, which has no stored file to link to. ` +
        "data.toBytes() keeps its rows.",
    );
  }
  // The spec id and version become path segments, so each must have its id's form.
  if (
    !matches(SPEC_ID, reading.spec.spec_id) ||
    !matches(CONTENT_VERSION, reading.contentVersion) ||
    !isRendering(reading.rendering)
  ) {
    throw notMember();
  }
  return reading;
}
