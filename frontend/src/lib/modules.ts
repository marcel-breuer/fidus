import type { ModuleEntry } from '#lib/api/types.ts';

export function isModuleEnabled(modules: readonly Pick<ModuleEntry, 'key'>[], key: string): boolean {
	return modules.some((module) => module.key === key);
}
