import { readFileSync } from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import * as ast from '@typescript/native/unstable/ast';
import type { Project } from '@typescript/native/unstable/async';
import { createSourceCompiler, SOURCE_CONFIG_FILE } from './typescript-api.ts';
import { workspaceFiles } from './audit-javascript.ts';
import type { AuditFinding } from './audit-javascript.ts';

const SOURCE_ROOTS = ['frontend_common/', 'frontend_private/static/private/ts/', 'frontend_public/static/ts/'];
const NETWORK_NAMES = new Set(['fetch', 'XMLHttpRequest', 'ajax', 'getJSON', 'getScript', 'axios', 'ky', 'superagent', 'apiRequest']);
const TRANSPORT_IMPORTS = new Set(['axios', 'ky', 'superagent', 'node-fetch', 'cross-fetch', 'undici']);

/** Each exception identifies a reviewed boundary outside the generated REST API. */
export const NETWORK_EXCEPTIONS = [
    { file: 'frontend_common/controllers/admin-campaign-preview.ts', argument: 'form.action || window.location.href', reason: 'CSRF-protected native Django admin form submission, including its save and validation hooks.' },
    { file: 'frontend_common/controllers/feedback.ts', argument: 'context.endpoint', reason: 'External Formspree feedback form.' },
    { file: 'frontend_common/controllers/xls2compass.ts', argument: 'nominatim', reason: 'External Nominatim location search.' },
    { file: 'frontend_private/static/private/ts/map_viewer/components/context_menu.ts', argument: 'iconUrl', reason: 'Static SVG icon asset.' },
    { file: 'frontend_private/static/private/ts/map_viewer/map/layers/gps.ts', argument: 'record.file', reason: 'API-provided signed GPS-track object URL.' },
    { file: 'frontend_private/static/private/ts/map_viewer/map/layers/gis.ts', argument: 'record.file', reason: 'API-provided signed GIS-layer object URL.' },
    { file: 'frontend_private/static/private/ts/map_viewer/map/layers/survey.ts', argument: 'url', reason: 'API-provided signed project GeoJSON object URL.' },
    { file: 'frontend_private/static/private/ts/map_viewer/map/sources.ts', argument: 'tileUrl', reason: 'Renderer tile source URL.' },
] as const;

function propertyName(node: ast.Node): string | undefined {
    if (ast.isPropertyAccessExpression(node)) return node.name.text;
    if (ast.isElementAccessExpression(node) && (ast.isStringLiteral(node.argumentExpression) || ast.isNoSubstitutionTemplateLiteral(node.argumentExpression))) return node.argumentExpression.text;
    return undefined;
}

/** Follow local aliases and destructuring with the checker, rather than matching call text. */
async function networkReference(node: ast.Node, project: Project, seen = new Set<ast.Node>()): Promise<boolean> {
    if (seen.has(node)) return false;
    seen.add(node);
    if (ast.isParenthesizedExpression(node) || ast.isAsExpression(node) || ast.isNonNullExpression(node)) return networkReference(node.expression, project, seen);
    if (ast.isPropertyAccessExpression(node) || ast.isElementAccessExpression(node)) {
        const name = propertyName(node);
        if (name && NETWORK_NAMES.has(name)) return true;
        if (name === 'call' || name === 'apply' || name === 'bind') return networkReference(node.expression, project, seen);
        if (name === 'get' || name === 'post') {
            return node.expression.getText() === '$' || node.expression.getText() === 'jQuery' || networkReference(node.expression, project, seen);
        }
    }
    if (ast.isCallExpression(node) && propertyName(node.expression) === 'bind') return networkReference(node.expression, project, seen);
    if (!ast.isIdentifier(node)) return false;
    if (NETWORK_NAMES.has(node.text)) return true;
    const symbol = await project.checker.getSymbolAtLocation(node);
    for (const handle of symbol?.declarations ?? []) {
        const declaration = await handle.resolve(project);
        if (!declaration) continue;
        if (ast.isVariableDeclaration(declaration) && declaration.initializer
            && await networkReference(declaration.initializer, project, seen)) return true;
        if (ast.isBindingElement(declaration)) {
            const name = declaration.propertyName ?? declaration.name;
            if (name && ast.isIdentifier(name) && NETWORK_NAMES.has(name.text)) return true;
        }
        if (ast.isImportSpecifier(declaration) && NETWORK_NAMES.has((declaration.propertyName ?? declaration.name).text)) return true;
    }
    return false;
}

