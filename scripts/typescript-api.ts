import path from 'node:path';
import { tmpdir } from 'node:os';
import { API } from '@typescript/native/unstable/async';

export const SOURCE_CONFIG_FILE = path.join(tmpdir(), `speleodb-audit-${process.pid}.json`);

/** Configure native compiler inputs without writing temporary project files. */
export function createSourceCompiler(
    files: readonly string[],
    contents: ReadonlyMap<string, string> = new Map(),
    syntaxOnly = false,
): API {
    const virtualFiles = new Map(contents);
    virtualFiles.set(SOURCE_CONFIG_FILE, JSON.stringify({
        files,
        compilerOptions: {
            noEmit: true,
            target: 'esnext',
            module: 'esnext',
            ...(syntaxOnly ? { noResolve: true, noLib: true, types: [], allowJs: true } : {}),
        },
    }));
    return new API({
        fs: {
            readFile: file => virtualFiles.get(file),
            fileExists: file => virtualFiles.has(file) ? true : undefined,
        },
    });
}
