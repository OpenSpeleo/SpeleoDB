// @vitest-environment node

import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import * as ast from '@typescript/native/unstable/ast';
import { createSourceCompiler, SOURCE_CONFIG_FILE } from '../../scripts/typescript-api.ts';
import { workspaceFiles, VENDOR_FILES } from '../../scripts/audit-javascript.ts';

const ROOT = process.cwd();
const URL_DECLARATION = join(ROOT, 'ts-types/browser/urls.d.ts');
const routes = new Map<string, number>();
beforeAll(async () => {
    const compiler = createSourceCompiler([URL_DECLARATION], undefined, true);
    try {
        const snapshot = await compiler.updateSnapshot({ openProjects: [SOURCE_CONFIG_FILE] });
        const declaration = await snapshot.getProjects()[0]?.program.getSourceFile(URL_DECLARATION);
        if (!declaration) throw new Error('Native compiler did not parse URL declarations.');
        const contract = declaration.statements.find((statement): statement is ast.InterfaceDeclaration =>
            ast.isInterfaceDeclaration(statement) && statement.name.text === 'ApplicationUrls');
        if (!contract) throw new Error('ApplicationUrls declaration is missing.');
        for (const member of contract.members) {
            if (!ast.isMethodSignatureDeclaration(member) || !ast.isStringLiteral(member.name)) throw new Error('URL contracts must use finite named functions');
            routes.set(member.name.text, member.parameters.filter(parameter => parameter.name?.getText(declaration) !== 'this').length);
        }
    } finally {
        // Native shutdown awaits snapshot releases before ending compiler stdin.
        await compiler.close();
    }
});

it('matches every declared URL name and argument count to the backend route inventory', () => {
    const backend = JSON.parse(readFileSync(join(ROOT, 'speleodb/common/tests/url_config.json'), 'utf8')) as Array<{ name: string; url: string }>;
    const byName = new Map(backend.map(route => [route.name, route.url]));
    expect(routes.size).toBe(12);
    for (const [name, arity] of routes) {
        expect(byName.has(name), name).toBe(true);
        expect(byName.get(name)!.match(/<[^>]+>/g)?.length ?? 0, name).toBe(arity);
    }
});

it('covers literal URL lookups in every application module without parsing comments as calls', async () => {
    const names = new Set<string>();
    const files = workspaceFiles(ROOT).filter(file => /^frontend_(?:common|public|private|errors)\//.test(file)
        && /\.(?:js|ts)$/.test(file) && !/\.test\./.test(file)
        && !file.includes('/test/') && !file.includes('/tests/') && !VENDOR_FILES.has(file));
    const compiler = createSourceCompiler(files.map(file => join(ROOT, file)), undefined, true);
    try {
        const snapshot = await compiler.updateSnapshot({ openProjects: [SOURCE_CONFIG_FILE] });
        const project = snapshot.getProjects()[0];
        if (!project) throw new Error('Native compiler did not open the URL lookup project.');
        for (const file of files) {
            const source = await project.program.getSourceFile(join(ROOT, file));
            if (!source) throw new Error(`Native compiler did not parse ${file}.`);
            const visit = (node: ast.Node): void => {
                if (ast.isElementAccessExpression(node)
                    && /^(?:window\.)?Urls$/.test(node.expression.getText(source))
                    && ast.isStringLiteral(node.argumentExpression)) names.add(node.argumentExpression.text);
                node.forEachChild(visit);
            };
            visit(source);
        }
    } finally {
        // Native shutdown awaits snapshot releases before ending compiler stdin.
        await compiler.close();
    }
    expect([...names].sort()).toEqual(['private:landmark_collection_new', 'private:project_details', 'private:project_revision_explorer']);
    expect([...names].some(name => name.startsWith('api:'))).toBe(false);
    expect([...names].filter(name => !routes.has(name))).toEqual([]);
});

it('rejects unknown route names, broad string lookup and incorrect argument tuples in the native checker', () => {
    const directory = mkdtempSync(join(tmpdir(), 'speleodb-url-contract-'));
    try {
        symlinkSync(join(ROOT, 'node_modules'), join(directory, 'node_modules'));
        const source = join(directory, 'contract.ts');
        const config = join(directory, 'tsconfig.json');
        writeFileSync(config, JSON.stringify({
            extends: join(ROOT, 'tsconfig.json'),
            compilerOptions: { tsBuildInfoFile: join(directory, 'contract.tsbuildinfo') },
            files: [source, URL_DECLARATION, join(ROOT, 'ts-types/domain/identifiers.ts')],
            include: [], exclude: [],
        }));
        const check = (text: string) => {
            writeFileSync(source, `export {};\n${text}\n`);
            return spawnSync(process.execPath, [join(ROOT, 'node_modules/@typescript/native/bin/tsc'), '-p', config], { cwd: ROOT, encoding: 'utf8' });
        };
        const valid = check("Urls['private:landmark_collection_new'](); Urls['private:project_revision_explorer']('project', 'commit'); Urls['private:project_details'](42);");
        expect(valid.status, valid.stdout + valid.stderr).toBe(0);
        for (const text of [
            "Urls['private:unknown']('id');",
            "declare const route: string; Urls[route]('id');",
            "Urls['private:project_revision_explorer']('project');",
            "Urls['private:landmark_collection_new']('extra');",
        ]) {
            const invalid = check(text);
            expect(invalid.status, invalid.stdout + invalid.stderr).toBe(1);
        }
    } finally {
        rmSync(directory, { recursive: true, force: true });
    }
});
