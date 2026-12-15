<script lang="ts">
	import { goto } from '$app/navigation';
	import { logout } from '#lib/api/client.ts';
	import { createConversation } from '#lib/api/chat.ts';
	import { runRoutineNow, getRoutines } from '#lib/api/routines.ts';
	import type { ModuleEntry } from '#lib/api/types.ts';
	import * as Command from '#lib/components/ui/command/index.ts';
	import type { Locale, MessageKey } from '#lib/i18n/index.ts';
	import { getT } from '#lib/i18n/context.ts';
	import { availablePaletteActions, type PaletteActionId } from '#lib/command/actions.ts';
	import { platformIsMac, shortcutForPaletteAction, shortcutText } from '#lib/command/keyboard-shortcuts.ts';

	type SearchResult = { id: string; type: 'file' | 'knowledge' | 'conversation' | 'task'; title: string; snippet: string; href: string };
	type RoutineItem = { id: string; name: string; enabled: boolean };
	let {
		modules,
		isAdmin,
		locale,
		currentPath,
		setLocale,
		open = $bindable(false)
	}: {
		modules: ModuleEntry[];
		isAdmin: boolean;
		locale: Locale;
		currentPath: string;
		setLocale: (locale: Locale) => Promise<void>;
		open?: boolean;
	} = $props();
	const t = getT();
	const isMac = typeof navigator !== 'undefined' && platformIsMac(navigator.platform);
	let query = $state('');
	let results = $state<SearchResult[]>([]);
	let routines = $state<RoutineItem[]>([]);
	let loading = $state(false);
	let error = $state(false);
	let runningRoutine = $state(false);
	let actionError = $state(false);
	const actions = $derived(availablePaletteActions(modules, isAdmin));
	const resultGroups = $derived(
		(['knowledge', 'file', 'conversation', 'task'] as const)
			.map((type) => ({ type, items: results.filter((result) => result.type === type) }))
			.filter((group) => group.items.length > 0)
	);

	$effect(() => {
		const search = query.trim();
		results = [];
		error = false;
		if (search.length < 3) {
			loading = false;
			return;
		}
		const controller = new AbortController();
		loading = true;
		const timer = setTimeout(() => {
			void fetch(`/api/v1/search/global?q=${encodeURIComponent(search)}`, { signal: controller.signal })
				.then(async (response) => {
					if (!response.ok) throw new Error('SEARCH_FAILED');
					return await response.json() as { results: SearchResult[] };
				})
				.then((payload) => { results = payload.results; })
				.catch((cause: unknown) => {
					if (!(cause instanceof DOMException && cause.name === 'AbortError')) error = true;
				})
				.finally(() => { if (!controller.signal.aborted) loading = false; });
		}, 250);
		return () => {
			clearTimeout(timer);
			controller.abort();
		};
	});

	$effect(() => {
		if (!open || !modules.some((module) => module.key === 'routines')) return;
		let active = true;
		void getRoutines().then((items) => {
			if (active) routines = items.map(({ id, name, enabled }) => ({ id, name, enabled }));
		}).catch(() => {
			if (active) routines = [];
		});
		return () => { active = false; };
	});

	function close() {
		open = false;
		query = '';
	}

	async function runAction(id: PaletteActionId) {
		actionError = false;
		try {
			switch (id) {
				case 'navigate.chat': await goto('/chat'); break;
				case 'navigate.files': await goto('/files'); break;
				case 'navigate.tasks': await goto('/tasks'); break;
				case 'navigate.audio': await goto('/audio'); break;
				case 'navigate.routines': await goto('/routines'); break;
				case 'navigate.settings': await goto('/settings'); break;
				case 'navigate.tokens': await goto('/settings/tokens'); break;
				case 'navigate.usage': await goto('/settings/usage'); break;
				case 'navigate.admin': await goto('/admin'); break;
				case 'chat.new': {
					const conversation = await createConversation();
					await goto(`/chat/${conversation.id}`);
					break;
				}
				case 'tasks.new': await goto('/tasks?create=1'); break;
				case 'files.upload': await goto('/files?upload=1'); break;
				case 'chat.dictate': await goto('/chat?dictate=1'); break;
				case 'routines.run': {
					const routine = routines.find((item) => item.enabled);
					if (!routine) {
						await goto('/routines');
						break;
					}
					runningRoutine = true;
					await runRoutineNow(routine.id);
					await goto('/routines');
					break;
				}
				case 'language.switch': await setLocale(locale === 'en' ? 'de' : 'en'); break;
				case 'auth.signOut': await logout(); await goto('/login', { invalidateAll: true }); break;
			}
		} catch {
			actionError = true;
		} finally {
			runningRoutine = false;
			if (!actionError) close();
		}
	}

	async function runRoutine(id: string) {
		actionError = false;
		try {
			runningRoutine = true;
			await runRoutineNow(id);
			await goto('/routines');
		} catch {
			actionError = true;
		} finally {
			runningRoutine = false;
			if (!actionError) close();
		}
	}
