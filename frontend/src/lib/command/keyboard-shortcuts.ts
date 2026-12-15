import type { ModuleEntry } from '#lib/api/types.ts';
import type { MessageKey } from '#lib/i18n/index.ts';

export type Shortcut = {
	id: string;
	label: MessageKey;
	keys: readonly string[];
	module?: string;
	modulesAny?: readonly string[];
	pages?: readonly string[];
	paletteActions?: readonly string[];
};

export const KEYBOARD_SHORTCUTS: readonly Shortcut[] = [
	{ id: 'navigate.chat', label: 'modules.chat', keys: ['g', 'c'], module: 'chat', paletteActions: ['navigate.chat'] },
	{ id: 'navigate.audio', label: 'modules.audio', keys: ['g', 'a'], module: 'audio', paletteActions: ['navigate.audio'] },
	{ id: 'navigate.files', label: 'modules.files', keys: ['g', 'f'], module: 'files', paletteActions: ['navigate.files'] },
	{ id: 'navigate.tasks', label: 'modules.tasks', keys: ['g', 't'], module: 'tasks', paletteActions: ['navigate.tasks'] },
	{ id: 'navigate.routines', label: 'modules.routines', keys: ['g', 'r'], module: 'routines', paletteActions: ['navigate.routines'] },
	{ id: 'navigate.settings', label: 'nav.settings', keys: ['g', 's'], paletteActions: ['navigate.settings'] },
	{ id: 'action.new', label: 'keyboard.new', keys: ['n'], modulesAny: ['chat', 'tasks', 'files', 'routines'], pages: ['chat', 'tasks', 'files', 'routines'], paletteActions: ['chat.new', 'tasks.new', 'files.upload'] },
	{ id: 'action.search', label: 'keyboard.search', keys: ['/'] },
	{ id: 'help', label: 'keyboard.help', keys: ['?'] },
	{ id: 'palette', label: 'palette.title', keys: ['mod', 'k'] },
	{ id: 'chat.stop', label: 'chat.stop', keys: ['Escape'], module: 'chat', pages: ['chat'] }
];

function keyboardPageContext(pathname: string): string | undefined {
	return pathname === '/chat' || (pathname !== '/chat/audit' && /^\/chat\/[^/]+$/.test(pathname)) ? 'chat'
		: pathname === '/files' ? 'files'
		: pathname === '/tasks' ? 'tasks'
		: pathname === '/routines' ? 'routines'
		: undefined;
}

export function availableKeyboardShortcuts(modules: readonly Pick<ModuleEntry, 'key'>[], pathname = ''): Shortcut[] {
	const enabled = new Set(modules.map(({ key }) => key));
	const context = keyboardPageContext(pathname);
	return KEYBOARD_SHORTCUTS.filter((shortcut) =>
		(!shortcut.module || enabled.has(shortcut.module)) &&
		(!shortcut.modulesAny || shortcut.modulesAny.some((key) => enabled.has(key))) &&
		(!shortcut.pages || (context !== undefined && shortcut.pages.includes(context)))
	);
}

export function shortcutForPaletteAction(actionId: string, pathname?: string): Shortcut | undefined {
	const shortcut = KEYBOARD_SHORTCUTS.find((item) => item.paletteActions?.includes(actionId));
	const contexts: Record<string, string> = { 'chat.new': 'chat', 'tasks.new': 'tasks', 'files.upload': 'files' };
	if (pathname !== undefined && contexts[actionId] && keyboardPageContext(pathname) !== contexts[actionId]) return undefined;
	return shortcut;
}

export function isTypingTarget(target: EventTarget | null): boolean {
	if (!target || typeof target !== 'object' || typeof (target as Element).closest !== 'function') return false;
	return Boolean((target as Element).closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"]'));
}

export function isShortcutBlockedTarget(target: EventTarget | null): boolean {
	if (!target || typeof target !== 'object' || typeof (target as Element).closest !== 'function') return false;
	return isTypingTarget(target) || Boolean((target as Element).closest('[role="dialog"], [data-command-root]'));
}

export function shouldIgnoreShortcutTarget(target: EventTarget | null, isModifierShortcut: boolean): boolean {
	return !isModifierShortcut && isShortcutBlockedTarget(target);
}

export function isKeyboardHelpShortcut(event: Pick<KeyboardEvent, 'key' | 'metaKey' | 'ctrlKey' | 'altKey'>): boolean {
	return event.key === '?' && !event.metaKey && !event.ctrlKey && !event.altKey;
}

export function isChatStopShortcut(event: Pick<KeyboardEvent, 'key' | 'target'>, streaming: boolean): boolean {
	return streaming && event.key === 'Escape' && !isShortcutBlockedTarget(event.target);
}

export function isPlainShortcut(event: Pick<KeyboardEvent, 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>): boolean {
	return !event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey;
}

export function shortcutText(shortcut: Shortcut, isMac: boolean): string {
	return shortcut.keys.map((key) => key === 'mod' ? (isMac ? '⌘' : 'Ctrl') : key.length === 1 ? key.toUpperCase() : key).join(' ');
}

export function platformIsMac(platform: string): boolean {
	return /Mac|iPhone|iPad|iPod/i.test(platform);
}

export type KeyboardListAction = { focusIndex: number } | { type: 'open' | 'delete' };

export function keyboardListAction(key: string, index: number, itemCount: number): KeyboardListAction | undefined {
	if (itemCount < 1 || index < 0 || index >= itemCount) return undefined;
	if (key === 'Home') return { focusIndex: 0 };
	if (key === 'End') return { focusIndex: itemCount - 1 };
	if (key === 'ArrowDown') return { focusIndex: (index + 1) % itemCount };
	if (key === 'ArrowUp') return { focusIndex: (index - 1 + itemCount) % itemCount };
	if (key === 'Enter') return { type: 'open' };
	if (key === 'Delete') return { type: 'delete' };
	return undefined;
}

export function handleKeyboardListKeydown(
	event: KeyboardEvent,
	requestDelete?: (item: HTMLElement) => void
): void {
	if (isTypingTarget(event.target)) return;
	const list = (event.currentTarget as HTMLElement).closest<HTMLElement>('[data-keyboard-list]');
	if (!list) return;
	const items = Array.from(list.querySelectorAll<HTMLElement>('[data-keyboard-item]'));
	const current = (event.target as Element | null)?.closest<HTMLElement>('[data-keyboard-item]');
	if (!current || !items.includes(current)) return;
	const index = items.indexOf(current);
	const action = keyboardListAction(event.key, index, items.length);
	if (!action) return;
	if ('focusIndex' in action) {
		event.preventDefault();
		items[action.focusIndex]?.focus();
		return;
	}
	if (action.type === 'open') {
		const openAction = current.matches('[data-keyboard-open]')
			? current
			: current.querySelector<HTMLElement>('[data-keyboard-open]');
		if (openAction) {
			event.preventDefault();
			openAction.click();
		}
		return;
	}
	if (action.type === 'delete' && requestDelete) {
		event.preventDefault();
		requestDelete(current);
	}
}

