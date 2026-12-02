import type { BunLock, PackageManifest, SetupBunStep, RailpackRecipe } from '../../ts-types/testing/vitest/toolchain.ts';
// @vitest-environment node

import { execFileSync, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const ROOT = process.cwd();
const INSTALL_SCRIPT_NAMES = ['preinstall', 'install', 'postinstall'];
const read = (relativePath: string) => fs.readFileSync(path.join(ROOT, relativePath), 'utf8');
const packageJson = JSON.parse(read('package.json')) as PackageManifest;
const lock = JSON.parse(execFileSync('bun', [
    '--eval',
    'process.stdout.write(JSON.stringify(Bun.JSONC.parse(await Bun.stdin.text())))',
], { input: read('bun.lock'), encoding: 'utf8' })) as BunLock;

function setupSteps(value: unknown): SetupBunStep[] {
    if (!value || typeof value !== 'object') return [];
    const candidate = value as Partial<SetupBunStep>;
    const current = candidate.uses?.startsWith('oven-sh/setup-bun@') ? [value as SetupBunStep] : [];
    return [...current, ...Object.values(value).flatMap(setupSteps)];
}

function installedPackages(modulesDirectory: string, visited = new Set<string>()): PackageManifest[] {
    if (!fs.existsSync(modulesDirectory)) {
        return [];
    }

    return fs.readdirSync(modulesDirectory, { withFileTypes: true })
        .filter(entry => !entry.name.startsWith('.') && !/\.before-workspace-\d+$/.test(entry.name))
        .flatMap(entry => {
            const packageDirectory = path.join(modulesDirectory, entry.name);
            if (!entry.isDirectory() && !(entry.isSymbolicLink() && fs.statSync(packageDirectory).isDirectory())) {
                return [];
            }
            // The devcontainer publishes package symlinks. Audit each physical
            // package once even if several links or a nested dependency lead to it.
            const source = fs.realpathSync(packageDirectory);
            if (visited.has(source)) return [];
            visited.add(source);
            if (entry.name.startsWith('@')) {
                return installedPackages(source, visited);
            }

            const manifest = JSON.parse(fs.readFileSync(path.join(source, 'package.json'), 'utf8')) as PackageManifest;
            return [manifest, ...installedPackages(path.join(source, 'node_modules'), visited)];
        });
}

describe('Bun package manager contract', () => {
    it('builds assets before starting Django and its automatic watcher', () => {
        const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'speleodb-watched-assets-'));
        try {
            const bin = path.join(directory, 'bin');
            const trace = path.join(directory, 'commands');
            fs.mkdirSync(bin);
            fs.writeFileSync(path.join(directory, 'bun.lock'), '{}\n');
            fs.mkdirSync(path.join(directory, 'compose'));
            fs.symlinkSync(path.join(ROOT, 'compose/start-web'), path.join(directory, 'compose/start-web'));
            for (const command of ['bun', 'python', 'granian']) {
                // The process boundary must not install dependencies or launch a
                // second application server. Keep both supervised children alive
                // briefly so startup ordering does not depend on OS scheduling.
                fs.writeFileSync(path.join(bin, command), `#!/bin/sh
printf '${command} %s\\n' "$*" >> "$SPELEO_TEST_TRACE"
case '${command}'" $*" in
  'bun run dev'|granian*) sleep 0.1 ;;
esac
`, { mode: 0o755 });
            }
            const result = spawnSync('bash', [path.join(ROOT, 'compose/start')], {
                cwd: directory,
                env: { ...process.env, SPELEODB_LOCAL_PACKAGES: '0', PATH: `${bin}:${process.env.PATH}`, SPELEO_TEST_TRACE: trace },
                encoding: 'utf8', timeout: 5000,
            });
            expect(result.error).toBeUndefined();
            expect(result.status).toBe(0);
            const commands = fs.readFileSync(trace, 'utf8').trim().split('\n');
            expect(commands.slice(0, -2)).toEqual([
                'python manage.py check --deploy --tag oidc',
                'python manage.py migrate',
                'bun scripts/check-shared-package-pins.ts',
                'bun install --frozen-lockfile',
                'bun run build:assets --emptyOutDir=false',
            ]);
            expect(commands.slice(-2).sort()).toEqual([
                'bun run dev',
                expect.stringMatching(/^granian .*config\.wsgi:application$/),
            ]);
        } finally {
            fs.rmSync(directory, { recursive: true, force: true });
        }
    });

    it.each([
        { failedStage: 'install', exitCode: 97, expectedCommands: ['bun install --frozen-lockfile'] },
        { failedStage: 'build', exitCode: 98, expectedCommands: ['bun install --frozen-lockfile', 'bun run build'] },
        { failedStage: '', exitCode: 0, expectedCommands: [
            'bun install --frozen-lockfile', 'bun run build',
            'python manage.py collectstatic --noinput', 'python manage.py compress --force',
        ] },
    ])('propagates post_compile status without publishing after $failedStage failure', ({ failedStage, exitCode, expectedCommands }) => {
        const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'speleodb-post-compile-'));
        try {
            const bin = path.join(directory, 'bin');
            const trace = path.join(directory, 'commands');
            fs.mkdirSync(bin);
            fs.writeFileSync(path.join(directory, 'bun.lock'), '{}\n');
            fs.writeFileSync(path.join(bin, 'bun'), `#!/bin/sh
printf 'bun %s\\n' "$*" >> "$SPELEO_TEST_TRACE"
if [ "$1" = install ] && [ "$SPELEO_TEST_FAILED_STAGE" = install ]; then exit 97; fi
if [ "$1" = run ] && [ "$2" = build ] && [ "$SPELEO_TEST_FAILED_STAGE" = build ]; then exit 98; fi
exit 0
`, { mode: 0o755 });
            fs.writeFileSync(path.join(bin, 'python'), `#!/bin/sh
printf 'python %s\\n' "$*" >> "$SPELEO_TEST_TRACE"
exit 0
`, { mode: 0o755 });
            const result = spawnSync('bash', [path.join(ROOT, 'bin/post_compile')], {
                cwd: directory,
                env: {
                    ...process.env, PATH: `${bin}:${process.env.PATH}`,
                    SPELEO_TEST_TRACE: trace, SPELEO_TEST_FAILED_STAGE: failedStage,
                },
                encoding: 'utf8',
                timeout: 5000,
            });
            expect(result.error).toBeUndefined();
            expect(result.status).toBe(exitCode);
            expect(fs.readFileSync(trace, 'utf8').trim().split('\n')).toEqual(expectedCommands);
        } finally {
            fs.rmSync(directory, { recursive: true, force: true });
        }
    });

    it.each(['compose/start', 'bin/post_compile'])('rejects a missing lock before running Bun in %s', script => {
        const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'speleodb-missing-lock-'));
        try {
            const bin = path.join(directory, 'bin');
            fs.mkdirSync(bin);
            fs.writeFileSync(path.join(bin, 'python'), '#!/bin/sh\nexit 0\n', { mode: 0o755 });
            fs.writeFileSync(path.join(bin, 'bun'), '#!/bin/sh\nexit 97\n', { mode: 0o755 });
            const result = spawnSync('bash', [path.join(ROOT, script)], {
                cwd: directory,
                env: { ...process.env, SPELEODB_LOCAL_PACKAGES: '0', PATH: `${bin}:${process.env.PATH}` },
                encoding: 'utf8',
                timeout: 5000,
            });
            expect(result.error).toBeUndefined();
            expect(result.status).toBe(1);
        } finally {
            fs.rmSync(directory, { recursive: true, force: true });
        }
    });

    it('runs the locked toolchain under the declared Bun release series', () => {
        const bunVersion = read('.bun-version').trim();
        const runtimeVersion = execFileSync('bun', ['--version'], { encoding: 'utf8' }).trim();

        expect(bunVersion).toMatch(/^\d+\.\d+$/);
        expect(runtimeVersion.split('.').slice(0, 2).join('.')).toBe(bunVersion);
        expect(process.versions.bun).toBe(runtimeVersion);
        expect((Bun.TOML.parse(read('bunfig.toml')) as {run: {bun: boolean}}).run.bun).toBe(true);
    });

    it('uses the shared runtime version in workflow and image provisioning', () => {
        const workflows = fs.readdirSync(path.join(ROOT, '.github/workflows'))
            .filter(file => /\.ya?ml$/.test(file))
            .flatMap(file => setupSteps(Bun.YAML.parse(read(`.github/workflows/${file}`))));
        expect(workflows.length).toBeGreaterThan(0);
        for (const step of workflows) {
            expect(step.with['bun-version-file']).toBe('.bun-version');
            expect(step.with['bun-version']).toBeUndefined();
        }
        const dockerfile = read('compose/Dockerfile');
        const bunVersion = read('.bun-version').trim();
        for (const binary of ['bun', 'bunx']) {
            expect(dockerfile).toContain(`COPY --from=oven/bun:${bunVersion}-slim /usr/local/bin/${binary} /usr/local/bin/${binary}`);
        }
        expect(dockerfile).toContain('RUN bun --version && bunx --version');
        const recipe = JSON.parse(read('railpack.json')) as RailpackRecipe;
        expect(recipe.packages.bun).toBeUndefined();
        const commands = recipe.steps.build.commands.map(command => command.cmd);
        expect(commands).toContain('mise exec -- bun --version');
        expect(commands).toContain("sh -c 'test -s bun.lock && mise exec -- bun install --frozen-lockfile'");
        expect(commands).toContain('mise exec -- bun run build');
    });

    it('keeps every declared dependency, registry archive and MapLibre fork revision in the committed lockfile', () => {
        for (const group of ['dependencies', 'devDependencies', 'optionalDependencies'] as const) {
            expect(lock.workspaces[''][group] ?? {}).toEqual(packageJson[group] ?? {});
        }

        expect(packageJson.overrides?.['@speleodb/map-core']).toBe(packageJson.dependencies?.['@speleodb/map-core']);
        expect(lock.overrides).toEqual(packageJson.overrides);

        for (const [packagePath, lockedPackage] of Object.entries(lock.packages)) {
            if (packagePath === 'maplibre-gl' || packagePath.endsWith('/maplibre-gl')) {
                expect(packageJson.dependencies?.['maplibre-gl'])
                    .toBe('github:DEKHTIARJonathan/maplibre-gl-js#hotpatch');
                const revision = lockedPackage[0].match(/^maplibre-gl@github:DEKHTIARJonathan\/maplibre-gl-js#([a-f0-9]{7,40})$/)?.[1];
                expect(revision, `Unpinned MapLibre fork revision for ${packagePath}`).toBeDefined();
                expect(lockedPackage[1]).toBeTypeOf('object');
                expect(lockedPackage[1]).toHaveProperty('dependencies');
                expect(lockedPackage[2]).toBe(`DEKHTIARJonathan-maplibre-gl-js-${revision}`);
                expect(lockedPackage[3], `Missing fork archive integrity for ${packagePath}`).toMatch(/^sha512-/);
                continue;
            }
            const packageName = ['@speleodb/api', '@speleodb/map-core', '@speleodb/map-viewer'].find(name => (
                packagePath === name || packagePath.endsWith(`/${name}`)
            ));
            if (packageName) {
                const declaration = packageJson.dependencies?.[packageName];
                expect(declaration).toMatch(/^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/);
                expect(lockedPackage[0], packagePath).toBe(`${packageName}@${declaration}`);
            }
            expect(lockedPackage[0], packagePath).toMatch(/@\d+\.\d+\.\d+/);
            expect(typeof lockedPackage[1], `Unexpected non-registry source for ${packagePath}`).toBe('string');
            if (typeof lockedPackage[2] !== 'object' || !lockedPackage[2].bundled) {
                expect(lockedPackage[3], `Missing integrity for ${packagePath}`).toMatch(/^sha512-/);
            }
        }
    });

    it.each([
        { description: 'exact npm releases', replacement: undefined, override: undefined, status: 0 },
        { description: 'local paths', replacement: 'file:./packages/map-core', override: undefined, status: 1 },
        { description: 'floating branches', replacement: 'git+https://github.com/OpenSpeleo/SpeleoDB-TS-MapCore.git#master', override: undefined, status: 1 },
        { description: 'Git revisions', replacement: `git+https://github.com/OpenSpeleo/SpeleoDB-TS-MapCore.git#${'a'.repeat(40)}`, override: undefined, status: 1 },
        { description: 'version ranges', replacement: '^0.1.0', override: undefined, status: 1 },
        { description: 'distribution tags', replacement: 'latest', override: undefined, status: 1 },
        { description: 'prereleases', replacement: '0.1.0-beta.1', override: undefined, status: 1 },
        { description: 'noncanonical versions', replacement: '00.1.0', override: undefined, status: 1 },
        { description: 'a missing version', replacement: '', override: undefined, status: 1 },
        { description: 'a mismatched core override', replacement: undefined, override: '^0.1.0', status: 1 },
    ])('checks shared-package release pins for $description', ({ replacement, override, status }) => {
        const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'speleodb-package-pins-'));
        try {
            const dependencies = { ...packageJson.dependencies };
            if (replacement !== undefined) dependencies['@speleodb/map-core'] = replacement;
            fs.mkdirSync(path.join(directory, 'scripts'));
            const script = path.join(directory, 'scripts/check-shared-package-pins.ts');
            fs.writeFileSync(script, read('scripts/check-shared-package-pins.ts'));
            fs.writeFileSync(path.join(directory, 'package.json'), JSON.stringify({
                dependencies,
                overrides: { '@speleodb/map-core': override ?? dependencies['@speleodb/map-core'] },
            }));
            const result = spawnSync('bun', [script], {
                cwd: directory,
                encoding: 'utf8',
                timeout: 5000,
            });
            expect(result.error).toBeUndefined();
            expect(result.status).toBe(status);
            if (status === 0) expect(result.stderr).toBe('');
            else expect(result.stderr).toMatch(/exact stable npm version|override must exactly match/);
        } finally {
            fs.rmSync(directory, { recursive: true, force: true });
        }
    });

    it('explicitly authorizes only the existing native installation scripts', () => {
        const trusted = packageJson.trustedDependencies;

        expect(trusted).toEqual(['esbuild', 'fsevents']);
        expect([...lock.trustedDependencies].sort()).toEqual(trusted.filter(packageName => lock.packages[packageName]).sort());
        for (const packageName of lock.trustedDependencies) {
            expect(lock.packages[packageName]).toBeDefined();
        }

        const installed = installedPackages(path.join(ROOT, 'node_modules'));
        const installedNames = new Set(installed.map(manifest => manifest.name));
        for (const name of Object.keys(packageJson.dependencies ?? {})) {
            expect(installedNames.has(name), `Missing installed dependency ${name}`).toBe(true);
        }
        for (const manifest of installed) {
            if (INSTALL_SCRIPT_NAMES.some(script => manifest.scripts?.[script])) {
                expect(trusted, `Unreviewed installation script in ${manifest.name}`).toContain(manifest.name);
            }
        }
    });
});