</script>

<Command.Dialog
	bind:open
	bind:value={query}
	title={t('palette.title')}
	description={t('palette.description')}
	closeLabel={t('common.close')}
	class="glass-dialog border-(--glass-rim) bg-(--glass-panel) shadow-2xl"
>
	<Command.Input bind:value={query} placeholder={t('palette.placeholder')} aria-label={t('palette.searchLabel')} />
	<Command.List class="max-h-[min(60vh,34rem)] overflow-y-auto p-2">
		<Command.Group heading={t('palette.actionsHeading')}>
			{#each actions as action (action.id)}
				<Command.Item value={t(action.label)} onSelect={() => runAction(action.id)}>
					<span>{t(action.label)}</span>
					{#if shortcutForPaletteAction(action.id, currentPath)}<Command.Shortcut>{shortcutText(shortcutForPaletteAction(action.id, currentPath)!, isMac)}</Command.Shortcut>{/if}
				</Command.Item>
			{/each}
			{#each routines as routine (routine.id)}
				{#if routine.enabled}
					<Command.Item value={`${t('palette.runRoutine')} ${routine.name}`} disabled={runningRoutine} onSelect={() => runRoutine(routine.id)}>
						<span>{t('palette.runNamedRoutine', { name: routine.name })}</span>
					</Command.Item>
				{/if}
			{/each}
		</Command.Group>
		{#if query.trim().length >= 3}
			{#each resultGroups as group (group.type)}
				<Command.Group heading={t(`palette.type.${group.type}` as MessageKey)}>
					{#each group.items as result (`${result.type}-${result.id}`)}
						<Command.Item value={`${result.title} ${result.snippet}`} onSelect={() => { void goto(result.href).then(close); }}>
							<span class="grid min-w-0 gap-0.5">
								<span class="truncate font-medium">{result.title}</span>
								<span class="line-clamp-2 text-xs text-muted-foreground">{result.snippet}</span>
							</span>
						</Command.Item>
					{/each}
				</Command.Group>
			{/each}
		{/if}
		{#if !loading && !error && query.trim().length >= 3 && results.length === 0}
			<Command.Empty>{t('palette.noResults')}</Command.Empty>
		{/if}
	</Command.List>
	<p class="sr-only" aria-live="polite">
		{#if loading}{t('palette.loading')}{:else if error}{t('palette.error')}{:else if query.trim().length >= 3}{t('palette.resultCount', { count: results.length })}{/if}
	</p>
	{#if loading}<p role="status" class="m-0 px-4 pb-3 text-xs text-muted-foreground">{t('palette.loading')}</p>{/if}
	{#if error}<p role="alert" class="m-0 px-4 pb-3 text-xs text-destructive">{t('palette.error')}</p>{/if}
	{#if actionError}<p role="alert" class="m-0 px-4 pb-3 text-xs text-destructive">{t('palette.actionError')}</p>{/if}
</Command.Dialog>
