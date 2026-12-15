<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import {
		createRoutine,
		deleteRoutine,
		formatRoutineDate,
		getRoutineTemplates,
		getRoutines,
		runRoutineNow,
		updateRoutine,
		type Routine,
		type RoutineInput,
		type RoutineScheduleType,
		type RoutineStatus,
		type RoutineTemplate
	} from '#lib/api/routines.ts';
	import { getT } from '#lib/i18n/context.ts';
	import type { MessageKey } from '#lib/i18n/en.ts';
	import { Alert, AlertDescription } from '#lib/components/ui/alert/index.ts';
	import { Button } from '#lib/components/ui/button/index.ts';
	import { Card } from '#lib/components/ui/card/index.ts';
	import { Checkbox } from '#lib/components/ui/checkbox/index.ts';
	import ConfirmDialog from '#lib/components/app/ConfirmDialog.svelte';
	import { Input } from '#lib/components/ui/input/index.ts';
	import { Label } from '#lib/components/ui/label/index.ts';
	import { Textarea } from '#lib/components/ui/textarea/index.ts';
	import * as Select from '#lib/components/ui/select/index.ts';
	import { handleKeyboardListKeydown } from '#lib/command/keyboard-shortcuts.ts';

	const t = getT();
	const weekdays = [0, 1, 2, 3, 4, 5, 6] as const;
	const scheduleTypes: RoutineScheduleType[] = ['daily', 'weekly', 'weekdays', 'cron'];
	let items = $state<Routine[]>([]);
	let templates = $state<RoutineTemplate[]>([]);
	let loading = $state(true);
	let saving = $state(false);
	let error = $state('');
	let name = $state('');
	let prompt = $state('');
	let scheduleType = $state<RoutineScheduleType>('daily');
	let scheduleTime = $state('08:00');
	let weekday = $state('0');
	let cronExpression = $state('0 8 * * *');
	let timezone = $state('UTC');
	let webSearch = $state(false);
	let selectedTemplate = $state('');
	let editingId = $state<string | null>(null);
	let busyId = $state<string | null>(null);
	let deleteTarget = $state<Routine | null>(null);
	let expandedHistory = $state<Record<string, boolean>>({});

	async function refresh() {
		loading = true;
		error = '';
		try {
			[items, templates] = await Promise.all([getRoutines(), getRoutineTemplates()]);
		} catch {
			error = t('routines.error');
		} finally {
			loading = false;
		}
	}

	onMount(() => {
		timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
		void refresh();
	});

	function selectTemplate(id: string | undefined) {
		if (!id) return;
		selectedTemplate = id;
		const template = templates.find((item) => item.id === id);
		if (!template) return;
		name = t(template.name_key as MessageKey);
		prompt = template.prompt;
		webSearch = template.web_search;
	}

	function clearForm() {
		name = '';
		prompt = '';
		scheduleType = 'daily';
		scheduleTime = '08:00';
		weekday = '0';
		cronExpression = '0 8 * * *';
		webSearch = false;
		selectedTemplate = '';
		editingId = null;
	}

	function beginEdit(item: Routine) {
		editingId = item.id;
		selectedTemplate = '';
		name = item.name;
		prompt = item.prompt;
		scheduleType = item.schedule_type;
		scheduleTime = item.schedule_time?.slice(0, 5) ?? '08:00';
		weekday = String(item.weekday ?? 0);
		cronExpression = item.cron_expression ?? '0 8 * * *';
		timezone = item.timezone;
		webSearch = item.web_search;
	}

	function formInput(enabled = true): RoutineInput {
		return {
			name: name.trim(),
			prompt: prompt.trim(),
			schedule_type: scheduleType,
			schedule_time: scheduleType === 'cron' ? null : `${scheduleTime}:00`,
			weekday: scheduleType === 'weekly' ? Number(weekday) : null,
			cron_expression: scheduleType === 'cron' ? cronExpression.trim() : null,
			timezone: timezone.trim(),
			web_search: webSearch,
			enabled
		};
	}

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		saving = true;
		error = '';
		try {
			if (editingId) {
				const existing = items.find((item) => item.id === editingId);
				await updateRoutine(editingId, formInput(existing?.enabled ?? true));
			} else {
				await createRoutine(formInput());
			}
			clearForm();
			await refresh();
		} catch {
			error = t('routines.error');
		} finally {
			saving = false;
		}
	}

	async function toggle(item: Routine) {
		busyId = item.id;
		error = '';
		try {
			await updateRoutine(item.id, { enabled: !item.enabled });
			await refresh();
		} catch {
			error = t('routines.error');
		} finally {
			busyId = null;
		}
	}

	async function runNow(item: Routine) {
		busyId = item.id;
		error = '';
		try {
			await runRoutineNow(item.id);
			await refresh();
		} catch {
			error = t('routines.error');
		} finally {
			busyId = null;
		}
	}

	async function remove(item: Routine) {
		busyId = item.id;
		error = '';
		try {
			await deleteRoutine(item.id);
			deleteTarget = null;
			if (editingId === item.id) clearForm();
			await refresh();
		} catch {
			error = t('routines.error');
		} finally {
			busyId = null;
		}
	}

	function scheduleLabel(item: Routine): string {
		const label = t(`routines.schedule.${item.schedule_type}` as MessageKey);
		if (item.schedule_type === 'cron') return `${label}: ${item.cron_expression ?? ''}`;
		const timeLabel = item.schedule_time?.slice(0, 5) ?? '';
		if (item.schedule_type === 'weekly') {
			return `${label} · ${t(`routines.weekday.${item.weekday ?? 0}` as MessageKey)} · ${timeLabel}`;
		}
		return `${label} · ${timeLabel}`;
	}

	function statusLabel(status: RoutineStatus): string {
		return t(`routines.status.${status}` as MessageKey);
	}

	function dateLabel(value: string | null, zone: string): string {
		return formatRoutineDate(value, page.data.locale, zone);
	}

	function toggleHistory(id: string) {
		expandedHistory = { ...expandedHistory, [id]: !expandedHistory[id] };
	}

	function handleRoutineListKeydown(event: KeyboardEvent) {
		handleKeyboardListKeydown(event, (row) => {
			const routine = items.find((item) => item.id === row.dataset.keyboardId);
			if (routine) deleteTarget = routine;
		});
	}
