import { describe, expect, it } from 'vitest';
import type { ModuleEntry } from '#lib/api/types.ts';
import { availablePaletteActions } from './actions';

const modules = (keys: string[]) => keys.map((key) => ({ key } as ModuleEntry));

describe('availablePaletteActions', () => {
	it('hides navigation and actions for disabled modules', () => {
		const actions = availablePaletteActions(modules(['chat']), false);
		expect(actions.map((action) => action.id)).toContain('chat.new');
		expect(actions.map((action) => action.id)).not.toContain('files.upload');
		expect(actions.map((action) => action.id)).not.toContain('navigate.tasks');
		expect(actions.map((action) => action.id)).not.toContain('navigate.admin');
	});

	it('includes the admin page only for administrators', () => {
		expect(availablePaletteActions([], true).map((action) => action.id)).toContain('navigate.admin');
		expect(availablePaletteActions([], false).map((action) => action.id)).not.toContain('navigate.admin');
	});
});
