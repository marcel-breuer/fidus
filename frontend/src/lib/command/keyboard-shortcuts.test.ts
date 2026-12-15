import { describe, expect, it } from 'vitest';
import { availableKeyboardShortcuts, isChatStopShortcut, isKeyboardHelpShortcut, isPlainShortcut, isShortcutBlockedTarget, isTypingTarget, keyboardListAction, KEYBOARD_SHORTCUTS, platformIsMac, shouldIgnoreShortcutTarget, shortcutForPaletteAction, shortcutText } from './keyboard-shortcuts';

describe('keyboard shortcut registry', () => {
	it('filters module routes according to enabled modules', () => {
		const shortcuts = availableKeyboardShortcuts([{ key: 'chat' }, { key: 'tasks' }]);
		expect(shortcuts.map(({ id }) => id)).toContain('navigate.chat');
		expect(shortcuts.map(({ id }) => id)).toContain('navigate.tasks');
		expect(shortcuts.map(({ id }) => id)).not.toContain('navigate.files');
		expect(shortcuts.map(({ id }) => id)).toContain('navigate.settings');
	});

	it('uses every unique registered shortcut in the help list', () => {
		const allModules = ['chat', 'audio', 'files', 'tasks', 'routines'].map((key) => ({ key }));
		const available = availableKeyboardShortcuts(allModules, '/chat');
		expect(available.map(({ id }) => id)).toEqual(KEYBOARD_SHORTCUTS.map(({ id }) => id));
		expect(new Set(KEYBOARD_SHORTCUTS.map(({ keys }) => keys.join(' '))).size).toBe(KEYBOARD_SHORTCUTS.length);
		expect(availableKeyboardShortcuts(allModules, '/chat/audit').map(({ id }) => id)).not.toContain('action.new');
	});

	it('keeps global key bindings free of browser modifier shortcuts', () => {
		expect(isPlainShortcut({ metaKey: false, ctrlKey: false, altKey: false, shiftKey: false })).toBe(true);
		expect(isPlainShortcut({ metaKey: true, ctrlKey: false, altKey: false, shiftKey: false })).toBe(false);
		expect(isPlainShortcut({ metaKey: false, ctrlKey: true, altKey: false, shiftKey: false })).toBe(false);
		expect(isPlainShortcut({ metaKey: false, ctrlKey: false, altKey: true, shiftKey: false })).toBe(false);
		expect(isPlainShortcut({ metaKey: false, ctrlKey: false, altKey: false, shiftKey: true })).toBe(false);
	});

	it('displays the palette shortcut using the platform modifier', () => {
		const palette = availableKeyboardShortcuts([]).find(({ id }) => id === 'palette');
		expect(palette).toBeDefined();
		expect(shortcutText(palette!, true)).toBe('⌘ K');
		expect(shortcutText(palette!, false)).toBe('Ctrl K');
		expect(platformIsMac('MacIntel')).toBe(true);
		expect(platformIsMac('Win32')).toBe(false);
	});

	it('shows the new-item hint in the palette only on the matching page', () => {
		expect(shortcutForPaletteAction('chat.new', '/chat')?.id).toBe('action.new');
		expect(shortcutForPaletteAction('tasks.new', '/tasks')?.id).toBe('action.new');
		expect(shortcutForPaletteAction('files.upload', '/files')?.id).toBe('action.new');
		expect(shortcutForPaletteAction('chat.new', '/settings')).toBeUndefined();
	});

	it('identifies inputs, textareas and editable content as typing targets', () => {
		const target = (matches: boolean) => ({ closest: () => matches ? {} : null }) as unknown as EventTarget;
		const input = target(true);
		const textarea = target(true);
		const editable = target(true);
		const button = target(false);
		expect(isTypingTarget(input)).toBe(true);
		expect(isShortcutBlockedTarget(input)).toBe(true);
		expect(isTypingTarget(textarea)).toBe(true);
		expect(isShortcutBlockedTarget(textarea)).toBe(true);
		expect(isTypingTarget(editable)).toBe(true);
		expect(isShortcutBlockedTarget(editable)).toBe(true);
		expect(isTypingTarget(button)).toBe(false);
		expect(isShortcutBlockedTarget(button)).toBe(false);
		expect(isTypingTarget(null)).toBe(false);
	});

	it('allows the modifier palette shortcut in typing fields and dialogs while blocking plain shortcuts', () => {
		const blockedTarget = (selector: string) => ({ closest: (query: string) => query === selector ? {} : null }) as unknown as EventTarget;
		const input = blockedTarget('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"]');
		const dialog = blockedTarget('[role="dialog"], [data-command-root]');
		expect(shouldIgnoreShortcutTarget(input, true)).toBe(false);
		expect(shouldIgnoreShortcutTarget(dialog, true)).toBe(false);
		expect(shouldIgnoreShortcutTarget(input, false)).toBe(true);
		expect(shouldIgnoreShortcutTarget(dialog, false)).toBe(true);
	});

	it('recognizes Shift+/ as the help key and blocks Escape chat stop in dialogs', () => {
		const keyEvent = (overrides: Partial<KeyboardEvent> = {}) => ({ key: '?', metaKey: false, ctrlKey: false, altKey: false, shiftKey: true, target: null, ...overrides });
		const dialog = { closest: (selector: string) => selector === '[role="dialog"], [data-command-root]' ? {} : null } as unknown as EventTarget;
		expect(isKeyboardHelpShortcut(keyEvent())).toBe(true);
		expect(isKeyboardHelpShortcut(keyEvent({ key: '/', shiftKey: true }))).toBe(false);
		expect(isKeyboardHelpShortcut(keyEvent({ ctrlKey: true }))).toBe(false);
		expect(isChatStopShortcut({ key: 'Escape', target: dialog }, true)).toBe(false);
		expect(isChatStopShortcut({ key: 'Escape', target: null }, true)).toBe(true);
		expect(isChatStopShortcut({ key: 'Escape', target: null }, false)).toBe(false);
	});

	it('wraps arrow navigation and maps Enter and Delete to list actions', () => {
		expect(keyboardListAction('ArrowDown', 1, 3)).toEqual({ focusIndex: 2 });
		expect(keyboardListAction('ArrowDown', 2, 3)).toEqual({ focusIndex: 0 });
		expect(keyboardListAction('ArrowUp', 0, 3)).toEqual({ focusIndex: 2 });
		expect(keyboardListAction('Home', 2, 3)).toEqual({ focusIndex: 0 });
		expect(keyboardListAction('End', 0, 3)).toEqual({ focusIndex: 2 });
		expect(keyboardListAction('Enter', 1, 3)).toEqual({ type: 'open' });
		expect(keyboardListAction('Delete', 1, 3)).toEqual({ type: 'delete' });
		expect(keyboardListAction('Delete', -1, 3)).toBeUndefined();
		expect(keyboardListAction('ArrowDown', 0, 0)).toBeUndefined();
	});
});
