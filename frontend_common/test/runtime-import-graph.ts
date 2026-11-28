import path from 'node:path';
import * as ast from '@typescript/native/unstable/ast';
import { API } from '@typescript/native/unstable/async';

/** Test-only runtime closure; Vite asset tests separately own registry/glob expansion. */
export async function runtimeClosure(entry: string, root = process.cwd()): Promise<Set<string>> {
    const visited = new Set<string>();
    const entryFile = path.resolve(root, entry);
    const configFile = path.join(root, `tsconfig.runtime-graph-${process.pid}.json`);
    const probes = new Map<string, string>();
    const compiler = new API({
        fs: {
            readFile: file => file === configFile ? JSON.stringify({
                files: [entryFile, ...probes.keys()],
                compilerOptions: {
                    noEmit: true, noLib: true, types: [], allowJs: true,
                    module: 'preserve', moduleResolution: 'bundler',
                    customConditions: ['speleodb-source'], allowImportingTsExtensions: true,
                    // Match Vite and the application compiler: linked packages
                    // resolve their imports through this installation's tree.
                    preserveSymlinks: true,
                    // Empty/script modules also need symbols for native resolution.
                    moduleDetection: 'force',
                },
            }) : probes.get(file),
            fileExists: file => file === configFile || probes.has(file) ? true : undefined,
        },
    });
    try {
        let snapshot = await compiler.updateSnapshot({ openProjects: [configFile] });
        async function follow(file: string): Promise<void> {
            if (visited.has(file)) return;
            visited.add(file);
            const project = snapshot.getProjects()[0];
            if (!project) throw new Error('Native compiler did not open the runtime graph project.');
            const source = await project.program.getSourceFile(file);
            if (!source) throw new Error(`Native compiler did not parse ${file}.`);
            const dependency = async (specifier: string, node: ast.Node, worker = false): Promise<void> => {
                const sharedPackage = specifier.startsWith('@speleodb/map-core')
                    || specifier.startsWith('@speleodb/map-viewer');
                if (!sharedPackage && !specifier.startsWith('.')) return;
                if (/\.(?:json|png|css)(?:\?|$)/.test(specifier)) return;
                if (!sharedPackage && !/\.[cm]?[jt]s$/.test(specifier)) return;
                let symbol;
                if (worker) {
                    // URL literals are not compiler imports. An adjacent virtual
                    // import preserves the referring file's native resolution rules.
                    const probeFile = path.join(path.dirname(file), `.speleodb-runtime-${process.pid}.ts`);
                    const created = !probes.has(probeFile);
                    // Retain earlier workers in the project's subsequent snapshots.
                    probes.set(probeFile, `${probes.get(probeFile) ?? ''}import ${JSON.stringify(specifier)};\n`);
                    snapshot = await compiler.updateSnapshot({
                        fileChanges: {
                            changed: created ? [configFile] : [probeFile],
                            created: created ? [probeFile] : [],
                        },
                    });
                    const probeProject = snapshot.getProjects()[0];
                    const probe = await probeProject?.program.getSourceFile(probeFile);
                    const imported = probe?.statements.findLast(ast.isImportDeclaration);
                    if (!probeProject || !imported) throw new Error(`Native compiler did not parse runtime import ${specifier} in ${file}.`);
                    symbol = await probeProject.checker.getSymbolAtLocation(imported.moduleSpecifier);
                } else {
                    symbol = await project.checker.getSymbolAtLocation(node);
                }
                const resolved = symbol?.declarations.find(declaration => declaration.kind === ast.SyntaxKind.SourceFile)?.path;
                if (!resolved) throw new Error(`Unresolved first-party runtime import ${specifier} in ${file}`);
                if (/\.d\.[cm]?ts$/.test(resolved)) {
                    throw new Error(`First-party runtime import must resolve to source: ${specifier} in ${file}`);
                }
                await follow(resolved);
            };
            async function visit(node: ast.Node): Promise<void> {
                // Inline `type` specifiers retain an empty runtime import/export under
                // verbatimModuleSyntax. Only declaration-level `type` is erased.
                if (ast.isImportDeclaration(node) && node.importClause?.phaseModifier !== ast.SyntaxKind.TypeKeyword && ast.isStringLiteral(node.moduleSpecifier)) {
                    await dependency(node.moduleSpecifier.text, node.moduleSpecifier);
                } else if (ast.isExportDeclaration(node) && !node.isTypeOnly && node.moduleSpecifier && ast.isStringLiteral(node.moduleSpecifier)) {
                    await dependency(node.moduleSpecifier.text, node.moduleSpecifier);
                } else if (ast.isCallExpression(node) && node.expression.kind === ast.SyntaxKind.ImportKeyword) {
                    const specifier = node.arguments?.[0];
                    if (!specifier || !(ast.isStringLiteral(specifier) || ast.isNoSubstitutionTemplateLiteral(specifier))) throw new Error(`Unclassified dynamic import in ${file}`);
                    await dependency(specifier.text, specifier);
                } else if (ast.isNewExpression(node) && node.expression.getText(source) === 'URL'
                    && node.arguments?.[1]?.getText(source) === 'import.meta.url') {
                    const specifier = node.arguments[0];
                    if (!specifier || !(ast.isStringLiteral(specifier) || ast.isNoSubstitutionTemplateLiteral(specifier))) throw new Error(`Unclassified module URL in ${file}`);
                    await dependency(specifier.text, specifier, true);
                } else if (ast.isNewExpression(node)
                    && /^(?:(?:window|globalThis|self)\.)?(?:Worker|SharedWorker)$/.test(node.expression.getText(source))) {
                    const workerUrl = node.arguments?.[0];
                    if (!workerUrl || !ast.isNewExpression(workerUrl) || workerUrl.expression.getText(source) !== 'URL'
                        || workerUrl.arguments?.[1]?.getText(source) !== 'import.meta.url') {
                        throw new Error(`Unclassified worker URL in ${file}`);
                    }
                } else if (ast.isCallExpression(node) && node.expression.getText(source) === 'import.meta.glob') {
                    throw new Error(`Glob requires Vite asset-graph classification in ${file}`);
                }
                const children: ast.Node[] = [];
                node.forEachChild(child => { children.push(child); });
                for (const child of children) await visit(child);
            }
            await visit(source);
        }
        await follow(entryFile);
        return visited;
    } finally {
        // The async SDK has no disposal protocol. Closing releases all snapshots
        // before ending compiler stdin, which allows its subprocess to exit.
        await compiler.close();
    }
}
