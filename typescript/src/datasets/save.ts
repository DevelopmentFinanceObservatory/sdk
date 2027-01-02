export type FileWriter = (path: string | URL, data: Uint8Array) => Promise<void>;

let platformWriter: FileWriter | undefined;

export const platformFileWriter = (): FileWriter | undefined => platformWriter;

export function installFileWriter(writer: FileWriter | undefined): void {
  platformWriter = writer;
}
