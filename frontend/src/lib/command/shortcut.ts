import { KEYBOARD_SHORTCUTS } from './keyboard-shortcuts.ts';

export function isCommandPaletteShortcut(
	event: Pick<KeyboardEvent, 'key' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>,
	authenticated: boolean
): boolean {
	const shortcut = KEYBOARD_SHORTCUTS.find(({ id }) => id === 'palette');
	const key = shortcut?.keys.at(-1)?.toLowerCase();
	const usesModifier = shortcut?.keys.includes('mod') ?? false;
	return (
		authenticated &&
		!event.altKey &&
		!event.shiftKey &&
		usesModifier &&
		(event.metaKey || event.ctrlKey) &&
		event.key.toLowerCase() === key
	);
}
