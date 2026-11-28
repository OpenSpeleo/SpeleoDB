import type { CompilerOptions } from '@typescript/native/unstable/async';
export interface DependencyGroups {
    dependencies?: Record<string, string>;
    devDependencies?: Record<string, string>;
    optionalDependencies?: Record<string, string>;
}
export interface PackageManifest extends DependencyGroups {
    name: string;
    packageManager: string;
    engines: { bun: string };
    trustedDependencies: string[];
    scripts?: Record<string, string>;
    overrides?: Record<string, string>;
}
export interface BunLock {
    workspaces: { '': DependencyGroups };
    overrides?: Record<string, string>;
    packages: Record<string,
        [string, string, { bundled?: boolean }, string?]
        | [string, { dependencies?: Record<string, string> }, string, string]
    >;
    trustedDependencies: string[];
}
export interface SetupBunStep { uses: string; with: { 'bun-version-file': string; 'bun-version'?: string } }
export interface RailpackRecipe { packages: { bun?: string }; steps: { build: { commands: { cmd: string }[] } } }
export interface CompilerConfiguration {
    extends?: string;
    files: string[];
    include: string[];
    references: { path: string }[];
    compilerOptions: Omit<CompilerOptions, 'module' | 'moduleResolution' | 'moduleDetection' | 'target'> & {
        module?: string;
        moduleResolution?: string;
        moduleDetection?: string;
        target?: string;
        types: string[];
        lib: string[];
        tsBuildInfoFile: string;
    };
}
