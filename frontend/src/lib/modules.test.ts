import { describe, expect, it } from 'vitest';
import { isModuleEnabled } from './modules';

describe('isModuleEnabled', () => {
	it('returns true when the module is enabled', () => {
		expect(isModuleEnabled([{ key: 'chat' }], 'chat')).toBe(true);
	});

	it('returns false when the module is disabled', () => {
		expect(isModuleEnabled([{ key: 'audio' }], 'chat')).toBe(false);
	});
});
