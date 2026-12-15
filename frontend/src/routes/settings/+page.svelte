<script lang="ts">
	import { onMount } from 'svelte';
	import {
		getAgentSettings,
		getMasterPrompt,
		resetMasterPrompt,
		setKnowledgeAutoWrite,
		setMasterPrompt,
		setWriteMode,
		type WriteMode
	} from '#lib/api/agent.ts';
	import { getT } from '#lib/i18n/context.ts';
	import { Alert, AlertDescription } from '#lib/components/ui/alert/index.ts';
	import { Button } from '#lib/components/ui/button/index.ts';
	import ConfirmDialog from '#lib/components/app/ConfirmDialog.svelte';
	import { Card } from '#lib/components/ui/card/index.ts';
	import { Label } from '#lib/components/ui/label/index.ts';
	import { RadioGroup, RadioGroupItem } from '#lib/components/ui/radio-group/index.ts';
	import { Switch } from '#lib/components/ui/switch/index.ts';
	import { Textarea } from '#lib/components/ui/textarea/index.ts';
	import AISettingsPanel from '#lib/components/app/AISettingsPanel.svelte';

	const t = getT();
	let writeMode = $state<WriteMode>('ask');
	let knowledgeAutoWrite = $state(true);
	let masterPrompt = $state('');
	let masterPromptDraft = $state('');
	let loading = $state(true);
	let busy = $state(false);
	let error = $state('');
	let confirmPromptReset = $state(false);

	onMount(async () => {
		try {
			const [settings, prompt] = await Promise.all([getAgentSettings(), getMasterPrompt()]);
			writeMode = settings.write_mode;
			knowledgeAutoWrite = settings.knowledge_auto_write;
			masterPrompt = prompt;
			masterPromptDraft = prompt;
		} catch {
			error = t('settings.error');
		} finally {
			loading = false;
		}
	});

	async function run(action: () => Promise<void>) {
		busy = true;
		error = '';
		try {
			await action();
		} catch {
			error = t('settings.error');
		} finally {
			busy = false;
		}
	}

	function changeMode(mode: WriteMode) {
		void run(async () => { writeMode = await setWriteMode(mode); });
	}

	function changeKnowledgeAutoWrite(enabled: boolean) {
		void run(async () => { knowledgeAutoWrite = await setKnowledgeAutoWrite(enabled); });
	}

	function savePrompt() {
		void run(async () => {
			masterPrompt = await setMasterPrompt(masterPromptDraft);
			masterPromptDraft = masterPrompt;
		});
	}

	function resetPrompt() {
		confirmPromptReset = false;
		void run(async () => {
			masterPrompt = await resetMasterPrompt();
			masterPromptDraft = masterPrompt;
		});
	}
</script>

<svelte:head><title>{t('settings.title')} · {t('app.name')}</title></svelte:head>
<Card class="mx-auto grid w-full max-w-208 gap-4 p-[clamp(1rem,3vw,1.5rem)]">
	<h1 class="m-0 text-[1.4rem] font-bold">{t('settings.title')}</h1>
	{#if error}<Alert variant="destructive"><AlertDescription class="text-foreground">{error}</AlertDescription></Alert>{/if}
	{#if loading}<p class="m-0" role="status">{t('common.loading')}</p>{/if}
		<section class="glass-inset grid gap-2 px-4 py-3.5" aria-labelledby="write-mode-label">
			<div>
				<h2 id="write-mode-label" class="m-0 font-semibold">{t('settings.writeModeTitle')}</h2>
				<p class="m-0 text-sm text-muted-foreground">{t('settings.writeModeHelp')}</p>
			</div>
			<RadioGroup value={writeMode} onValueChange={(mode) => changeMode(mode as WriteMode)} disabled={loading || busy} aria-labelledby="write-mode-label" class="gap-0">
				<Label for="write-mode-ask" class="min-h-11 font-normal"><RadioGroupItem id="write-mode-ask" value="ask" class="border-muted-foreground" />{t('settings.writeModeAsk')}</Label>
				<Label for="write-mode-allow" class="min-h-11 font-normal"><RadioGroupItem id="write-mode-allow" value="allow" class="border-muted-foreground" />{t('settings.writeModeAllow')}</Label>
			</RadioGroup>
		</section>

		<section class="glass-inset grid gap-2 px-4 py-3.5" aria-labelledby="knowledge-auto-write-title">
			<div>
				<h2 id="knowledge-auto-write-title" class="m-0 font-semibold">{t('settings.knowledgeAutoWriteTitle')}</h2>
				<p class="m-0 text-sm text-muted-foreground">{t('settings.knowledgeAutoWriteHelp')}</p>
			</div>
			<div class="flex min-h-11 items-center justify-between gap-4">
				<Label for="knowledge-auto-write" class="min-h-11 flex-1 font-normal">{t('settings.knowledgeAutoWriteLabel')}</Label>
				<Switch id="knowledge-auto-write" checked={knowledgeAutoWrite} disabled={loading || busy} onCheckedChange={changeKnowledgeAutoWrite} />
			</div>
		</section>

		<section class="glass-inset grid gap-2 px-4 py-3.5" aria-labelledby="master-prompt-heading">
			<div>
				<h2 id="master-prompt-heading" class="m-0 font-semibold">{t('settings.masterPromptTitle')}</h2>
				<p class="m-0 text-sm text-muted-foreground">{t('settings.masterPromptHelp')}</p>
			</div>
			<div class="grid gap-1.5">
				<Label for="master-prompt" class="font-semibold">{t('settings.masterPromptLabel')}</Label>
				<Textarea id="master-prompt" bind:value={masterPromptDraft} rows={7} maxlength={5000} disabled={loading || busy} class="field-sizing-fixed min-h-0 resize-y" />
				<p class="m-0 text-right text-sm text-muted-foreground" aria-live="polite">{t('settings.masterPromptCount', { count: masterPromptDraft.length, max: 5000 })}</p>
			</div>
			<div class="flex flex-wrap gap-2">
				<Button type="button" disabled={loading || busy || !masterPromptDraft.trim() || masterPromptDraft === masterPrompt} onclick={savePrompt}>{t('settings.masterPromptSave')}</Button>
				<Button type="button" variant="outline" disabled={loading || busy} onclick={() => confirmPromptReset = true}>{t('settings.masterPromptReset')}</Button>
			</div>
		</section>

		<AISettingsPanel />
</Card>

<ConfirmDialog
	open={confirmPromptReset}
	title={t('settings.masterPromptReset')}
	description={t('settings.masterPromptConfirmReset')}
	confirmLabel={t('settings.masterPromptReset')}
	cancelLabel={t('common.cancel')}
	onconfirm={resetPrompt}
	oncancel={() => confirmPromptReset = false}
/>
