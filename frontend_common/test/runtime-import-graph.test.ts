// @vitest-environment node
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { runtimeClosure } from './runtime-import-graph.ts';

let root: string;
beforeEach(() => { root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'speleodb-runtime-graph-'))); });
afterEach(() => { fs.rmSync(root, { recursive: true, force: true }); });
function fixture(files: Record<string, string>) {
    for (const [file, source] of Object.entries(files)) {
        fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
        fs.writeFileSync(path.join(root, file), source);
    }
}

it('follows static, re-export, nested dynamic and worker edges through cycles', async () => {
    fixture({
        'entry.ts': 'import "./static.ts"; export { value } from "./export.ts"; async function load() { return import("./dynamic.ts"); } new Worker(new URL("./worker.ts", import.meta.url), {type: "module"}); new Worker(new URL("./other-worker.ts", import.meta.url), {type: "module"});',
        'static.ts': 'export const value = 1;',
        'export.ts': 'export * from "./static.ts";',
        'dynamic.ts': 'export const load = () => import(`./nested.ts`);',
        'nested.ts': 'import "./entry.ts";',
        'worker.ts': 'new Worker(new URL("./nested-worker.ts", import.meta.url)); import "./worker-leaf.ts";',
        'worker-leaf.ts': 'export const value = 2;',
        'nested-worker.ts': '',
        'other-worker.ts': '',
    });
    expect([...await runtimeClosure('entry.ts', root)].map(file => path.basename(file)).sort()).toEqual([
        'dynamic.ts', 'entry.ts', 'export.ts', 'nested-worker.ts', 'nested.ts', 'other-worker.ts', 'static.ts', 'worker-leaf.ts', 'worker.ts',
    ]);
});

it('omits erased declarations and import types while retaining inline type-only side effects', async () => {
    const source = 'import type { A } from "./erased.ts"; export type { B } from "./erased.ts"; type C = import("./erased.ts").C; import { type D } from "./retained.ts"; export { type E } from "./retained.ts";';
    fixture({ 'entry.ts': source, 'retained.ts': '' });
    // Missing erased.ts also proves the walker does not attempt to read it.
    expect([...await runtimeClosure('entry.ts', root)].map(file => path.basename(file))).toEqual(['entry.ts', 'retained.ts']);
    const output = path.join(root, 'emitted');
    const emission = spawnSync(process.execPath, [
        path.join(process.cwd(), 'node_modules/@typescript/native/bin/tsc'),
        '--ignoreConfig', '--noCheck', '--module', 'preserve', '--verbatimModuleSyntax',
        '--outDir', output, path.join(root, 'entry.ts'),
    ], { encoding: 'utf8' });
    expect(emission.error).toBeUndefined();
    expect(emission.status, emission.stdout + emission.stderr).toBe(0);
    const emitted = fs.readFileSync(path.join(output, 'entry.js'), 'utf8');
    expect(emitted).not.toContain('erased.ts');
    expect(emitted).toContain('import {} from "./retained.ts"');
    expect(emitted).toContain('export {} from "./retained.ts"');
});

it('ignores external packages, JSON and ordinary URLs that do not load modules', async () => {
    fixture({ 'entry.ts': 'import "external-package"; import data from "./data.json"; new URL("./not-a-module.ts", "https://example.test/");' });
    expect([...await runtimeClosure('entry.ts', root)]).toEqual([path.join(root, 'entry.ts')]);
});

it.each([
    ['import(target)', 'Unclassified dynamic import'],
    ['new Worker(new URL(target, import.meta.url))', 'Unclassified module URL'],
    ['new Worker(workerUrl)', 'Unclassified worker URL'],
    ['new SharedWorker("./worker.ts")', 'Unclassified worker URL'],
    ['import.meta.glob("./*.ts")', 'Glob requires Vite asset-graph classification'],
])('fails closed on %s', async (source, message) => {
    fixture({ 'entry.ts': source });
    await expect(runtimeClosure('entry.ts', root)).rejects.toThrow(message);
});

it('traverses default source exports, legacy source conditions and package-internal JS specifiers', async () => {
    fixture({
        'entry.ts': 'import "@speleodb/map-core"; import "@speleodb/map-viewer";',
        'node_modules/@speleodb/map-core/package.json': JSON.stringify({ exports: { '.': { 'speleodb-source': './src/index.ts', types: './dist/index.d.ts', import: './dist/index.js' } } }),
        'node_modules/@speleodb/map-core/src/index.ts': 'export * from "./leaf.js";',
        'node_modules/@speleodb/map-core/src/leaf.ts': 'export const value = 1;',
        'node_modules/@speleodb/map-viewer/package.json': JSON.stringify({ exports: { '.': { types: './src/index.ts', default: './src/index.ts' } } }),
        'node_modules/@speleodb/map-viewer/src/index.ts': 'export const value = 2;',
    });
    expect([...await runtimeClosure('entry.ts', root)].map(file => path.relative(root, file))).toEqual([
        'entry.ts', 'node_modules/@speleodb/map-core/src/index.ts',
        'node_modules/@speleodb/map-core/src/leaf.ts', 'node_modules/@speleodb/map-viewer/src/index.ts',
    ]);
});

it('rejects shared declaration-only exports instead of auditing generated artifacts', async () => {
    fixture({
        'entry.ts': 'import "@speleodb/map-core";',
        'node_modules/@speleodb/map-core/package.json': JSON.stringify({ exports: { '.': { types: './dist/index.d.ts', import: './dist/index.js' } } }),
        'node_modules/@speleodb/map-core/dist/index.d.ts': 'export declare const value: number;',
    });
    await expect(runtimeClosure('entry.ts', root)).rejects.toThrow('First-party runtime import must resolve to source');
});

it('resolves linked package dependencies through the application installation', async () => {
    fixture({
        'app/entry.ts': 'import "@speleodb/map-viewer";',
        'app/node_modules/@speleodb/map-core/package.json': JSON.stringify({ exports: { './landmark-icons': './src/landmark-icons.ts' } }),
        'app/node_modules/@speleodb/map-core/src/landmark-icons.ts': 'export const icons = [];',
        'linked/map-viewer/package.json': JSON.stringify({ exports: { '.': './src/index.ts' } }),
        'linked/map-viewer/src/index.ts': 'export { icons } from "@speleodb/map-core/landmark-icons";',
    });
    const appRoot = path.join(root, 'app');
    fs.symlinkSync(path.join(root, 'linked/map-viewer'), path.join(appRoot, 'node_modules/@speleodb/map-viewer'), 'dir');
    expect([...await runtimeClosure('entry.ts', appRoot)].map(file => path.relative(appRoot, file))).toEqual([
        'entry.ts', 'node_modules/@speleodb/map-viewer/src/index.ts',
        'node_modules/@speleodb/map-core/src/landmark-icons.ts',
    ]);
});