async function exceptionArgument(call: ast.CallExpression | ast.NewExpression, project: Project): Promise<string> {
    const argument = call.arguments?.[0];
    if (argument && ast.isObjectLiteralExpression(argument)) {
        const url = argument.properties.find(property => ast.isPropertyAssignment(property) && property.name.getText() === 'url');
        if (url && ast.isPropertyAssignment(url)) {
            const symbol = await project.checker.getSymbolAtLocation(url.initializer);
            const declaration = await symbol?.valueDeclaration?.resolve(project);
            const target = declaration && ast.isVariableDeclaration(declaration) ? declaration.initializer : url.initializer;
            if (target?.getText().includes('https://nominatim.openstreetmap.org/search?')) return 'nominatim';
        }
    }
    return argument?.getText() ?? '';
}

export async function auditApi(root: string, files = workspaceFiles(root)): Promise<AuditFinding[]> {
    const sources = files.filter(file => SOURCE_ROOTS.some(prefix => file.startsWith(prefix)) && file.endsWith('.ts') && !file.endsWith('.test.ts') && !file.includes('/test/') && !file.includes('/tests/'));
    if (!sources.length) return [];
    const compiler = createSourceCompiler(sources.map(file => path.resolve(root, file)));
    try {
        const snapshot = await compiler.updateSnapshot({ openProjects: [SOURCE_CONFIG_FILE] });
        const project = snapshot.getProjects()[0];
        if (!project) throw new Error('Native compiler did not open the API audit project.');
        const findings: AuditFinding[] = [];
        for (const file of sources) {
            const source = await project.program.getSourceFile(path.resolve(root, file));
            if (!source) throw new Error(`Native compiler did not parse ${file}.`);
            const report = (node: ast.Node, rule: string, message: string) => findings.push({ file, rule, message, line: source.getLineAndCharacterOfPosition(node.getStart()).line + 1 });
            const visit = async (node: ast.Node): Promise<void> => {
                if ((ast.isCallExpression(node) || ast.isNewExpression(node)) && await networkReference(node.expression, project)) {
                    const argument = await exceptionArgument(node, project);
                    if (!NETWORK_EXCEPTIONS.some(exception => exception.file === file && exception.argument === argument)) {
                        report(node, 'custom-api-transport', 'Use a generated @speleodb/api operation. New external/storage boundaries require a reviewed exception.');
                    }
                }
                if ((ast.isVariableDeclaration(node) || ast.isPropertyAssignment(node)) && node.initializer && await networkReference(node.initializer, project)) {
                    report(node, 'transport-alias', 'Do not store raw network functions in application aliases; use generated operations.');
                }
                if (ast.isBinaryExpression(node) && node.operatorToken.kind === ast.SyntaxKind.EqualsToken && await networkReference(node.right, project)) {
                    report(node, 'transport-alias', 'Do not assign raw network functions to application aliases.');
                }
                if (ast.isImportDeclaration(node) && ast.isStringLiteral(node.moduleSpecifier)) {
                    const dependency = node.moduleSpecifier.text;
                    if (TRANSPORT_IMPORTS.has(dependency)) report(node, 'transport-dependency', 'Application transports belong to @speleodb/api.');
                    if (dependency === '@speleodb/api' && node.importClause?.namedBindings && ast.isNamedImports(node.importClause.namedBindings)) {
                        for (const imported of node.importClause.namedBindings.elements) {
                            const name = (imported.propertyName ?? imported.name).text;
                            if (name === 'apiRequest' || (name === 'createApiClient' && file !== 'frontend_common/api/client.ts')) {
                                report(imported, 'sdk-transport-boundary', 'Consumers use generated operations and the browser policy adapter.');
                            }
                        }
                    }
                }
                if ((ast.isStringLiteral(node) || ast.isNoSubstitutionTemplateLiteral(node)) && (/^api:v\d:/.test(node.text) || /^\/(?:api\/v\d|_allauth)\//.test(node.text))) {
                    report(node, 'handwritten-api-url', 'Use a generated operation or its generated URL builder.');
                }
                const children: ast.Node[] = [];
                node.forEachChild(child => { children.push(child); });
                for (const child of children) await visit(child);
            };
            await visit(source);
        }
        return findings;
    } finally {
        // The async SDK has no disposal protocol. Closing awaits its snapshots
        // before ending compiler stdin, which allows the subprocess to exit.
        await compiler.close();
    }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
    const root = process.cwd();
    // Reading the manifest here also prevents silently auditing the wrong directory.
    JSON.parse(readFileSync(path.join(root, 'package.json'), 'utf8'));
    const findings = await auditApi(root);
    for (const finding of findings) console.error(`${finding.file}:${finding.line}: ${finding.rule}: ${finding.message}`);
    if (findings.length) process.exitCode = 1;
    else console.log('API boundaries pass: first-party requests use generated operations.');
}