</script>

<svelte:head><title>{t('routines.title')} · {t('app.name')}</title></svelte:head>

<div class="grid gap-4">
	<Card class="gap-4 p-[clamp(1rem,3vw,1.5rem)]">
		<div>
			<h1 class="m-0 text-[1.4rem] font-bold">{t('routines.title')}</h1>
			<p class="mb-0 mt-2 text-muted-foreground">{t('routines.description')}</p>
		</div>
		<form class="grid gap-3" onsubmit={submit}>
			{#if templates.length > 0}
				<div class="grid gap-1.5">
					<Label for="routine-template" class="font-semibold">{t('routines.templateLabel')}</Label>
					<Select.Root type="single" value={selectedTemplate} onValueChange={selectTemplate}>
						<Select.Trigger id="routine-template" class="w-full">
							{selectedTemplate ? t((templates.find((item) => item.id === selectedTemplate)?.name_key ?? 'routines.chooseTemplate') as MessageKey) : t('routines.chooseTemplate')}
						</Select.Trigger>
						<Select.Content>
							{#each templates as template (template.id)}
								<Select.Item value={template.id} label={t(template.name_key as MessageKey)}>{t(template.name_key as MessageKey)}</Select.Item>
							{/each}
						</Select.Content>
					</Select.Root>
				</div>
			{/if}
			<h2 class="m-0 text-lg font-semibold">{editingId ? t('routines.editing') : t('routines.create')}</h2>
			<div class="grid grid-cols-[repeat(auto-fit,minmax(min(100%,14rem),1fr))] gap-3">
				<div class="grid gap-1.5">
					<Label for="routine-name" class="font-semibold">{t('routines.name')}</Label>
					<Input id="routine-name" title={t('keyboard.shortcutHint', { keys: 'N' })} bind:value={name} maxlength={120} required />
				</div>
				<div class="grid gap-1.5">
					<Label for="routine-schedule" class="font-semibold">{t('routines.schedule')}</Label>
					<Select.Root type="single" value={scheduleType} onValueChange={(value) => { if (value) scheduleType = value as RoutineScheduleType; }}>
						<Select.Trigger id="routine-schedule" class="w-full">{t(`routines.schedule.${scheduleType}` as MessageKey)}</Select.Trigger>
						<Select.Content>
							{#each scheduleTypes as option (option)}
								<Select.Item value={option} label={t(`routines.schedule.${option}` as MessageKey)}>{t(`routines.schedule.${option}` as MessageKey)}</Select.Item>
							{/each}
						</Select.Content>
					</Select.Root>
				</div>
				{#if scheduleType === 'weekly'}
					<div class="grid gap-1.5">
						<Label for="routine-weekday" class="font-semibold">{t('routines.weekday')}</Label>
						<Select.Root type="single" value={weekday} onValueChange={(value) => { if (value) weekday = value; }}>
							<Select.Trigger id="routine-weekday" class="w-full">{t(`routines.weekday.${weekday}` as MessageKey)}</Select.Trigger>
							<Select.Content>
								{#each weekdays as day (day)}
									<Select.Item value={String(day)} label={t(`routines.weekday.${day}` as MessageKey)}>{t(`routines.weekday.${day}` as MessageKey)}</Select.Item>
								{/each}
							</Select.Content>
						</Select.Root>
					</div>
				{/if}
				{#if scheduleType === 'cron'}
					<div class="grid gap-1.5">
						<Label for="routine-cron" class="font-semibold">{t('routines.schedule.cron')}</Label>
						<Input id="routine-cron" bind:value={cronExpression} maxlength={100} required />
						<p class="m-0 text-sm text-muted-foreground">{t('routines.cronHelp')}</p>
					</div>
				{:else}
					<div class="grid gap-1.5">
						<Label for="routine-time" class="font-semibold">{t('routines.time')}</Label>
						<Input id="routine-time" type="time" bind:value={scheduleTime} required />
					</div>
				{/if}
				<div class="grid gap-1.5">
					<Label for="routine-timezone" class="font-semibold">{t('routines.timezone')}</Label>
					<Input id="routine-timezone" bind:value={timezone} maxlength={64} required />
				</div>
				<div class="grid gap-1.5">
					<Label for="routine-prompt" class="font-semibold">{t('routines.prompt')}</Label>
					<Textarea id="routine-prompt" bind:value={prompt} maxlength={20000} rows={5} class="resize-y" required />
				</div>
			</div>
			<div class="flex min-h-11 items-center gap-2">
				<Checkbox id="routine-web-search" checked={webSearch} onCheckedChange={(value) => webSearch = value === true} />
				<Label for="routine-web-search" class="font-normal">{t('routines.webSearch')}</Label>
			</div>
			<div class="flex flex-wrap gap-2">
				<Button type="submit" disabled={saving || !name.trim() || !prompt.trim() || !timezone.trim()}>{saving ? t('common.loading') : editingId ? t('routines.save') : t('routines.add')}</Button>
				{#if editingId}<Button type="button" variant="outline" onclick={clearForm}>{t('routines.cancel')}</Button>{/if}
			</div>
		</form>
		{#if error}<Alert variant="destructive"><AlertDescription class="text-foreground">{error}</AlertDescription></Alert>{/if}
	</Card>

	<Card class="gap-4 p-[clamp(1rem,3vw,1.5rem)]">
		<h2 class="m-0 text-lg font-semibold">{t('routines.title')}</h2>
		{#if loading}<p role="status" class="m-0">{t('routines.loading')}</p>
		{:else if items.length === 0}<p class="m-0 text-muted-foreground">{t('routines.empty')}</p>
		{:else}
			<ul data-keyboard-list class="m-0 grid list-none gap-3 p-0">
				{#each items as item (item.id)}
					<li class="glass-inset grid gap-3 rounded-xl p-4">
						<div class="flex flex-wrap items-start justify-between gap-3">
							<div class="grid gap-1">
								<h3 class="m-0 text-base font-semibold [overflow-wrap:anywhere]">{item.name}</h3>
								<p class="m-0 text-sm text-muted-foreground">{scheduleLabel(item)} · {item.timezone}</p>
								{#if item.next_run_at}<p class="m-0 text-sm text-muted-foreground">{t('routines.nextRun', { date: dateLabel(item.next_run_at, item.timezone) })}</p>{/if}
								{#if item.last_run_at}<p class="m-0 text-sm text-muted-foreground">{t('routines.lastRun', { date: dateLabel(item.last_run_at, item.timezone) })} · {item.last_status ? statusLabel(item.last_status) : ''}</p>{/if}
							</div>
							<div class="flex flex-wrap gap-2">
								<Button type="button" variant="outline" disabled={busyId === item.id} onclick={() => runNow(item)}>{t('routines.runNow')}</Button>
								<Button type="button" variant="outline" disabled={busyId === item.id} onclick={() => toggle(item)}>{item.enabled ? t('routines.pause') : t('routines.resume')}</Button>
								<Button data-keyboard-item data-keyboard-id={item.id} data-keyboard-open onkeydown={handleRoutineListKeydown} type="button" variant="outline" onclick={() => beginEdit(item)}>{t('routines.edit')}</Button>
								<Button type="button" variant="destructive" onclick={() => deleteTarget = item}>{t('routines.delete')}</Button>
							</div>
						</div>
						{#if item.runs.length > 0}
							<div class="grid gap-2">
								<Button
									type="button"
									variant="ghost"
									class="min-h-11 justify-between px-2 font-medium"
									aria-expanded={expandedHistory[item.id] ?? false}
									aria-controls={`routine-history-${item.id}`}
									onclick={() => toggleHistory(item.id)}
								>
									{t('routines.history')}
								</Button>
								<ul
									id={`routine-history-${item.id}`}
									hidden={!expandedHistory[item.id]}
									class="m-0 grid list-none gap-2 p-0"
								>
									{#each item.runs as run (run.id)}
										<li class="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 py-2">
											<span>{statusLabel(run.status)} · {dateLabel(run.finished_at ?? run.scheduled_for, item.timezone)}</span>
											{#if run.conversation_id}<a class="underline underline-offset-4" href={`/chat/${encodeURIComponent(run.conversation_id)}`}>{t('routines.openConversation')}</a>{/if}
										</li>
									{/each}
								</ul>
							</div>
						{/if}
					</li>
				{/each}
			</ul>
		{/if}
	</Card>
</div>

<ConfirmDialog
	open={deleteTarget !== null}
	title={t('routines.deleteTitle')}
	description={t('routines.deleteConfirm', { name: deleteTarget?.name ?? '' })}
	confirmLabel={t('routines.confirmDelete')}
	cancelLabel={t('common.cancel')}
	onconfirm={() => { if (deleteTarget) void remove(deleteTarget); }}
	oncancel={() => deleteTarget = null}
/>
