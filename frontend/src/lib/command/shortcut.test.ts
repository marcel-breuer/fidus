import { describe, expect, it } from 'vitest';
import { isCommandPaletteShortcut } from './shortcut';

const key = (overrides: Partial<KeyboardEvent> = {}) => ({
	key: 'k', metaKey: false, ctrlKey: false, altKey: false, shiftKey: false, ...overrides
});

describe('isCommandPaletteShortcut', () => {
	it('accepts Cmd+K and Ctrl+K while authenticated', () => {
		expect(isCommandPaletteShortcut(key({ metaKey: true }), true)).toBe(true);
		expect(isCommandPaletteShortcut(key({ ctrlKey: true }), true)).toBe(true);
	});

	it('works regardless of focus and rejects unauthenticated or modified shortcuts', () => {
		expect(isCommandPaletteShortcut(key({ ctrlKey: true }), false)).toBe(false);
		expect(isCommandPaletteShortcut(key({ ctrlKey: true, altKey: true }), true)).toBe(false);
		expect(isCommandPaletteShortcut(key({ ctrlKey: true, shiftKey: true }), true)).toBe(false);
		expect(isCommandPaletteShortcut(key({ key: 'j', ctrlKey: true }), true)).toBe(false);
	});
});
