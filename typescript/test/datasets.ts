/** The `saved-v1-*.parquet` files under `test/data/` were written by an earlier TypeScript
 *  client: `chain`, `rank` and `rank-per` have frames DFO computed for an analysis,
 *  `partial-answer` one of an answer's two parts, and `place-choice` a gap whose options settle
 *  an ambiguous place. */
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";

import { parquetMetadata } from "hyparquet";
import type { FileMetaData } from "hyparquet";
import { ByteWriter, parquetWriteBuffer } from "hyparquet-writer";
import { writeMetadata } from "hyparquet-writer/src/metadata.js";

import { Dataset } from "../src/datasets/dataset.ts";
import type { FetchedMember } from "../src/datasets/dataset.ts";

export const dataFile = async (name: string): Promise<Uint8Array<ArrayBuffer>> =>
  new Uint8Array(await readFile(new URL(`data/${name}`, import.meta.url)));

export const digestOf = (data: Uint8Array): string =>
  `sha256:${createHash("sha256").update(data).digest("hex")}`;

export const parquetOf = (columns: Record<string, unknown[]>): Uint8Array<ArrayBuffer> =>
  new Uint8Array(
    parquetWriteBuffer({
      columnData: Object.entries(columns).map(([name, data]) => ({ name, data })),
    }),
  );

export const FLOWS = parquetOf({
  time_period: ["2020", "2021", "2022"],
  financingProvider: Array<string>(3).fill("country/DEU"),
  financingRecipient: Array<string>(3).fill("country/NGA"),
  value: [12.5, 14, 9.25],
  unit: Array<string>(3).fill("USDollar"),
  stat_var: Array<string>(3).fill("dfo/grossOda"),
});

export const INDICATOR = parquetOf({
  time_period: ["2020", "2021"],
  observationAbout: Array<string>(2).fill("country/NGA"),
  value: [432.2, 440.8],
  unit: Array<string>(2).fill("USDollar"),
  stat_var: Array<string>(2).fill("Amount_EconomicActivity_GrossDomesticProduction_Nominal"),
});

export function member(data: Uint8Array, overrides: Partial<FetchedMember> = {}): FetchedMember {
  return {
    parts: [],
    spec: { spec_id: `spec_${"0".repeat(32)}`, definition: {} },
    sentence: "A sentence.",
    contentVersion: `cv_${"0".repeat(32)}`,
    manifest: {},
    digest: digestOf(data),
    rendering: { format: "parquet", bundle: false, layout: "frame" },
    data,
    v2: true,
    ...overrides,
  };
}

export const oldDataset = async (name: string): Promise<Dataset> =>
  Dataset.fromBytes(await dataFile(`saved-v1-${name}.parquet`));

export const metadataOf = (bytes: Uint8Array): Record<string, string | undefined> =>
  Object.fromEntries(
    (parquetMetadata(bytes.slice().buffer).key_value_metadata ?? []).map(({ key, value }) => [
      key,
      value,
    ]),
  );

export const savedMetadata = async (
  dataset: Dataset,
): Promise<Record<string, string | undefined>> => metadataOf(await dataset.toBytes());

export function footerOnly(metadata: FileMetaData): Uint8Array {
  const writer = new ByteWriter();
  writer.appendUint32(0x31524150);
  writeMetadata(writer, metadata);
  writer.appendUint32(0x31524150);
  return new Uint8Array(writer.getBuffer());
}

export function withFooter(
  bytes: Uint8Array,
  change: (metadata: FileMetaData) => FileMetaData,
): Uint8Array {
  const metadata = parquetMetadata(bytes.slice().buffer);
  const pages = bytes.subarray(0, bytes.length - 8 - metadata.metadata_length);
  const footer = footerOnly(change(metadata)).subarray(4);
  const rewritten = new Uint8Array(pages.length + footer.length);
  rewritten.set(pages);
  rewritten.set(footer, pages.length);
  return rewritten;
}

export const withKeys = (bytes: Uint8Array, changes: Record<string, unknown>): Uint8Array =>
  withFooter(bytes, (metadata) => ({
    ...metadata,
    key_value_metadata: (metadata.key_value_metadata ?? []).map((entry) =>
      Object.hasOwn(changes, entry.key)
        ? { key: entry.key, value: JSON.stringify(changes[entry.key]) }
        : entry,
    ),
  }));
