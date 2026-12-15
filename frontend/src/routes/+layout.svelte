<script lang="ts">
	import '../app.css';
	import { goto, invalidateAll } from '$app/navigation';
	import { page } from '$app/state';
	import { logout, logoutAll } from '#lib/api/client.ts';
	import { LOCALES, LOCALE_COOKIE, type Locale } from '#lib/i18n/index.ts';
	import { getT, provideT } from '#lib/i18n/context.ts';
	import { Button } from '#lib/components/ui/button/index.ts';
	import { Label } from '#lib/components/ui/label/index.ts';
	import * as Select from '#lib/components/ui/select/index.ts';
	import * as SidebarUi from '#lib/components/ui/sidebar/index.ts';
	import Sidebar from '#lib/components/app/Sidebar.svelte';
	import ReminderBanner from '#lib/components/app/ReminderBanner.svelte';
	import RoutineRunBanner from '#lib/components/app/RoutineRunBanner.svelte';
	import CommandPalette from '#lib/command/CommandPalette.svelte';
	import { isCommandPaletteShortcut } from '#lib/command/shortcut.ts';
	import { availableKeyboardShortcuts, isKeyboardHelpShortcut, isPlainShortcut, platformIsMac, shortcutText, shouldIgnoreShortcutTarget } from '#lib/command/keyboard-shortcuts.ts';
	import * as Dialog from '#lib/components/ui/dialog/index.ts';

	let { data, children } = $props();
	provideT(() => data.locale);
	const t = getT();
	const languageId = 'language-select';
	let paletteOpen = $state(false);
	let keyboardHelpOpen = $state(false);
	let waitingForGo = false;
	let navigationTimer: ReturnType<typeof setTimeout> | undefined;
	const isMac = typeof navigator !== 'undefined' && platformIsMac(navigator.platform);
	const shortcuts = $derived(availableKeyboardShortcuts(data.modules, page.url.pathname));

	function shortcutTitle(id: string): string {
		const shortcut = shortcuts.find((item) => item.id === id);
		return shortcut ? t('keyboard.shortcutHint', { keys: shortcutText(shortcut, isMac) }) : '';
	}

	function navigateToModule(key: string) {
		const module = data.modules.find((item) => item.key === key);
		if (module) void goto(module.route);
	}

	function navigateByShortcut(id: string) {
		const shortcut = shortcuts.find((item) => item.id === id);
		if (!shortcut) return;
		if (shortcut.module) navigateToModule(shortcut.module);
		else if (id === 'navigate.settings') void goto('/settings');
	}

	function clearNavigationSequence() {
		waitingForGo = false;
		if (navigationTimer) clearTimeout(navigationTimer);
		navigationTimer = undefined;
	}

	function handleGlobalShortcut(event: KeyboardEvent) {
		if (!data.user) return;
		const paletteShortcut = isCommandPaletteShortcut(event, true);
		if (shouldIgnoreShortcutTarget(event.target, paletteShortcut)) return;
		if (paletteShortcut) {
			event.preventDefault();
			paletteOpen = !paletteOpen;
			return;
		}
		const helpShortcut = shortcuts.find((item) => item.id === 'help');
		if (helpShortcut && isKeyboardHelpShortcut(event)) {
			event.preventDefault();
			keyboardHelpOpen = true;
			return;
		}
		if (!isPlainShortcut(event)) return;
		const navigationPrefix = shortcuts.find((item) => item.id.startsWith('navigate.') && item.keys.length === 2)?.keys[0];
		if (waitingForGo) {
			clearNavigationSequence();
			const destination = shortcuts.find((item) => item.id.startsWith('navigate.') && item.keys.length === 2 && item.keys[0] === navigationPrefix && item.keys[1] === event.key.toLowerCase());
			if (destination) {
				event.preventDefault();
				navigateByShortcut(destination.id);
			}
			return;
		}
		if (navigationPrefix && event.key.toLowerCase() === navigationPrefix) {
			waitingForGo = true;
			navigationTimer = setTimeout(clearNavigationSequence, 1200);
			event.preventDefault();
			return;
		}
		const searchShortcut = shortcuts.find((item) => item.id === 'action.search');
		if (searchShortcut && event.key === searchShortcut.keys[0]) {
			const path = page.url.pathname;
			const focusTarget = path.startsWith('/chat')
				? document.getElementById('chat-composer')
				: path.startsWith('/files') ? document.getElementById('knowledge-search') : null;
			event.preventDefault();
			if (focusTarget instanceof HTMLElement) focusTarget.focus();
			else paletteOpen = true;
			return;
		}
		if (shortcuts.some((item) => item.id === 'action.new' && item.keys[0] === event.key.toLowerCase())) {
			const path = page.url.pathname;
			if ((path === '/chat' || (path !== '/chat/audit' && /^\/chat\/[^/]+$/.test(path))) && data.modules.some((module) => module.key === 'chat')) {
				document.querySelector<HTMLButtonElement>('[data-shortcut="chat-new"]')?.click();
			} else if (path.startsWith('/tasks') && data.modules.some((module) => module.key === 'tasks')) {
				document.getElementById('task-title')?.focus();
			} else if (path.startsWith('/files') && data.modules.some((module) => module.key === 'files')) {
				document.getElementById('file-picker')?.click();
			} else if (path.startsWith('/routines') && data.modules.some((module) => module.key === 'routines')) {
				document.getElementById('routine-name')?.focus();
			} else return;
			event.preventDefault();
		}
	}

	async function signOut() {
		await logout();
		await goto('/login', { invalidateAll: true });
	}

	async function signOutEverywhere() {
		await logoutAll();
		await goto('/login', { invalidateAll: true });
	}

	async function setLocale(locale: Locale) {
		document.cookie = `${LOCALE_COOKIE}=${locale}; path=/; max-age=31536000; samesite=lax`;
		await invalidateAll();
	}
