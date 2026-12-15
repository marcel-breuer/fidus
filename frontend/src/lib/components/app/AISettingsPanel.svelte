<script lang="ts">
	import { onMount } from 'svelte';
	import {
		deleteAIKey,
		getAISettings,
		resetAIFunction,
		saveAIFunction,
		saveAIKey,
		testAIConnection,
		type AIFunction,
		type AIProvider,
		type ConnectionTest,
		type FunctionSettings
	} from '#lib/api/ai-settings.ts';
	import { getAIKeyHint } from '#lib/api/ai-settings-policy.ts';
	import { getT } from '#lib/i18n/context.ts';
	import { Alert, AlertDescription } from '#lib/components/ui/alert/index.ts';
	import { Button } from '#lib/components/ui/button/index.ts';
	import ConfirmDialog from '#lib/components/app/ConfirmDialog.svelte';
	import { Input } from '#lib/components/ui/input/index.ts';
	import { Label } from '#lib/components/ui/label/index.ts';
	import * as Select from '#lib/components/ui/select/index.ts';

	type FunctionRow = FunctionSettings & { key: AIFunction };
	type KeyRow = { provider: AIProvider; hasKey: boolean; value: string; busy: boolean; error: boolean };
	type RowState = { busy: boolean; error: boolean; test: ConnectionTest | null };

	const t = getT();
	const providerNames: AIProvider[] = ['openai', 'openrouter'];
	const functionNames: AIFunction[] = ['chat', 'vision', 'summary', 'embedding', 'transcription', 'speech', 'web_search'];
	const allowedProviders: Record<AIFunction, AIProvider[]> = {
		chat: ['openai', 'openrouter'],
		vision: ['openai', 'openrouter'],
		summary: ['openai', 'openrouter'],
		embedding: ['openai', 'openrouter'],
		transcription: ['openai'],
		speech: ['openai'],
		web_search: ['openai']
	};
	// Backend ALLOWED_PROVIDERS is the source of truth; #129 may change it, so sync this map after that merge.
	const functionRows = $state<FunctionRow[]>([]);
	const keyRows = $state<KeyRow[]>(providerNames.map((provider) => ({ provider, hasKey: false, value: '', busy: false, error: false })));
	const rowStates = $state<Record<string, RowState>>({});
	let loading = $state(true);
	let loadError = $state(false);
	let allowUserAIKeys = $state(true);
	let allowServerKeyFallback = $state(true);
	let pendingDelete = $state<AIProvider | null>(null);

	onMount(() => { void load(); });

	async function load() {
		loading = true;
		loadError = false;
		try {
			const settings = await getAISettings();
			allowUserAIKeys = settings.allow_user_ai_keys;
			allowServerKeyFallback = settings.allow_server_key_fallback;
			const loadedFunctions = functionNames.map((key) => ({ key, ...settings.functions[key] }));
			functionRows.splice(0, functionRows.length, ...loadedFunctions);
			for (const row of loadedFunctions) originalRows[row.key] = row;
			for (const provider of providerNames) {
				const row = keyRows.find((candidate) => candidate.provider === provider);
				if (row) row.hasKey = settings.providers[provider]?.has_key ?? false;
			}
		} catch {
			loadError = true;
		} finally {
			loading = false;
		}
	}

	function isDirty(row: FunctionRow): boolean {
		return row.provider !== rowSettings(row.key).provider || row.model !== rowSettings(row.key).model || row.enabled !== rowSettings(row.key).enabled;
	}
	const originalRows = $state<Record<string, FunctionSettings>>({});
	function rowSettings(key: AIFunction): FunctionSettings {
		return originalRows[key] ?? functionRows.find((row) => row.key === key) ?? {
			provider: 'openai', model: '', default_provider: 'openai', default_model: '', enabled: null
		};
	}

	function getRowState(key: AIFunction): RowState {
		if (!rowStates[key]) rowStates[key] = { busy: false, error: false, test: null };
		return rowStates[key];
	}

	function replaceRow(key: AIFunction, settings: FunctionSettings) {
		const index = functionRows.findIndex((row) => row.key === key);
		if (index >= 0) functionRows[index] = { key, ...settings };
		originalRows[key] = settings;
	}

	async function saveKey(row: KeyRow) {
		if (!row.value.trim()) return;
		row.busy = true;
		row.error = false;
		try {
			await saveAIKey(row.provider, row.value);
			row.value = '';
			row.hasKey = true;
		} catch {
			row.error = true;
		} finally {
			row.busy = false;
		}
	}

	async function removeKey() {
		const provider = pendingDelete;
		pendingDelete = null;
		if (!provider) return;
		const row = keyRows.find((candidate) => candidate.provider === provider);
		if (!row) return;
		row.busy = true;
		row.error = false;
		try {
			await deleteAIKey(provider);
			row.hasKey = false;
			row.value = '';
		} catch {
			row.error = true;
		} finally {
			row.busy = false;
		}
	}

	async function saveFunction(row: FunctionRow): Promise<boolean> {
		const state = getRowState(row.key);
		state.busy = true;
		state.error = false;
		state.test = null;
		try {
			const saved = await saveAIFunction(row.key, row);
			replaceRow(row.key, saved);
			return true;
		} catch {
			state.error = true;
			return false;
		} finally {
			state.busy = false;
		}
	}

	async function resetFunction(key: AIFunction) {
		const state = getRowState(key);
		state.busy = true;
		state.error = false;
		state.test = null;
		try {
			replaceRow(key, await resetAIFunction(key));
		} catch {
			state.error = true;
		} finally {
			state.busy = false;
		}
	}

	async function testFunction(row: FunctionRow) {
		const state = getRowState(row.key);
		if (isDirty(row) && !(await saveFunction(row))) return;
		state.busy = true;
		state.error = false;
		state.test = null;
		try {
			state.test = await testAIConnection(row.key);
		} catch {
			state.error = true;
		} finally {
			state.busy = false;
		}
	}

	function testMessage(result: ConnectionTest): string {
		return result.ok ? t('aiSettings.testSuccess') : t(`aiSettings.testError.${result.error ?? 'CONNECTION_FAILED'}`);
	}
