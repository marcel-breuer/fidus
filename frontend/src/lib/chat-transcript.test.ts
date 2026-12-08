import { describe, expect, it } from 'vitest';
import { MAX_CHAT_MESSAGE_LENGTH, shouldShowTranscriptShortened, storeTranscriptPrefill, takeTranscriptPrefill } from './chat-transcript';

function memoryStorage(): Storage {
	const values = new Map<string, string>();
	return {
		setItem: (key, value) => values.set(key, String(value)),
		getItem: (key) => values.get(key) ?? null,
		removeItem: (key) => { values.delete(key); },
		clear: () => values.clear(),
		key: (index) => [...values.keys()][index] ?? null,
		get length() { return values.size; }
	} as Storage;
}

describe('chat transcript handoff', () => {
	it('hides the shortened notice when its draft is cleared', () => {
		expect(shouldShowTranscriptShortened('', true)).toBe(false);
		expect(shouldShowTranscriptShortened('Transcript', true)).toBe(true);
	});

	it('prefills the complete transcript once', () => {
		const storage = memoryStorage();
		storeTranscriptPrefill(storage, 'Meeting notes');

		expect(takeTranscriptPrefill(storage)).toEqual({ text: 'Meeting notes', shortened: false });
		expect(takeTranscriptPrefill(storage)).toBeNull();
	});

	it('truncates the transcript to the composer limit', () => {
		const storage = memoryStorage();
		storeTranscriptPrefill(storage, 'a'.repeat(MAX_CHAT_MESSAGE_LENGTH + 1));

		expect(takeTranscriptPrefill(storage)).toEqual({
			text: 'a'.repeat(MAX_CHAT_MESSAGE_LENGTH),
			shortened: true
		});
	});

	it('does not split a Unicode character at the composer limit', () => {
		const storage = memoryStorage();
		storeTranscriptPrefill(storage, `${'a'.repeat(MAX_CHAT_MESSAGE_LENGTH - 1)}😀`);

		expect(takeTranscriptPrefill(storage)).toEqual({
			text: 'a'.repeat(MAX_CHAT_MESSAGE_LENGTH - 1),
			shortened: true
		});
	});
});