</script>

<svelte:window onkeydown={handleGlobalShortcut} />

{#if data.user}
	<a class="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-md focus:bg-background focus:p-3 focus:text-foreground focus:ring-2 focus:ring-ring" href="#main-content">{t('nav.skipToContent')}</a>
	<CommandPalette bind:open={paletteOpen} modules={data.modules} isAdmin={data.user.role === 'admin'} locale={data.locale} currentPath={page.url.pathname} {setLocale} />
	<Dialog.Root bind:open={keyboardHelpOpen}>
		<Dialog.Content class="glass-dialog border-(--glass-rim) bg-(--glass-panel)" closeLabel={t('common.close')}>
			<Dialog.Header>
				<Dialog.Title>{t('keyboard.helpTitle')}</Dialog.Title>
				<Dialog.Description>{t('keyboard.helpDescription')}</Dialog.Description>
			</Dialog.Header>
			<table class="w-full text-left text-sm">
				<thead><tr><th scope="col" class="p-2">{t('keyboard.shortcut')}</th><th scope="col" class="p-2">{t('keyboard.action')}</th></tr></thead>
				<tbody>
					{#each shortcuts as shortcut (shortcut.id)}
						<tr class="border-t border-border/50">
							<td class="p-2 font-mono">{shortcutText(shortcut, isMac)}</td>
							<td class="p-2">{shortcut.id.startsWith('navigate.') ? t('keyboard.navigate', { page: t(shortcut.label) }) : t(shortcut.id === 'palette' ? 'keyboard.palette' : shortcut.label)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</Dialog.Content>
	</Dialog.Root>
	<SidebarUi.Provider>
		<SidebarUi.Root variant="floating" title={t('app.name')} description={t('nav.primary')} closeLabel={t('nav.open')}>
			<SidebarUi.Header class="p-5 pb-0">
				<p class="mx-3 my-0 text-[1.1rem] font-bold">{t('app.name')}</p>
				<Button type="button" variant="ghost" title={shortcutTitle('help')} onclick={() => keyboardHelpOpen = true}>{t('keyboard.helpTitle')}</Button>
			</SidebarUi.Header>
			<SidebarUi.Content class="px-3.5 py-5">
				<Sidebar modules={data.modules} current={page.url.pathname} admin={data.user.role === 'admin'} />
			</SidebarUi.Content>
			<SidebarUi.Footer class="gap-2.5 p-3.5">
				<p class="m-0 text-[0.8rem] text-muted-foreground [overflow-wrap:anywhere]">{t('nav.signedInAs', { email: data.user.email })}</p>
				<div class="grid gap-1">
					<Label for={languageId} class="text-[0.8rem] font-normal">{t('nav.language')}</Label>
					<Select.Root type="single" value={data.locale} onValueChange={(value) => setLocale(value as Locale)}>
						<Select.Trigger id={languageId} class="w-full">{t(`language.${data.locale}`)}</Select.Trigger>
						<Select.Content>
							{#each LOCALES as locale}
								<Select.Item value={locale} label={t(`language.${locale}`)} />
							{/each}
						</Select.Content>
					</Select.Root>
				</div>
				<div class="grid grid-cols-2 gap-2">
					<Button variant="outline" class="h-auto whitespace-normal py-2" onclick={signOut}>{t('nav.logout')}</Button>
					<Button variant="outline" class="h-auto whitespace-normal py-2" onclick={signOutEverywhere}>{t('nav.logoutAll')}</Button>
				</div>
			</SidebarUi.Footer>
		</SidebarUi.Root>
		<div class="flex min-w-0 flex-1 flex-col">
			<header class="flex items-center gap-2 px-3 pt-3 md:hidden">
				<SidebarUi.Trigger class="size-11" aria-label={t('nav.open')} />
				<p class="m-0 font-bold">{t('app.name')}</p>
				<Button type="button" variant="ghost" class="ml-auto" title={shortcutTitle('help')} onclick={() => keyboardHelpOpen = true}>{t('keyboard.helpTitle')}</Button>
			</header>
			<main id="main-content" tabindex="-1" class="min-w-0 p-6 md:py-9 md:pr-9 md:pl-6">
				{#if data.modules.some((module) => module.key === 'tasks')}
					<ReminderBanner enabled={true} />
				{/if}
				{#if data.modules.some((module) => module.key === 'routines')}
					<RoutineRunBanner enabled={true} />
				{/if}
				{@render children()}
			</main>
		</div>
	</SidebarUi.Provider>
{:else}
	{@render children()}
{/if}