</script>

<section class="glass-inset grid gap-5 p-4 sm:p-5" aria-labelledby="ai-settings-title">
	<div class="grid gap-1">
		<h2 id="ai-settings-title" class="m-0 text-lg font-semibold">{t('aiSettings.title')}</h2>
		<p class="m-0 text-sm text-muted-foreground">{t('aiSettings.intro')}</p>
	</div>
	{#if loading}<p class="m-0" role="status">{t('common.loading')}</p>{/if}
	{#if loadError}<Alert variant="destructive"><AlertDescription class="text-foreground">{t('aiSettings.loadError')}</AlertDescription></Alert>{/if}
	{#if !loading && !loadError}
		{#if allowUserAIKeys}
		<section class="grid gap-3" aria-labelledby="ai-provider-keys-title">
			<h3 id="ai-provider-keys-title" class="m-0 font-semibold">{t('aiSettings.keysTitle')}</h3>
			{#each keyRows as row (row.provider)}
				<div class="glass-control grid gap-3 rounded-lg p-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end sm:p-4">
					<div class="grid gap-2">
						<div class="flex flex-wrap items-center gap-2">
							<Label for={`ai-key-${row.provider}`}>{t(`aiSettings.provider.${row.provider}`)}</Label>
							{#if row.hasKey}<span class="text-sm text-muted-foreground" role="status">{t('aiSettings.keySaved')}</span>{/if}
						</div>
						<Input id={`ai-key-${row.provider}`} type="password" autocomplete="new-password" bind:value={row.value} placeholder={t('aiSettings.keyPlaceholder')} disabled={row.busy} />
						{#if row.error}<p class="m-0 text-sm text-destructive" role="alert">{t('aiSettings.keyError')}</p>{/if}
					</div>
					<div class="flex flex-wrap gap-2">
						<Button type="button" disabled={row.busy || !row.value.trim()} onclick={() => saveKey(row)}>{row.hasKey ? t('aiSettings.replaceKey') : t('aiSettings.saveKey')}</Button>
						{#if row.hasKey}<Button type="button" variant="outline" disabled={row.busy} onclick={() => pendingDelete = row.provider}>{t('aiSettings.deleteKey')}</Button>{/if}
					</div>
				</div>
			{/each}
		</section>
		{:else}
		<p class="m-0 text-sm text-muted-foreground" role="status">{t('aiSettings.userKeysDisabled')}</p>
		{/if}

		<section class="grid gap-3" aria-labelledby="ai-functions-title">
			<h3 id="ai-functions-title" class="m-0 font-semibold">{t('aiSettings.functionsTitle')}</h3>
			{#each functionRows as row (row.key)}
				{@const state = rowStates[row.key] ?? { busy: false, error: false, test: null }}
				{@const providers = allowedProviders[row.key]}
				{@const hasProviderKey = keyRows.find((key) => key.provider === row.provider)?.hasKey ?? false}
				{@const keyHint = getAIKeyHint(allowUserAIKeys, allowServerKeyFallback, hasProviderKey)}
				<div class="glass-control grid gap-3 rounded-lg p-3 sm:p-4" aria-labelledby={`ai-function-${row.key}`}>
					<div class="grid gap-1">
						<h4 id={`ai-function-${row.key}`} class="m-0 font-semibold">{t(`aiSettings.function.${row.key}`)}</h4>
						{#if row.key === 'embedding'}<p class="m-0 text-sm text-muted-foreground">{t('aiSettings.embeddingWarning')}</p>{/if}
					</div>
					<div class="grid gap-3 md:grid-cols-2">
						<div class="grid content-start gap-1.5">
							<Label for={`ai-provider-${row.key}`}>{t('aiSettings.providerLabel')}</Label>
							<Select.Root type="single" value={row.provider} onValueChange={(value) => { if (value) { row.provider = value as AIProvider; state.test = null; } }} disabled={state.busy}>
								<Select.Trigger id={`ai-provider-${row.key}`} class="w-full">{t(`aiSettings.provider.${row.provider}`)}</Select.Trigger>
								<Select.Content>{#each providers as provider (provider)}<Select.Item value={provider} label={t(`aiSettings.provider.${provider}`)}>{t(`aiSettings.provider.${provider}`)}</Select.Item>{/each}</Select.Content>
							</Select.Root>
							{#if keyHint === 'serverFallback'}<p class="m-0 text-sm text-muted-foreground">{t('aiSettings.serverFallbackHint')}</p>
							{:else if keyHint === 'configureKey'}<p class="m-0 text-sm text-muted-foreground">{t('aiSettings.configureKeyAbove', { provider: t(`aiSettings.provider.${row.provider}`) })}</p>
							{:else if keyHint === 'unavailable'}<p class="m-0 text-sm text-muted-foreground">{t('aiSettings.noUsableKey', { provider: t(`aiSettings.provider.${row.provider}`) })}</p>{/if}
						</div>
						<div class="grid content-start gap-1.5">
							<Label for={`ai-model-${row.key}`}>{t('aiSettings.modelLabel')}</Label>
							<Input id={`ai-model-${row.key}`} bind:value={row.model} autocomplete="off" maxlength={128} disabled={state.busy} oninput={() => state.test = null} />
						</div>
					</div>
					{#if state.error}<p class="m-0 text-sm text-destructive" role="alert">{t('aiSettings.saveError')}</p>{/if}
					{#if state.test}<p class={`m-0 text-sm ${state.test.ok ? 'text-muted-foreground' : 'text-destructive'}`} role="status" aria-live="polite">{testMessage(state.test)}</p>{/if}
					<div class="flex flex-wrap gap-2">
						<Button type="button" disabled={state.busy || !isDirty(row)} onclick={() => saveFunction(row)}>{t('aiSettings.saveFunction')}</Button>
						<Button type="button" variant="outline" disabled={state.busy || (!isDirty(row) && row.provider === row.default_provider && row.model === row.default_model)} onclick={() => resetFunction(row.key)}>{t('aiSettings.resetFunction')}</Button>
						<Button type="button" variant="outline" disabled={state.busy || !row.model.trim()} onclick={() => testFunction(row)}>{state.busy ? t('aiSettings.testing') : t('aiSettings.testFunction')}</Button>
					</div>
				</div>
			{/each}
		</section>
	{/if}
</section>

<ConfirmDialog
	open={pendingDelete !== null}
	title={t('aiSettings.deleteKey')}
	description={t('aiSettings.deleteKeyConfirm', { provider: pendingDelete ? t(`aiSettings.provider.${pendingDelete}`) : '' })}
	confirmLabel={t('aiSettings.deleteKey')}
	cancelLabel={t('common.cancel')}
	onconfirm={removeKey}
	oncancel={() => pendingDelete = null}
/>
