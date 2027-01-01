import { datasetAt } from "./dataset.ts";
import type { Dataset } from "./dataset.ts";
import { clientError } from "../core/errors.ts";

export type FileReader = (path: string | URL) => Promise<Uint8Array>;

let platformReader: FileReader | undefined;

export function installFileReader(reader: FileReader | undefined): void {
  platformReader = reader;
}

/**
 * Reads the dataset in the file at `path`, as `data.save(path)` or Python's `data.save` wrote
 * it, with its rows, provenance and ref, on Node. It reads the file whole and returns what
 * `Dataset.fromBytes` returns for its bytes.
 *
 * @throws {InvalidRequestError} The runtime has no file system, as in a browser, where
 *   `Dataset.fromBytes(bytes)` reads the file's bytes, or `path` is neither a string nor a URL
 *   (`invalid_argument`).
 * @throws {BundleError} The file is no Parquet file, such as a bundle downloaded from the
 *   website, which the Python client's `dfo.load` opens; a damaged one; or one without a saved
 *   dataset's `dfo.*` keys (`not_a_bundle`).
 * @throws {FormatError} The file's `dfo.*` keys break the saved format, as `Dataset.fromBytes`
 *   throws.
 */
export async function load(path: string | URL): Promise<Dataset> {
  const read = platformReader;
  if (read === undefined) {
    throw clientError("invalid_argument", {
      detail:
        "load(path) reads files on Node alone; here, Dataset.fromBytes(bytes) reads the file's bytes.",
    });
  }
  if (typeof path !== "string" && !(path instanceof URL)) {
    throw clientError("invalid_argument", {
      detail: `load takes a path as a string or a URL, not ${(path as unknown) === null ? "null" : typeof path}.`,
    });
  }
  return datasetAt(await read(path), String(path));
}
