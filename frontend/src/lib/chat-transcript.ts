export const MAX_CHAT_MESSAGE_LENGTH = 20_000;

const TRANSCRIPT_PREFILL_KEY = 'chat-transcript-prefill';

export function shouldShowTranscriptShortened(draft: string, shortened: boolean): boolean {
	return shortened && draft.length > 0;
}

export function storeTranscriptPrefill(storage: Pick<Storage, 'setItem'>, transcript: string): void {
	storage.setItem(TRANSCRIPT_PREFILL_KEY, transcript);
}

export function takeTranscriptPrefill(
	storage: Pick<Storage, 'getItem' | 'removeItem'>
): { text: string; shortened: boolean } | null {
	const transcript = storage.getItem(TRANSCRIPT_PREFILL_KEY);
	if (transcript === null) return null;
	storage.removeItem(TRANSCRIPT_PREFILL_KEY);
	let text = transcript.slice(0, MAX_CHAT_MESSAGE_LENGTH);
	const last = text.charCodeAt(text.length - 1);
	if (last >= 0xd800 && last <= 0xdbff) text = text.slice(0, -1);
	return {
		text,
		shortened: transcript.length > MAX_CHAT_MESSAGE_LENGTH
	};
}
