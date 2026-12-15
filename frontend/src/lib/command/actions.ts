import type { ModuleEntry } from '#lib/api/types.ts';
import type { MessageKey } from '#lib/i18n/index.ts';

export type PaletteActionId =
	| 'navigate.chat'
	| 'navigate.files'
	| 'navigate.tasks'
	| 'navigate.audio'
	| 'navigate.routines'
	| 'navigate.settings'
	| 'navigate.tokens'
	| 'navigate.usage'
	| 'navigate.admin'
	| 'chat.new'
	| 'tasks.new'
	| 'files.upload'
	| 'chat.dictate'
	| 'routines.run'
	| 'language.switch'
	| 'auth.signOut';

export type PaletteAction = {
	id: PaletteActionId;
	label: MessageKey;
	module?: string;
};

export const PALETTE_ACTIONS: readonly PaletteAction[] = [
	{ id: 'navigate.chat', label: 'modules.chat', module: 'chat' },
	{ id: 'navigate.files', label: 'modules.files', module: 'files' },
	{ id: 'navigate.tasks', label: 'modules.tasks', module: 'tasks' },
	{ id: 'navigate.audio', label: 'modules.audio', module: 'audio' },
	{ id: 'navigate.routines', label: 'modules.routines', module: 'routines' },
	{ id: 'navigate.settings', label: 'nav.settings' },
	{ id: 'navigate.tokens', label: 'nav.tokens' },
	{ id: 'navigate.usage', label: 'nav.usage' },
	{ id: 'navigate.admin', label: 'nav.admin' },
	{ id: 'chat.new', label: 'palette.newChat', module: 'chat' },
	{ id: 'tasks.new', label: 'palette.newTask', module: 'tasks' },
	{ id: 'files.upload', label: 'palette.uploadFile', module: 'files' },
	{ id: 'chat.dictate', label: 'palette.startDictation', module: 'chat' },
	{ id: 'routines.run', label: 'palette.runRoutine', module: 'routines' },
	{ id: 'language.switch', label: 'palette.switchLanguage' },
	{ id: 'auth.signOut', label: 'nav.logout' }
];

export function availablePaletteActions(modules: ModuleEntry[], isAdmin: boolean): PaletteAction[] {
	const enabled = new Set(modules.map((module) => module.key));
	return PALETTE_ACTIONS.filter((action) => {
		if (action.id === 'navigate.admin') return isAdmin;
		return !action.module || enabled.has(action.module);
	});
}
