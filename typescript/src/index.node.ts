// The entry point under the `node` export condition: index.ts with the file system installed for
// the credentials file, `data.save(path)` and `load(path)`.
import { readCredentialsFile } from "./config/credentials-node.ts";
import { installCredentialsFileReader } from "./config/credentials.ts";
import { installFileReader } from "./datasets/load.ts";
import { readDatasetFile, writeDatasetFile } from "./datasets/save-node.ts";
import { installFileWriter } from "./datasets/save.ts";

installCredentialsFileReader(readCredentialsFile);
installFileWriter(writeDatasetFile);
installFileReader(readDatasetFile);

export * from "./index.ts";
