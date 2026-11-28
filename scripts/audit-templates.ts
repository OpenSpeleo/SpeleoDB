import { readFileSync } from 'node:fs';
import path from 'node:path';
import * as ast from '@typescript/native/unstable/ast';
import { createSourceCompiler, SOURCE_CONFIG_FILE } from './typescript-api.ts';
import {
    auditOptions, invokedDirectly, reportAudit, VENDOR_FILES, workspaceFiles,
} from './audit-javascript.ts';
import type { AuditFinding } from './audit-javascript.ts';

const INERT_SCRIPT_TYPES = new Set(['application/json', 'application/ld+json']);
const EXECUTABLE_ALPINE = /^(?:x-(?:data|init|show|text|html|model|bind|on|effect|for|if|id)(?:[.:]|$)|[@:])/i;
const ATTRIBUTE = /([^\s=/'"<>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s<>]+)))?/g;
const OPEN_TAG = /<([a-z][\w:-]*)\b((?:[^'"<>]|"[^"]*"|'[^']*')*)>/gi;

function hideComments(source: string): string {
    return source.replace(/{%\s*comment\b[^%]*%}[\s\S]*?{%\s*endcomment\s*%}|{#[\s\S]*?#}|<!--[\s\S]*?-->/g,
        comment => comment.replace(/[^\n]/g, ' '));
}

/** Scan HTML tokens, preserving quoted > characters and original line offsets. */
export function auditHtml(source: string, file: string, baseLine = 1): AuditFinding[] {
    const active = hideComments(source);
    const findings: AuditFinding[] = [];
    let scriptBodyEnd = 0;
    for (const tag of active.matchAll(OPEN_TAG)) {
        if (tag.index < scriptBodyEnd) continue;
        const name = tag[1]?.toLowerCase();
        const attributes = tag[2] ?? '';
        const line = baseLine + active.slice(0, tag.index).split('\n').length - 1;
        let scriptType = '';
        let external = false;
        for (const attribute of attributes.matchAll(ATTRIBUTE)) {
            const attributeName = attribute[1] ?? '';
            const value = attribute[2] ?? attribute[3] ?? attribute[4] ?? '';
            if (attributeName.toLowerCase() === 'type') scriptType = value.toLowerCase();
            if (attributeName.toLowerCase() === 'src') external = true;
            if (/^on[a-z]+$/i.test(attributeName) || EXECUTABLE_ALPINE.test(attributeName)) {
                findings.push({ file, line, rule: 'executable-attribute', message: `Move ${attributeName} behavior to compiled TypeScript.` });
            }
        }
        if (name === 'script') {
            const bodyStart = tag.index + tag[0].length;
            const bodyEnd = active.toLowerCase().indexOf('</script', bodyStart);
            const body = active.slice(bodyStart, bodyEnd === -1 ? undefined : bodyEnd);
            scriptBodyEnd = bodyEnd === -1 ? active.length : bodyEnd;
            if (!external && !INERT_SCRIPT_TYPES.has(scriptType) && body.trim()) {
                findings.push({ file, line, rule: 'inline-script', message: 'Move executable script bodies to compiled TypeScript.' });
            }
        }
    }
    return findings;
}

/** Parse authored source so comments and escaped string delimiters are handled. */
export async function auditGeneratedHtml(source: string, file: string): Promise<AuditFinding[]> {
    return (await auditGeneratedSources(new Map([[file, source]]))).get(file) ?? [];
}

async function auditGeneratedSources(sources: ReadonlyMap<string, string>): Promise<Map<string, AuditFinding[]>> {
    // Force TypeScript parsing even for authored JavaScript filenames, matching
    // the source audit's existing treatment of assertions and typed literals.
    const contents = new Map([...sources].map(([file, source]) => [path.resolve(`${file}.ts`), source]));
    const compiler = createSourceCompiler([...contents.keys()], contents, true);
    try {
        const snapshot = await compiler.updateSnapshot({ openProjects: [SOURCE_CONFIG_FILE] });
        const project = snapshot.getProjects()[0];
        if (!project) throw new Error('Native compiler did not open the template audit project.');
        const findings = new Map<string, AuditFinding[]>();
        for (const file of sources.keys()) {
            const parsed = await project.program.getSourceFile(path.resolve(`${file}.ts`));
            if (!parsed) throw new Error(`Native compiler did not parse ${file}.`);
            findings.set(file, inspectGeneratedHtml(parsed, file));
        }
        return findings;
    } finally {
        // The async SDK has no disposal protocol. Closing awaits its snapshots
        // before ending compiler stdin, which allows the subprocess to exit.
        await compiler.close();
    }
}

function inspectGeneratedHtml(parsed: ast.SourceFile, file: string): AuditFinding[] {
    const findings: AuditFinding[] = [];
    const inspect = (node: ast.Node): void => {
        if ((ast.isStringLiteral(node) || ast.isNoSubstitutionTemplateLiteral(node)) || ast.isTemplateExpression(node)) {
            const text = ast.isTemplateExpression(node)
                ? node.head.text + node.templateSpans.map(span => `__SPELEO_DYNAMIC__${span.literal.text}`).join('')
                : node.text;
            const line = parsed.getLineAndCharacterOfPosition(node.getStart(parsed)).line + 1;
            if (text.includes('<')) {
                findings.push(...auditHtml(text, file, line));
            } else if (/(?:^|\s)(?:on[a-z]+|x-[\w:.-]+|[@:][\w:.-]+)\s*=/i.test(text)) {
                findings.push(...auditHtml(`<audit ${text}>`, file, line));
            }
        }
        node.forEachChild(inspect);
    };
    inspect(parsed);
    return findings;
}

export async function auditTemplates(root: string, files: readonly string[]): Promise<AuditFinding[]> {
    const findings = new Map<string, AuditFinding[]>();
    const runtimeSources = new Map<string, string>();
    for (const file of files) {
        if (VENDOR_FILES.has(file)) continue;
        const template = file.includes('/templates/') && /\.(?:html|js)$/.test(file);
        const runtime = /^(?:frontend_common|frontend_private\/static\/private\/ts|frontend_public\/static\/ts|frontend_errors\/static\/ts)\//.test(file)
            && /\.(?:js|mjs|cjs|ts)$/.test(file)
            && !/(?:\.test\.[^.]+$|\/tests?\/|\.d\.ts$)/.test(file);
        if (!template && !runtime) continue;
        const source = readFileSync(path.join(root, file), 'utf8');
        if (template) findings.set(file, auditHtml(source, file));
        else runtimeSources.set(file, source);
    }
    if (runtimeSources.size) {
        for (const [file, result] of await auditGeneratedSources(runtimeSources)) findings.set(file, result);
    }
    return files.flatMap(file => findings.get(file) ?? []);
}

if (invokedDirectly(import.meta.url)) {
    const options = auditOptions(process.argv.slice(2));
    reportAudit(await auditTemplates(options.root, workspaceFiles(options.root, options.tracked)), options.inventory);
}
