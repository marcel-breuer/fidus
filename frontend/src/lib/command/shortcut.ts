export function isCommandPaletteShortcut(
	event: Pick<KeyboardEvent, 'key' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>,
	authenticated: boolean
): boolean {
	return (
		authenticated &&
		!event.altKey &&
		!event.shiftKey &&
		(event.metaKey || event.ctrlKey) &&
		event.key.toLowerCase() === 'k'
	);
}
